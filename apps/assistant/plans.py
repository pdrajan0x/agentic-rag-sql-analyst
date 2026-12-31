"""The model's output is a proposal. Only typed plans reach the reporting gateway."""

import json
import re
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal

from apps.analytics.sql_validation import NAME, ROW_LIMIT, validate_parameter


def _object(properties):
    return {"type": "object", "properties": properties, "required": list(properties), "additionalProperties": False}


_STRING = {"type": "string"}
_NULLABLE_TEXT = {"type": ["string", "null"]}
_KINDS = ("text", "integer", "decimal", "boolean", "date", "timestamp", "null")
PLAN_SCHEMA = _object({
    "sql": _NULLABLE_TEXT,
    "parameters": {"type": "array", "items": _object({
        "name": _STRING,
        "kind": {"type": "string", "enum": list(_KINDS)},
        "value": _NULLABLE_TEXT,
    })},
})

_DECIMAL = re.compile(r"-?[0-9]{1,28}(?:\.[0-9]{1,12})?\Z")
_INTEGER = re.compile(r"-?[0-9]{1,19}\Z")


class InvalidPlan(ValueError):
    """The generation is outside the assistant response schema."""


@dataclass(frozen=True)
class NumericClaim:
    row: int
    column: str
    value: Decimal


@dataclass(frozen=True)
class QueryPlan:
    sql: str | None
    parameters: dict[str, object]
    claims: tuple[NumericClaim, ...]


def _keys(value, *names):
    if not isinstance(value, dict) or value.keys() != set(names):
        raise InvalidPlan("Unexpected plan fields.")


def _unique_object(items):
    obj = dict(items)
    if len(obj) != len(items):
        raise InvalidPlan("Plan fields must be unique.")
    return obj


def _text(value, max_length, *, nullable=False):
    if nullable and value is None:
        return
    if not isinstance(value, str) or not value.strip() or len(value) > max_length or "\x00" in value:
        raise InvalidPlan("Plan text exceeded its allowed size or type.")
    try:
        value.encode("utf-8")
    except UnicodeError:
        raise InvalidPlan("Plan text must be valid UTF-8.") from None


def _parameter(parameter):
    _keys(parameter, "name", "kind", "value")
    name, kind, value = parameter["name"], parameter["kind"], parameter["value"]
    if not isinstance(name, str) or not NAME.fullmatch(name) or kind not in _KINDS:
        raise InvalidPlan("Use approved parameter names and types.")
    if kind == "null":
        if value is not None:
            raise InvalidPlan("A null parameter requires a null value.")
        return name, None
    _text(value, 200)
    try:
        if kind == "integer":
            if not _INTEGER.fullmatch(value):
                raise InvalidPlan("An integer parameter must use decimal digits.")
            value = int(value)
        if kind == "decimal":
            if not _DECIMAL.fullmatch(value):
                raise InvalidPlan("A decimal parameter must be finite.")
            value = Decimal(value)
        if kind == "boolean":
            if value not in {"true", "false"}:
                raise InvalidPlan("A boolean parameter must be true or false.")
            value = value == "true"
        if kind == "date":
            value = date.fromisoformat(value)
        if kind == "timestamp":
            value = datetime.fromisoformat(value)
        validate_parameter(value)
    except ValueError:
        raise InvalidPlan("A bound parameter value does not match its type.") from None
    return name, value


def _claims(raw):
    if not isinstance(raw, list) or len(raw) > 8:
        raise InvalidPlan("Use up to eight numeric claims.")
    claims = []
    for claim in raw:
        _keys(claim, "row", "column", "value")
        row, column, value = claim["row"], claim["column"], claim["value"]
        if (type(row) is not int or row < 0 or row >= ROW_LIMIT or not isinstance(column, str) or not NAME.fullmatch(column)
                or not isinstance(value, str) or not _DECIMAL.fullmatch(value)):
            raise InvalidPlan("A numeric claim must identify a row and numeric column value.")
        claims.append(NumericClaim(row, column, Decimal(value)))
    return tuple(claims)


def decode_plan(content: str) -> QueryPlan:
    _text(content, 8192)
    try:
        raw = json.loads(content, object_pairs_hook=_unique_object)
    except (ValueError, RecursionError):
        raise InvalidPlan("The model did not return a single structured plan.") from None
    # The small live schema needs only SQL and typed bindings. Offline plans
    # may also include the original route and claims for evidence checks.
    if isinstance(raw, dict) and raw.keys() == set(PLAN_SCHEMA["required"]):
        raw.update(
            route="clarification" if raw["sql"] is None else "query",
            claims=[], narrative=None, clarification=None,
        )
    _keys(raw, "route", "sql", "parameters", "claims", "narrative", "clarification")
    route, statement = raw["route"], raw["sql"]
    _text(raw["narrative"], 1000, nullable=True)
    _text(raw["clarification"], 300, nullable=True)
    if not isinstance(raw["parameters"], list) or len(raw["parameters"]) > 16:
        raise InvalidPlan("Use up to 16 typed parameters.")
    parameters = dict(_parameter(parameter) for parameter in raw["parameters"])
    if len(parameters) != len(raw["parameters"]):
        raise InvalidPlan("Parameter names must be unique.")
    if route == "clarification" and statement is None and not parameters and raw["claims"] == []:
        return QueryPlan(None, {}, ())
    if route != "query" or raw["clarification"] is not None:
        raise InvalidPlan("Choose one supported plan route.")
    _text(statement, 4096)
    try:
        claims = _claims(raw["claims"])
    except InvalidPlan:
        claims = ()
    return QueryPlan(statement, parameters, claims)
