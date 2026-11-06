"""URL configuration for Project A's current server-side foundation."""

from django.urls import path

from core.views import temporary_password_change


urlpatterns = [
    path(
        "staff/change-temporary-password/",
        temporary_password_change,
        name="temporary-password-change",
    ),
]
