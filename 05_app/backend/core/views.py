"""Small public views for the current staff credential setup flow."""

from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_http_methods, require_POST

from core.forms import (
    CredentialManagementForm,
    FacilityOperationInitialForm,
    InPersonDeliveryConfirmationForm,
    ReasonForm,
    RolePermissionForm,
    StaffAccountForm,
    StaffAccountListForm,
    StaffBasicEditForm,
    StaffLoginForm,
    StaffRoleAssignmentForm,
    StaffRoleForm,
    StaffRoleListForm,
    TemporaryPasswordChangeForm,
    WaterCupSettingForm,
)
from core.management.commands.initialize_facility import APPLICABLE_OPERATIONS, OPERATION_FIELDS
from core.models import FacilityOperationVersion, FunctionPermission, OperationHistory, PermissionRole, SystemSetting, SystemUser
from core.services.login_attempts import LoginResult, login_staff
from core.services.staff_account_management import (
    DuplicateStaffCandidates,
    FUNCTION_CODES,
    ManagementOperationError,
    change_staff_role,
    create_staff_account,
    create_staff_role,
    find_duplicate_staff_candidates,
    issue_credentials,
    revoke_credentials,
    set_staff_role_status,
    set_staff_status,
    _staff_status_history,
    _permission_difference,
    role_permission_version,
    update_role_permissions,
    update_staff_basic,
    update_staff_role,
)
from core.services.credential_issuance import CredentialOperationError
from core.services.credential_issuance import (
    confirm_staff_in_person_delivery,
    prepare_staff_credentials_for_in_person,
)
from core.services.staff_permissions import has_staff_permission
from core.services.session_authentication import logout_staff
from core.services.facility_operations import (
    FacilityOperationError,
    WATER_CUP_ML_CODE,
    register_initial_operation_version,
    save_water_cup_ml,
)
from core.services.temporary_password_change import (
    PasswordChangeOutcome,
    change_temporary_password,
)


GENERIC_CREDENTIAL_ERROR = "ログインIDまたは一時パスワードを確認し、もう一度お試しください。"
GENERIC_LOGIN_ERROR = "ログインIDまたはパスワードを確認し、もう一度お試しください。"


def _can(request, function, operation):
    return has_staff_permission(request, function, operation)


def _require_screen_permission(request, function, operation):
    if not _can(request, function, operation):
        raise PermissionDenied("この画面を表示する権限がありません。")


def _staff_home_links(request):
    return {
        "can_view_staff": _can(request, "STAFF_ACCOUNT", "view"),
        "can_create_staff": _can(request, "STAFF_ACCOUNT", "create"),
        "can_view_roles": _can(request, "ROLE_MANAGE", "view"),
        "can_create_roles": _can(request, "ROLE_MANAGE", "create"),
        "can_manage_operation_settings": _can(request, "FACILITY_OPERATION_SETTING", "manage"),
        "can_manage_bath_settings": _can(request, "BATH_RECORD_SETTING", "manage"),
    }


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
    return render(request, "core/staff_home.html", _staff_home_links(request))


@require_POST
def staff_logout(request):
    logout_staff(request)
    return redirect("staff-login")


