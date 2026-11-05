"""Minimal local development settings for Project A."""

import os
from pathlib import Path

from django.core.exceptions import ImproperlyConfigured

BASE_DIR = Path(__file__).resolve().parent.parent
APP_ENV_FILE = BASE_DIR.parent / ".env"


def load_local_environment(path: Path) -> None:
    """Load simple KEY=VALUE entries without adding a dotenv dependency."""
    if not path.exists():
        return
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        name, value = line.split("=", 1)
        name = name.strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        if name:
            os.environ.setdefault(name, value)


load_local_environment(APP_ENV_FILE)

SECRET_KEY = os.environ.get("DJANGO_SECRET_KEY")
DB_PASSWORD = os.environ.get("PROJECT_A_DB_PASSWORD")
if not SECRET_KEY:
    raise ImproperlyConfigured("DJANGO_SECRET_KEY must be set in the environment or 05_app/.env.")
if not DB_PASSWORD:
    raise ImproperlyConfigured("PROJECT_A_DB_PASSWORD must be set in the environment or 05_app/.env.")

DEBUG = True
ALLOWED_HOSTS = ["127.0.0.1", "localhost"]

# Keep the bootstrap free of auth, admin, and business models.
INSTALLED_APPS = ["core.apps.CoreConfig"]
MIDDLEWARE = []
ROOT_URLCONF = "config.urls"
AUTH_USER_MODEL = "core.SystemUser"
TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [],
        "APP_DIRS": True,
        "OPTIONS": {"context_processors": []},
    },
]
WSGI_APPLICATION = "config.wsgi.application"
ASGI_APPLICATION = "config.asgi.application"

DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": "project_a_dev",
        "USER": "project_a_dev",
        "PASSWORD": DB_PASSWORD,
        "HOST": "127.0.0.1",
        "PORT": "15432",
    }
}

LANGUAGE_CODE = "ja"
TIME_ZONE = "Asia/Tokyo"
USE_I18N = True
USE_TZ = True
STATIC_URL = "static/"
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
