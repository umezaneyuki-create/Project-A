"""URL configuration for Project A's current server-side foundation."""

from django.urls import path

from core.views import staff_home, staff_login, staff_logout, temporary_password_change


urlpatterns = [
    path("staff/login/", staff_login, name="staff-login"),
    path("staff/", staff_home, name="staff-home"),
    path("staff/logout/", staff_logout, name="staff-logout"),
    path(
        "staff/change-temporary-password/",
        temporary_password_change,
        name="temporary-password-change",
    ),
]
