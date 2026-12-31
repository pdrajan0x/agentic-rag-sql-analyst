import re
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum
from itertools import islice
from typing import Literal

import networkx as nx
from django.contrib.postgres.search import SearchQuery, SearchRank, SearchVector
from django.db import DatabaseError, transaction
from django.db.models import F, Value
from pgvector.django import CosineDistance

from .models import CatalogEmbedding, CatalogEntry, CatalogJoin

SEARCH_CONFIG = "english"
MAX_TERMS = 24
MAX_CANDIDATES = 24
MAX_SEEDS = 8
MAX_JOIN_HOPS = 4
MAX_CONTEXT_RELATIONS = 16
MAX_COSINE_DISTANCE = 0.65
RRF_CONSTANT = 60
WORDS = re.compile(r"[^\W_]+")


class CatalogStrategy(StrEnum):
    FULL = "full"
    VECTOR = "vector"
    HYBRID = "hybrid"
    HYBRID_JOIN = "hybrid_join"


@dataclass(frozen=True)
class CatalogRelation:
    key: str
    title: str
    section: str
    description: str
    grain: str
    aliases: tuple[str, ...]
    columns: tuple[dict, ...]
    reporting_name: str
    fingerprint: str


@dataclass(frozen=True)
class JoinContext:
    source: str
    target: str
    pairs: tuple[tuple[str, str], ...]
    reporting_pairs: tuple[tuple[str, str], ...]
    cardinality: str
    executable: bool
    fingerprint: str


@dataclass(frozen=True)
class JoinOption:
    relations: tuple[str, ...]
    joins: tuple[JoinContext, ...]


@dataclass(frozen=True)
class JoinClarification:
    source: str
    target: str
    options: tuple[JoinOption, ...]


@dataclass(frozen=True)
class CatalogContext:
    mode: Literal["hybrid", "keyword_only", "vector", "full"]
    entries: tuple[CatalogRelation, ...]
    joins: tuple[JoinContext, ...]
    clarifications: tuple[JoinClarification, ...]
    unconnected: tuple[tuple[str, str], ...]


def _keyword_keys(question, entries):
    terms = tuple(dict.fromkeys(WORDS.findall(question[:1000].casefold())))[:MAX_TERMS]
    if not terms:
        return ()
    search_query = SearchQuery(
        " OR ".join(f'"{term}"' for term in terms), config=SEARCH_CONFIG, search_type="websearch",
    )
    document = SearchVector("search_text", config=SEARCH_CONFIG)
    return tuple(
        entries.alias(document=document).filter(document=search_query)
        .annotate(rank=SearchRank(document, search_query, normalization=Value(32)))
        .order_by("-rank", "key").values_list("key", flat=True)[:MAX_CANDIDATES]
    )


def _embedding_keys(entries, namespace, query_vector):
    if not namespace or query_vector is None:
        return ()
    try:
        # A vector index failure should leave the keyword query and its transaction usable.
        with transaction.atomic():
            result = (
                CatalogEmbedding.objects.filter(namespace=namespace, fingerprint=F("entry__fingerprint"), entry__in=entries)
                .alias(distance=CosineDistance("vector", list(query_vector)))
                .filter(distance__lte=MAX_COSINE_DISTANCE)
                .order_by("distance", "entry__key").values_list("entry__key", flat=True)[:MAX_CANDIDATES]
            )
            return tuple(result)
    except DatabaseError:
        return ()


def _fused_keys(*ranked_lists):
    scores = defaultdict(float)
    for keys in ranked_lists:
        for rank, key in enumerate(keys, 1):
            scores[key] += 1 / (RRF_CONSTANT + rank)
    return tuple(sorted(scores, key=lambda key: (-scores[key], key)))


def _join_context(join):
    return JoinContext(
        join.source.key, join.target.key, tuple(map(tuple, join.pairs)), tuple(map(tuple, join.reporting_pairs)),
        join.cardinality, join.executable, join.fingerprint,
    )


def _join_records(entries, executable_only):
    joins = CatalogJoin.objects.filter(source__in=entries, target__in=entries).select_related(
        "source", "target",
    ).order_by("source__key", "target__key", "pk")
    return joins.filter(executable=True) if executable_only else joins


