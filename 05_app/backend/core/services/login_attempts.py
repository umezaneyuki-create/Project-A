"""PostgreSQL-backed, fail-closed staff and family/person login throttling."""

import hashlib
import hmac
import ipaddress
from datetime import datetime, timedelta

from django.conf import settings
from django.contrib.auth import authenticate, login as django_login
from django.db import DatabaseError, IntegrityError, transaction
from django.utils import timezone

from core.models import LoginAttemptState, PermissionRole, SystemLog, SystemUser


ID_FAILURE_LIMIT = 5
SOURCE_FAILURE_LIMIT = 30
SOURCE_WINDOW = timedelta(minutes=5)
BLOCK_DURATION = timedelta(minutes=15)
MAX_SOURCE_FAILURE_TIMESTAMPS = 30
AUTH_BACKEND_PATH = "core.services.staff_authentication.StaffAuthenticationBackend"


class LoginResult:
    AUTHENTICATED = "authenticated"
    TEMPORARY_PASSWORD_CHANGE_REQUIRED = "temporary_password_change_required"
    INVALID_CREDENTIALS = "invalid_credentials"
    RATE_LIMITED = "rate_limited"
    TECHNICAL_FAILURE = "technical_failure"


def _digest(target_type, value):
    message = f"Project A login-attempt:{target_type}:{value}".encode("utf-8")
    return hmac.new(settings.SECRET_KEY.encode("utf-8"), message, hashlib.sha256).hexdigest()


def _target_digests(request, login_identifier):
    if not isinstance(login_identifier, str):
        login_identifier = ""
    identifier = login_identifier.strip().casefold()
    source = request.META.get("REMOTE_ADDR")
    if not isinstance(source, str) or not source:
        raise ValueError("REMOTE_ADDR is required for login throttling")
    canonical_source = str(ipaddress.ip_address(source))
    return (
        (LoginAttemptState.TargetType.LOGIN_ID, _digest("LOGIN_ID", identifier)),
        (LoginAttemptState.TargetType.SOURCE, _digest("SOURCE", canonical_source)),
    )


def _is_blocked(targets, now):
    for target_type, target_digest in targets:
        blocked_until = LoginAttemptState.objects.filter(
            target_type=target_type,
            target_digest=target_digest,
        ).values_list("blocked_until", flat=True).first()
        if blocked_until is not None and blocked_until > now:
            return True
    return False


def _get_locked_state(target_type, target_digest):
    queryset = LoginAttemptState.objects.select_for_update()
    try:
        return queryset.get(target_type=target_type, target_digest=target_digest)
    except LoginAttemptState.DoesNotExist:
        try:
            # The nested savepoint lets a concurrent unique-key insert fail
            # without breaking the enclosing transaction.
            with transaction.atomic():
                LoginAttemptState.objects.create(
                    target_type=target_type,
                    target_digest=target_digest,
                )
        except IntegrityError:
            pass
        return queryset.get(target_type=target_type, target_digest=target_digest)


def _locked_targets(targets):
    # Every login attempt locks LOGIN_ID before SOURCE, preventing lock-order
    # inversion when requests share either target.
    return tuple(_get_locked_state(target_type, digest) for target_type, digest in targets)


def _active_block(states, now):
    return any(state.blocked_until is not None and state.blocked_until > now for state in states)


def _reset_expired_id_block(state, now):
    if state.blocked_until is not None and state.blocked_until <= now:
        state.failure_count = 0
        state.window_started_at = None
        state.blocked_until = None


def _source_timestamps(state, now):
    cutoff = now - SOURCE_WINDOW
    raw_timestamps = state.failure_timestamps
    if not isinstance(raw_timestamps, list):
        raise ValueError("Invalid source failure timestamp state")
    timestamps = []
    for raw in raw_timestamps:
        if not isinstance(raw, str):
            raise ValueError("Invalid source failure timestamp state")
        parsed = datetime.fromisoformat(raw)
        if timezone.is_naive(parsed):
            raise ValueError("Naive source failure timestamp")
        if parsed > cutoff:
            timestamps.append(parsed)
    return sorted(timestamps)[-MAX_SOURCE_FAILURE_TIMESTAMPS:]


def _save_state(state, update_fields):
    state.save(update_fields=tuple(dict.fromkeys((*update_fields, "updated_at"))))


def _write_log(level, details, related_info=None, error_info=None, *, source="core.staff_authentication"):
    SystemLog.objects.create(
        occurred_at=timezone.now(),
        log_level=level,
        source=source,
        event_details=details,
        related_info=related_info or {},
        error_info=error_info,
    )


