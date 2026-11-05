"""Django authentication backend for Project A staff accounts."""

from django.contrib.auth import get_user_model
from django.utils import timezone

from core.models import PermissionRole, SystemUser


class StaffAuthenticationBackend:
    """Authenticate the existing No.1 user model without Django Group rights."""

    def authenticate(self, request, username=None, password=None, allow_temporary=False, **kwargs):
        identifier = username or kwargs.get(get_user_model().USERNAME_FIELD)
        if not isinstance(identifier, str) or not isinstance(password, str):
            if isinstance(password, str):
                SystemUser().set_password(password)
            return None

        try:
            user = SystemUser.objects.get_by_natural_key(identifier)
        except SystemUser.DoesNotExist:
            # Match the password-hashing work for unknown IDs to reduce
            # account-enumeration timing differences.
            SystemUser().set_password(password)
            return None

        if not user.check_password(password) or not self._eligible_user(user, allow_temporary):
            return None
        return user

    def get_user(self, user_id):
        try:
            user = SystemUser.objects.get(pk=user_id)
        except (SystemUser.DoesNotExist, TypeError, ValueError):
            return None
        return user if self._eligible_user(user, allow_temporary=False) else None

    @staticmethod
    def _eligible_user(user, allow_temporary, now=None):
        now = now or timezone.now()
        if (
            user.account_type != SystemUser.AccountType.STAFF
            or user.account_status != SystemUser.AccountStatus.ENABLED
        ):
            return False

        role_is_valid = PermissionRole.objects.filter(
            pk=user.permission_role_id,
            target_account_group=PermissionRole.AccountGroup.STAFF,
            status=PermissionRole.Status.ENABLED,
        ).exists()
        if not role_is_valid:
            return False

        if user.credential_status == SystemUser.CredentialStatus.REGULAR:
            # A normal credential has no temporary expiry date in DEC-108.
            return user.temporary_expires_at is None
        if (
            allow_temporary
            and user.credential_status == SystemUser.CredentialStatus.TEMPORARY
            and user.temporary_expires_at is not None
            and user.temporary_expires_at > now
        ):
            return True
        return False
