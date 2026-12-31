FROM python:3.14.7-slim-bookworm AS python
COPY requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir -r /tmp/requirements.txt && pip check

FROM pgvector/pgvector:0.8.2-pg17-bookworm
COPY --from=python /usr/local/ /usr/local/
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /opt/analyst
COPY manage.py ./
COPY apps/ apps/
COPY config/ config/
COPY deploy/ deploy/
COPY --chmod=755 deploy/postgres-entrypoint.sh /usr/local/bin/analyst-postgres
RUN python -c 'import django, psycopg, ssl'
ENTRYPOINT ["analyst-postgres"]
CMD ["postgres"]
