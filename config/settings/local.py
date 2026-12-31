from .base import *  # noqa: F403

DEBUG = True
PUBLIC_WORKSPACE = "seed-tiny-42-a"
ALLOWED_HOSTS = ["127.0.0.1", "localhost", "[::1]"]
AI_FAKE_ENABLED = env_flag("AI_FAKE_ENABLED", not AI_ENABLED)  # noqa: F405
