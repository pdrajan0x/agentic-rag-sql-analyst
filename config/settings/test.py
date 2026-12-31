from .local import *  # noqa: F403

DATABASES = {"default": postgres_database("POSTGRES_ADMIN_DATABASE_URL")}  # noqa: F405
ANALYTICS_DATABASE_URLS = {}
AI_ENABLED = False
AI_FAKE_ENABLED = True
AI_FREE_VERIFICATION_FILE = ""
