"""Fail-closed shared permission checks for staff requests."""

from core.models import FunctionPermission, PermissionRole, SystemUser


# DEC-093: a permission value is meaningful only when the operation applies
# to the selected business function. Keep these codes aligned with the
# approved matrix used by the initial setup command.
OPERATION_FIELDS = {
    "view": "view_permission",
    "create": "create_permission",
    "edit": "edit_permission",
    "delete": "delete_permission",
    "confirm": "confirm_permission",
    "publish": "publish_permission",
    "manage": "manage_permission",
}

APPLICABLE_OPERATIONS = {
    "HEALTH_RECORD": frozenset(("view", "create", "edit", "delete", "confirm", "publish")),
    "BATH_RECORD": frozenset(("view", "create", "edit", "delete", "confirm", "publish")),
    "MEAL_RECORD": frozenset(("view", "create", "edit", "delete", "confirm", "publish")),
    "WATER_RECORD": frozenset(("view", "create", "edit", "delete", "confirm", "publish")),
    "ACTIVITY_RECORD": frozenset(("view", "create", "edit", "delete")),
    "ACTIVITY_OBSERVATION": frozenset(("view", "create", "edit", "delete", "publish")),
    "OTHER_RECORD": frozenset(("view", "create", "edit", "delete", "confirm", "publish")),
    "PHOTO_MANAGE": frozenset(("view", "create", "edit", "delete")),
    "NOTEBOOK_MANAGE": frozenset(("view", "create", "edit", "confirm", "publish")),
    "MESSAGE_MANAGE": frozenset(("view", "create", "edit", "delete")),
    "PHOTO_PUBLISH": frozenset(("publish",)),
    "ACTIVITY_PLAN": frozenset(("view", "create", "edit", "delete")),
    "MEAL_MENU": frozenset(("view", "create", "edit", "delete")),
    "VISIT_CHANGE": frozenset(("view", "create", "edit", "delete", "manage")),
    "BATH_PLAN": frozenset(("view", "create", "edit", "delete")),
    "CALENDAR_EXCEPTION": frozenset(("view", "create", "edit", "delete", "manage")),
    "STAFF_ACCOUNT": frozenset(("view", "create", "edit", "manage")),
    "ROLE_MANAGE": frozenset(("view", "create", "edit", "manage")),
    "OPERATION_HISTORY_VIEW": frozenset(("view",)),
    "SYSTEM_LOG_VIEW": frozenset(("view",)),
    "RECORD_DATA_EXPORT": frozenset(("view", "manage")),
    "NOTEBOOK_SYSTEM_SETTING": frozenset(("view", "manage")),
    "FACILITY_OPERATION_SETTING": frozenset(("view", "manage")),
    "BATH_RECORD_SETTING": frozenset(("view", "manage")),
    "FAMILY_EXPIRY_SETTING": frozenset(("view", "manage")),
    "BATH_SLOT_SETTING": frozenset(("view", "manage")),
    "CLIENT_MANAGE": frozenset(("view", "create", "edit", "manage")),
    "BASIC_WEEKLY_PLAN": frozenset(("view", "create", "edit", "manage")),
    "FAMILY_ACCOUNT": frozenset(("view", "create", "edit", "manage")),
    "ACTIVITY_MASTER": frozenset(("view", "create", "edit", "manage")),
    "PAST_SCHEDULE_CORRECTION": frozenset(("view", "confirm", "manage")),
}


def has_staff_permission(request, business_function, operation):
    """Return whether the authenticated staff user has this No.3 permission.

    This is only the shared staff-role permission decision. Business-specific
    conditions and final authorization remain the responsibility of callers.
    Each invocation reads current No.1, No.2, and No.3 state from the database.
    """
    try:
        request_user = request.user
        if not request_user.is_authenticated:
            return False

        user_id = request_user.pk
        if user_id is None:
            return False

        # No.1: reload from the database so stale request objects cannot grant
        # access after an account or credential status change.
        user = SystemUser.objects.only(
            "pk", "account_type", "account_status", "credential_status", "permission_role_id"
        ).get(pk=user_id)
        if (
            user.account_type != SystemUser.AccountType.STAFF
            or user.account_status != SystemUser.AccountStatus.ENABLED
            or user.credential_status != SystemUser.CredentialStatus.REGULAR
        ):
            return False

        # No.2: only an enabled staff role can be considered.
        role_is_eligible = PermissionRole.objects.filter(
            pk=user.permission_role_id,
            target_account_group=PermissionRole.AccountGroup.STAFF,
            status=PermissionRole.Status.ENABLED,
        ).exists()
        if not role_is_eligible:
            return False

        # No.3: reject unknown function/operation pairs, then read only the
        # independently configured permission value for that operation.
        permission_field = OPERATION_FIELDS.get(operation)
        applicable = APPLICABLE_OPERATIONS.get(business_function)
        if permission_field is None or applicable is None or operation not in applicable:
            return False

        permission_value = FunctionPermission.objects.filter(
            permission_role_id=user.permission_role_id,
            business_function=business_function,
        ).values_list(permission_field, flat=True).get()
        allowed = permission_value == FunctionPermission.PermissionValue.ALLOW
        if allowed:
            checks = getattr(request, "_staff_session_permission_checks", None)
            if checks is None:
                checks = set()
                request._staff_session_permission_checks = checks
            checks.add((business_function, operation))
        return allowed
    except Exception:
        # Missing rows, malformed input, and database failures all fail closed.
        return False
