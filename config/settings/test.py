from .local import *  # noqa: F403

DATABASES = {"default": postgres_database("POSTGRES_ADMIN_DATABASE_URL")}  # noqa: F405
ANALYTICS_DATABASE_URLS = {}