def _expand_joins(selected, entries, executable_only):
    if len(selected) < 2:
        return selected, (), (), ()

    graph = nx.Graph()
    graph.add_nodes_from(selected)
    edges = {}
    for join in _join_records(entries, executable_only):
        # Represent join records as nodes so distinct key pairs can compete between the same relations.
        edge = _join_context(join)
        edges[join.pk] = edge
        weight = 1 if join.executable else MAX_CONTEXT_RELATIONS + 1
        graph.add_edge(edge.source, join.pk, weight=weight)
        graph.add_edge(join.pk, edge.target, weight=weight)

    used_relations = dict.fromkeys(selected)
    used_joins = {}
    clarifications = []
    unconnected = []
    root, *targets = selected
    for target in targets:
        try:
            paths = list(islice(nx.all_shortest_paths(graph, root, target, weight="weight"), 2))
        except nx.NetworkXNoPath:
            unconnected.append((root, target))
            continue
        options = tuple(
            JoinOption(tuple(path[::2]), tuple(edges[node] for node in path[1::2]))
            for path in paths
            if len(path[1::2]) <= MAX_JOIN_HOPS
        )
        if len(options) > 1:
            clarifications.append(JoinClarification(root, target, options))
        elif options and len(used_relations.keys() | set(options[0].relations)) <= MAX_CONTEXT_RELATIONS:
            option = options[0]
            used_relations.update(dict.fromkeys(option.relations))
            used_joins.update({(join.source, join.target, join.pairs): join for join in option.joins})
        else:
            unconnected.append((root, target))
    return tuple(used_relations), tuple(used_joins.values()), tuple(clarifications), tuple(unconnected)


def retrieve_ranked_context(
    question: str,
    *,
    namespace: str | None = None,
    query_vector: Sequence[float] | None = None,
    seeds: Sequence[str] = (),
    limit: int = 4,
    executable_only: bool = False,
    strategy: CatalogStrategy = CatalogStrategy.HYBRID_JOIN,
) -> CatalogContext:
    """Rank approved entries from a verified catalog using an optional validated query vector."""
    if not 1 <= limit <= MAX_SEEDS or len(seeds) > limit:
        raise ValueError(f"Provide up to {MAX_SEEDS} catalog seeds and a limit that covers them.")
    entries = CatalogEntry.objects.all()
    if executable_only:
        entries = entries.exclude(reporting_name="")
    if seeds:
        known_seeds = set(entries.filter(key__in=seeds).values_list("key", flat=True))
        if known_seeds != set(seeds):
            raise ValueError("Catalog seeds must be current, approved relation names.")
    if strategy == CatalogStrategy.FULL:
        selected = tuple(entries.order_by("key").values_list("key", flat=True))
        mode = "full"
    else:
        embedding_keys = _embedding_keys(entries, namespace, query_vector)
        if strategy == CatalogStrategy.VECTOR:
            selected = tuple(dict.fromkeys((*seeds, *embedding_keys)))[:limit]
            mode = "vector"
        else:
            keyword_keys = _keyword_keys(question, entries)
            selected = tuple(dict.fromkeys((*seeds, *_fused_keys(keyword_keys, embedding_keys))))[:limit]
            mode = "hybrid" if embedding_keys else "keyword_only"
    if strategy == CatalogStrategy.HYBRID_JOIN:
        keys, joins, clarifications, unconnected = _expand_joins(selected, entries, executable_only)
    else:
        keys = selected
        joins = tuple(map(_join_context, _join_records(entries.filter(key__in=keys), executable_only)))
        clarifications, unconnected = (), ()
    by_key = entries.in_bulk(keys, field_name="key")
    return CatalogContext(
        mode=mode,
        entries=tuple(
            CatalogRelation(
                entry.key, entry.title, entry.section, entry.description, entry.grain, tuple(entry.aliases),
                tuple(entry.columns), entry.reporting_name, entry.fingerprint,
            )
            for key in keys
            if (entry := by_key.get(key)) is not None
        ),
        joins=joins,
        clarifications=clarifications,
        unconnected=unconnected,
    )
