import re
from collections.abc import Collection, Mapping
from datetime import date, datetime
from decimal import Decimal

import sqlglot
from sqlglot import exp
from sqlglot.dialects.postgres import Postgres
from sqlglot.errors import OptimizeError, SqlglotError
from sqlglot.optimizer.qualify import qualify
from sqlglot.optimizer.scope import Scope, traverse_scope
from sqlglot.parsers.postgres import PostgresParser

from .relations import REPORTING_COLUMNS, REPORTING_SCHEMA

ROW_LIMIT = 200
NAME = re.compile(r"[a-z_][a-z0-9_]{0,62}\Z")
NUMBER = re.compile(r"[0-9]{1,18}(?:\.[0-9]{1,8})?\Z")

ALLOWED_NODES = {
    exp.Select, exp.With, exp.CTE, exp.Subquery, exp.From, exp.Table, exp.TableAlias, exp.Join,
    exp.Column, exp.Identifier, exp.Alias, exp.Star, exp.Distinct, exp.Placeholder, exp.Literal,
    exp.Null, exp.Boolean, exp.Where, exp.Group, exp.Having, exp.Order, exp.Ordered, exp.Filter,
    exp.Paren, exp.And, exp.Or, exp.Not, exp.EQ, exp.NEQ, exp.GT, exp.GTE, exp.LT, exp.LTE,
    exp.Is, exp.In, exp.Between, exp.Add, exp.Sub, exp.Mul, exp.Div, exp.Neg,
    exp.Count, exp.Sum, exp.Avg, exp.Min, exp.Max, exp.Coalesce, exp.Nullif, exp.Round,
}

SELECT_OPTIONS = {
    "expressions", "from_", "with_", "where", "group", "having", "order", "distinct", "joins",
}


class InvalidQuery(ValueError):
    """The query is outside the exploratory SQL policy."""


class CorrectableQuery(InvalidQuery):
    """A straightforward read of an approved relation needs a column correction."""


class ReportingParser(PostgresParser):
    def _warn_unsupported(self):
        # SQLGlot's command fallback ordinarily logs the submitted SQL.
        raise InvalidQuery("Unsupported PostgreSQL statement.")


def validate_shape(tree):
    nodes = list(tree.walk())
    if len(nodes) > 220 or len(list(tree.find_all(exp.Select))) > 6 or len(list(tree.find_all(exp.Join))) > 3:
        raise InvalidQuery("Query exceeds the complexity limit.")
    for node in nodes:
        if type(node) not in ALLOWED_NODES:
            raise InvalidQuery("Unsupported SQL expression.")
        if isinstance(node, (exp.Identifier, exp.Placeholder)) and not (
            isinstance(node.this, str) and NAME.fullmatch(node.this)
        ):
            raise InvalidQuery("Use lowercase SQL identifiers and named parameters.")
        if isinstance(node, exp.Select) and any(value for key, value in node.args.items() if key not in SELECT_OPTIONS):
            raise InvalidQuery("Unsupported SELECT option.")
        if isinstance(node, (exp.With, exp.TableAlias)) and (node.args.get("recursive") or node.args.get("columns")):
            raise InvalidQuery("Recursive queries and column lists on aliases are unsupported.")
        if isinstance(node, exp.CTE) and node.alias in {*REPORTING_COLUMNS, "workspace_scope"}:
            raise InvalidQuery("A CTE alias cannot shadow a reporting relation.")
        if isinstance(node, exp.Table) and (node.catalog or node.db not in {"", REPORTING_SCHEMA}):
            raise InvalidQuery("Only approved reporting relations are available.")
        if isinstance(node, exp.Column) and (node.db or node.catalog or node.is_star):
            raise InvalidQuery("Use explicit approved columns.")
        if isinstance(node, exp.Star) and not (isinstance(node.parent, exp.Count) and node.parent.this is node):
            raise InvalidQuery("Use explicit approved columns.")
        if isinstance(node, exp.Literal) and (node.is_string or not NUMBER.fullmatch(node.this)):
            raise InvalidQuery("Bind text and other filter values as named parameters.")


def column_origin(scope, column):
    selected = scope.selected_sources.get(column.table)
    if selected is None:
        return None
    _, source = selected
    if isinstance(source, exp.Table):
        return (source.name, column.name) if column.name in REPORTING_COLUMNS.get(source.name, ()) else None
    if isinstance(source, Scope):
        expressions = [item.unalias() for item in source.expression.selects if item.alias_or_name == column.name]
        if len(expressions) == 1 and isinstance(expressions[0], exp.Column):
            return column_origin(source, expressions[0])
    return None


