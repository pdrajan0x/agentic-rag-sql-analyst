"""Inspect the approved commerce and reporting schema without reading business rows."""

import hashlib
import json
from dataclasses import dataclass

from django.db import connection

from apps.analytics.relations import REPORTING_COLUMNS, REPORTING_SCHEMA
from apps.commerce.models import BUSINESS_MODELS

from .curation import JOINS, TABLES


@dataclass(frozen=True)
class CatalogSnapshot:
    fingerprint: str
    entries: tuple[dict, ...]
    joins: tuple[dict, ...]


@dataclass(frozen=True)
class Relation:
    kind: str
    options: tuple[str, ...]
    definition: str | None
    columns: dict[str, dict]
    constraints: tuple[dict, ...]


# Query pg_catalog directly because the web login has no reporting schema USAGE.
# All scopes and relation names come from the reviewed registry.
INSPECT_SQL = """
SELECT ns.nspname, c.relname, c.relkind, c.reloptions,
       CASE WHEN c.relkind = 'v' THEN pg_catalog.pg_get_viewdef(c.oid, false) END,
       COALESCE((
           SELECT jsonb_object_agg(a.attname, jsonb_build_object(
               'type', pg_catalog.format_type(a.atttypid, a.atttypmod),
               'base_type', t.typname, 'nullable', NOT a.attnotnull
           ))
           FROM pg_catalog.pg_attribute a JOIN pg_catalog.pg_type t ON t.oid = a.atttypid
           WHERE a.attrelid = c.oid AND a.attnum > 0 AND NOT a.attisdropped
       ), '{}'::jsonb)::text,
       COALESCE((
           SELECT jsonb_agg(jsonb_build_object(
               'type', k.contype, 'target_table', dst.relname, 'target_schema', dst_ns.nspname,
               'pairs', (
                   SELECT jsonb_agg(jsonb_build_array(src_a.attname, dst_a.attname) ORDER BY idx.i)
                   FROM pg_catalog.generate_subscripts(k.conkey, 1) AS idx(i)
                   JOIN pg_catalog.pg_attribute src_a
                     ON src_a.attrelid = k.conrelid AND src_a.attnum = k.conkey[idx.i]
                   LEFT JOIN pg_catalog.pg_attribute dst_a
                     ON dst_a.attrelid = k.confrelid AND dst_a.attnum = k.confkey[idx.i]
               )
           ) ORDER BY k.conname)
           FROM pg_catalog.pg_constraint k
           LEFT JOIN pg_catalog.pg_class dst ON dst.oid = k.confrelid
           LEFT JOIN pg_catalog.pg_namespace dst_ns ON dst_ns.oid = dst.relnamespace
           WHERE k.conrelid = c.oid AND k.contype IN ('p', 'u', 'f') AND k.convalidated
       ), '[]'::jsonb)::text
FROM pg_catalog.pg_class c JOIN pg_catalog.pg_namespace ns ON ns.oid = c.relnamespace
WHERE (ns.nspname = 'public' AND c.relkind IN ('r', 'p') AND c.relname = ANY(%s))
   OR (ns.nspname = %s AND c.relkind = 'v' AND c.relname = ANY(%s))
"""

POSTGRES_TYPES = {
    "BIGINT": "int8",
    "VARCHAR": "varchar",
    "TIMESTAMPTZ": "timestamptz",
    "INT": "int4",
    "DECIMAL": "numeric",
}


def fingerprint(value: object) -> str:
    canonical = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode()).hexdigest()


def _read_relations(public_tables: set[str]) -> dict[tuple[str, str], Relation]:
    with connection.cursor() as cursor:
        cursor.execute(INSPECT_SQL, (sorted(public_tables), REPORTING_SCHEMA, sorted((*REPORTING_COLUMNS, "workspace_scope"))))
        return {
            (schema, table): Relation(kind, tuple(options or ()), definition, json.loads(columns), tuple(json.loads(constraints)))
            for schema, table, kind, options, definition, columns, constraints in cursor.fetchall()
        }


def _key_flags(relation: Relation, column: str) -> tuple[bool, bool]:
    types = {
        constraint["type"] for constraint in relation.constraints
        if constraint["pairs"] == [[column, None]]
    }
    return "p" in types, bool(types & {"p", "u"})


def _column_context(spec, table: str, model_fields: dict, relations: dict) -> list[dict]:
    columns = []
    for declaration in spec.columns:
        origin = declaration.table or table
        relation = relations.get(("public", origin))
        model_field = model_fields.get(origin, {}).get(declaration.name)
        metadata = relation.columns.get(declaration.name) if relation else None
        if metadata is None or model_field is None:
            continue
        primary_key, unique = _key_flags(relation, declaration.name)
        choices = {value for value, _ in model_field.flatchoices}
        columns.append({
            "name": declaration.name,
            "table": origin,
            "description": declaration.description,
            "type": metadata["type"],
            "django_type": model_field.get_internal_type(),
            "nullable": metadata["nullable"],
            "primary_key": primary_key,
            "unique": unique,
            "sensitivity": declaration.sensitivity,
            "values": [value for value in declaration.values if value in choices],
            "reporting_name": declaration.report_name,
        })
    return columns


