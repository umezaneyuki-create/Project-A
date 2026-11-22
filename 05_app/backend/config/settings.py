"""Minimal local development settings for Project A."""

import os
from pathlib import Path

from django.core.exceptions import ImproperlyConfigured

BASE_DIR = Path(__file__).resolve().parent.parent
APP_ENV_FILE = BASE_DIR.parent / ".env"
PROJECT_A_DB_NAME_EXPLICIT = bool(os.environ.get("PROJECT_A_DB_NAME", "").strip())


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

# 23-1 AI notebook drafting. The key is supplied only through the environment
# (the existing local environment loader may populate it from 05_app/.env).
OPENAI_API_KEY = os.environ.get("OPENAI_API_KEY", "")
NOTEBOOK_AI_MODEL = os.environ.get("NOTEBOOK_AI_MODEL", "gpt-6-luna")
NOTEBOOK_AI_TIMEOUT_SECONDS = 20

# Use Django's standard database sessions and authentication API with the
# existing No.1 user model; Django Group/Permission are not enabled.
INSTALLED_APPS = ["django.contrib.sessions", "core.apps.CoreConfig"]
MIDDLEWARE = [
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "core.services.session_authentication.StaffSessionMiddleware",
]
ROOT_URLCONF = "config.urls"
AUTH_USER_MODEL = "core.SystemUser"
AUTHENTICATION_BACKENDS = ["core.services.staff_authentication.StaffAuthenticationBackend"]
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
        "NAME": os.environ.get("PROJECT_A_DB_NAME", "project_a_dev"),
        "USER": "project_a_dev",
        "PASSWORD": DB_PASSWORD,
        "HOST": "127.0.0.1",
        "PORT": "15432",
    }
}
TEST_RUNNER = "core.safe_test_runner.SafeDiscoverRunner"

LANGUAGE_CODE = "ja"
TIME_ZONE = "Asia/Tokyo"
USE_I18N = True
USE_TZ = True
STATIC_URL = "static/"
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
SESSION_ENGINE = "django.contrib.sessions.backends.db"
SESSION_COOKIE_AGE = 1800
SESSION_SAVE_EVERY_REQUEST = False
SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = "Lax"

# Photo files are held outside static/public URL routing and are served only
# through the permission-checked photo image view. Deployments may point this
# path at a dedicated private volume.
PROJECT_A_PRIVATE_PHOTO_ROOT = Path(
    os.environ.get("PROJECT_A_PRIVATE_PHOTO_ROOT", BASE_DIR / "private_photos")
)
PROJECT_A_PRIVATE_MEAL_MENU_SOURCE_ROOT = Path(
    os.environ.get("PROJECT_A_PRIVATE_MEAL_MENU_SOURCE_ROOT", BASE_DIR / "private_meal_menu_sources")
)

# Credential email settings are intentionally empty until a deployment supplies
# encrypted SMTP details and facility-specific message content through env vars.
EMAIL_BACKEND = "django.core.mail.backends.smtp.EmailBackend"
EMAIL_HOST = os.environ.get("PROJECT_A_SMTP_HOST", "")
EMAIL_PORT = int(os.environ.get("PROJECT_A_SMTP_PORT", "587"))
EMAIL_HOST_USER = os.environ.get("PROJECT_A_SMTP_USER", "")
EMAIL_HOST_PASSWORD = os.environ.get("PROJECT_A_SMTP_PASSWORD", "")
EMAIL_USE_TLS = True
DEFAULT_FROM_EMAIL = os.environ.get("PROJECT_A_SMTP_FROM_EMAIL", "")
PROJECT_A_LOGIN_URL = os.environ.get("PROJECT_A_LOGIN_URL", "")
PROJECT_A_SUPPORT_CONTACT = os.environ.get("PROJECT_A_SUPPORT_CONTACT", "")
