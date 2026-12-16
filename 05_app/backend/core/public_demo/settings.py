"""Dedicated local environment. Never load the development .env."""
from pathlib import Path
import os
import sys

ROOT = Path(r"C:\Project A Data\public-demo\r1")
if ROOT.resolve() != ROOT:
    raise RuntimeError("Unexpected demo root")
BASE_DIR = Path(__file__).resolve().parents[2]
MODE = os.environ.get("FIXED_MODE", "review")
PHOTO_MODE = os.environ.get("FIXED_PHOTO_MODE", "")
if PHOTO_MODE not in ("", "1", "restore"):
    raise RuntimeError("Unknown photo configuration")
DB = "project_a_public_demo_20261201_r1"
ROLE = "demo_view"
if MODE == "probe":
    DB, ROLE = "project_a_demo_probe_r1", "demo_build"
elif MODE == "build":
    ROLE = "demo_build"
elif MODE != "review":
    raise RuntimeError("Unknown mode")
if Path(sys.argv[0]).name == "manage.py":
    allowed = {"check", "makemigrations", "validate_public_demo", "plan_public_demo"}
    if MODE == "review":
        allowed.add("runserver")
    else:
        allowed.update({"migrate", "apply_public_demo"})
    if sys.argv[1] not in allowed:
        raise RuntimeError("Command disabled for demo")
SECRET_KEY = (ROOT / "secret.key").read_text()
PORT = "16432"
if PHOTO_MODE:
    from .photo_target import target
    ROOT, DB, ROLE, MEDIA = target(PHOTO_MODE, MODE)
    keyfile = ROOT / ("db-view.key" if MODE=="review" else "db-build.key")
else:
    MEDIA = ROOT / ("probe-media" if MODE=="probe" else "media")
    keyfile = ROOT / (ROLE+".key")
DEBUG = False
ALLOWED_HOSTS = ["127.0.0.1", "localhost"]
DATABASES = {"default": dict(ENGINE="django.db.backends.postgresql", NAME=DB,
    HOST="127.0.0.1", PORT=PORT, USER=ROLE, PASSWORD=keyfile.read_text())}
PROJECT_A_PRIVATE_PHOTO_ROOT = MEDIA
PROJECT_A_PRIVATE_MEAL_MENU_SOURCE_ROOT = ROOT / "menus"
INSTALLED_APPS = ["django.contrib.sessions", "core.apps.CoreConfig"]
AUTH_USER_MODEL = "core.SystemUser"
AUTHENTICATION_BACKENDS = ["core.services.staff_authentication.StaffAuthenticationBackend"]
SESSION_ENGINE = "django.contrib.sessions.backends.signed_cookies"
SESSION_COOKIE_NAME = "hid_demo"
CSRF_COOKIE_NAME = "hid_demo_csrf"
SESSION_COOKIE_AGE = 1800
SESSION_COOKIE_SAMESITE = "Strict"
MIDDLEWARE = ["django.contrib.sessions.middleware.SessionMiddleware",
              "core.public_demo.review.Review", "django.middleware.csrf.CsrfViewMiddleware"]
DATA_UPLOAD_MAX_MEMORY_SIZE = 65536
FILE_UPLOAD_HANDLERS = ["django.core.files.uploadhandler.MemoryFileUploadHandler"]
ROOT_URLCONF = "core.public_demo.urls"
TEMPLATES = [dict(BACKEND="django.template.backends.django.DjangoTemplates",
    APP_DIRS=True, OPTIONS={"context_processors":["django.template.context_processors.request"]})]
LANGUAGE_CODE = "ja"
TIME_ZONE = "Asia/Tokyo"
USE_TZ = True
STATIC_URL = "/static/"
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
EMAIL_BACKEND = "django.core.mail.backends.dummy.EmailBackend"
OPENAI_API_KEY = ""
PUBLIC_TOUR = os.environ.get("FIXED_ENTRY", "internal") == "tour"
if PUBLIC_TOUR:
    if PHOTO_MODE != "1" or MODE != "review":
        raise RuntimeError("Tour requires read-only photo edition")
    SESSION_COOKIE_NAME = "hid_tour"
    CSRF_COOKIE_NAME = "hid_tour_csrf"
    TEMPLATES[0]["DIRS"] = [Path(__file__).parent]
