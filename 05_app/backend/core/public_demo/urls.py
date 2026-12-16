"""Loaded exclusively by the isolated review process."""
from contextvars import ContextVar
from importlib import import_module

from django.conf import settings
from django.urls import path
from django.utils import timezone
from django.views.static import serve
from config.urls import urlpatterns as regular
from .review import enter

selected = ContextVar("business_day", default=None)


class BusinessTime:
    def localdate(self, value=None, timezone=None):
        if value is None and timezone is None and selected.get():
            return selected.get()
        return self.real.localdate(value, timezone)

    real = timezone

    def __getattr__(self, key):
        return getattr(self.real, key)


if settings.SETTINGS_MODULE not in ("core.public_demo.settings","core.public_demo.cloud") or settings.MODE != "review":
    raise RuntimeError("Review process only")
# Only the isolated process loads this URLconf. Protect storage even on GET.
from core.photo_storage import private_photo_storage


def refuse_file_change(*args, **kwargs):
    raise PermissionError("Fixed review media")


private_photo_storage.save = refuse_file_change
private_photo_storage.delete = refuse_file_change
# Only business modules in this process. Django/session/auth clocks stay real.
for name in ("views", "services.a1_user_records", "services.notebooks",
             "services.activity_records", "services.activity_observations",
             "services.water_records", "services.health_records", "services.bath_records",
             "services.insight_records", "services.meal_records", "services.facility_calendar"):
    module = import_module("core."+name)
    if getattr(module, "timezone", None) is timezone:
        module.timezone = BusinessTime()

urlpatterns = [
    path("", enter, name="demo-entry"),
    path("demo-script/", serve, {"document_root":settings.BASE_DIR/"core"/"public_demo","path":"review.js"}, name="demo-script"),
    path("static/<path:path>", serve, {"document_root":settings.BASE_DIR/"core"/"static"}, name="demo-static"),
    *regular,
]

if settings.PUBLIC_TOUR:
    from .tour import stage
    urlpatterns.insert(0, path("experience/", stage, name="demo-stage"))
