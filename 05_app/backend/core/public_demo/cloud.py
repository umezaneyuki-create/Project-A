"""Read-only portfolio process. No imports from development or build settings."""
import os
import re
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parents[2]
MODE, PHOTO_MODE, PUBLIC_TOUR = "review", "1", True
DEBUG = False
LOCAL = os.environ.get("HD_LOCAL_TLS") == "1"
HOST = os.environ["HD_HOST"]
PGHOST = os.environ["HD_PG_HOST"]
PORT = os.environ["HD_PG_PORT"]
DB, ROLE = "hidayori_r1", "hd_reader"
if LOCAL:
    if (HOST, PGHOST, PORT) != ("127.0.0.1", "hd237-db", "5432") or os.getenv("RENDER"):
        raise RuntimeError("Invalid local target")
elif not (re.fullmatch(r"[a-z0-9-]+\.onrender\.com", HOST)
          and re.fullmatch(r"hidayori-demo-pg-[a-z0-9.-]+\.aivencloud\.com", PGHOST)
          and PORT.isdecimal() and 0 < int(PORT) <= 65535):
    raise RuntimeError("Invalid deployment target")
if any(os.environ.get(k) for k in ("OPENAI_API_KEY","EMAIL_HOST_PASSWORD","DATABASE_URL","PGPASSWORD","FIXED_MODE","GUNICORN_CMD_ARGS")):
    raise RuntimeError("Unexpected credentials or overrides")
SECRETS = Path("/local" if LOCAL else "/etc/secrets")
SECRET_KEY = (SECRETS/"django").read_text().strip()
if len(SECRET_KEY) < 50:
    raise RuntimeError("Missing signing key")
ALLOWED_HOSTS = [HOST]
SECURE_SSL_REDIRECT = True
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO","https")
SECURE_REFERRER_POLICY = "same-origin"
SESSION_ENGINE = "django.contrib.sessions.backends.signed_cookies"
SESSION_COOKIE_NAME = "__Host-hd"
CSRF_COOKIE_NAME = "__Host-hdcsrf"
SESSION_COOKIE_AGE = 1800
SESSION_COOKIE_SAMESITE = CSRF_COOKIE_SAMESITE = "Strict"
SESSION_COOKIE_SECURE = CSRF_COOKIE_SECURE = True
SESSION_COOKIE_HTTPONLY = True
DATABASES = {"default": dict(ENGINE="django.db.backends.postgresql", NAME=DB,
    HOST=PGHOST, PORT=PORT, USER=ROLE, PASSWORD=(SECRETS/"reader").read_text().strip(),
    CONN_MAX_AGE=30, CONN_HEALTH_CHECKS=True,
    OPTIONS=dict(sslmode="verify-full", sslrootcert=str(SECRETS/"ca.pem"),
                 connect_timeout=5, options="-c statement_timeout=8000 -c default_transaction_read_only=on"))}
PROJECT_A_PRIVATE_PHOTO_ROOT = Path("/var/data/hidayori/media")
PROJECT_A_PRIVATE_MEAL_MENU_SOURCE_ROOT = Path("/disabled")
INSTALLED_APPS = ["django.contrib.sessions", "core.apps.CoreConfig"]
AUTH_USER_MODEL = "core.SystemUser"
AUTHENTICATION_BACKENDS = ["core.services.staff_authentication.StaffAuthenticationBackend"]
MIDDLEWARE = ["django.middleware.security.SecurityMiddleware",
              "core.public_demo.cloud_gate.HostCheck",
              "whitenoise.middleware.WhiteNoiseMiddleware",
              "django.contrib.sessions.middleware.SessionMiddleware",
              "core.public_demo.review.Review", "django.middleware.csrf.CsrfViewMiddleware"]
DATA_UPLOAD_MAX_MEMORY_SIZE = 65536
FILE_UPLOAD_HANDLERS = ["django.core.files.uploadhandler.MemoryFileUploadHandler"]
ROOT_URLCONF = "core.public_demo.urls"
TEMPLATES = [dict(BACKEND="django.template.backends.django.DjangoTemplates",
    DIRS=[Path(__file__).parent], APP_DIRS=True,
    OPTIONS={"context_processors":["django.template.context_processors.request"]})]
LANGUAGE_CODE = "ja"
TIME_ZONE = "Asia/Tokyo"
USE_TZ = True
STATIC_URL = "/static/"
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
EMAIL_BACKEND = "django.core.mail.backends.dummy.EmailBackend"
OPENAI_API_KEY = ""

STATIC_ROOT = "/assets"
WHITENOISE_ALLOW_ALL_ORIGINS = False
