from time import monotonic

from django.db import OperationalError, connection, transaction
from psycopg.errors import QueryCanceled

MAX_ANALYTICS_QUERIES = 4
INVESTIGATION_SECONDS = 20
STATEMENT_SECONDS = 3
TIME_LIMIT = "The investigation reached its time limit. Narrow the filters and try again."
QUERY_LIMIT = "The investigation reached its limit of four analytics queries."


class InvestigationLimit(Exception):
    pass


class InvestigationBudget:
    def __init__(self, *, seconds=INVESTIGATION_SECONDS, clock=monotonic):
        self.clock = clock
        self.deadline = clock() + seconds
        self.queries = 0

    def remaining(self):
        remaining = self.deadline - self.clock()
        if remaining <= 0:
            raise InvestigationLimit(TIME_LIMIT)
        return remaining

    def begin_query(self):
        remaining = self.remaining()
        if self.queries >= MAX_ANALYTICS_QUERIES:
            raise InvestigationLimit(QUERY_LIMIT)
        self.queries += 1
        return remaining

    def reviewed_query(self, service, **kwargs):
        self.begin_query()
        return self.read(service, **kwargs)

    def read(self, service, **kwargs):
        self.remaining()

        def set_timeout(execute, sql, params, many, context):
            if isinstance(sql, str) and sql.startswith(("SAVEPOINT ", "ROLLBACK TO SAVEPOINT ", "RELEASE SAVEPOINT ")):
                return execute(sql, params, many, context)
            milliseconds = max(1, int(min(STATEMENT_SECONDS, self.remaining()) * 1000))
            with connection.connection.cursor() as timeout_cursor:
                timeout_cursor.execute("SELECT set_config('statement_timeout', %s, true)", (str(milliseconds),))
            return execute(sql, params, many, context)

        try:
            with transaction.atomic(), connection.cursor() as cursor:
                cursor.execute("SHOW statement_timeout")
                (previous_timeout,) = cursor.fetchone()
                with connection.execute_wrapper(set_timeout):
                    result = service(**kwargs)
                cursor.execute("SELECT set_config('statement_timeout', %s, true)", (previous_timeout,))
        except OperationalError as error:
            if isinstance(error.__cause__, QueryCanceled):
                raise InvestigationLimit("A reviewed query timed out. Try narrowing the dates or filters.") from None
            raise
        self.remaining()
        return result