@require_http_methods(["GET", "POST"])
def facility_operation_settings(request):
    if request.method == "GET":
        _require_screen_permission(request, "FACILITY_OPERATION_SETTING", "view")
        current = FacilityOperationVersion.objects.filter(
            version_status=FacilityOperationVersion.VersionStatus.REGISTERED
        ).order_by("-effective_date", "-pk").first()
        return render(request, "core/facility_operation_settings.html", {
            "current": current,
            "form": FacilityOperationInitialForm() if current is None else None,
        })
    form = FacilityOperationInitialForm(request.POST)
    if form.is_valid():
        try:
            register_initial_operation_version(request, {
                key: form.cleaned_data[key]
                for key in ("effective_date", "sunday", "monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "holiday_policy")
            })
            return redirect("facility-operation-settings")
        except FacilityOperationError as exc:
            form.add_error(None, str(exc))
    else:
        # Permission is checked for every attempted operation, including invalid submissions.
        if not _can(request, "FACILITY_OPERATION_SETTING", "manage"):
            raise PermissionDenied("この操作を実行する権限がありません。")
    current = FacilityOperationVersion.objects.filter(
        version_status=FacilityOperationVersion.VersionStatus.REGISTERED
    ).order_by("-effective_date", "-pk").first()
    return render(request, "core/facility_operation_settings.html", {
        "current": current,
        "form": form if current is None else None,
    })


@require_http_methods(["GET", "POST"])
def water_cup_setting(request):
    setting = SystemSetting.objects.filter(setting_code=WATER_CUP_ML_CODE, is_active=True).first()
    if request.method == "GET":
        _require_screen_permission(request, "BATH_RECORD_SETTING", "view")
        form = WaterCupSettingForm(initial={"milliliters": setting.setting_value} if setting else None)
        return render(request, "core/water_cup_setting.html", {"form": form, "setting": setting})
    form = WaterCupSettingForm(request.POST)
    if form.is_valid():
        try:
            save_water_cup_ml(request, form.cleaned_data["milliliters"])
            return redirect("water-cup-setting")
        except FacilityOperationError as exc:
            form.add_error(None, str(exc))
    elif not _can(request, "BATH_RECORD_SETTING", "manage"):
        raise PermissionDenied("この操作を実行する権限がありません。")
    return render(request, "core/water_cup_setting.html", {"form": form, "setting": setting})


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


@require_http_methods(["GET"])
def staff_account_list(request):
    _require_screen_permission(request, "STAFF_ACCOUNT", "view")
    form = StaffAccountListForm(request.GET)
    users = SystemUser.objects.filter(
        account_type=SystemUser.AccountType.STAFF,
        permission_role__target_account_group=PermissionRole.AccountGroup.STAFF,
    ).select_related("permission_role")
    if form.is_valid():
        full_name = form.cleaned_data["full_name"]
        name_kana = form.cleaned_data["name_kana"]
        position = form.cleaned_data["position"]
        role_ids = form.cleaned_data["permission_role"]
        statuses = form.cleaned_data["status"]
        if statuses:
            users = users.filter(account_status__in=statuses)
        else:
            users = users.filter(account_status=SystemUser.AccountStatus.ENABLED)
        if full_name:
            users = users.filter(full_name__icontains=full_name)
        if name_kana:
            users = users.filter(name_kana__icontains=name_kana)
        if position:
            users = users.filter(position__icontains=position)
        if role_ids:
            users = users.filter(permission_role__in=role_ids)
        if request.GET.get("sort") == "desc":
            users = users.order_by("-name_kana", "-full_name", "-pk")
        else:
            users = users.order_by("name_kana", "full_name", "pk")
    else:
        users = users.none()
    page = Paginator(users, 50).get_page(request.GET.get("page"))
    return render(request, "core/staff_account_list.html", {
        "form": form,
        "page": page,
        "query": request.GET,
        "can_create": _can(request, "STAFF_ACCOUNT", "create"),
    })


@require_http_methods(["GET", "POST"])
def staff_account_new(request):
    _require_screen_permission(request, "STAFF_ACCOUNT", "create")
    form = StaffAccountForm(request.POST or None)
    candidates = []
    message = ""
    if request.method == "POST" and form.is_valid():
        resolution = form.cleaned_data.get("duplicate_resolution") or None
        if resolution == "same_person":
            candidates = list(find_duplicate_staff_candidates(form.cleaned_data))
            message = "同一人物と判断したため登録していません。既存アカウントの詳細を確認してください。"
        elif resolution == "undetermined":
            candidates = list(find_duplicate_staff_candidates(form.cleaned_data))
            message = "同一人物か判断できないため、登録を保留しました。"
        else:
            try:
                user = create_staff_account(request, form.cleaned_data, duplicate_resolution=resolution)
                return redirect("staff-account-detail", user_id=user.pk)
            except DuplicateStaffCandidates as exc:
                candidates = exc.candidates
                message = str(exc)
            except ManagementOperationError as exc:
                form.add_error(None, str(exc))
    return render(request, "core/staff_account_detail.html", {
        "form": form,
        "is_new": True,
        "candidates": candidates,
        "candidate_message": message,
        "can_view_staff": _can(request, "STAFF_ACCOUNT", "view"),
        "can_create": True,
    })


@require_http_methods(["GET", "POST"])
def staff_account_detail(request, user_id):
    _require_screen_permission(request, "STAFF_ACCOUNT", "view")
    user = get_object_or_404(
        SystemUser.objects.select_related("permission_role"),
        pk=user_id,
        account_type=SystemUser.AccountType.STAFF,
    )
    message = ""
    message_level = "info"
    version_token = user.updated_at.isoformat()
    basic_form = StaffBasicEditForm(initial={
        **{field: getattr(user, field) for field in ("full_name", "name_kana", "position", "email", "phone")},
        "expected_updated_at": version_token,
    })
    role_form = StaffRoleAssignmentForm(initial={
        "permission_role": user.permission_role_id,
        "expected_updated_at": version_token,
    })
    credential_form = CredentialManagementForm()
    delivery_confirm_form = None
    one_time_credentials = None
    reason_form = ReasonForm(initial={"expected_updated_at": version_token})
    if request.method == "POST":
        action = request.POST.get("action", "")
        try:
            if action == "save_basic":
                basic_form = StaffBasicEditForm(request.POST)
                if basic_form.is_valid():
                    user = update_staff_basic(
                        request, user.pk, basic_form.cleaned_data,
                        expected_updated_at=basic_form.cleaned_data["expected_updated_at"],
                    )
                    message = "職員情報を保存しました。"
            elif action == "change_role":
                role_form = StaffRoleAssignmentForm(request.POST)
                if role_form.is_valid():
                    user = change_staff_role(
                        request, user.pk, role_form.cleaned_data["permission_role"].pk,
                        reason=role_form.cleaned_data["reason"],
                        expected_updated_at=role_form.cleaned_data["expected_updated_at"],
                    )
                    message = "権限ロールを変更しました。"
            elif action in {"initial_enable", "suspend", "resume"}:
                reason_form = ReasonForm(request.POST)
                if reason_form.is_valid():
                    set_staff_status(
                        request, user.pk, enabled=(action != "suspend"),
                        reason=("" if action == "initial_enable" else reason_form.cleaned_data["reason"]),
                        expected_updated_at=reason_form.cleaned_data["expected_updated_at"],
                    )
                    message = "職員アカウントの状態を変更しました。"
            elif action == "credential":
                credential_form = CredentialManagementForm(request.POST)
                if credential_form.is_valid():
                    evidence = credential_form.to_evidence()
                    if credential_form.cleaned_data["credential_action"] == "revoke":
                        result = revoke_credentials(request, user.pk, evidence)
                        message = f"認証情報を失効しました（状態：{result['credential_status']}）。"
                    elif not user.email.strip():
                        result = prepare_staff_credentials_for_in_person(
                            request,
                            user.pk,
                            evidence,
                            reissue=credential_form.cleaned_data["credential_action"] == "reissue",
                        )
                        one_time_credentials = result
                        delivery_confirm_form = InPersonDeliveryConfirmationForm(initial={
                            "issuance_id": result["issuance_id"],
                        })
                        message = "発行準備が確定しました。対面交付を完了し、最後の確認を行うまで認証は有効になりません。"
                    else:
                        result = issue_credentials(
                            request, user.pk, evidence,
                            reissue=credential_form.cleaned_data["credential_action"] == "reissue",
                        )
                        message = f"認証情報発行処理の結果を確認してください（状態：{result['credential_status']}）。"
            elif action == "confirm_in_person_delivery":
                delivery_confirm_form = InPersonDeliveryConfirmationForm(request.POST)
                if delivery_confirm_form.is_valid():
                    result = confirm_staff_in_person_delivery(
                        request,
                        user.pk,
                        delivery_confirm_form.cleaned_data["issuance_id"],
                    )
                    message = f"対面交付を確認し、認証状態を更新しました（状態：{result['credential_status']}）。"
            else:
                raise ManagementOperationError("操作内容を確認できません。")
        except (ManagementOperationError, CredentialOperationError) as exc:
            message = str(exc)
            message_level = "error"
        user.refresh_from_db()
    elif request.GET.get("message"):
        message = "職員情報を更新しました。"

    if request.method == "POST" and user.updated_at.isoformat() != version_token:
        basic_form = basic_form if basic_form.is_bound else StaffBasicEditForm(initial={
            **{field: getattr(user, field) for field in ("full_name", "name_kana", "position", "email", "phone")},
            "expected_updated_at": user.updated_at.isoformat(),
        })
        role_form = role_form if role_form.is_bound else StaffRoleAssignmentForm(initial={
            "permission_role": user.permission_role_id,
            "expected_updated_at": user.updated_at.isoformat(),
        })
        reason_form = ReasonForm(initial={"expected_updated_at": user.updated_at.isoformat()})
    selected_role_id = (
        request.POST.get("permission_role")
        if request.method == "POST" and request.POST.get("action") == "change_role"
        else request.GET.get("permission_role")
    ) or user.permission_role_id
    selected_role = PermissionRole.objects.filter(
        pk=selected_role_id,
        target_account_group=PermissionRole.AccountGroup.STAFF,
        status=PermissionRole.Status.ENABLED,
    ).first()
    if selected_role and not role_form.is_bound:
        role_form.initial["permission_role"] = selected_role.pk
    current_rights = list(FunctionPermission.objects.filter(permission_role=user.permission_role).order_by("business_function"))
    selected_rights = list(FunctionPermission.objects.filter(permission_role=selected_role).order_by("business_function")) if selected_role else []
    role_comparison = _permission_difference(current_rights, selected_rights)
    try:
        was_enabled = _staff_status_history(user)
    except ManagementOperationError:
        was_enabled = None
    response = render(request, "core/staff_account_detail.html", {
        "user": user,
        "basic_form": basic_form,
        "role_form": role_form,
        "selected_role": selected_role,
        "role_comparison": role_comparison,
        "version_token": user.updated_at.isoformat(),
        "can_edit": _can(request, "STAFF_ACCOUNT", "edit"),
        "can_manage": _can(request, "STAFF_ACCOUNT", "manage"),
        "can_view_roles": _can(request, "ROLE_MANAGE", "view"),
        "was_enabled": was_enabled,
        "message": message,
        "message_level": message_level,
        "can_manage_credentials": _can(request, "STAFF_ACCOUNT", "manage"),
        "credential_form": credential_form,
        "delivery_confirm_form": delivery_confirm_form,
        "one_time_credentials": one_time_credentials,
        "reason_form": reason_form,
    })
    if one_time_credentials is not None:
        response["Cache-Control"] = "no-store, no-cache, max-age=0, must-revalidate"
        response["Pragma"] = "no-cache"
        response["Expires"] = "0"
        response["Referrer-Policy"] = "no-referrer"
    return response


@require_http_methods(["GET"])
def staff_role_list(request):
    _require_screen_permission(request, "ROLE_MANAGE", "view")
    form = StaffRoleListForm(request.GET)
    roles = PermissionRole.objects.all().annotate()
    if form.is_valid():
        name = form.cleaned_data["name"]
        group = form.cleaned_data["group"]
        statuses = form.cleaned_data["status"]
        roles = roles.filter(target_account_group=group or PermissionRole.AccountGroup.STAFF)
        if statuses:
            roles = roles.filter(status__in=statuses)
        else:
            roles = roles.filter(status=PermissionRole.Status.ENABLED)
        if name:
            roles = roles.filter(role_name__icontains=name)
        roles = roles.order_by("role_name", "pk")
    else:
        roles = roles.none()
    page = Paginator(roles, 50).get_page(request.GET.get("page"))
    for role in page.object_list:
        role.assignment_count = role.system_users.count()
        role.enabled_staff_count = role.system_users.filter(
            account_type=SystemUser.AccountType.STAFF,
            account_status=SystemUser.AccountStatus.ENABLED,
        ).count()
    return render(request, "core/staff_role_list.html", {
        "form": form,
        "page": page,
        "query": request.GET,
        "can_create": _can(request, "ROLE_MANAGE", "create"),
    })


@require_http_methods(["GET", "POST"])
def staff_role_new(request):
    _require_screen_permission(request, "ROLE_MANAGE", "create")
    form = StaffRoleForm(request.POST or None)
    message = ""
    if request.method == "POST" and form.is_valid():
        if not request.POST.get("confirm_change"):
            form.add_error(None, "ロール名・説明・初期状態を確認してから登録してください。")
        else:
            try:
                role = create_staff_role(request, form.cleaned_data)
                return redirect("staff-role-detail", role_id=role.pk)
            except ManagementOperationError as exc:
                form.add_error(None, str(exc))
    return render(request, "core/staff_role_detail.html", {
        "is_new": True,
        "form": form,
        "message": message,
        "can_edit": False,
        "can_manage": False,
    })


@require_http_methods(["GET", "POST"])
def staff_role_detail(request, role_id):
    _require_screen_permission(request, "ROLE_MANAGE", "view")
    role = get_object_or_404(PermissionRole, pk=role_id)
    message = ""
    message_level = "info"
    version_token = role.updated_at.isoformat()
    current_rows = list(FunctionPermission.objects.filter(permission_role=role).order_by("business_function"))
    permission_version = role_permission_version(role)
    role_form = StaffRoleForm(initial={
        "role_name": role.role_name,
        "description": role.description,
        "expected_updated_at": version_token,
    })
    status_form = ReasonForm(initial={"expected_updated_at": version_token})
    permission_form = RolePermissionForm(initial={"permission_version": permission_version})
    if request.method == "POST":
        action = request.POST.get("action", "")
        try:
            if action == "save_role":
                role_form = StaffRoleForm(request.POST)
                if role_form.is_valid() and not role_form.cleaned_data["confirm_change"]:
                    role_form.add_error(None, "ロール名・説明を確認してから保存してください。")
                elif role_form.is_valid():
                    role = update_staff_role(
                        request, role.pk, role_form.cleaned_data,
                        expected_updated_at=role_form.cleaned_data["expected_updated_at"],
                    )
                    message = "ロール情報を保存しました。"
            elif action in {"role_enable", "role_disable", "role_reactivate"}:
                status_form = ReasonForm(request.POST)
                if status_form.is_valid():
                    role = set_staff_role_status(
                        request, role.pk, enabled=action in {"role_enable", "role_reactivate"},
                        reason=status_form.cleaned_data["reason"],
                        expected_updated_at=status_form.cleaned_data["expected_updated_at"],
                    )
                    message = "ロール状態を変更しました。"
            elif action == "save_permissions":
                permission_form = RolePermissionForm(request.POST)
                if permission_form.is_valid():
                    permission_values = {
                        code: {field: permission_form.cleaned_data[f"{code}__{field}"] for field in OPERATION_FIELDS}
                        for code in FUNCTION_CODES
                    }
                    changed_count = update_role_permissions(
                        request, role.pk, permission_values,
                        reason=permission_form.cleaned_data["reason"],
                        expected_version=permission_form.cleaned_data["permission_version"],
                    )
                    message = f"機能別権限定義を保存しました（変更 {changed_count} 件）。"
            else:
                raise ManagementOperationError("操作内容を確認できません。")
        except ManagementOperationError as exc:
            message = str(exc)
            message_level = "error"
        role.refresh_from_db()
    rows = list(FunctionPermission.objects.filter(permission_role=role).order_by("business_function"))
    permission_map = {row.business_function: row for row in rows}
    if request.method != "POST" or not permission_form.is_bound:
        permission_form = RolePermissionForm(initial={"permission_version": role_permission_version(role)})
    for code, row in permission_map.items():
        if code in FUNCTION_CODES:
            for field in OPERATION_FIELDS:
                permission_form.fields[f"{code}__{field}"].initial = getattr(row, field)
    labels = {
        "view_permission": "閲覧", "create_permission": "作成", "edit_permission": "編集",
        "delete_permission": "削除", "confirm_permission": "確認・確定",
        "publish_permission": "公開", "manage_permission": "管理",
    }
    matrix = []
    for code in FUNCTION_CODES:
        matrix.append({
            "code": code,
            "row": permission_map.get(code),
            "applicable": APPLICABLE_OPERATIONS.get(code, frozenset()),
            "fields": [(labels[field], permission_form[f"{code}__{field}"]) for field in OPERATION_FIELDS],
        })
    try:
        from core.services.staff_account_management import _role_was_enabled

        was_enabled = _role_was_enabled(role)
    except ManagementOperationError:
        was_enabled = None
    assignment_count = role.system_users.count()
    return render(request, "core/staff_role_detail.html", {
        "role": role,
        "is_new": False,
        "form": role_form if role_form.is_bound else StaffRoleForm(initial={
            "role_name": role.role_name,
            "description": role.description,
            "expected_updated_at": role.updated_at.isoformat(),
        }),
        "status_form": status_form if status_form.is_bound else ReasonForm(initial={
            "expected_updated_at": role.updated_at.isoformat(),
        }),
        "permission_form": permission_form,
        "matrix": matrix,
        "assignment_count": assignment_count,
        "enabled_staff_count": role.system_users.filter(
            account_type=SystemUser.AccountType.STAFF,
            account_status=SystemUser.AccountStatus.ENABLED,
        ).count(),
        "can_edit": _can(request, "ROLE_MANAGE", "edit") and role.target_account_group == PermissionRole.AccountGroup.STAFF,
        "can_manage": _can(request, "ROLE_MANAGE", "manage") and role.target_account_group == PermissionRole.AccountGroup.STAFF,
        "can_view_staff": _can(request, "STAFF_ACCOUNT", "view"),
        "was_enabled": was_enabled,
        "message": message,
        "message_level": message_level,
        "all_permissions_exist": len(rows) == len(FUNCTION_CODES),
        "version_token": role.updated_at.isoformat(),
        "permission_version": role_permission_version(role),
    })
