"""Change an eligible user's temporary password without issuing a session."""

from dataclasses import dataclass

from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from core.models import OperationHistory, SystemLog, SystemUser
from core.services.login_attempts import (
    LoginResult,
    _current_family_user_locked,
    _current_staff_user_locked,
    login_family,
    login_staff,
)


class PasswordChangeOutcome:
    COMPLETED = "completed"
    INVALID_CREDENTIALS = "invalid_credentials"
    INVALID_NEW_PASSWORD = "invalid_new_password"
    TECHNICAL_FAILURE = "technical_failure"


@dataclass(frozen=True)
class PasswordChangeResult:
    outcome: str
    validation_messages: tuple[str, ...] = ()


def _record_technical_failure(error):
    try:
        SystemLog.objects.create(
            occurred_at=timezone.now(),
            log_level=SystemLog.LogLevel.ERROR,
            source="core.temporary_password_change",
            event_details="Temporary password change could not be completed.",
            related_info={"event": "temporary_password_change_failed"},
            error_info={"exception_type": type(error).__name__},
        )
    except Exception:
        # The change remains denied when the operational log store is unavailable.
        return


def change_temporary_password(request, login_identifier, temporary_password, new_password, *, family=False):
    """Verify the temporary credential through the existing throttled login flow,
    then atomically update No.1 and its No.29 history without creating a session.
    """
    try:
        login_result = (
            login_family(request, login_identifier, temporary_password)
            if family
            else login_staff(request, login_identifier, temporary_password)
        )
    except Exception as error:
        _record_technical_failure(error)
        return PasswordChangeResult(PasswordChangeOutcome.TECHNICAL_FAILURE)

    if login_result != LoginResult.TEMPORARY_PASSWORD_CHANGE_REQUIRED:
        outcome = (
            PasswordChangeOutcome.TECHNICAL_FAILURE
            if login_result == LoginResult.TECHNICAL_FAILURE
            else PasswordChangeOutcome.INVALID_CREDENTIALS
        )
        return PasswordChangeResult(outcome)

    try:
        candidate = SystemUser.objects.get_by_natural_key(login_identifier)
        with transaction.atomic():
            now = timezone.now()
            user = (
                _current_family_user_locked(candidate.pk, now)
                if family
                else _current_staff_user_locked(candidate.pk, now)
            )
            if (
                user is None
                or user.credential_status != SystemUser.CredentialStatus.TEMPORARY
                or user.temporary_expires_at is None
                or user.temporary_expires_at <= now
                or not user.check_password(temporary_password)
            ):
                return PasswordChangeResult(PasswordChangeOutcome.INVALID_CREDENTIALS)

            try:
                validate_password(new_password, user=user)
            except ValidationError as error:
                return PasswordChangeResult(
                    PasswordChangeOutcome.INVALID_NEW_PASSWORD,
                    tuple(error.messages),
                )

            before = {
                "credential_status": user.credential_status,
                "temporary_expires_at": user.temporary_expires_at.isoformat(),
            }
            user.set_password(new_password)
            user.credential_status = SystemUser.CredentialStatus.REGULAR
            user.temporary_expires_at = None
            user.save(
                update_fields=("password", "credential_status", "temporary_expires_at", "updated_at")
            )
            OperationHistory.objects.create(
                target_entity="No.1",
                target_record_id=str(user.pk),
                operation_type=OperationHistory.OperationType.STATUS_CHANGE,
                actor_type=OperationHistory.ActorType.SYSTEM_USER,
                actor=user,
                change_details={
                    "action": "temporary_password_changed",
                    "before": before,
                    "after": {
                        "credential_status": user.credential_status,
                        "temporary_expires_at": None,
                    },
                },
                operated_at=now,
            )
        return PasswordChangeResult(PasswordChangeOutcome.COMPLETED)
    except Exception as error:
        _record_technical_failure(error)
        return PasswordChangeResult(PasswordChangeOutcome.TECHNICAL_FAILURE)