def validate_sources(tree, allowed_relations, allow_join):
    found_relation = False
    for scope in traverse_scope(tree):
        if scope.external_columns:
            raise InvalidQuery("Correlated queries and unresolved columns are unsupported.")
        for _, source in scope.selected_sources.values():
            if isinstance(source, exp.Table):
                if source.db != REPORTING_SCHEMA or source.name not in allowed_relations:
                    raise InvalidQuery("Only approved reporting relations are available.")
                found_relation = True
        for column in scope.columns:
            selected = scope.selected_sources.get(column.table)
            if selected is None:
                raise InvalidQuery("Use explicit approved columns.")
            _, source = selected
            names = REPORTING_COLUMNS[source.name] if isinstance(source, exp.Table) else source.expression.named_selects
            if column.name not in names:
                raise InvalidQuery("Use explicit approved columns.")
        for join in scope.expression.args.get("joins", []):
            on = join.args.get("on")
            if (
                not allow_join or join.side not in {"", "LEFT"} or join.kind not in {"", "INNER", "OUTER"}
                or join.method or join.args.get("using") or not isinstance(on, exp.EQ)
                or not isinstance(on.left, exp.Column) or not isinstance(on.right, exp.Column)
                or on.left.table == on.right.table or join.this.alias_or_name not in {on.left.table, on.right.table}
                or {column_origin(scope, on.left), column_origin(scope, on.right)}
                != {("order_lines", "line_id"), ("refund_allocations", "line_id")}
            ):
                raise InvalidQuery("Join order lines to refund allocations on line_id.")
    if not found_relation:
        raise InvalidQuery("Select from an approved reporting relation.")


def validate_parameter(value):
    if value is None or type(value) in {bool, date}:
        return
    if type(value) is datetime and value.utcoffset() is not None:
        return
    if type(value) is str and len(value) <= 200 and "\x00" not in value:
        try:
            value.encode("utf-8")
            return
        except UnicodeError:
            pass
    if type(value) is int and -(2**63) <= value < 2**63:
        return
    if type(value) is Decimal and value.is_finite():
        number = value.as_tuple()
        if len(number.digits) <= 28 and -12 <= number.exponent <= 12:
            return
    raise InvalidQuery("Unsupported parameter type or size.")


def _restrict_snapshot(tree, bound, snapshot):
    validate_parameter(snapshot)
    if type(snapshot) is not datetime:
        raise InvalidQuery("The reporting snapshot must be a timezone-aware timestamp.")
    name = "reporting_as_of"
    while name in bound:
        name += "_"
    for table in list(tree.find_all(exp.Table)):
        if table.db != REPORTING_SCHEMA:
            continue
        source = table.copy()
        alias = source.args.get("alias")
        source.set("alias", None)
        time_column = "placed_at" if table.name == "order_lines" else "recorded_at"
        restricted = exp.select(*REPORTING_COLUMNS[table.name]).from_(source).where(
            exp.LTE(this=exp.column(time_column), expression=exp.Placeholder(this=name)),
        )
        table.replace(exp.Subquery(this=restricted, alias=alias))
    bound[name] = snapshot


def validate_query(
    query: str, parameters: Mapping[str, object], *, allowed_relations: Collection[str] | None = None,
    allow_join: bool = True, snapshot: datetime | None = None,
) -> tuple[str, dict[str, object]]:
    if not isinstance(query, str) or not query.strip() or len(query) > 4096:
        raise InvalidQuery("Provide one SQL statement of at most 4096 characters.")
    if not isinstance(parameters, Mapping) or len(parameters) > 16:
        raise InvalidQuery("Provide up to 16 named parameters.")
    bound = dict(parameters)
    approved = REPORTING_COLUMNS.keys() if allowed_relations is None else REPORTING_COLUMNS.keys() & set(allowed_relations)
    try:
        dialect = Postgres()
        statements = ReportingParser(dialect=dialect).parse(dialect.tokenize(query), query)
        if len(statements) != 1 or not isinstance(statements[0], exp.Select):
            raise InvalidQuery("Provide one SELECT statement.")
        tree = statements[0]
        validate_shape(tree)
        names = {placeholder.this for placeholder in tree.find_all(exp.Placeholder)}
        if names != bound.keys():
            raise InvalidQuery("Provide exactly the named parameters used in the SQL.")
        for value in bound.values():
            validate_parameter(value)
        tables = list(tree.find_all(exp.Table))
        simple_read = (
            len(tables) == 1 and tables[0].name in approved
            and not tree.find(exp.Join, exp.With, exp.Subquery, exp.Lock)
        )
        try:
            tree = qualify(
                tree, dialect="postgres", db=REPORTING_SCHEMA, schema={REPORTING_SCHEMA: REPORTING_COLUMNS},
                expand_stars=False, quote_identifiers=False, identify=False, max_nodes=300,
            )
        except OptimizeError:
            if simple_read:
                raise CorrectableQuery("Use column names from the approved reporting relation.") from None
            raise
        validate_shape(tree)
        validate_sources(tree, approved, allow_join)
        labels = tree.named_selects
        if len(labels) > 16 or len(labels) != len(set(labels)):
            raise InvalidQuery("Select up to 16 columns with unique names.")
        if snapshot is not None:
            _restrict_snapshot(tree, bound, snapshot)
        statement = tree.limit(ROW_LIMIT + 1).sql(
            dialect="postgres", comments=False, unsupported_level=sqlglot.ErrorLevel.RAISE,
        )
        return statement, bound
    except (SqlglotError, RecursionError):
        raise InvalidQuery("Query could not be validated against the reporting schema.") from None
