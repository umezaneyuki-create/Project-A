"""Small public views for the current staff credential setup flow."""

from django.shortcuts import render
from django.views.decorators.http import require_http_methods

from core.forms import TemporaryPasswordChangeForm
from core.services.temporary_password_change import (
    PasswordChangeOutcome,
    change_temporary_password,
)


GENERIC_CREDENTIAL_ERROR = "ログインIDまたは一時パスワードを確認し、もう一度お試しください。"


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
