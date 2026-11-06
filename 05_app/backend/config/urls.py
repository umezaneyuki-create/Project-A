"""URL configuration for Project A's current server-side foundation."""

from django.urls import path

from core.views import (
    staff_account_detail,
    staff_account_list,
    staff_account_new,
    staff_home,
    staff_login,
    staff_logout,
    staff_role_detail,
    staff_role_list,
    staff_role_new,
    temporary_password_change,
)


urlpatterns = [
    path("staff/login/", staff_login, name="staff-login"),
    path("staff/", staff_home, name="staff-home"),
    path("staff/logout/", staff_logout, name="staff-logout"),
    path("staff/accounts/", staff_account_list, name="staff-account-list"),
    path("staff/accounts/new/", staff_account_new, name="staff-account-new"),
    path("staff/accounts/<int:user_id>/", staff_account_detail, name="staff-account-detail"),
    path("staff/roles/", staff_role_list, name="staff-role-list"),
    path("staff/roles/new/", staff_role_new, name="staff-role-new"),
    path("staff/roles/<int:role_id>/", staff_role_detail, name="staff-role-detail"),
    path(
        "staff/change-temporary-password/",
        temporary_password_change,
        name="temporary-password-change",
    ),
]
