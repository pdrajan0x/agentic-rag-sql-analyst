import re
from contextlib import contextmanager
from time import monotonic

from django.db import connection

from apps.commerce.models import BUSINESS_MODELS

SOURCES = {model._meta.db_table for model in BUSINESS_MODELS}
RELATION = re.compile(r'\b(?:FROM|JOIN)\s+"?([a-z_][a-z_0-9]*)"?', re.I)
STAGES = {
    "first": "Load the reporting snapshot",
    "resolve_policy": "Check policy and return requirements",
    "resolve_metric": "Identify metrics and filters",
    "resolve_sql_task": "Check the requested measure and filters",
    "resolve_sales_followup": "Resolve comparison periods and filters",
    "compare_city_net_sales": "Calculate net sales by city",
    "compare_approved_returns": "Check approved returns against delivery policies",
    "count_stock_alerts": "Check warehouse stock alerts",
    "search_documents": "Retrieve effective policy passages",
    "search_catalog": "Retrieve relevant schema and definitions",
    "_shipping_cities": "Find distinct shipping cities",
    "_order_counts": "Count orders by destination",
}


@contextmanager
def timed_step(steps, label):
    started = monotonic()
    step = {"label": label, "tables": [], "statements": []}
    steps.append(step)
    try:
        yield step
    except Exception:
        step["failed"] = True
        raise
    finally:
        step["ms"] = round((monotonic() - started) * 1000, 2)


def record_sources(step, sql, duration_ms):
    if not isinstance(sql, str):
        return
    names = RELATION.findall(sql)
    for table in names:
        if table in SOURCES or table.startswith(("knowledge_", "catalog_", "commerce_")):
            if table not in step["tables"]:
                step["tables"].append(table)
            step["database"] = connection.settings_dict["NAME"]
    # Only fixed business queries are eligible. Never interpolate bindings or
    # expose authorization lookups and internal policy records.
    if step["label"] in (STAGES["compare_city_net_sales"], STAGES["_shipping_cities"],
                         STAGES["count_stock_alerts"], STAGES["_order_counts"], STAGES["compare_approved_returns"]):
        if any(name in SOURCES for name in names) and len(step["statements"]) < 3:
            step["statements"].append({"sql": sql.strip()[:6000], "ms": duration_ms})
