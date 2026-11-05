"""Django DB-session authentication and activity expiry for staff."""

from django.conf import settings
from django.contrib.auth import (
    BACKEND_SESSION_KEY,
    HASH_SESSION_KEY,
    SESSION_KEY,
    load_backend,
    logout as django_logout,
)
from django.contrib.auth import get_user_model
from django.core.exceptions import ImproperlyConfigured
from django.db import DatabaseError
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
        request.user = self.get_user(request)
        return self.get_response(request)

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
    request.session.set_expiry(settings.SESSION_COOKIE_AGE)
    return True
