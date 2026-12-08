"""Django DB-session authentication, account rechecks, and access boundaries."""

from django.conf import settings
from django.contrib.auth import (
    BACKEND_SESSION_KEY,
    HASH_SESSION_KEY,
    SESSION_KEY,
    load_backend,
    logout as django_logout,
)
from django.contrib.auth import get_user_model
from django.contrib.sessions.models import Session
from django.core.exceptions import ImproperlyConfigured
from django.db import DatabaseError
from datetime import timedelta
from django.db.models import F, Value
from django.db.models.functions import Greatest
from django.http import HttpResponseForbidden
from django.utils import timezone
from django.utils.crypto import constant_time_compare

from .staff_authentication import StaffAuthenticationBackend


class AnonymousStaffUser:
    is_authenticated = False
    is_anonymous = True
    pk = None
    id = None


class StaffSessionMiddleware:
    """Load the Django auth session and recheck No.1/No.2 on every request."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if not hasattr(request, "session"):
            raise ImproperlyConfigured(
                "StaffSessionMiddleware requires SessionMiddleware before it."
            )
        request._staff_session_key_at_authentication = request.session.session_key
        request.user = self.get_user(request)
        if getattr(request.user, "is_authenticated", False):
            account_type = getattr(request.user, "account_type", None)
            path = request.path_info
            family_account = account_type in {"家族", "本人"}
            if family_account and path.startswith("/staff/"):
                return HttpResponseForbidden("この画面を利用できません。")
            elif account_type == "職員" and path in {"/family/", "/family/logout/"}:
                return HttpResponseForbidden("この画面を利用できません。")
        response = self.get_response(request)
        self._refresh_session_after_valid_activity(request, response)
        return response

    def _refresh_session_after_valid_activity(self, request, response):
        if request.method not in {"GET", "POST"} or not 200 <= response.status_code < 400:
            return
        if request.method == "POST" and response.status_code < 300:
            staff_activity = getattr(request, "_staff_session_activity_success", False)
            a43_activity = (
                getattr(request, "_a43_session_expiry_only", False)
                and getattr(request, "_a43_session_activity_success", False)
            )
            if not (staff_activity or a43_activity):
                return
        if request.path_info.startswith(("/static/", "/media/")) or request.path_info == "/favicon.ico":
            return

        try:
            user = self.get_user(request)
            request.user = user
            if not getattr(user, "is_authenticated", False):
                return

            if user.account_type in {"家族", "本人"}:
                if response.status_code >= 400 or not getattr(request, "_family_session_activity", False):
                    return
                if refresh_family_session(request, business_operation_allowed=True):
                    return

            elif user.account_type == "職員":
                permission_checks = getattr(request, "_staff_session_permission_checks", set())
                if getattr(request, "_a43_session_expiry_only", False):
                    if request.method == "POST" and not getattr(
                        request, "_a43_session_activity_success", False
                    ):
                        return
                    for business_function, operation in permission_checks:
                        if (business_function, operation) in {
                            ("BATH_RECORD_SETTING", "view"),
                            ("BATH_RECORD_SETTING", "manage"),
                            ("BATH_SLOT_SETTING", "view"),
                            ("BATH_SLOT_SETTING", "manage"),
                        } and refresh_a43_staff_session(
                            request, business_function, operation, response
                        ):
                            return
                    return
                for business_function, operation in permission_checks:
                    if refresh_staff_session(
                        request,
                        business_function,
                        operation,
                        business_operation_allowed=True,
                    ):
                        return
                if getattr(request, "_staff_home_session_activity", False):
                    _refresh_expiry_if_active(request)
        except DatabaseError:
            # A failed refresh check must never turn into a session grant.
            return

    def get_user(self, request):
        try:
            if SESSION_KEY not in request.session:
                return AnonymousStaffUser()
            backend_path = request.session.get(BACKEND_SESSION_KEY)
            if backend_path not in settings.AUTHENTICATION_BACKENDS:
                self._flush(request)
                return AnonymousStaffUser()
            user_id = get_user_model()._meta.pk.to_python(request.session[SESSION_KEY])
            backend = load_backend(backend_path)
            user = backend.get_user(user_id)
            if user is None:
                self._flush(request)
                return AnonymousStaffUser()

            session_hash = request.session.get(HASH_SESSION_KEY)
            current_hash = user.get_session_auth_hash()
            if session_hash and constant_time_compare(session_hash, current_hash):
                return user

            if session_hash and any(
                constant_time_compare(session_hash, fallback_hash)
                for fallback_hash in user.get_session_auth_fallback_hash()
            ):
                request.session.cycle_key()
                request.session[HASH_SESSION_KEY] = current_hash
                return user

            self._flush(request)
            return AnonymousStaffUser()
        except DatabaseError:
            # A session is never treated as authenticated when current state
            # cannot be checked. Leave stored data untouched for recovery.
            return AnonymousStaffUser()
        except Exception:
            self._flush(request)
            return AnonymousStaffUser()

    @staticmethod
    def _flush(request):
        try:
            request.session.flush()
        except Exception:
            request.session.clear()
            request.session.session_key = None


def logout_staff(request):
    """Use Django's logout/session flush without installing its auth app tables."""
    if hasattr(request, "user"):
        del request.user
    django_logout(request)
    request.user = AnonymousStaffUser()


