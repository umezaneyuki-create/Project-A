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
    facility_operation_settings,
    water_cup_setting,
    temporary_password_change,
    facility_user_list,
    facility_user_new,
    facility_user_detail,
    facility_user_weekly_plan_new,
    facility_user_start_date,
    today_facility_users,
    water_record_list,
    water_record_add,
    water_record_cancel,
    health_measurements,
)


urlpatterns = [
    path("staff/login/", staff_login, name="staff-login"),
    path("staff/", staff_home, name="staff-home"),
    path("staff/today/", today_facility_users, name="today-facility-users"),
    path("staff/water-records/<int:facility_user_id>/", water_record_list, name="water-record-list"),
    path("staff/water-records/<int:facility_user_id>/add/", water_record_add, name="water-record-add"),
    path("staff/water-records/<int:facility_user_id>/<int:record_id>/cancel/", water_record_cancel, name="water-record-cancel"),
    path("staff/facility-users/<int:facility_user_id>/health/", health_measurements, name="health-measurements"),
    path("staff/logout/", staff_logout, name="staff-logout"),
    path("staff/accounts/", staff_account_list, name="staff-account-list"),
    path("staff/accounts/new/", staff_account_new, name="staff-account-new"),
    path("staff/accounts/<int:user_id>/", staff_account_detail, name="staff-account-detail"),
    path("staff/roles/", staff_role_list, name="staff-role-list"),
    path("staff/roles/new/", staff_role_new, name="staff-role-new"),
    path("staff/roles/<int:role_id>/", staff_role_detail, name="staff-role-detail"),
    path("staff/settings/facility-operation/", facility_operation_settings, name="facility-operation-settings"),
    path("staff/settings/water-cup/", water_cup_setting, name="water-cup-setting"),
    path("staff/facility-users/", facility_user_list, name="facility-user-list"),
    path("staff/facility-users/new/", facility_user_new, name="facility-user-new"),
    path("staff/facility-users/<int:facility_user_id>/", facility_user_detail, name="facility-user-detail"),
    path("staff/facility-users/<int:facility_user_id>/weekly-plan/", facility_user_weekly_plan_new, name="facility-user-weekly-plan-new"),
    path("staff/facility-users/<int:facility_user_id>/start-date/", facility_user_start_date, name="facility-user-start-date"),
    path(
        "staff/change-temporary-password/",
        temporary_password_change,
        name="temporary-password-change",
    ),
]
