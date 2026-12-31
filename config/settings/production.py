import os
import re

from django.core.exceptions import ImproperlyConfigured

from .base import *  # noqa: F403

ALLOWED_HOSTS = env_list("ALLOWED_HOSTS")  # noqa: F405
CSRF_TRUSTED_ORIGINS = env_list("CSRF_TRUSTED_ORIGINS")  # noqa: F405

if os.environ.get("RAILWAY_PROJECT_ID"):
    public_host = os.environ.get("RAILWAY_PUBLIC_DOMAIN", "").strip().lower()
    if public_host and not re.fullmatch(r"[a-z0-9-]+(?:\.[a-z0-9-]+)+", public_host):
        raise ImproperlyConfigured("RAILWAY_PUBLIC_DOMAIN must be a hostname.")
    if public_host and public_host not in ALLOWED_HOSTS:
        ALLOWED_HOSTS.append(public_host)
    if "healthcheck.railway.app" not in ALLOWED_HOSTS:
        ALLOWED_HOSTS.append("healthcheck.railway.app")
    if public_host and (public_origin := f"https://{public_host}") not in CSRF_TRUSTED_ORIGINS:
        CSRF_TRUSTED_ORIGINS.append(public_origin)

if not ALLOWED_HOSTS or "*" in ALLOWED_HOSTS:
    raise ImproperlyConfigured("Configure explicit production ALLOWED_HOSTS.")

SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
SECURE_SSL_REDIRECT = True
SECURE_REDIRECT_EXEMPT = [r"^ready/$"]
SESSION_COOKIE_SECURE = True
CSRF_COOKIE_SECURE = True
SECURE_HSTS_SECONDS = 31536000
SECURE_HSTS_INCLUDE_SUBDOMAINS = True
STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "whitenoise.storage.CompressedManifestStaticFilesStorage"},
}
