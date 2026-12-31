FROM node:26.14.0-bookworm-slim AS assets
WORKDIR /app
COPY package.json package-lock.json ./
RUN npm ci
COPY scripts/copy-assets.mjs scripts/
COPY static/src/ static/src/
COPY templates/ templates/
RUN npm run build

FROM python:3.14.7-slim-trixie
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 DJANGO_SETTINGS_MODULE=config.settings.production
WORKDIR /app
COPY requirements.txt requirements-deploy.txt ./
RUN pip install --no-cache-dir -r requirements-deploy.txt && pip check
COPY manage.py ./
COPY apps/ apps/
COPY config/ config/
COPY deploy/ deploy/
COPY templates/ templates/
COPY static/src/*.js static/src/run-print.css static/src/
COPY --from=assets /app/static/dist/ static/dist/
RUN SECRET_KEY=static-build-only DATABASE_URL=postgresql://unused@localhost/unused ALLOWED_HOSTS=localhost \
    python manage.py collectstatic --noinput
USER 10001:10001
CMD ["sh", "-c", "exec gunicorn config.wsgi:application --bind \"[::]:${PORT:-8000}\" --workers 1 --threads 2 --timeout 35 --no-control-socket --access-logfile -"]