def _is_security_barrier(relation: Relation | None) -> bool:
    return bool(relation and "security_barrier=true" in relation.options and "security_invoker=true" not in relation.options)


def _reporting_relation(name: str, columns: list[dict], relations: dict) -> Relation | None:
    if not name:
        return None
    schema, view_name = name.split(".")
    approved = REPORTING_COLUMNS.get(view_name)
    view = relations.get((schema, view_name))
    scope = relations.get((schema, "workspace_scope"))
    if schema != REPORTING_SCHEMA or not _is_security_barrier(view) or not _is_security_barrier(scope) or not approved:
        return None
    if set(scope.columns) != {"workspace_id"} or scope.columns["workspace_id"]["base_type"] != "int8":
        return None
    projected_types = {column["reporting_name"]: column["type"] for column in columns if column["reporting_name"]}
    if view.columns.keys() != approved.keys() or projected_types.keys() != approved.keys():
        return None
    if any(
        view.columns[column]["base_type"] != POSTGRES_TYPES[sql_type]
        or view.columns[column]["type"] != projected_types[column]
        for column, sql_type in approved.items()
    ):
        return None
    return view


def _build_entry(spec, model_fields: dict, relations: dict) -> dict | None:
    if ("public", spec.table) not in relations or spec.table not in model_fields:
        return None
    columns = _column_context(spec, spec.table, model_fields, relations)
    view = _reporting_relation(spec.reporting_relation, columns, relations)
    if view is None:
        for column in columns:
            column["reporting_name"] = ""
    search_text = " ".join((
        spec.title, spec.grain, *spec.aliases,
        *(" ".join((column["reporting_name"].replace("_", " "), *column["values"]))
          for column in columns if column["reporting_name"]),
        spec.description, *(column["description"] for column in columns),
    ))
    entry = {
        "key": spec.key,
        "title": spec.title,
        "section": spec.section,
        "description": spec.description,
        "grain": spec.grain,
        "aliases": list(spec.aliases),
        "columns": columns,
        "reporting_name": spec.reporting_relation if view else "",
        "search_text": search_text,
    }
    view_definitions = (view.definition, relations[(REPORTING_SCHEMA, "workspace_scope")].definition) if view else None
    entry["fingerprint"] = fingerprint((entry, view_definitions))
    return entry


def _build_join(spec, tables: dict, entries: dict, model_fields: dict, relations: dict) -> dict | None:
    source, target = entries.get(spec.source), entries.get(spec.target)
    if source is None or target is None:
        return None
    source_table, target_table = tables[spec.source].table, tables[spec.target].table
    pairs = [list(pair) for pair in spec.pairs]
    if ["workspace_id", "workspace_id"] not in pairs:
        return None
    if not any(
        constraint["type"] == "f" and constraint["target_schema"] == "public"
        and constraint["target_table"] == target_table and constraint["pairs"] == pairs
        for constraint in relations[("public", source_table)].constraints
    ):
        return None
    if not any(
        getattr(model_fields[source_table].get(left), "related_model", None)
        and model_fields[source_table][left].related_model._meta.db_table == target_table
        and model_fields[source_table][left].target_field.column == right
        for left, right in pairs
    ):
        return None
    source_projection = {column["reporting_name"] for column in source["columns"] if column["reporting_name"]}
    target_projection = {column["reporting_name"] for column in target["columns"] if column["reporting_name"]}
    executable = bool(spec.reporting_pairs) and all(
        left in source_projection and right in target_projection for left, right in spec.reporting_pairs
    )
    join = {
        "source_key": spec.source,
        "target_key": spec.target,
        "pairs": pairs,
        "reporting_pairs": [list(pair) for pair in spec.reporting_pairs] if executable else [],
        "cardinality": "many_to_one",
        "executable": executable,
    }
    join["fingerprint"] = fingerprint((join, source["fingerprint"], target["fingerprint"]))
    return join


def inspect_catalog() -> CatalogSnapshot:
    tables = {spec.key: spec for spec in TABLES}
    public_tables = {spec.table for spec in TABLES} | {column.table for spec in TABLES for column in spec.columns if column.table}
    models = {model._meta.db_table: model for model in BUSINESS_MODELS if model._meta.db_table in public_tables}
    model_fields = {
        name: {field.column: field for field in model._meta.local_fields}
        for name, model in models.items()
    }
    relations = _read_relations(set(models))
    entries = {}
    for key, spec in sorted(tables.items()):
        if entry := _build_entry(spec, model_fields, relations):
            entries[key] = entry
    joins = []
    for spec in sorted(JOINS, key=lambda join: (join.source, join.target)):
        if join := _build_join(spec, tables, entries, model_fields, relations):
            joins.append(join)
    result_entries = tuple(entries.values())
    result_joins = tuple(joins)
    return CatalogSnapshot(fingerprint((result_entries, result_joins)), result_entries, result_joins)
