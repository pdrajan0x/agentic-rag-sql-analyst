import json
import os
from pathlib import Path

import dj_database_url
from django.core.exceptions import ImproperlyConfigured
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parents[2]
load_dotenv(BASE_DIR / ".env", interpolate=False)


def required_env(name):
    value = os.environ.get(name, "").strip()
    if not value:
        raise ImproperlyConfigured(f"Set {name} in the environment or .env.")
    return value


def env_list(name):
    return [item.strip() for item in os.environ.get(name, "").split(",") if item.strip()]


def env_flag(name, default):
    value = os.environ.get(name, "").strip().lower()
    if not value:
        return default
    if value not in {"true", "false"}:
        raise ImproperlyConfigured(f"{name} must be true or false.")
    return value == "true"


SECRET_KEY = required_env("SECRET_KEY")
DEBUG = False
ALLOWED_HOSTS = []

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "apps.accounts",
    "apps.assistant",
    "apps.catalog",
    "apps.commerce",
    "apps.knowledge",
    "apps.workspace",
]

PUBLIC_WORKSPACE = "seed-demo-42-a"

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "apps.accounts.public.PublicWorkspace",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "config.urls"
TEMPLATES = [{
    "BACKEND": "django.template.backends.django.DjangoTemplates",
    "DIRS": [BASE_DIR / "templates"],
    "APP_DIRS": True,
    "OPTIONS": {
        "context_processors": [
            "django.template.context_processors.request",
            "django.contrib.auth.context_processors.auth",
            "django.contrib.messages.context_processors.messages",
        ],
    },
}]
WSGI_APPLICATION = "config.wsgi.application"

def postgres_database(name):
    database = dj_database_url.parse(required_env(name), conn_max_age=0)
    if database["ENGINE"] != "django.db.backends.postgresql":
        raise ImproperlyConfigured(f"{name} must point to PostgreSQL.")
    return database


DATABASES = {"default": postgres_database("DATABASE_URL")}

try:
    ANALYTICS_DATABASE_URLS = json.loads(os.environ.get("ANALYTICS_DATABASE_URLS") or "{}")
    if not isinstance(ANALYTICS_DATABASE_URLS, dict) or any(
        not key.isascii() or not key.isdecimal() or str(int(key)) != key or int(key) < 1
        or not isinstance(url, str) or not url.strip()
        for key, url in ANALYTICS_DATABASE_URLS.items()
    ):
        raise ValueError
except ValueError:
    raise ImproperlyConfigured("ANALYTICS_DATABASE_URLS must map workspace IDs to connection URLs.") from None

try:
    ANALYTICS_DATABASE_URLS_BY_SLUG = json.loads(os.environ.get("ANALYTICS_DATABASE_URLS_BY_SLUG") or "{}")
    if not isinstance(ANALYTICS_DATABASE_URLS_BY_SLUG, dict) or any(
        not slug or not isinstance(url, str) or not url.strip()
        for slug, url in ANALYTICS_DATABASE_URLS_BY_SLUG.items()
    ):
        raise ValueError
except ValueError:
    raise ImproperlyConfigured(
        "ANALYTICS_DATABASE_URLS_BY_SLUG must map workspace slugs to connection URLs."
    ) from None

AUTH_USER_MODEL = "accounts.User"
AUTH_PASSWORD_VALIDATORS = [
    {"NAME": f"django.contrib.auth.password_validation.{validator}"}
    for validator in (
        "UserAttributeSimilarityValidator",
        "MinimumLengthValidator",
        "CommonPasswordValidator",
        "NumericPasswordValidator",
    )
]
LOGIN_URL = "login"
LOGIN_REDIRECT_URL = "workspace:ask"
LOGOUT_REDIRECT_URL = "login"

LANGUAGE_CODE = "en-in"
TIME_ZONE = "Asia/Kolkata"
USE_I18N = True
USE_TZ = True
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

STATIC_URL = "/static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
STATICFILES_DIRS = [BASE_DIR / "static"]

if not env_flag("AI_FREE_ONLY", True):
    raise ImproperlyConfigured("AI_FREE_ONLY must be true.")
AI_ENABLED = env_flag("AI_ENABLED", False)
AI_FAKE_ENABLED = env_flag("AI_FAKE_ENABLED", False)
if AI_ENABLED and AI_FAKE_ENABLED:
    raise ImproperlyConfigured("Select either live AI or the offline fake provider.")

for setting, expected in {
    "AI_PRIMARY_PROVIDER": "cloudflare",
    "AI_FALLBACK_PROVIDER": "groq",
    "CLOUDFLARE_GENERATION_MODEL": "@cf/openai/gpt-oss-120b",
    "CLOUDFLARE_EMBEDDING_MODEL": "@cf/baai/bge-base-en-v1.5",
    "GROQ_GENERATION_MODEL": "openai/gpt-oss-120b",
    "AI_EMBEDDING_DIMENSIONS": "768",
}.items():
    if (os.environ.get(setting, "").strip() or expected) != expected:
        raise ImproperlyConfigured(f"{setting} has an unsupported value for the free-only provider configuration.")

AI_FREE_VERIFICATION_FILE = os.environ.get("AI_FREE_VERIFICATION_FILE", "").strip()
AI_FREE_VERIFICATION_JSON = os.environ.get("AI_FREE_VERIFICATION_JSON", "").strip()
CLOUDFLARE_ACCOUNT_ID = os.environ.get("CLOUDFLARE_ACCOUNT_ID", "").strip()
CLOUDFLARE_API_TOKEN = os.environ.get("CLOUDFLARE_API_TOKEN", "").strip()
GROQ_ORGANIZATION_ID = os.environ.get("GROQ_ORGANIZATION_ID", "").strip()
GROQ_API_KEY = os.environ.get("GROQ_API_KEY", "").strip()
