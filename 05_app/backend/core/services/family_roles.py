"""The immutable No.2/No.3 role used by family and person accounts."""

from core.models import FunctionPermission, PermissionRole


FAMILY_ROLE_NAME = "家族・本人"
FAMILY_ALLOWED_OPERATIONS = {
    "NOTEBOOK_MANAGE": {"view_permission"},
    "MESSAGE_MANAGE": {
        "view_permission",
        "create_permission",
        "edit_permission",
        "delete_permission",
    },
}
FAMILY_NOT_APPLICABLE_OPERATIONS = {
    ("NOTEBOOK_MANAGE", "confirm_permission"),
}


def expected_family_permission_values(business_function):
    # Import lazily so initialize_facility can use this policy without a cycle.
    from core.management.commands.initialize_facility import APPLICABLE_OPERATIONS, OPERATION_FIELDS

    applicable = APPLICABLE_OPERATIONS[business_function]
    allowed = FAMILY_ALLOWED_OPERATIONS.get(business_function, set())
    return {
        field: (
            FunctionPermission.PermissionValue.NOT_APPLICABLE
            if field not in applicable or (business_function, field) in FAMILY_NOT_APPLICABLE_OPERATIONS
            else FunctionPermission.PermissionValue.ALLOW
            if field in allowed
            else FunctionPermission.PermissionValue.DENY
        )
        for field in OPERATION_FIELDS
    }


def get_valid_family_role(*, lock=False):
    roles = PermissionRole.objects.filter(
        role_name=FAMILY_ROLE_NAME,
        target_account_group=PermissionRole.AccountGroup.FAMILY_AND_PERSON,
        status=PermissionRole.Status.ENABLED,
    )
    if lock:
        roles = roles.select_for_update()
    role = roles.first()
    if role is None:
        return None

    from core.management.commands.initialize_facility import APPLICABLE_OPERATIONS

    permissions = FunctionPermission.objects.filter(permission_role=role)
    if lock:
        permissions = permissions.select_for_update()
    by_function = {row.business_function: row for row in permissions}
    expected_functions = set(APPLICABLE_OPERATIONS)
    if set(by_function) != expected_functions:
        return None
    for function, row in by_function.items():
        if any(
            getattr(row, field) != value
            for field, value in expected_family_permission_values(function).items()
        ):
            return None
    return role
