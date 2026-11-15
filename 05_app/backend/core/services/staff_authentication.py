"""Django authentication backend for Project A No.1 accounts."""

from django.contrib.auth import get_user_model
from django.db import DatabaseError
from django.utils import timezone

from core.models import PermissionRole, SystemUser


class StaffAuthenticationBackend:
    """Authenticate eligible staff or family/person No.1 users without Django Groups."""

    def authenticate(self, request, username=None, password=None, allow_temporary=False, allow_family=False, **kwargs):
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

        if not user.check_password(password) or not self._eligible_user(
            user, allow_temporary, allow_family=allow_family
        ):
            return None
        return user

    def get_user(self, user_id):
        try:
            user = SystemUser.objects.get(pk=user_id)
        except (SystemUser.DoesNotExist, TypeError, ValueError):
            return None
        return user if self._eligible_user(user, allow_temporary=False, allow_family=True) else None

    @staticmethod
    def _eligible_user(user, allow_temporary, now=None, allow_family=False):
        now = now or timezone.now()
        if user.account_type in {SystemUser.AccountType.FAMILY, SystemUser.AccountType.PERSON}:
            if not allow_family or user.credential_status not in {
                SystemUser.CredentialStatus.REGULAR,
                SystemUser.CredentialStatus.TEMPORARY,
            }:
                return False
            if user.credential_status == SystemUser.CredentialStatus.REGULAR:
                if user.temporary_expires_at is not None:
                    return False
            elif (
                not allow_temporary
                or user.temporary_expires_at is None
                or user.temporary_expires_at <= now
            ):
                return False
            try:
                from core.models import FacilityUser
                from core.services.family_accounts import family_login_state_valid

                facility_user = FacilityUser.objects.get(pk=user.facility_user_id)
                return family_login_state_valid(user, facility_user, as_of=timezone.localdate(now))
            except DatabaseError:
                raise
            except Exception:
                return False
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