def refresh_staff_session(
    request,
    business_function,
    operation,
    *,
    business_operation_allowed,
):
    """Refresh inactivity expiry only after a caller confirms a valid operation.

    Call after business-specific checks succeed. The No.3 common permission is
    rechecked here; this helper does not replace final business authorization.
    """
    if not business_operation_allowed or not getattr(request.user, "is_authenticated", False):
        return False

    from .staff_permissions import has_staff_permission

    if not has_staff_permission(request, business_function, operation):
        return False
    return _refresh_expiry_if_active(request)


def refresh_family_session(request, *, business_operation_allowed):
    """Refresh a family/person session only after its scoped view check succeeds."""
    if not business_operation_allowed or not getattr(request.user, "is_authenticated", False):
        return False
    if getattr(request.user, "account_type", None) not in {"家族", "本人"}:
        return False

    from .notebooks import family_notebook_context

    if family_notebook_context(request) is None:
        return False
    return _refresh_expiry_if_active(request)


def refresh_a43_staff_session(request, business_function, operation, response):
    """Refresh a qualified A43 operation without rewriting session contents."""
    if not getattr(request.user, "is_authenticated", False):
        return False
    if (business_function, operation) not in {
        ("BATH_RECORD_SETTING", "view"),
        ("BATH_RECORD_SETTING", "manage"),
        ("BATH_SLOT_SETTING", "view"),
        ("BATH_SLOT_SETTING", "manage"),
    }:
        return False

    from .staff_permissions import has_staff_permission

    if not has_staff_permission(request, business_function, operation):
        return False

    if (request.session.modified
            or request.session.session_key != getattr(
                request, "_staff_session_key_at_authentication", request.session.session_key
            )):
        # Preserve legitimate auth/session mutations through Django's normal path.
        return _refresh_expiry_if_active(request)
    return _refresh_expiry_in_database_only(request, response)


def mark_family_session_activity(request):
    """Mark a fully authorized family/person read for post-response refresh."""
    request._family_session_activity = True


def mark_staff_session_activity(request):
    """Mark a completed staff POST operation that intentionally renders 2xx."""
    request._staff_session_activity_success = True


def mark_a43_session_activity(request, *, succeeded=True):
    """Mark a server-authorized A43 setting operation for expiry-only refresh."""
    request._a43_session_expiry_only = True
    if succeeded:
        request._a43_session_activity_success = True


def _refresh_expiry_if_active(request):
    session_key = request.session.session_key
    if not session_key:
        return False
    expiry = Session.objects.filter(session_key=session_key).values_list("expire_date", flat=True).first()
    if expiry is None or expiry <= timezone.now():
        return False
    request.session.set_expiry(settings.SESSION_COOKIE_AGE)
    return True


def _refresh_expiry_in_database_only(request, response):
    """Monotonically extend an active DB session without saving session_data."""
    session_key = request.session.session_key
    if (not session_key or request.session.modified
            or session_key != getattr(
                request, "_staff_session_key_at_authentication", session_key
            )):
        return False

    now = timezone.now()
    target_expiry = now + timedelta(seconds=settings.SESSION_COOKIE_AGE)
    updated = Session.objects.filter(
        session_key=session_key,
        expire_date__gt=now,
    ).update(expire_date=Greatest(F("expire_date"), Value(target_expiry)))
    if not updated:
        return False

    # Recheck after the write so a concurrent logout or key rotation does not
    # cause a fresh cookie to be issued for a session row that is already gone.
    current = Session.objects.filter(
        session_key=session_key,
        expire_date__gt=timezone.now(),
    ).values_list("session_key", flat=True).first()
    if current is None:
        return False

    # Match the established 30-minute cookie policy. The DB row remains the
    # authentication authority if a delayed response arrives after logout.
    cookie_age = settings.SESSION_COOKIE_AGE
    response.set_cookie(
        settings.SESSION_COOKIE_NAME,
        session_key,
        max_age=cookie_age,
        domain=getattr(settings, "SESSION_COOKIE_DOMAIN", None),
        path=getattr(settings, "SESSION_COOKIE_PATH", "/"),
        secure=getattr(settings, "SESSION_COOKIE_SECURE", False),
        httponly=getattr(settings, "SESSION_COOKIE_HTTPONLY", True),
        samesite=getattr(settings, "SESSION_COOKIE_SAMESITE", "Lax"),
    )
    return True
