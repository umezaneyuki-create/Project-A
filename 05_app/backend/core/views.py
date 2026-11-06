"""Small public views for the current staff credential setup flow."""

from django.shortcuts import redirect, render
from django.views.decorators.http import require_http_methods, require_POST

from core.forms import StaffLoginForm, TemporaryPasswordChangeForm
from core.services.login_attempts import LoginResult, login_staff
from core.services.session_authentication import logout_staff
from core.services.temporary_password_change import (
    PasswordChangeOutcome,
    change_temporary_password,
)


GENERIC_CREDENTIAL_ERROR = "ログインIDまたは一時パスワードを確認し、もう一度お試しください。"
GENERIC_LOGIN_ERROR = "ログインIDまたはパスワードを確認し、もう一度お試しください。"


@require_http_methods(["GET", "POST"])
def staff_login(request):
    if getattr(getattr(request, "user", None), "is_authenticated", False):
        return redirect("staff-home")

    if request.method == "GET":
        return render(request, "core/staff_login.html", {"form": StaffLoginForm()})

    form = StaffLoginForm(request.POST)
    if not form.is_valid():
        return render(request, "core/staff_login.html", {"form": form})

    result = login_staff(
        request,
        form.cleaned_data["login_identifier"],
        form.cleaned_data["password"],
    )
    if result == LoginResult.AUTHENTICATED:
        return redirect("staff-home")
    if result == LoginResult.TEMPORARY_PASSWORD_CHANGE_REQUIRED:
        return render(
            request,
            "core/staff_login.html",
            {"form": StaffLoginForm(), "requires_password_change": True},
        )

    form.add_error(None, GENERIC_LOGIN_ERROR)
    return render(request, "core/staff_login.html", {"form": form})


def staff_home(request):
    if not getattr(getattr(request, "user", None), "is_authenticated", False):
        return redirect("staff-login")
    return render(request, "core/staff_home.html")


@require_POST
def staff_logout(request):
    logout_staff(request)
    return redirect("staff-login")


@require_http_methods(["GET", "POST"])
def temporary_password_change(request):
    if request.method == "GET":
        return render(
            request,
            "core/temporary_password_change.html",
            {"form": TemporaryPasswordChangeForm()},
        )

    form = TemporaryPasswordChangeForm(request.POST)
    if not form.is_valid():
        return render(request, "core/temporary_password_change.html", {"form": form})

    result = change_temporary_password(
        request,
        form.cleaned_data["login_identifier"],
        form.cleaned_data["temporary_password"],
        form.cleaned_data["new_password"],
    )
    if result.outcome == PasswordChangeOutcome.COMPLETED:
        return render(
            request,
            "core/temporary_password_change.html",
            {"form": TemporaryPasswordChangeForm(), "completed": True},
        )
    if result.outcome == PasswordChangeOutcome.INVALID_NEW_PASSWORD:
        for message in result.validation_messages:
            form.add_error("new_password", message)
    else:
        form.add_error(None, GENERIC_CREDENTIAL_ERROR)
    return render(request, "core/temporary_password_change.html", {"form": form})