def _best_effort_technical_log(error, *, family=False):
    try:
        _write_log(
            SystemLog.LogLevel.ERROR,
            "家族・本人認証の技術処理に失敗しました。" if family else "職員認証の技術処理に失敗しました。",
            related_info={"event": "authentication_technical_failure"},
            error_info={"exception_type": type(error).__name__},
            source="core.family_authentication" if family else "core.staff_authentication",
        )
    except Exception:
        # Authentication remains denied even if the required log store fails.
        return


def _clear_failed_login_session(request):
    from .session_authentication import AnonymousStaffUser

    request.user = AnonymousStaffUser()
    try:
        request.session.flush()
    except Exception:
        try:
            request.session.clear()
            request.session.session_key = None
        except Exception:
            return


def _current_staff_user_locked(user_id, now):
    user = SystemUser.objects.select_for_update().get(pk=user_id)
    if (
        user.account_type != SystemUser.AccountType.STAFF
        or user.account_status != SystemUser.AccountStatus.ENABLED
    ):
        return None
    role = PermissionRole.objects.select_for_update().filter(
        pk=user.permission_role_id,
        target_account_group=PermissionRole.AccountGroup.STAFF,
        status=PermissionRole.Status.ENABLED,
    ).first()
    if role is None:
        return None
    if user.credential_status == SystemUser.CredentialStatus.REGULAR:
        return user if user.temporary_expires_at is None else None
    if (
        user.credential_status == SystemUser.CredentialStatus.TEMPORARY
        and user.temporary_expires_at is not None
        and user.temporary_expires_at > now
    ):
        return user
    return None


def _current_family_user_locked(user_id, now):
    user = SystemUser.objects.select_for_update().get(pk=user_id)
    if user.account_type not in {SystemUser.AccountType.FAMILY, SystemUser.AccountType.PERSON}:
        return None
    if user.facility_user_id is None:
        return None
    from core.models import FacilityUser
    from core.services.family_accounts import family_login_state_valid
    from core.services.family_roles import get_valid_family_role

    facility_user = FacilityUser.objects.select_for_update().filter(pk=user.facility_user_id).first()
    role = get_valid_family_role(lock=True)
    if facility_user is None or role is None or role.pk != user.permission_role_id:
        return None
    if not family_login_state_valid(user, facility_user, as_of=timezone.localdate(now)):
        return None
    if user.account_status != SystemUser.AccountStatus.ENABLED:
        return None
    if user.credential_status == SystemUser.CredentialStatus.REGULAR:
        return user if user.temporary_expires_at is None else None
    if (
        user.credential_status == SystemUser.CredentialStatus.TEMPORARY
        and user.temporary_expires_at is not None
        and user.temporary_expires_at > now
    ):
        return user
    return None


def _finish_success(request, user_id, verified_password_hash, targets, temporary=False, family=False):
    now = timezone.now()
    with transaction.atomic():
        id_state, source_state = _locked_targets(targets)
        if _active_block((id_state, source_state), now):
            return LoginResult.RATE_LIMITED

        current_user = (
            _current_family_user_locked(user_id, now)
            if family
            else _current_staff_user_locked(user_id, now)
        )
        if current_user is None:
            return _record_locked_failure(id_state, source_state, now, family=family)
        if current_user.password != verified_password_hash:
            return _record_locked_failure(id_state, source_state, now, family=family)

        if temporary:
            if current_user.credential_status != SystemUser.CredentialStatus.TEMPORARY:
                return _record_locked_failure(id_state, source_state, now, family=family)
            id_state.failure_count = 0
            id_state.window_started_at = None
            id_state.blocked_until = None
            _save_state(id_state, ("failure_count", "window_started_at", "blocked_until"))
            return LoginResult.TEMPORARY_PASSWORD_CHANGE_REQUIRED

        if current_user.credential_status != SystemUser.CredentialStatus.REGULAR:
            return _record_locked_failure(id_state, source_state, now, family=family)

        id_state.failure_count = 0
        id_state.window_started_at = None
        id_state.blocked_until = None
        _save_state(id_state, ("failure_count", "window_started_at", "blocked_until"))
        django_login(request, current_user, backend=AUTH_BACKEND_PATH)
        request.session.set_expiry(settings.SESSION_COOKIE_AGE)
        request.session.save()
        return LoginResult.AUTHENTICATED


