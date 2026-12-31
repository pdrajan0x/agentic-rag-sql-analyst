from dataclasses import dataclass, replace

from django.db import transaction
from django.utils.timezone import localdate

from .glossary import metric_search_text
from .inspection import fingerprint, inspect_catalog
from .models import CatalogEmbedding, CatalogEntry, CatalogJoin, CatalogState


class StaleCatalog(Exception):
    """The stored catalog does not match the approved schema."""


@dataclass(frozen=True)
class SyncResult:
    fingerprint: str
    entries: int
    joins: int
    updated: bool


def embedding_input(search_text: str) -> str:
    # Bound inputs conservatively below the 512-token provider limit.
    return search_text.encode("utf-8")[:480].decode("utf-8", errors="ignore").rstrip()


def current_snapshot():
    snapshot = inspect_catalog()
    effective_on = localdate()
    entries = []
    for entry in snapshot.entries:
        definitions = metric_search_text(entry["key"], effective_on=effective_on)
        if definitions:
            # Keep grain and aliases ahead of shared metric definitions in bounded embeddings.
            text = entry["search_text"] + "\n" + definitions
            entry = {**entry, "search_text": text, "fingerprint": fingerprint((entry["fingerprint"], text))}
        entries.append(entry)
    version = fingerprint((snapshot.fingerprint, [entry["fingerprint"] for entry in entries]))
    return replace(snapshot, entries=tuple(entries), fingerprint=version)


def require_current_snapshot():
    state = CatalogState.objects.select_for_update().filter(pk=1).first()
    if state is None:
        raise StaleCatalog("Sync the catalog before retrieving schema context.")
    snapshot = current_snapshot()
    if state.fingerprint != snapshot.fingerprint:
        raise StaleCatalog("The schema changed. Sync the catalog before retrieving schema context.")
    return snapshot


@transaction.atomic
def sync_catalog() -> SyncResult:
    CatalogState.objects.get_or_create(pk=1, defaults={"fingerprint": ""})
    state = CatalogState.objects.select_for_update().get(pk=1)
    snapshot = current_snapshot()
    updated = state.fingerprint != snapshot.fingerprint
    if updated:
        existing = CatalogEntry.objects.in_bulk(field_name="key")
        entries = {}
        for fields in snapshot.entries:
            key = fields["key"]
            old = existing.get(key)
            if old is not None and old.fingerprint == fields["fingerprint"]:
                entries[key] = old
                continue
            entry, _ = CatalogEntry.objects.update_or_create(key=key, defaults=fields)
            entries[key] = entry
            if old is not None:
                vectors = CatalogEmbedding.objects.filter(entry=entry)
                if embedding_input(old.search_text) == embedding_input(entry.search_text):
                    vectors.filter(fingerprint=old.fingerprint).update(fingerprint=entry.fingerprint)
                vectors.exclude(fingerprint=entry.fingerprint).delete()
        CatalogEntry.objects.exclude(key__in=entries).delete()

        CatalogJoin.objects.all().delete()
        joins = []
        for spec in snapshot.joins:
            fields = dict(spec)
            source = entries[fields.pop("source_key")]
            target = entries[fields.pop("target_key")]
            joins.append(CatalogJoin(source=source, target=target, **fields))
        CatalogJoin.objects.bulk_create(joins)
        state.fingerprint = snapshot.fingerprint
        state.save(update_fields=["fingerprint"])
    return SyncResult(snapshot.fingerprint, len(snapshot.entries), len(snapshot.joins), updated)
