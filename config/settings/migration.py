from .base import *  # noqa: F403

DATABASES = {"default": postgres_database("MIGRATION_DATABASE_URL")}  # noqa: F405
