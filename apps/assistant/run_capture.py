from time import monotonic

from .runs import record_run


def capture_run(*, user_id, workspace_id, question, result, broker, budget, started):
    return record_run(
        user_id=user_id, workspace_id=workspace_id, question=question, result=result,
        attempts=broker.attempts, duration_ms=round((monotonic() - started) * 1000),
        trace={
            "sql": result.sql_template, "query_duration_ms": result.query_duration_ms,
            "schema_source_ids": result.schema_source_ids, "failure_category": result.failure_category,
            "sql_executions": budget.queries, "steps": budget.steps,
        },
    )