def _record_locked_failure(id_state, source_state, now, *, family=False):
    _reset_expired_id_block(id_state, now)
    if source_state.blocked_until is not None and source_state.blocked_until <= now:
        source_state.blocked_until = None
    if id_state.failure_count >= ID_FAILURE_LIMIT:
        # A threshold count without its corresponding block is inconsistent;
        # restore the block instead of allowing another attempt.
        id_state.blocked_until = now + BLOCK_DURATION

    id_state.failure_count += 1
    if id_state.window_started_at is None:
        id_state.window_started_at = now
    id_limit_started = id_state.failure_count >= ID_FAILURE_LIMIT
    if id_limit_started:
        id_state.blocked_until = now + BLOCK_DURATION
    _save_state(id_state, ("failure_count", "window_started_at", "blocked_until"))

    timestamps = _source_timestamps(source_state, now)
    timestamps.append(now)
    timestamps = timestamps[-MAX_SOURCE_FAILURE_TIMESTAMPS:]
    source_state.failure_timestamps = [timestamp.isoformat() for timestamp in timestamps]
    source_limit_started = len(timestamps) >= SOURCE_FAILURE_LIMIT
    if source_limit_started:
        source_state.blocked_until = now + BLOCK_DURATION
    _save_state(source_state, ("failure_timestamps", "blocked_until"))

    if id_limit_started or source_limit_started:
        _write_log(
            SystemLog.LogLevel.WARN,
            "家族・本人ログイン試行を一時制限しました。" if family else "ログイン試行を一時制限しました。",
            related_info={
                "event": "login_rate_limit_started",
                "target_types": [
                    target_type
                    for target_type, started in (
                        (LoginAttemptState.TargetType.LOGIN_ID, id_limit_started),
                        (LoginAttemptState.TargetType.SOURCE, source_limit_started),
                    )
                    if started
                ],
            },
            source="core.family_authentication" if family else "core.staff_authentication",
        )
        return LoginResult.RATE_LIMITED

    _write_log(
        SystemLog.LogLevel.WARN,
        "家族・本人ログインに失敗しました。" if family else "職員ログインに失敗しました。",
        related_info={"event": "login_failure"},
        source="core.family_authentication" if family else "core.staff_authentication",
    )
    return LoginResult.INVALID_CREDENTIALS


def _record_failure(targets, *, family=False):
    now = timezone.now()
    with transaction.atomic():
        id_state, source_state = _locked_targets(targets)
        if _active_block((id_state, source_state), now):
            return LoginResult.RATE_LIMITED
        return _record_locked_failure(id_state, source_state, now, family=family)


def login_staff(request, login_identifier, password):
    """Authenticate a staff credential, apply limits, and issue only valid sessions."""
    try:
        if not hasattr(request, "session"):
            return LoginResult.TECHNICAL_FAILURE
        targets = _target_digests(request, login_identifier)
        now = timezone.now()
        if _is_blocked(targets, now):
            return LoginResult.RATE_LIMITED

        user = authenticate(
            request,
            username=login_identifier,
            password=password,
            allow_temporary=True,
        )
        if user is None:
            return _record_failure(targets)
        return _finish_success(
            request,
            user.pk,
            user.password,
            targets,
            temporary=user.credential_status == SystemUser.CredentialStatus.TEMPORARY,
        )
    except Exception as error:
        if hasattr(request, "session"):
            _clear_failed_login_session(request)
        _best_effort_technical_log(error)
        return LoginResult.TECHNICAL_FAILURE


def login_family(request, login_identifier, password):
    """Authenticate a family/person account through the shared throttling flow."""
    try:
        if not hasattr(request, "session"):
            return LoginResult.TECHNICAL_FAILURE
        targets = _target_digests(request, login_identifier)
        now = timezone.now()
        if _is_blocked(targets, now):
            return LoginResult.RATE_LIMITED

        user = authenticate(
            request,
            username=login_identifier,
            password=password,
            allow_temporary=True,
            allow_family=True,
        )
        if user is None:
            return _record_failure(targets, family=True)
        return _finish_success(
            request,
            user.pk,
            user.password,
            targets,
            temporary=user.credential_status == SystemUser.CredentialStatus.TEMPORARY,
            family=True,
        )
    except Exception as error:
        if hasattr(request, "session"):
            _clear_failed_login_session(request)
        _best_effort_technical_log(error, family=True)
        return LoginResult.TECHNICAL_FAILURE
