"""Small public views for the current staff credential setup flow."""

from django.core.exceptions import PermissionDenied, ValidationError
from datetime import date, datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo
import calendar
import hashlib
import hmac
import json
import os
import uuid
from urllib.parse import parse_qsl, urlencode, urlsplit
from django.core.paginator import Paginator
from django.core import signing
from django.core.serializers.json import DjangoJSONEncoder
from django.conf import settings
from django.contrib.sessions.backends.db import SessionStore
from django.contrib.sessions.models import Session
from django.db import DatabaseError, connection, transaction
from django.http import FileResponse, Http404, HttpResponseForbidden, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.db.models import Q, Count
from django.views.decorators.http import require_GET, require_http_methods, require_POST
from django.utils import timezone
from django.utils.http import content_disposition_header

from core.forms import (
    CredentialManagementForm,
    StaffCredentialManagementForm,
    FamilyAccountRegistrationForm,
    FamilyAccountListForm,
    FamilyAccountStatusForm,
    FamilyCredentialManagementForm,
    ActivityMasterForm,
    ActivityOrderForm,
    ActivityPlanForm,
    ActivityRecordCreateForm,
    ActivityRecordEditForm,
    ActivityRecordDeleteForm,
    ActivityObservationSelectionForm,
    ActivityObservationCreateForm,
    ActivityObservationEditForm,
    ActivityObservationPublicationForm,
    ActivityObservationDeleteForm,
    PhotoCreateForm,
    PhotoCommentForm,
    PhotoTagForm,
    PhotoDeleteForm,
    FacilityOperationInitialForm,
    HealthMeasurementForm,
    HealthSpecialNoteForm,
    HealthMeasurementCorrectionForm,
    MealMenuCreateForm,
    MealMenuDeleteForm,
    MealMenuEditForm,
    MealMenuSourceCreateForm,
    MealMenuCSVImportForm,
    MealRecordInputForm,
    MealRecordEditForm,
    MealRecordConfirmForm,
    MealRecordPublicationForm,
    MealRecordDeleteForm,
    InsightCreateForm,
    InsightContentForm,
    InsightPublicationForm,
    InsightDeleteForm,
    VisitPlanChangeForm,
    FacilityCalendarForm,
    HealthThresholdForm,
    FacilityUserCreateForm,
    FacilityUserListForm,
    FacilityUserStartDateForm,
    InPersonDeliveryConfirmationForm,
    ReasonForm,
    RolePermissionForm,
    StaffAccountForm,
    StaffAccountListForm,
    StaffBasicEditForm,
    StaffLoginForm,
    FamilyLoginForm,
    FamilyMessageDraftForm,
    StaffMessageDraftForm,
    StaffMessageRecipientForm,
    StaffMessageSearchForm,
    FamilyTemporaryPasswordChangeForm,
    StaffRoleAssignmentForm,
    StaffRoleForm,
    StaffRoleListForm,
    TemporaryPasswordChangeForm,
    A43ConfirmationCheckForm,
    WaterCupSettingForm,
    WaterRecordEntryForm,
    BathSlotSettingForm,
    BathPlanDateForm,
    BathPlanSaveForm,
    BathRecordForm,
    BathRecordDeleteForm,
    BathRecordPublishForm,
    WeeklyPlanInitialForm,
    WeeklyPlanReviewForm,
    FacilityOperationChangeForm,
    NotebookBodyForm,
    PublishedNotebookCorrectionForm,
    NotebookAutomationScheduleForm,
    NotebookAutomationConfirmForm,
    NotebookPublicDefaultsForm,
    NotebookPublicDefaultsConfirmForm,
    OperationHistorySearchForm,
    SystemLogSearchForm,
)
from core.management.commands.initialize_facility import APPLICABLE_OPERATIONS, OPERATION_FIELDS
from core.models import A43SettingConfirmation, ActivityMaster, ActivityObservationRecord, ActivityPlan, ActivityRecord, BathPlan, BathRecord, FacilityCalendar, FacilityOperationVersion, FacilityUser, FunctionPermission, HealthMeasurementRecord, HealthRecord, HolidayYear, OperationHistory, PermissionRole, SystemLog, SystemSetting, SystemUser, VisitPlanChange, WaterRecord, WeeklyPlanVersion
from core.models import MealMenu, MealMenuSource, MealRecord, OtherRecord
from core.models import ContactMessage, ContactMessageDraft, ContactMessageDraftRecipient, Notebook, NotebookPhotoRelation, Photo, PhotoFacilityUserRelation
from core.services.family_accounts import (
    FamilyAccountError,
    change_family_account_status,
    deadline_access_stopped,
    derive_facility_user_status,
    family_login_state_valid,
    list_family_account_rows,
    register_family_account,
)
from core.services.notebooks import (
    NotebookOperationError, confirm_notebook, create_notebook, current_vitals, edit_notebook,
    family_notebook_context, family_published_notebook_detail, family_published_photo,
    get_published_display, list_family_published_notebooks, publish_notebook,
    reconfirm_notebook_vitals, save_and_confirm_notebook, search_notebook_history,
    start_notebook_edit,
)
from core.services.record_publication_defaults import (
    PUBLICATION_DEFAULTS_DISPLAY_ROWS,
    PUBLICATION_DEFAULTS_FORM_FIELDS,
    PublicationDefaultsError,
    read_publication_defaults,
    requires_ai_reference_confirmation,
    save_publication_defaults,
)
from core.services.notebook_corrections import (
    NotebookCorrectionError, correct_published_notebook, correction_status,
    correction_targets, get_corrected_display, release_published_photo,
    replace_published_photo,
)
from core.services.login_attempts import LoginResult, login_family, login_staff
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
    staff_credential_action_choices,
)
from core.services.staff_permissions import has_staff_permission
from core.services.operation_history_reader import authorized_operation_histories
from core.services.operation_history_presentation import build_change_presentation, entity_display_name
from core.services.system_log_reader import safe_error_info_label, system_logs_for_search
from core.services.visit_schedule import (
    VisitScheduleOperationError,
    cancel_visit_change,
    create_visit_change,
    derive_daily_visit,
    log_recheck_failure,
    recheck_target_day,
)
from core.services.session_authentication import (
    logout_staff,
    mark_a43_session_activity,
    mark_family_session_activity,
    mark_staff_session_activity,
)
from core.services.contact_messages import (
    ContactMessageError,
    create_message_draft,
    delete_message_draft,
    get_family_message_detail,
    get_message_draft,
    hide_family_message,
    list_family_message_drafts,
    list_family_messages,
    send_message_draft,
    send_staff_reply_draft,
    list_staff_facility_messages,
    list_staff_message_queue,
    send_message_draft_batch,
    change_message_response_status,
    update_message_draft,
    validate_family_message_source,
)
from core.services.photos import (
    PhotoOperationError,
    add_photo_tag,
    create_photo,
    delete_photo,
    edit_photo_comment,
    get_photo_for_image,
    issue_photo_create_token,
    issue_photo_token,
    photo_tag_candidates,
    photo_target_date,
    remove_photo_tag,
    set_notebook_photo_publication,
)
from core.services.facility_operations import (
    FacilityOperationError,
    HEALTH_THRESHOLD_FIELDS,
    WATER_CUP_ML_CODE,
    _validate_setting_state,
    evaluate_facility_opening,
    confirm_operation_change,
    import_initial_holidays_after_operation_registration,
    preview_operation_change,
    register_initial_operation_version,
    register_weekly_plan,
    save_water_cup_ml,
    health_threshold_settings,
    health_threshold_setting_state,
    save_health_thresholds,
    water_cup_setting_state,
)
from core.services.facility_calendar import FacilityCalendarError, bath_plan_closure_impact, change_calendar_exception
from core.services.bath_slots import (
    BathSlotOperationError,
    active_slots,
    confirm_settings as confirm_bath_slot_settings,
    create_preview_token as create_bath_slot_preview,
    current_values as current_bath_slot_values,
    normalize_values as normalize_bath_slot_values,
)
from core.services.bath_plans import (
    BathPlanError, candidates_for_day as bath_plan_candidates,
    day_display as bath_plan_day_display, issue_day_token as issue_bath_plan_token,
    save_day_plan as save_bath_plan_day,
)
from core.services.bath_records import (
    BathRecordError, change_publication as change_bath_record_publication,
    confirm_record as confirm_bath_record, create_record as create_bath_record,
    delete_record as delete_bath_record, edit_record as edit_bath_record,
)
from core.services.facility_user_management import (
    FacilityUserOperationError,
    applicable_weekly_plan,
    create_facility_user,
    derive_facility_user_status,
    register_facility_user_start_date,
    weekday_labels,
)
from core.services.temporary_password_change import (
    PasswordChangeOutcome,
    change_temporary_password,
)
from core.services.water_records import (
    WaterRecordOperationError,
    cancel_water_record,
    current_water_cup_ml,
    issue_water_cup_token,
    issue_water_entry_token,
    register_water_cup,
    register_water_entry,
    water_day_summary,
)
from core.services.health_records import (
    HealthRecordOperationError,
    health_measurements_for_day,
    issue_health_measurement_token,
    issue_health_special_note_token,
    register_health_measurement,
    save_health_special_note,
    adopt_health_measurement,
    bulk_adopt_health_measurements,
    health_record_adoption_state,
    issue_health_adoption_token,
    measurement_adoption_label,
    health_measurement_review_flags,
    issue_health_record_operation_token,
    correct_health_measurement,
    change_health_measurement_source,
    delete_health_measurement,
    delete_empty_health_record,
)
from core.services.a1_user_records import a1_user_records_context
from core.services.meal_menus import (
    DuplicateMealMenuError,
    MealMenuOperationError,
    create_meal_menu,
    delete_meal_menu,
    edit_meal_menu,
    issue_meal_menu_create_token,
    issue_meal_menu_record_token,
    list_meal_menus,
)
from core.services.meal_menu_sources import (
    MealMenuSourceError,
    create_meal_menu_source,
    get_meal_menu_source,
    issue_source_create_token,
    list_meal_menu_sources,
    open_meal_menu_source,
)
from core.services.meal_menu_csv_import import (
    CSVEncodingAmbiguous,
    MealMenuCSVImportError,
    IMPORT_SESSION_KEY as MEAL_MENU_CSV_SESSION_KEY,
    commit_import as commit_meal_menu_csv_import,
    final_counts as meal_menu_csv_final_counts,
    get_import_state as get_meal_menu_csv_state,
    issue_commit_token as issue_meal_menu_csv_commit_token,
    issue_import_token as issue_meal_menu_csv_import_token,
    issue_review_token as issue_meal_menu_csv_review_token,
    start_import as start_meal_menu_csv_import,
    update_review as update_meal_menu_csv_review,
    _classify_rows as classify_meal_menu_csv_rows,
    _state_errors as meal_menu_csv_state_errors,
)
from core.services.meal_records import (
    MealRecordOperationError,
    bulk_confirm_meal_records,
    change_meal_record_publication,
    confirm_meal_record,
    create_meal_record,
    delete_meal_record,
    issue_meal_record_token,
    list_meal_record_rows,
    update_meal_record,
)
from core.services.insight_records import (
    InsightOperationError,
    allowed_categories as allowed_insight_categories,
    change_insight_publication,
    confirm_insight,
    correct_insight,
    create_insight,
    delete_insight,
    issue_insight_create_token,
    issue_insight_record_token,
    visible_insights,
)
from core.services.activity_master import (
    ActivityMasterOperationError,
    active_activities,
    create_activity,
    change_activity_status,
    edit_activity,
    issue_create_token as issue_activity_create_token,
    issue_record_token as issue_activity_record_token,
    issue_order_token as issue_activity_order_token,
    save_activity_order,
)
from core.services.activity_plans import (
    ActivityPlanOperationError,
    create_activity_plan,
    delete_activity_plan,
    issue_create_token as issue_activity_plan_create_token,
    issue_record_token as issue_activity_plan_record_token,
    update_activity_plan,
)
from core.services.activity_records import (
    ActivityRecordOperationError,
    create_activity_records,
    delete_activity_record,
    issue_batch_token as issue_activity_batch_token,
    issue_record_token as issue_activity_data_token,
    preview_activity_record_delete,
    update_activity_record,
)
from core.services.activity_observations import (
    ActivityObservationOperationError,
    change_observation_publication,
    create_observation,
    delete_observation,
    issue_create_token as issue_activity_observation_create_token,
    issue_record_token as issue_activity_observation_token,
    limited_parent_candidates,
    update_observation,
)


WEEKLY_PLAN_REVIEW_SALT = "project-a.weekly-plan-initial-review"
A1_BUSINESS_FUNCTIONS = (
    "HEALTH_RECORD", "BATH_RECORD", "MEAL_RECORD", "WATER_RECORD",
    "ACTIVITY_RECORD", "ACTIVITY_OBSERVATION", "OTHER_RECORD", "PHOTO_MANAGE",
)
PERMISSION_FIELD_OPERATIONS = {
    "view_permission": "view",
    "create_permission": "create",
    "edit_permission": "edit",
    "delete_permission": "delete",
    "confirm_permission": "confirm",
    "publish_permission": "publish",
    "manage_permission": "manage",
}

# DEC-090 approved labels for the 31 staff business functions. Keep database
# codes and permission checks unchanged; this map is presentation-only.
STAFF_BUSINESS_FUNCTION_LABELS = {
    "HEALTH_RECORD": "健康記録",
    "BATH_RECORD": "入浴記録",
    "MEAL_RECORD": "食事記録",
    "WATER_RECORD": "水分記録",
    "ACTIVITY_RECORD": "活動記録",
    "ACTIVITY_OBSERVATION": "活動観察",
    "OTHER_RECORD": "その他記録",
    "PHOTO_MANAGE": "写真管理",
    "NOTEBOOK_MANAGE": "連絡帳",
    "MESSAGE_MANAGE": "家族連絡",
    "PHOTO_PUBLISH": "写真公開",
    "ACTIVITY_PLAN": "活動予定",
    "MEAL_MENU": "食事メニュー",
    "VISIT_CHANGE": "来所予定・出欠",
    "BATH_PLAN": "入浴予定",
    "CALENDAR_EXCEPTION": "臨時営業・休業",
    "STAFF_ACCOUNT": "職員アカウント",
    "ROLE_MANAGE": "権限ロール",
    "OPERATION_HISTORY_VIEW": "操作履歴",
    "SYSTEM_LOG_VIEW": "システムログ",
    "RECORD_DATA_EXPORT": "記録データ出力",
    "NOTEBOOK_SYSTEM_SETTING": "連絡帳設定",
    "FACILITY_OPERATION_SETTING": "施設運営設定",
    "BATH_RECORD_SETTING": "入浴・記録設定",
    "FAMILY_EXPIRY_SETTING": "家族アカウント期限設定",
    "BATH_SLOT_SETTING": "入浴枠設定",
    "CLIENT_MANAGE": "施設利用者管理",
    "BASIC_WEEKLY_PLAN": "基本利用曜日",
    "FAMILY_ACCOUNT": "家族・本人アカウント",
    "ACTIVITY_MASTER": "活動マスタ",
    "PAST_SCHEDULE_CORRECTION": "過去予定例外訂正",
}
STAFF_PERMISSION_OPERATION_LABELS = {
    "view_permission": "閲覧",
    "create_permission": "作成",
    "edit_permission": "編集",
    "delete_permission": "削除",
    "confirm_permission": "確認・確定",
    "publish_permission": "公開",
    "manage_permission": "管理",
}


GENERIC_CREDENTIAL_ERROR = "ログインIDまたは一時パスワードを確認し、もう一度お試しください。"
GENERIC_LOGIN_ERROR = "ログインIDまたはパスワードを確認し、もう一度お試しください。"


def _can(request, function, operation):
    return has_staff_permission(request, function, operation)


def _require_screen_permission(request, function, operation):
    if not _can(request, function, operation):
        raise PermissionDenied("この画面を表示する権限がありません。")


def _safe_positive_model_pk(value):
    if not isinstance(value, str) or not value.isascii() or not value.isdecimal() or len(value) > 19:
        return False
    return 0 < int(value) <= 9223372036854775807


def _staff_home_links(request):
    return {
        "can_view_staff": _can(request, "STAFF_ACCOUNT", "view"),
        "can_view_operation_history": _can(request, "OPERATION_HISTORY_VIEW", "view"),
        "can_view_system_logs": _can(request, "SYSTEM_LOG_VIEW", "view"),
        "can_create_staff": _can(request, "STAFF_ACCOUNT", "create"),
        "can_view_roles": _can(request, "ROLE_MANAGE", "view"),
        "can_create_roles": _can(request, "ROLE_MANAGE", "create"),
        "can_view_operation_settings": _can(request, "FACILITY_OPERATION_SETTING", "view"),
        "can_manage_operation_settings": _can(request, "FACILITY_OPERATION_SETTING", "manage"),
        "can_view_notebook_system_settings": _can(request, "NOTEBOOK_SYSTEM_SETTING", "view"),
        "can_manage_bath_settings": _can(request, "BATH_RECORD_SETTING", "manage"),
        "can_view_bath_settings": _can(request, "BATH_RECORD_SETTING", "view"),
        "can_view_bath_slot_settings": _can(request, "BATH_SLOT_SETTING", "view"),
        "can_access_bath_plans": _can(request, "BATH_PLAN", "view"),
        "can_access_bath_records": any(_can(request, "BATH_RECORD", operation)
                                        for operation in ("view", "create", "edit", "delete", "confirm", "publish")),
        "can_view_facility_users": _can(request, "CLIENT_MANAGE", "view"),
        "can_create_facility_users": _can(request, "CLIENT_MANAGE", "create"),
        "can_view_family_accounts": _can(request, "FAMILY_ACCOUNT", "view"),
        "can_access_a1": _has_a1_access(request),
        "can_access_meal_menus": (
            _can(request, "MEAL_MENU", "view") or _can(request, "MEAL_MENU", "create")
        ),
        "can_access_meal_records": any(
            _can(request, "MEAL_RECORD", operation)
            for operation in ("view", "create", "edit", "delete", "confirm", "publish")
        ),
        "can_access_activity_master": any(
            _can(request, "ACTIVITY_MASTER", operation) for operation in ("view", "create", "edit", "manage")
        ),
        "can_access_activity_plans": any(
            _can(request, "ACTIVITY_PLAN", operation) for operation in ("view", "create", "edit", "delete")
        ),
        "can_access_visit_schedule": _can(request, "VISIT_CHANGE", "view"),
        "can_access_calendar_exceptions": _can(request, "CALENDAR_EXCEPTION", "view"),
        "can_access_insights": bool(
            allowed_insight_categories(request, "view") or allowed_insight_categories(request, "create")
        ),
        "can_access_activity_observations": any(
            _can(request, "ACTIVITY_OBSERVATION", operation)
            for operation in ("view", "create", "edit", "delete")
        ) or (_can(request, "ACTIVITY_OBSERVATION", "view")
              and _can(request, "ACTIVITY_OBSERVATION", "publish")),
        "can_access_photos": any(_can(request, "PHOTO_MANAGE", operation)
                                  for operation in ("view", "create", "edit", "delete")),
        "can_access_notebooks": _can(request, "NOTEBOOK_MANAGE", "view"),
        "can_access_messages": _can(request, "MESSAGE_MANAGE", "view"),
    }


@require_http_methods(["GET", "POST"])
def facility_calendar_exceptions(request):
    _require_screen_permission(request, "CALENDAR_EXCEPTION", "view")
    today = timezone.localdate()
    message = request.GET.get("message", "")
    form = FacilityCalendarForm(initial={"action": "create", "target_date": today + timedelta(days=1)})
    if request.method == "POST":
        action = request.POST.get("action", "")
        form = FacilityCalendarForm(request.POST)
        if form.is_valid():
            values = form.cleaned_data
            try:
                expected = json.loads(values["expected"]) if values.get("expected") else None
                change_calendar_exception(
                    request, action=action, target_date=values["target_date"],
                    day_type=values.get("day_type"), name_reason=values.get("name_reason", ""),
                    remarks=values.get("remarks", ""), nonce=values["nonce"], expected=expected,
                    reason=values.get("reason", ""), confirm_change=values.get("confirm_change", False),
                    before_open=values.get("before_open", False),
                    source_date=values.get("source_date"),
                )
                label = {"create": "登録", "edit": "更新", "delete": "削除",
                         "emergency_close": "当日休業化", "emergency_remove": "当日臨時営業の取消"}.get(action, "操作")
                return redirect(f"{reverse('facility-calendar-exceptions')}?message={label}しました")
            except (FacilityCalendarError, ValueError, TypeError) as exc:
                form.add_error(None, str(exc))
        elif not _can(request, "CALENDAR_EXCEPTION", {
            "create": "create", "edit": "edit", "delete": "delete",
            "emergency_close": "manage", "emergency_remove": "manage",
        }.get(action, "view")):
            raise PermissionDenied("この操作を実行する権限がありません。")

    rows = FacilityCalendar.objects.all().order_by("target_date")
    period_from = request.GET.get("from", "")
    period_to = request.GET.get("to", "")
    day_type_filter = request.GET.get("day_type", "")
    try:
        if period_from:
            rows = rows.filter(target_date__gte=date.fromisoformat(period_from))
        if period_to:
            rows = rows.filter(target_date__lte=date.fromisoformat(period_to))
    except ValueError:
        message = "対象期間を確認してください。"
        rows = FacilityCalendar.objects.none()
    if day_type_filter in FacilityCalendar.DayType.values:
        rows = rows.filter(day_type=day_type_filter)
    operation = FacilityOperationVersion.objects.filter(
        version_status=FacilityOperationVersion.VersionStatus.REGISTERED, effective_date__lte=today,
    ).order_by("-effective_date", "-pk").first()
    weekdays = ("月", "火", "水", "木", "金", "土", "日")
    display_rows = []
    for row in rows:
        calendar_snapshot = {"target_date": row.target_date.isoformat(), "day_type": row.day_type,
                             "name_reason": row.name_reason, "remarks": row.remarks}
        closure_after_delete = (
            row.day_type == FacilityCalendar.DayType.EXTRA_OPEN
            and evaluate_facility_opening(row.target_date, include_calendar=False).operating is False
        )
        impact = bath_plan_closure_impact(row.target_date) if closure_after_delete else None
        delete_snapshot = {**calendar_snapshot, "bath_plans": impact["plans"]} if impact is not None else calendar_snapshot
        display_rows.append({
            "row": row, "weekday": weekdays[row.target_date.weekday()],
            "expected": json.dumps(calendar_snapshot, ensure_ascii=False),
            "delete_expected": json.dumps(delete_snapshot, ensure_ascii=False),
            "opening": evaluate_facility_opening(row.target_date),
            "closure_after_delete": closure_after_delete,
            "closure_impact": impact,
        })
    today_opening = evaluate_facility_opening(today)
    today_impact = bath_plan_closure_impact(today)
    weekday_card_rows = []
    if operation:
        weekday_fields = (("monday", "月"), ("tuesday", "火"), ("wednesday", "水"),
                          ("thursday", "木"), ("friday", "金"), ("saturday", "土"), ("sunday", "日"))
        weekday_card_rows = [(getattr(operation, field), label) for field, label in weekday_fields]
    today_expected = json.dumps({
        "target_date": None, "day_type": None, "name_reason": None, "remarks": None,
        "bath_plans": today_impact["plans"],
    }, ensure_ascii=False)
    return render(request, "core/facility_calendar_exceptions.html", {
        "form": form, "rows": display_rows, "today": today, "message": message,
        "tomorrow": today + timedelta(days=1),
        "row_nonce": uuid.uuid4().hex,
        "period_from": period_from, "period_to": period_to, "day_type_filter": day_type_filter,
        "operation": operation, "today_opening": today_opening,
        "today_impact": today_impact, "today_expected": today_expected,
        "weekday_card_rows": weekday_card_rows,
        "can_view_operation_settings": _can(request, "FACILITY_OPERATION_SETTING", "view"),
        "can_create": _can(request, "CALENDAR_EXCEPTION", "create"),
        "can_edit": _can(request, "CALENDAR_EXCEPTION", "edit"),
        "can_delete": _can(request, "CALENDAR_EXCEPTION", "delete"),
        "can_manage": _can(request, "CALENDAR_EXCEPTION", "manage"),
    })


def _has_a1_access(request):
    return any(
        _can(request, business_function, PERMISSION_FIELD_OPERATIONS[field])
        for business_function in A1_BUSINESS_FUNCTIONS
        for field in APPLICABLE_OPERATIONS.get(business_function, ())
    )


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


@require_http_methods(["GET", "POST"])
def family_login(request):
    if getattr(getattr(request, "user", None), "is_authenticated", False):
        if request.user.account_type in {SystemUser.AccountType.FAMILY, SystemUser.AccountType.PERSON}:
            return redirect("family-home")

    if request.method == "GET":
        return render(request, "core/family_login.html", {"form": FamilyLoginForm()})
    form = FamilyLoginForm(request.POST)
    if not form.is_valid():
        return render(request, "core/family_login.html", {"form": form})
    result = login_family(request, form.cleaned_data["login_identifier"], form.cleaned_data["password"])
    if result == LoginResult.AUTHENTICATED:
        return redirect("family-home")
    if result == LoginResult.TEMPORARY_PASSWORD_CHANGE_REQUIRED:
        return render(
            request,
            "core/family_login.html",
            {"form": FamilyLoginForm(), "requires_password_change": True},
        )
    form.add_error(None, GENERIC_LOGIN_ERROR)
    return render(request, "core/family_login.html", {"form": form})


@require_http_methods(["GET", "POST"])
def family_temporary_password_change(request):
    if request.method == "GET":
        return render(
            request,
            "core/family_temporary_password_change.html",
            {"form": FamilyTemporaryPasswordChangeForm()},
        )
    form = FamilyTemporaryPasswordChangeForm(request.POST)
    if not form.is_valid():
        return render(request, "core/family_temporary_password_change.html", {"form": form})
    result = change_temporary_password(
        request,
        form.cleaned_data["login_identifier"],
        form.cleaned_data["temporary_password"],
        form.cleaned_data["new_password"],
        family=True,
    )
    if result.outcome == PasswordChangeOutcome.COMPLETED:
        return render(
            request,
            "core/family_temporary_password_change.html",
            {"form": FamilyTemporaryPasswordChangeForm(), "completed": True},
        )
    if result.outcome == PasswordChangeOutcome.INVALID_NEW_PASSWORD:
        for message in result.validation_messages:
            form.add_error("new_password", message)
    else:
        form.add_error(None, GENERIC_CREDENTIAL_ERROR)
    return render(request, "core/family_temporary_password_change.html", {"form": form})


@require_http_methods(["GET"])
def family_home(request):
    user = getattr(request, "user", None)
    if not getattr(user, "is_authenticated", False):
        return redirect("family-login")
    if user.account_type not in {SystemUser.AccountType.FAMILY, SystemUser.AccountType.PERSON}:
        return HttpResponseForbidden("この画面を利用できません。")
    identity = family_notebook_context(request)
    if identity is None:
        raise Http404
    account, facility_user = identity

    requested_date = request.GET.get("date", "").strip()
    target_date = None
    date_error = False
    if requested_date:
        try:
            target_date = date.fromisoformat(requested_date)
            if target_date.isoformat() != requested_date:
                raise ValueError
        except ValueError:
            date_error = True

    page_error = False
    if "page" in request.GET and not target_date and not date_error:
        try:
            int(request.GET.get("page", ""))
        except (TypeError, ValueError):
            page_error = True

    if date_error:
        rows = []
    else:
        rows = list_family_published_notebooks(
            facility_user_id=facility_user.pk,
            target_date=target_date,
            page=0,
            page_size=1,
        )
        rows = rows[:1]
        if not page_error:
            mark_family_session_activity(request)
    return render(request, "core/family_home.html", {
        "account": account,
        "facility_user": facility_user,
        "notebooks": rows,
        "requested_date": requested_date,
        "date_error": date_error,
        "search_active": bool(requested_date),
    })


@require_GET
def family_notebook_detail(request, notebook_id):
    user = getattr(request, "user", None)
    if not getattr(user, "is_authenticated", False):
        return redirect("family-login")
    if user.account_type not in {SystemUser.AccountType.FAMILY, SystemUser.AccountType.PERSON}:
        return HttpResponseForbidden("この画面を利用できません。")
    identity = family_notebook_context(request)
    if identity is None:
        raise Http404
    _account, facility_user = identity
    notebook = Notebook.objects.filter(
        pk=notebook_id,
        facility_user_id=facility_user.pk,
        notebook_status=Notebook.Status.PUBLISHED,
    ).first()
    if notebook is None:
        raise Http404
    try:
        display = family_published_notebook_detail(
            notebook, facility_user_id=facility_user.pk,
        )
    except Exception as exc:
        # A damaged public snapshot or photo relation is never replaced with live source data.
        raise Http404 from exc
    confirmed = {
        "temperature": notebook.confirmed_temperature,
        "systolic": notebook.confirmed_systolic_blood_pressure,
        "diastolic": notebook.confirmed_diastolic_blood_pressure,
        "pulse": notebook.confirmed_pulse,
        "oxygen_saturation": notebook.confirmed_oxygen_saturation,
    }
    mark_family_session_activity(request)
    return render(request, "core/family_notebook_detail.html", {
        "facility_user": facility_user,
        "notebook": notebook,
        "payload": display["payload"],
        "photos": display["photos"],
        "corrected": display["correction_status"]["corrected"],
        "corrected_at": display["correction_status"]["latest_at"],
        "confirmed": confirmed,
        "has_confirmed": any(value is not None for value in confirmed.values()),
    })


@require_GET
def family_notebook_photo_image(request, relation_id):
    user = getattr(request, "user", None)
    if not getattr(user, "is_authenticated", False):
        return redirect("family-login")
    if user.account_type not in {SystemUser.AccountType.FAMILY, SystemUser.AccountType.PERSON}:
        return HttpResponseForbidden("この画像を利用できません。")
    identity = family_notebook_context(request)
    if identity is None:
        raise Http404
    _account, facility_user = identity
    try:
        photo = family_published_photo(
            relation_id=relation_id,
            facility_user_id=facility_user.pk,
            notebook_id=(int(request.GET["notebook_id"]) if "notebook_id" in request.GET else None),
        )
        suffix = photo.file_reference.name.lower().rsplit(".", 1)[-1]
        if suffix not in {"jpg", "jpeg", "png"}:
            raise Http404
        image_file = photo.file_reference.open("rb")
    except Exception as exc:
        raise Http404 from exc
    response = FileResponse(
        image_file,
        content_type="image/png" if suffix == "png" else "image/jpeg",
    )
    response["Cache-Control"] = "private, no-store"
    response["X-Content-Type-Options"] = "nosniff"
    mark_family_session_activity(request)
    return response


def _family_message_access(request):
    user = getattr(request, "user", None)
    if not getattr(user, "is_authenticated", False):
        return redirect("family-login")
    if user.account_type not in {SystemUser.AccountType.FAMILY, SystemUser.AccountType.PERSON}:
        return HttpResponseForbidden("この画面を利用できません。")
    return None


def _family_message_source_id(value):
    if not value:
        return None
    try:
        parsed = int(value)
    except (TypeError, ValueError) as exc:
        raise Http404 from exc
    if parsed < 1:
        raise Http404
    return parsed


_FAMILY_MESSAGE_REVIEW_SESSION_KEY = "family_message_pending_send_reviews"


def _mutate_family_message_reviews(request, callback):
    """Update short-lived confirmation payloads under the existing DB session lock."""
    if settings.SESSION_ENGINE != "django.contrib.sessions.backends.db":
        raise ContactMessageError("送信確認の一時情報を安全に管理できません。")
    session_key = request.session.session_key
    if not session_key:
        raise ContactMessageError("ログイン状態を確認してください。")
    try:
        with transaction.atomic():
            session = Session.objects.select_for_update().get(
                session_key=session_key, expire_date__gt=timezone.now(),
            )
            store = SessionStore(session_key=session_key)
            data = store.decode(session.session_data)
            if not isinstance(data, dict):
                data = {}
            pending = data.get(_FAMILY_MESSAGE_REVIEW_SESSION_KEY)
            if not isinstance(pending, dict):
                pending = {}
            result = callback(pending)
            if pending:
                data[_FAMILY_MESSAGE_REVIEW_SESSION_KEY] = pending
            else:
                data.pop(_FAMILY_MESSAGE_REVIEW_SESSION_KEY, None)
            session.session_data = store.encode(data)
            session.save(update_fields=("session_data",))
            # Keep SessionMiddleware from writing a stale pre-lock snapshot later.
            request.session._session_cache = data
            request.session.modified = False
            return result
    except Session.DoesNotExist as exc:
        raise ContactMessageError("送信確認の有効期限が切れました。入力を確認してください。") from exc


def _store_family_message_review(request, *, content, notebook_id, reply_to_message_id,
                                 draft_id=None, expected_last_updated_at=None):
    token = uuid.uuid4().hex
    payload = {
        "actor_id": request.user.pk,
        "content": content,
        "notebook_id": notebook_id,
        "reply_to_message_id": reply_to_message_id,
        "facility_user_id": request.user.facility_user_id,
        "draft_id": draft_id,
        "expected_last_updated_at": expected_last_updated_at,
        "created_at": timezone.now().timestamp(),
    }

    def store(pending):
        cutoff = timezone.now().timestamp() - settings.SESSION_COOKIE_AGE
        for key, value in tuple(pending.items()):
            if not isinstance(value, dict) or value.get("created_at", 0) < cutoff:
                pending.pop(key, None)
        pending[token] = payload
        return token

    return _mutate_family_message_reviews(request, store)


def _take_family_message_review(request, token, *, expected_draft_id=None):
    if not isinstance(token, str) or len(token) != 32:
        raise ContactMessageError("送信確認の情報を確認できません。入力画面へ戻ってください。")

    def take(pending):
        payload = pending.get(token)
        if not isinstance(payload, dict) or payload.get("actor_id") != request.user.pk:
            raise ContactMessageError("送信確認の情報を確認できません。入力画面へ戻ってください。")
        if payload.get("draft_id") != expected_draft_id:
            raise ContactMessageError("送信対象の下書きが画面と一致しません。")
        if payload.get("created_at", 0) < timezone.now().timestamp() - settings.SESSION_COOKIE_AGE:
            pending.pop(token, None)
            raise ContactMessageError("送信確認の有効期限が切れました。入力画面へ戻ってください。")
        pending.pop(token)
        return payload

    return _mutate_family_message_reviews(request, take)


def _peek_family_message_review(request, token, *, expected_draft_id=None):
    session_key = request.session.session_key
    if not session_key or settings.SESSION_ENGINE != "django.contrib.sessions.backends.db":
        return None
    try:
        session = Session.objects.get(session_key=session_key, expire_date__gt=timezone.now())
    except Session.DoesNotExist:
        return None
    data = SessionStore(session_key=session_key).decode(session.session_data)
    pending = data.get(_FAMILY_MESSAGE_REVIEW_SESSION_KEY, {}) if isinstance(data, dict) else {}
    payload = pending.get(token) if isinstance(pending, dict) and isinstance(token, str) else None
    if (not isinstance(payload, dict) or payload.get("actor_id") != request.user.pk
            or payload.get("draft_id") != expected_draft_id
            or payload.get("created_at", 0) < timezone.now().timestamp() - settings.SESSION_COOKIE_AGE):
        return None
    return payload


def _family_message_list_context(request, *, expanded_message=None):
    raw_start = request.GET.get("from", "").strip()
    raw_end = request.GET.get("to", "").strip()
    try:
        start_date = date.fromisoformat(raw_start) if raw_start else None
        end_date = date.fromisoformat(raw_end) if raw_end else None
        if ((start_date and start_date.isoformat() != raw_start)
                or (end_date and end_date.isoformat() != raw_end)
                or (start_date and end_date and start_date > end_date)):
            raise ValueError
    except ValueError:
        return {
            "messages_list": (), "draft_count": 0, "start_date": raw_start,
            "end_date": raw_end, "date_error": True,
            "expanded_message": expanded_message,
            "expanded_sender_label": (
                "施設" if expanded_message and expanded_message.sender.account_type == SystemUser.AccountType.STAFF
                else "あなた"
            ),
        }
    try:
        _actor, rows = list_family_messages(
            request, start_date=start_date, end_date=end_date,
        )
        messages_list = list(rows)
        _actor, drafts = list_family_message_drafts(request)
    except ContactMessageError as exc:
        raise Http404 from exc
    mark_family_session_activity(request)
    return {
        "messages_list": messages_list,
        "draft_count": drafts.count(),
        "start_date": raw_start,
        "end_date": raw_end,
        "date_error": False,
        "expanded_message": expanded_message,
        "expanded_sender_label": (
            "施設" if expanded_message and expanded_message.sender.account_type == SystemUser.AccountType.STAFF
            else "あなた"
        ),
    }


@require_GET
def family_message_list(request):
    denied = _family_message_access(request)
    if denied:
        return denied
    return render(
        request, "core/family_message_list.html",
        _family_message_list_context(request),
    )


@require_GET
def family_message_detail(request, message_id):
    denied = _family_message_access(request)
    if denied:
        return denied
    try:
        message = get_family_message_detail(request, message_id)
    except ContactMessageError as exc:
        raise Http404 from exc
    return render(
        request, "core/family_message_list.html",
        _family_message_list_context(request, expanded_message=message),
    )


@require_POST
def family_message_hide(request, message_id):
    denied = _family_message_access(request)
    if denied:
        return denied
    try:
        hide_family_message(request, message_id)
    except ContactMessageError as exc:
        raise Http404 from exc
    mark_family_session_activity(request)
    raw_start = request.POST.get("from", "").strip()
    raw_end = request.POST.get("to", "").strip()
    try:
        start_date = date.fromisoformat(raw_start) if raw_start else None
        end_date = date.fromisoformat(raw_end) if raw_end else None
        if ((start_date and start_date.isoformat() != raw_start)
                or (end_date and end_date.isoformat() != raw_end)
                or (start_date and end_date and start_date > end_date)):
            raise ValueError
    except ValueError:
        return redirect("family-message-list")
    params = {key: value for key, value in (("from", raw_start), ("to", raw_end)) if value}
    return redirect(f"{reverse('family-message-list')}?{urlencode(params)}" if params else "family-message-list")


@require_http_methods(["GET", "POST"])
def family_message_new(request):
    denied = _family_message_access(request)
    if denied:
        return denied
    action = request.POST.get("action", "") if request.method == "POST" else ""
    error = None
    review_payload = None
    review_token = ""

    if action == "send_confirmed":
        review_token = request.POST.get("review_token", "")
        try:
            with transaction.atomic():
                SystemUser.objects.select_for_update(of=("self",)).get(pk=request.user.pk)
                review_payload = _take_family_message_review(request, review_token)
                if review_payload.get("facility_user_id") != request.user.facility_user_id:
                    raise ContactMessageError("宛先が現在のアカウントと一致しません。")
                notebook_id = review_payload.get("notebook_id")
                reply_to_message_id = review_payload.get("reply_to_message_id")
                validate_family_message_source(
                    request, notebook_id=notebook_id,
                    reply_to_message_id=reply_to_message_id,
                )
                draft = create_message_draft(
                    request, content=review_payload.get("content", ""),
                    facility_user_id=request.user.facility_user_id,
                    notebook_id=notebook_id,
                    reply_to_message_id=reply_to_message_id,
                )
                message = send_message_draft(request, draft.pk)
        except ContactMessageError as exc:
            error = str(exc)
            review_payload = _peek_family_message_review(request, review_token)
        else:
            mark_family_session_activity(request)
            return redirect("family-message-detail", message_id=message.pk)

        if review_payload is not None:
            notebook = reply_to_message = None
            try:
                _actor, notebook, reply_to_message = validate_family_message_source(
                    request, notebook_id=review_payload.get("notebook_id"),
                    reply_to_message_id=review_payload.get("reply_to_message_id"),
                )
            except ContactMessageError:
                pass
            form = FamilyMessageDraftForm(initial={"content": review_payload.get("content", "")})
            return render(request, "core/family_message_form.html", {
                "form": form, "notebook": notebook,
                "reply_to_message": reply_to_message,
                "page_title": "返信" if notebook or reply_to_message else "新しいメッセージ",
                "notebook_id": review_payload.get("notebook_id") or "",
                "reply_to_message_id": review_payload.get("reply_to_message_id") or "",
                "review": True, "review_payload": review_payload,
                "review_token": review_token, "operation_error": error,
            })

        notebook_id = _family_message_source_id(request.POST.get("notebook_id"))
        reply_to_message_id = _family_message_source_id(request.POST.get("reply_to_message_id"))
        try:
            _actor, notebook, reply_to_message = validate_family_message_source(
                request, notebook_id=notebook_id,
                reply_to_message_id=reply_to_message_id,
            )
        except ContactMessageError as exc:
            raise Http404 from exc
        form = FamilyMessageDraftForm({"content": request.POST.get("content", "")})
        form.is_valid()
        form.add_error(None, error or "送信確認を確認できません。内容を確認して再度お進みください。")
        return render(request, "core/family_message_form.html", {
            "form": form, "notebook": notebook,
            "reply_to_message": reply_to_message,
            "page_title": "返信" if notebook or reply_to_message else "新しいメッセージ",
            "notebook_id": notebook_id or "",
            "reply_to_message_id": reply_to_message_id or "",
        })

    if action == "return_to_input":
        review_token = request.POST.get("review_token", "")
        try:
            review_payload = _take_family_message_review(request, review_token)
        except ContactMessageError as exc:
            error = str(exc)
        if review_payload is None:
            notebook_id = _family_message_source_id(request.POST.get("notebook_id"))
            reply_to_message_id = _family_message_source_id(request.POST.get("reply_to_message_id"))
            content = request.POST.get("content", "")
        else:
            notebook_id = review_payload.get("notebook_id")
            reply_to_message_id = review_payload.get("reply_to_message_id")
            content = review_payload.get("content", "")
        try:
            _actor, notebook, reply_to_message = validate_family_message_source(
                request, notebook_id=notebook_id,
                reply_to_message_id=reply_to_message_id,
            )
        except ContactMessageError as exc:
            raise Http404 from exc
        form = FamilyMessageDraftForm(initial={"content": content})
        if error:
            form.add_error(None, error)
        mark_family_session_activity(request)
        return render(request, "core/family_message_form.html", {
            "form": form, "notebook": notebook,
            "reply_to_message": reply_to_message,
            "page_title": "返信" if notebook or reply_to_message else "新しいメッセージ",
            "notebook_id": notebook_id or "",
            "reply_to_message_id": reply_to_message_id or "",
        })

    notebook_id = request.POST.get("notebook_id") if request.method == "POST" else request.GET.get("notebook_id")
    reply_to_message_id = request.POST.get("reply_to_message_id") if request.method == "POST" else request.GET.get("reply_to_message_id")
    notebook_id = _family_message_source_id(notebook_id)
    reply_to_message_id = _family_message_source_id(reply_to_message_id)
    try:
        _actor, notebook, reply_to_message = validate_family_message_source(
            request, notebook_id=notebook_id,
            reply_to_message_id=reply_to_message_id,
        )
    except ContactMessageError as exc:
        raise Http404 from exc
    if request.method == "POST":
        form = FamilyMessageDraftForm(request.POST)
        if form.is_valid():
            if action == "review":
                if not form.cleaned_data["content"].strip():
                    form.add_error("content", "送信する本文を入力してください。")
                else:
                    try:
                        review_token = _store_family_message_review(
                            request, content=form.cleaned_data["content"],
                            notebook_id=notebook_id,
                            reply_to_message_id=reply_to_message_id,
                        )
                    except ContactMessageError as exc:
                        form.add_error(None, str(exc))
                    else:
                        mark_family_session_activity(request)
                        return render(request, "core/family_message_form.html", {
                            "form": form, "notebook": notebook,
                            "reply_to_message": reply_to_message,
                            "page_title": "返信" if notebook or reply_to_message else "新しいメッセージ",
                            "notebook_id": notebook_id or "",
                            "reply_to_message_id": reply_to_message_id or "",
                            "review": True,
                            "review_payload": {
                                "content": form.cleaned_data["content"],
                                "notebook_id": notebook_id,
                                "reply_to_message_id": reply_to_message_id,
                            },
                            "review_token": review_token,
                        })
            elif action in {"", "save"}:
                try:
                    draft = create_message_draft(
                        request,
                        content=form.cleaned_data["content"],
                        facility_user_id=request.user.facility_user_id,
                        notebook_id=notebook_id,
                        reply_to_message_id=reply_to_message_id,
                    )
                except ContactMessageError as exc:
                    form.add_error(None, str(exc))
                else:
                    mark_family_session_activity(request)
                    return redirect("family-message-draft-detail", draft_id=draft.pk)
            else:
                form.add_error(None, "操作を確認してください。")
    else:
        form = FamilyMessageDraftForm()
    if request.method == "GET":
        mark_family_session_activity(request)
    return render(request, "core/family_message_form.html", {
        "form": form,
        "notebook": notebook,
        "reply_to_message": reply_to_message,
        "page_title": "返信" if notebook or reply_to_message else "新しいメッセージ",
        "notebook_id": notebook_id or "",
        "reply_to_message_id": reply_to_message_id or "",
    })


@require_GET
def family_message_draft_list(request):
    denied = _family_message_access(request)
    if denied:
        return denied
    try:
        _actor, drafts = list_family_message_drafts(request)
        draft_rows = list(drafts)
    except ContactMessageError as exc:
        raise Http404 from exc
    mark_family_session_activity(request)
    return render(request, "core/family_message_draft_list.html", {"drafts": draft_rows})


@require_http_methods(["GET", "POST"])
def family_message_draft_detail(request, draft_id):
    denied = _family_message_access(request)
    if denied:
        return denied
    try:
        draft = get_message_draft(request, draft_id)
        recipient = draft.recipients.select_related("facility_user").get().facility_user
    except (ContactMessageError, ContactMessageDraftRecipient.DoesNotExist,
            ContactMessageDraftRecipient.MultipleObjectsReturned) as exc:
        raise Http404 from exc
    error = None
    review = False
    review_payload = None
    review_token = ""
    notebook = reply_to_message = None

    if request.method == "POST":
        action = request.POST.get("action")
        if action == "save":
            form = FamilyMessageDraftForm(request.POST)
            if form.is_valid():
                try:
                    update_message_draft(request, draft.pk, content=form.cleaned_data["content"])
                except ContactMessageError as exc:
                    error = str(exc)
                else:
                    mark_family_session_activity(request)
                    return redirect("family-message-draft-detail", draft_id=draft.pk)
        elif action == "review":
            form = FamilyMessageDraftForm(request.POST)
            if not form.is_valid():
                error = "本文の形式を確認してください。"
            elif not form.cleaned_data["content"].strip():
                form.add_error("content", "送信する本文を入力してください。")
            else:
                try:
                    review_token = _store_family_message_review(
                        request, content=form.cleaned_data["content"],
                        notebook_id=draft.notebook_id,
                        reply_to_message_id=draft.reply_to_message_id,
                        draft_id=draft.pk,
                        expected_last_updated_at=draft.last_updated_at.isoformat(),
                    )
                except ContactMessageError as exc:
                    error = str(exc)
                else:
                    review = True
                    review_payload = {
                        "content": form.cleaned_data["content"],
                        "notebook_id": draft.notebook_id,
                        "reply_to_message_id": draft.reply_to_message_id,
                    }
                    mark_family_session_activity(request)
        elif action == "return_to_input":
            review_token = request.POST.get("review_token", "")
            try:
                review_payload = _take_family_message_review(
                    request, review_token, expected_draft_id=draft.pk,
                )
            except ContactMessageError as exc:
                error = str(exc)
            form = FamilyMessageDraftForm(initial={
                "content": (review_payload.get("content") if review_payload
                            else request.POST.get("content", draft.content or "")),
            })
        elif action == "send_confirmed":
            review_token = request.POST.get("review_token", "")
            try:
                with transaction.atomic():
                    SystemUser.objects.select_for_update(of=("self",)).get(pk=request.user.pk)
                    review_payload = _take_family_message_review(
                        request, review_token, expected_draft_id=draft.pk,
                    )
                    locked_draft = ContactMessageDraft.objects.select_for_update(of=("self",)).get(
                        pk=draft.pk, author_id=request.user.pk,
                    )
                    if review_payload.get("expected_last_updated_at") != locked_draft.last_updated_at.isoformat():
                        raise ContactMessageError("別の画面で下書きが更新されています。最新内容を確認してください。")
                    if review_payload.get("content") != (locked_draft.content or ""):
                        update_message_draft(
                            request, locked_draft.pk,
                            content=review_payload.get("content", ""),
                            expected_last_updated_at=review_payload.get("expected_last_updated_at"),
                        )
                    message = send_message_draft(request, locked_draft.pk)
            except ContactMessageError as exc:
                error = str(exc)
                review_payload = _peek_family_message_review(
                    request, review_token, expected_draft_id=draft.pk,
                )
                if review_payload is None:
                    form = FamilyMessageDraftForm(initial={
                        "content": request.POST.get("content", draft.content or ""),
                    })
                else:
                    review = True
                    form = FamilyMessageDraftForm(initial={"content": review_payload.get("content", "")})
            else:
                mark_family_session_activity(request)
                return redirect("family-message-detail", message_id=message.pk)
        else:
            form = FamilyMessageDraftForm(initial={"content": draft.content or ""})
            error = "操作を確認できません。"
    else:
        form = FamilyMessageDraftForm(initial={"content": draft.content or ""})
    if request.method == "GET":
        mark_family_session_activity(request)
    try:
        _actor, notebook, reply_to_message = validate_family_message_source(
            request, notebook_id=draft.notebook_id,
            reply_to_message_id=draft.reply_to_message_id,
        )
    except ContactMessageError:
        if error is None:
            raise Http404
    return render(request, "core/family_message_draft_detail.html", {
        "draft": draft, "form": form, "recipient": recipient,
        "error": error, "notebook": notebook,
        "reply_to_message": reply_to_message,
        "review": review, "review_payload": review_payload,
        "review_token": review_token,
    })


@require_POST
def family_message_draft_delete(request, draft_id):
    denied = _family_message_access(request)
    if denied:
        return denied
    try:
        delete_message_draft(request, draft_id)
    except ContactMessageError as exc:
        raise Http404 from exc
    mark_family_session_activity(request)
    return redirect("family-message-draft-list")


@require_POST
def family_logout(request):
    user = getattr(request, "user", None)
    if getattr(user, "is_authenticated", False) and user.account_type not in {
        SystemUser.AccountType.FAMILY,
        SystemUser.AccountType.PERSON,
    }:
        return redirect("staff-home")
    logout_staff(request)
    return redirect("family-login")


def staff_home(request):
    if not getattr(getattr(request, "user", None), "is_authenticated", False):
        return redirect("staff-login")
    request._staff_home_session_activity = True
    return render(request, "core/staff_home.html", _staff_home_links(request))


@require_GET
def operation_history_list(request):
    _require_screen_permission(request, "OPERATION_HISTORY_VIEW", "view")
    today = timezone.localdate()
    start_default = today - timedelta(days=29)
    data = request.GET.copy()
    if "start_date" not in data and "end_date" not in data:
        data["start_date"] = start_default.isoformat()
        data["end_date"] = today.isoformat()

    initial = {"start_date": start_default, "end_date": today}
    raw_dates_valid = True
    parsed_dates = {}
    for field_name in ("start_date", "end_date"):
        raw_value = data.get(field_name)
        if raw_value:
            try:
                parsed_dates[field_name] = OperationHistorySearchForm.base_fields[field_name].clean(raw_value)
            except ValidationError:
                raw_dates_valid = False
    raw_start = parsed_dates.get("start_date")
    raw_end = parsed_dates.get("end_date")
    if raw_start and raw_end and raw_start > raw_end:
        raw_dates_valid = False

    actor_name = data.get("actor_name", "").strip()
    actor_choices = ()
    fetch_error = False
    try:
        histories = authorized_operation_histories(request) if raw_dates_valid else OperationHistory.objects.none()
        if raw_dates_valid and actor_name:
            candidate_histories = histories
            if raw_start:
                candidate_histories = candidate_histories.filter(operated_at__date__gte=raw_start)
            if raw_end:
                candidate_histories = candidate_histories.filter(operated_at__date__lte=raw_end)
            actor_rows = candidate_histories.filter(actor__full_name__icontains=actor_name).values_list(
                "actor_id", "actor__full_name",
            ).distinct().order_by("actor__full_name", "actor_id")
            actor_choices = tuple((str(actor_id), f"{name}（ID: {actor_id}）") for actor_id, name in actor_rows)
    except Exception:
        histories = OperationHistory.objects.none()
        fetch_error = True
    form = OperationHistorySearchForm(data, initial=initial, actor_choices=actor_choices)
    page_obj = None
    page_urls = {}
    detail = None
    detail_change_json = ""
    detail_change_presentation = None
    detail_error = False
    if form.is_valid() and not fetch_error:
        values = form.cleaned_data
        queryset = histories
        if values.get("start_date"):
            queryset = queryset.filter(operated_at__date__gte=values["start_date"])
        if values.get("end_date"):
            queryset = queryset.filter(operated_at__date__lte=values["end_date"])
        if values.get("operation_types"):
            queryset = queryset.filter(operation_type__in=values["operation_types"])
        if values.get("target_entity"):
            queryset = queryset.filter(target_entity=values["target_entity"])
        if values.get("actor_id"):
            queryset = queryset.filter(actor_id=values["actor_id"])
        if values.get("actor_type") == "person":
            queryset = queryset.filter(actor_type=OperationHistory.ActorType.SYSTEM_USER)
        elif values.get("actor_type") == "system":
            queryset = queryset.filter(actor_type=OperationHistory.ActorType.SYSTEM)
        if values.get("target_record_id"):
            queryset = queryset.filter(target_record_id=values["target_record_id"])
        queryset = queryset.order_by("-operated_at", "pk")
        try:
            page_obj = Paginator(queryset, 50).get_page(request.GET.get("page", "1"))
            # Evaluate the current page before constructing the response so DB
            # errors are distinguishable from a valid zero-result search.
            list(page_obj.object_list)
            detail_id = request.GET.get("detail", "")
            if detail_id:
                if detail_id.isdigit():
                    detail = queryset.filter(pk=int(detail_id)).first()
                if detail is None:
                    detail_error = True
                elif detail.change_details is not None:
                    detail_change_json = json.dumps(detail.change_details, ensure_ascii=False, indent=2)
                    detail_change_presentation = build_change_presentation(
                        detail.target_entity, detail.operation_type, detail.change_details,
                    )
            last_page = page_obj.paginator.num_pages
            visible_pages = {1, last_page, *range(max(1, page_obj.number - 2), min(last_page, page_obj.number + 2) + 1)}
            for page_number in sorted(visible_pages):
                params = request.GET.copy()
                params.pop("detail", None)
                params["page"] = str(page_number)
                page_urls[page_number] = f"{request.path}?{urlencode(params, doseq=True)}"
        except Exception:
            page_obj = None
            detail = None
            page_urls = {}
            fetch_error = True

    # Detail links preserve every selected filter and never point to the target record.
    detail_urls = {}
    if page_obj is not None and not fetch_error:
        for history in page_obj.object_list:
            history.target_entity_label = entity_display_name(history.target_entity)
            params = request.GET.copy()
            params["detail"] = str(history.pk)
            detail_urls[history.pk] = f"{request.path}?{urlencode(params, doseq=True)}"
            history.detail_url = detail_urls[history.pk]

    return render(request, "core/operation_history_list.html", {
        "form": form,
        "page_obj": page_obj,
        "page_urls": page_urls,
        "previous_page_url": page_urls.get(page_obj.previous_page_number()) if page_obj and page_obj.has_previous() else "",
        "next_page_url": page_urls.get(page_obj.next_page_number()) if page_obj and page_obj.has_next() else "",
        "detail": detail,
        "detail_change_json": detail_change_json,
        "detail_entity_label": entity_display_name(detail.target_entity) if detail else "",
        "detail_change_presentation": detail_change_presentation,
        "detail_error": detail_error,
        "detail_urls": detail_urls,
        "fetch_error": fetch_error,
        "search_valid": form.is_valid(),
        "default_start_date": start_default,
        "default_end_date": today,
    })


@require_GET
def system_log_list(request):
    _require_screen_permission(request, "SYSTEM_LOG_VIEW", "view")
    today = timezone.localdate()
    start_default = today - timedelta(days=6)
    data = request.GET.copy()
    if not data:
        data["start_date"] = start_default.isoformat()
        data["end_date"] = today.isoformat()
        data.setlist("log_levels", [SystemLog.LogLevel.WARN, SystemLog.LogLevel.ERROR])

    form = SystemLogSearchForm(data, initial={
        "start_date": start_default,
        "end_date": today,
        "log_levels": [SystemLog.LogLevel.WARN, SystemLog.LogLevel.ERROR],
    })
    page_obj = None
    page_urls = {}
    previous_page_url = None
    next_page_url = None
    detail = None
    related_info_json = ""
    error_info_label = None
    detail_error = False
    fetch_error = False

    if form.is_valid():
        try:
            queryset = system_logs_for_search(**form.cleaned_data)
            page_obj = Paginator(queryset, 50).get_page(request.GET.get("page", "1"))
            # Evaluate only the current page; keep database errors distinct from zero results.
            list(page_obj.object_list)
            detail_id = request.GET.get("detail", "")
            if detail_id:
                if detail_id.isdigit():
                    detail = queryset.filter(pk=int(detail_id)).first()
                if detail is None:
                    detail_error = True
                else:
                    if detail.related_info is not None:
                        related_info_json = json.dumps(detail.related_info, ensure_ascii=False, indent=2)
                    if detail.error_info is not None:
                        error_info_label = safe_error_info_label(detail.error_info)
            last_page = page_obj.paginator.num_pages
            visible_pages = {1, last_page, *range(max(1, page_obj.number - 2), min(last_page, page_obj.number + 2) + 1)}
            for page_number in sorted(visible_pages):
                params = request.GET.copy()
                params.pop("detail", None)
                params["page"] = str(page_number)
                page_urls[page_number] = f"{request.path}?{urlencode(params, doseq=True)}"
            if page_obj.has_previous():
                previous_page_url = page_urls.get(page_obj.previous_page_number())
            if page_obj.has_next():
                next_page_url = page_urls.get(page_obj.next_page_number())
        except Exception:
            page_obj = None
            detail = None
            page_urls = {}
            previous_page_url = None
            next_page_url = None
            fetch_error = True

    detail_urls = {}
    if page_obj is not None and not fetch_error:
        for log in page_obj.object_list:
            params = request.GET.copy()
            params["detail"] = str(log.pk)
            log.detail_url = f"{request.path}?{urlencode(params, doseq=True)}"
            detail_urls[log.pk] = log.detail_url

    return render(request, "core/system_log_list.html", {
        "form": form,
        "page_obj": page_obj,
        "page_urls": page_urls,
        "previous_page_url": previous_page_url,
        "next_page_url": next_page_url,
        "detail": detail,
        "detail_error": detail_error,
        "detail_urls": detail_urls,
        "related_info_json": related_info_json,
        "error_info_label": error_info_label,
        "fetch_error": fetch_error,
        "search_valid": form.is_valid(),
        "default_start_date": start_default,
        "default_end_date": today,
    })


def _staff_message_filter(request):
    form = StaffMessageSearchForm(request.GET)
    if not form.is_valid():
        return form, None
    values = form.cleaned_data
    tab = values.get("tab") or "inbox"
    status = values.get("status") or None
    if tab == "inbox" and status not in {None, "未対応", "対応中", "対応済み"}:
        form.add_error("status", "対応状況を確認してください。")
        return form, None
    if tab == "sent" and status not in {None, "未確認", "確認済み"}:
        form.add_error("status", "確認状態を確認してください。")
        return form, None
    if tab == "drafts":
        status = None
    return form, {
        "tab": tab,
        "status": status,
        "facility_user_name": values.get("facility_user_name") or None,
        "start_date": values.get("start_date"),
        "end_date": values.get("end_date"),
        "ordering": values.get("ordering") or "newest",
    }


def _staff_message_return_to(value, default="/staff/messages/"):
    if not isinstance(value, str) or "\\" in value or any(ord(char) < 32 for char in value):
        return default
    try:
        parsed = urlsplit(value)
        if parsed.scheme or parsed.netloc or parsed.fragment or parsed.path != "/staff/messages/":
            return default
        pairs = parse_qsl(parsed.query, keep_blank_values=True, max_num_fields=20)
    except ValueError:
        return default

    allowed = {"tab", "status", "facility_user_name", "start_date", "end_date", "ordering"}
    values = {}
    for key, item in pairs:
        if key not in allowed or key in values:
            continue
        values[key] = item

    tab = values.get("tab")
    effective_tab = tab or "inbox"
    if effective_tab not in {"inbox", "sent", "drafts"}:
        return default
    safe_values = {"tab": tab} if tab else {}
    status = values.get("status", "")
    permitted_statuses = {
        "inbox": {"", "未対応", "対応中", "対応済み"},
        "sent": {"", "未確認", "確認済み"},
        "drafts": {""},
    }
    if status in permitted_statuses[effective_tab] and status:
        safe_values["status"] = status
    facility_user_name = values.get("facility_user_name", "").strip()
    if facility_user_name and len(facility_user_name) <= 200 and not any(ord(char) < 32 for char in facility_user_name):
        safe_values["facility_user_name"] = facility_user_name
    for key in ("start_date", "end_date"):
        raw_date = values.get(key, "")
        if raw_date:
            try:
                parsed_date = date.fromisoformat(raw_date)
            except ValueError:
                continue
            if parsed_date.isoformat() == raw_date:
                safe_values[key] = raw_date
    ordering = values.get("ordering", "")
    if ordering in {"newest", "oldest"}:
        safe_values["ordering"] = ordering
    query = urlencode(safe_values)
    return f"/staff/messages/?{query}" if query else "/staff/messages/"


@require_GET
def staff_message_list(request):
    _require_screen_permission(request, "MESSAGE_MANAGE", "view")
    search_form, filters = _staff_message_filter(request)
    if filters is None:
        tab, rows = request.GET.get("tab", "inbox"), []
        tab = tab if tab in {"inbox", "sent", "drafts"} else "inbox"
    else:
        tab = filters["tab"]
        try:
            _actor, query = list_staff_message_queue(request, **filters)
            rows = list(query)
            if tab == "drafts":
                group_ids = [str(row.pk) for row in rows]
                sent_group_ids = set(ContactMessage.objects.filter(
                    sender_id=request.user.pk, broadcast_group_id__in=group_ids,
                ).values_list("broadcast_group_id", flat=True)) if group_ids else set()
                for row in rows:
                    row.has_prior_success = str(row.pk) in sent_group_ids
                    row.recipient_count = row.recipients.count()
        except ContactMessageError:
            raise Http404
    return render(request, "core/staff_message_list.html", {
        "tab": tab, "rows": rows, "search_form": search_form,
        "return_to": request.get_full_path(),
        "can_create": _can(request, "MESSAGE_MANAGE", "create"),
        "can_edit": _can(request, "MESSAGE_MANAGE", "edit"),
        "can_delete": _can(request, "MESSAGE_MANAGE", "delete"),
    })


def _staff_recipient_rows(search="", visit_date=None):
    accounts = {
        account.facility_user_id: account
        for account in SystemUser.objects.filter(
            account_type__in=(SystemUser.AccountType.FAMILY, SystemUser.AccountType.PERSON),
            facility_user__isnull=False,
        ).select_related("facility_user", "permission_role")
    }
    facilities = FacilityUser.objects.order_by("name_kana", "pk")
    if search:
        facilities = facilities.filter(Q(full_name__icontains=search) | Q(name_kana__icontains=search))
    result = []
    for facility_user in facilities:
        visit = derive_daily_visit(facility_user, visit_date) if visit_date else None
        if visit and visit.status not in {"基本利用", "追加利用"}:
            continue
        account = accounts.get(facility_user.pk)
        reason = ""
        if account is None:
            reason = "家族・本人アカウント未登録"
        elif account.account_status != SystemUser.AccountStatus.ENABLED:
            reason = "アカウント停止中"
        elif account.credential_status != SystemUser.CredentialStatus.REGULAR:
            reason = "認証情報が通常状態ではありません"
        elif not family_login_state_valid(account, facility_user):
            reason = "利用期限またはアカウント条件を確認してください"
        result.append({
            "facility_user": facility_user,
            "account": account,
            "facility_status": derive_facility_user_status(facility_user),
            "sendable": not reason,
            "reason": reason,
            "visit_status": visit.status if visit else None,
        })
    return result


@require_http_methods(["GET", "POST"])
def staff_message_new(request):
    _require_screen_permission(request, "MESSAGE_MANAGE", "create")
    is_post = request.method == "POST"
    search = request.POST.get("search", "") if is_post else request.GET.get("search", "")
    visit_date_value = request.POST.get("visit_date", "") if is_post else request.GET.get("visit_date", "")
    form = StaffMessageRecipientForm(request.POST if is_post else None,
                                     initial={"search": search, "visit_date": visit_date_value})
    try:
        visit_date = date.fromisoformat(visit_date_value) if visit_date_value else None
    except ValueError:
        visit_date = None
    recipients = _staff_recipient_rows(search, visit_date)
    choices = [(str(row["facility_user"].pk), row["facility_user"].full_name)
               for row in recipients if row["sendable"]]
    form.fields["facility_user_ids"].choices = choices
    draft_id = request.GET.get("draft") or request.POST.get("draft_id")
    if draft_id:
        try:
            draft = get_message_draft(request, int(draft_id))
        except (ValueError, ContactMessageError):
            raise Http404
        links = list(draft.recipients.select_related("facility_user").order_by("facility_user__name_kana"))
        sent_rows = list(ContactMessage.objects.filter(
            sender_id=request.user.pk, broadcast_group_id=str(draft.pk),
        ).select_related("facility_user").order_by("facility_user__name_kana"))
        has_prior_success = bool(sent_rows)
        selected_ids = [link.facility_user_id for link in links]
        selected_rows = _staff_recipient_rows()
        selected_rows = [row for row in selected_rows
                         if row["facility_user"].pk in selected_ids]
        if is_post and request.POST.get("action") == "send":
            try:
                if request.POST.get("content", "") != (draft.content or ""):
                    raise ContactMessageError("下書きの本文が画面表示と一致しません。先に保存してください。")
                if not has_prior_success and len(links) == 1:
                    message = send_message_draft(request, draft.pk)
                    result = {"succeeded": [{"facility_user_id": message.facility_user_id,
                                             "facility_user_name": message.facility_user.full_name,
                                             "message_id": message.pk}], "failed": [],
                              "draft_consumed": True, "broadcast_group_id": None}
                else:
                    result = send_message_draft_batch(
                        request, draft.pk, submitted_content=request.POST.get("content", ""),
                    )
                if result["draft_consumed"]:
                    return render(request, "core/staff_message_new.html", {
                        "form": form, "recipients": recipients, "search": search,
                        "send_result": result, "send_complete": True,
                        "can_delete": _can(request, "MESSAGE_MANAGE", "delete"),
                    })
                fresh_draft = get_message_draft(request, draft.pk)
                fresh_links = list(fresh_draft.recipients.select_related("facility_user").order_by(
                    "facility_user__name_kana"))
                fresh_ids = [link.facility_user_id for link in fresh_links]
                selected_rows = [row for row in _staff_recipient_rows()
                                 if row["facility_user"].pk in fresh_ids]
                sent_rows = list(ContactMessage.objects.filter(
                    sender_id=request.user.pk, broadcast_group_id=str(draft.pk),
                ).select_related("facility_user").order_by("facility_user__name_kana"))
                has_prior_success = bool(sent_rows)
                return render(request, "core/staff_message_new.html", {
                    "form": form, "recipients": recipients, "search": search,
                    "draft": fresh_draft, "draft_recipients": selected_rows,
                    "sent_rows": sent_rows, "has_prior_success": has_prior_success,
                    "draft_recipient_ids": fresh_ids,
                    "send_result": result, "expected_last_updated_at": fresh_draft.last_updated_at.isoformat(),
                    "can_delete": _can(request, "MESSAGE_MANAGE", "delete"),
                })
            except ContactMessageError as exc:
                form.add_error(None, str(exc))
        return render(request, "core/staff_message_new.html", {
            "form": form, "recipients": recipients, "search": search,
            "draft": draft, "draft_recipients": selected_rows,
            "sent_rows": sent_rows, "has_prior_success": has_prior_success,
            "draft_recipient_ids": selected_ids,
            "recipients": _staff_recipient_rows(),
            "expected_last_updated_at": draft.last_updated_at.isoformat(),
            "can_delete": _can(request, "MESSAGE_MANAGE", "delete"),
        })
    if is_post and request.POST.get("action") == "create_draft" and form.is_valid():
        ids = [int(value) for value in form.cleaned_data["facility_user_ids"]]
        if form.cleaned_data.get("facility_user_id"):
            ids.append(form.cleaned_data["facility_user_id"])
        ids = list(dict.fromkeys(ids))
        available = {row["facility_user"].pk: row for row in recipients}
        if not ids:
            form.add_error(None, "宛先を1名以上選択してください。")
        elif any(value not in available for value in ids):
            form.add_error(None, "表示中の宛先を選択してください。")
        elif any(not available[value]["sendable"] for value in ids):
            form.add_error(None, "送信不可の宛先が含まれています。理由を確認してください。")
        elif len(ids) == 1:
            return redirect(f"/staff/messages/users/{ids[0]}/?compose=1")
        else:
            try:
                draft = create_message_draft(request, facility_user_ids=ids)
                return redirect(f"/staff/messages/new/?draft={draft.pk}")
            except ContactMessageError as exc:
                form.add_error(None, str(exc))
    return render(request, "core/staff_message_new.html", {
        "form": form, "recipients": recipients, "search": search,
        "visit_date": visit_date_value,
        "can_delete": _can(request, "MESSAGE_MANAGE", "delete"),
    })


@require_POST
def staff_message_draft_autosave(request):
    is_new = not request.POST.get("draft_id")
    operation = "create" if is_new else "edit"
    _require_screen_permission(request, "MESSAGE_MANAGE", operation)
    form = StaffMessageDraftForm(request.POST)
    if not form.is_valid():
        return JsonResponse({"ok": False, "error": "下書きの入力を確認してください。"}, status=400)
    values = form.cleaned_data
    try:
        if is_new:
            if not (values.get("content") or "").strip():
                return JsonResponse({"ok": False, "error": "本文を入力してください。"}, status=400)
            raw_ids = request.POST.getlist("facility_user_ids")
            try:
                recipient_ids = [int(value) for value in raw_ids]
            except ValueError:
                return JsonResponse({"ok": False, "error": "宛先を確認してください。"}, status=400)
            draft = create_message_draft(
                request,
                content=values["content"],
                facility_user_id=values.get("facility_user_id"),
                facility_user_ids=recipient_ids if recipient_ids else None,
                reply_to_message_id=values.get("reply_to_message_id"),
            )
        else:
            if not values.get("expected_last_updated_at"):
                return JsonResponse({
                    "ok": False, "conflict": True,
                    "error": "下書きの更新情報を確認できません。画面を再読み込みしてください。",
                }, status=409)
            raw_ids = request.POST.getlist("facility_user_ids")
            try:
                recipient_ids = [int(value) for value in raw_ids]
            except ValueError:
                return JsonResponse({"ok": False, "error": "宛先を確認してください。"}, status=400)
            draft = update_message_draft(
                request, values["draft_id"], content=values["content"],
                facility_user_ids=(recipient_ids if "recipient_selection_present" in request.POST
                                   else recipient_ids if recipient_ids else None),
                expected_last_updated_at=values["expected_last_updated_at"],
            )
    except ContactMessageError as exc:
        status = 409 if "別の画面" in str(exc) or "更新情報" in str(exc) else 400
        return JsonResponse({"ok": False, "conflict": status == 409, "error": str(exc)}, status=status)
    return JsonResponse({
        "ok": True, "draft_id": draft.pk,
        "last_updated_at": draft.last_updated_at.isoformat(),
        "status": "保存済み",
    })


@require_POST
def staff_message_draft_delete(request, draft_id):
    _require_screen_permission(request, "MESSAGE_MANAGE", "delete")
    try:
        draft = get_message_draft(request, draft_id)
        facility_user_ids = list(draft.recipients.values_list("facility_user_id", flat=True))
        delete_message_draft(request, draft_id)
    except ContactMessageError:
        raise Http404
    if len(facility_user_ids) == 1:
        return redirect(f"/staff/messages/users/{facility_user_ids[0]}/")
    return redirect("/staff/messages/?tab=drafts")


@require_POST
def staff_message_response_status(request, message_id):
    _require_screen_permission(request, "MESSAGE_MANAGE", "edit")
    response_status = request.POST.get("response_status", "")
    try:
        message = change_message_response_status(
            request, message_id, response_status=response_status,
        )
    except ContactMessageError as exc:
        raise Http404 from exc
    fallback = "/staff/messages/"
    return redirect(_staff_message_return_to(request.POST.get("return_to"), fallback))


@require_http_methods(["GET", "POST"])
def staff_message_user_detail(request, facility_user_id):
    _require_screen_permission(request, "MESSAGE_MANAGE", "view")
    return_to = _staff_message_return_to(
        request.GET.get("return_to") or request.POST.get("return_to")
    )
    sender_filter = request.GET.get("sender", "").strip()
    requested_status = request.GET.get("response_status", "").strip()
    status_error = requested_status not in {"", "未対応", "対応中", "対応済み"}
    response_status_filter = "" if status_error else requested_status
    start_raw, end_raw = request.GET.get("from", ""), request.GET.get("to", "")
    try:
        start_date = date.fromisoformat(start_raw) if start_raw else None
        end_date = date.fromisoformat(end_raw) if end_raw else None
        if (start_date and start_date.isoformat() != start_raw) or (end_date and end_date.isoformat() != end_raw):
            raise ValueError
        if start_date and end_date and start_date > end_date:
            raise ValueError
    except ValueError:
        start_date = end_date = None
        date_error = True
    else:
        date_error = False
    ordering = request.GET.get("ordering", "newest")
    if ordering not in {"newest", "oldest"}:
        ordering = "newest"
    history_values = {}
    if sender_filter:
        history_values["sender"] = sender_filter
    if response_status_filter:
        history_values["response_status"] = response_status_filter
    if start_date:
        history_values["from"] = start_date.isoformat()
    if end_date:
        history_values["to"] = end_date.isoformat()
    history_values["ordering"] = ordering
    if return_to != "/staff/messages/":
        history_values["return_to"] = return_to
    history_url = reverse("staff-message-user-detail", args=(facility_user_id,))
    if selected_for_history := request.GET.get("message"):
        try:
            selected_for_history = int(selected_for_history)
        except (TypeError, ValueError):
            selected_for_history = None
        if selected_for_history and ContactMessage.objects.filter(
            pk=selected_for_history, facility_user_id=facility_user_id,
        ).exists():
            history_values["message"] = selected_for_history
    history_url += "?" + urlencode(history_values) if history_values else ""
    compose_values = dict(history_values)
    compose_values["compose"] = "1"
    compose_url = f"{reverse('staff-message-user-detail', args=(facility_user_id,))}?{urlencode(compose_values)}"
    try:
        _actor, facility_user, query = list_staff_facility_messages(
            request, facility_user_id, sender=sender_filter or None,
            start_date=start_date, end_date=end_date, ordering=ordering,
            response_status=response_status_filter or None,
        )
        message_rows = [] if date_error or status_error else list(query)
    except ContactMessageError as exc:
        raise Http404 from exc

    selected_id = request.GET.get("message") or request.POST.get("message_id")
    selected_message = None
    if selected_id:
        try:
            selected_id = int(selected_id)
        except (TypeError, ValueError) as exc:
            raise Http404 from exc
        selected_message = query.select_related(
            "sender", "notebook", "reply_to_message"
        ).filter(pk=selected_id).first()
        if selected_message is None:
            raise Http404

    draft_id = request.GET.get("draft") or request.POST.get("draft_id")
    reply_to_id = request.GET.get("reply_to") or request.POST.get("reply_to_message_id")
    compose = request.GET.get("compose") == "1"
    draft = None
    reply_source = None
    if draft_id:
        try:
            draft = get_message_draft(request, int(draft_id))
            recipient_links = list(draft.recipients.all())
        except (ValueError, ContactMessageError) as exc:
            raise Http404 from exc
        if len(recipient_links) != 1 or recipient_links[0].facility_user_id != facility_user.pk:
            raise Http404
        if draft.reply_to_message_id:
            reply_source = ContactMessage.objects.filter(
                pk=draft.reply_to_message_id, facility_user_id=facility_user.pk,
                sender__account_type__in=(SystemUser.AccountType.FAMILY, SystemUser.AccountType.PERSON),
            ).first()
            if reply_source is None:
                raise Http404
    elif reply_to_id:
        try:
            reply_to_id = int(reply_to_id)
        except (TypeError, ValueError) as exc:
            raise Http404 from exc
        reply_source = ContactMessage.objects.filter(
            pk=reply_to_id, facility_user_id=facility_user.pk,
            sender__account_type__in=(SystemUser.AccountType.FAMILY, SystemUser.AccountType.PERSON),
            response_status__isnull=False,
        ).select_related("sender").first()
        if reply_source is None:
            raise Http404
    composer_visible = bool(draft or reply_source or compose)
    can_create = _can(request, "MESSAGE_MANAGE", "create")
    operation_error = ""
    review = False
    expected_response_status = ""
    bound_form = None

    if request.method == "POST":
        action = request.POST.get("action")
        _require_screen_permission(request, "MESSAGE_MANAGE", "create")
        bound_form = StaffMessageDraftForm(request.POST)
        if not bound_form.is_valid():
            operation_error = "入力内容を確認してください。"
        elif action == "review":
            if not bound_form.cleaned_data.get("draft_id"):
                operation_error = "下書きの保存を完了してから内容を確認してください。"
            else:
                try:
                    saved = get_message_draft(request, bound_form.cleaned_data["draft_id"])
                except ContactMessageError:
                    raise Http404
                links = list(saved.recipients.all())
                if len(links) != 1 or links[0].facility_user_id != facility_user.pk:
                    raise Http404
                if bound_form.cleaned_data["content"] != (saved.content or ""):
                    operation_error = "下書きの保存を完了してから内容を確認してください。"
                else:
                    draft = saved
                    if draft.reply_to_message_id:
                        reply_source = ContactMessage.objects.filter(
                            pk=draft.reply_to_message_id, facility_user_id=facility_user.pk,
                            sender__account_type__in=(SystemUser.AccountType.FAMILY,
                                                      SystemUser.AccountType.PERSON),
                        ).first()
                        if reply_source is None or reply_source.response_status is None:
                            raise Http404
                        expected_response_status = reply_source.response_status
                    review = True
                    composer_visible = True
        elif action == "final_send":
            values = bound_form.cleaned_data
            if not values.get("draft_id") or "content" not in request.POST:
                operation_error = "下書きを保存してから送信してください。"
            else:
                try:
                    with transaction.atomic():
                        SystemUser.objects.select_for_update(of=("self",)).get(pk=request.user.pk)
                        locked_draft = ContactMessageDraft.objects.select_for_update(of=("self",)).get(
                            pk=values["draft_id"], author_id=request.user.pk,
                        )
                        links = list(ContactMessageDraftRecipient.objects.select_for_update().filter(
                            draft=locked_draft,
                        ))
                        if len(links) != 1 or links[0].facility_user_id != facility_user.pk:
                            raise ContactMessageDraft.DoesNotExist
                        if locked_draft.content != values["content"]:
                            operation_error = "別の画面で下書きが更新されています。保存状態を確認してください。"
                        elif locked_draft.reply_to_message_id:
                            reply = send_staff_reply_draft(
                                request, locked_draft.pk,
                                response_status=values.get("response_status"),
                                expected_response_status=values.get("expected_response_status"),
                            )
                        else:
                            reply = send_message_draft(request, locked_draft.pk)
                except (ContactMessageError, ContactMessageDraft.DoesNotExist) as exc:
                    operation_error = str(exc) if isinstance(exc, ContactMessageError) else "下書きを確認できません。"
                else:
                    if not operation_error:
                        return redirect(return_to)
                composer_visible = True
                review = action == "final_send" and "expected_response_status" in request.POST
                draft = ContactMessageDraft.objects.filter(
                    pk=values.get("draft_id"), author_id=request.user.pk,
                ).first()
                if draft and draft.reply_to_message_id:
                    reply_source = ContactMessage.objects.filter(pk=draft.reply_to_message_id).first()
                    expected_response_status = values.get("expected_response_status", "")
        else:
            operation_error = "操作を確認できません。"
        if operation_error and bound_form.cleaned_data.get("draft_id"):
            draft = ContactMessageDraft.objects.filter(
                pk=bound_form.cleaned_data["draft_id"], author_id=request.user.pk,
            ).first()
            composer_visible = True
            if draft and draft.reply_to_message_id:
                reply_source = ContactMessage.objects.filter(pk=draft.reply_to_message_id).first()
                expected_response_status = bound_form.cleaned_data.get("expected_response_status", "")

    if not composer_visible and not selected_message and not message_rows:
        pass
    return render(request, "core/staff_message_detail.html", {
        "facility_user": facility_user,
        "messages_list": message_rows,
        "selected_message": selected_message,
        "draft": draft,
        "reply_source": reply_source,
        "composer_visible": composer_visible and can_create,
        "can_create": can_create,
        "can_edit": _can(request, "MESSAGE_MANAGE", "edit"),
        "can_delete": _can(request, "MESSAGE_MANAGE", "delete"),
        "can_view_notebooks": _can(request, "NOTEBOOK_MANAGE", "view"),
        "date_error": date_error,
        "status_error": status_error,
        "sender_filter": sender_filter,
        "response_status_filter": response_status_filter,
        "start_date": start_raw,
        "end_date": end_raw,
        "ordering": ordering,
        "return_to": return_to,
        "history_url": history_url,
        "compose_url": compose_url,
        "operation_error": operation_error,
        "review": review,
        "expected_response_status": expected_response_status,
        "form": bound_form or StaffMessageDraftForm(initial={
            "content": draft.content if draft else "",
            "facility_user_id": facility_user.pk,
            "draft_id": draft.pk if draft else "",
            "reply_to_message_id": (draft.reply_to_message_id if draft else
                                     (reply_source.pk if reply_source else "")),
        }),
    })


def _notebook_pending(request, facility_user_id, target_date):
    from core.services.notebooks import _unresolved_reviews
    return _unresolved_reviews(request, facility_user_id, target_date)


def _notebook_pending_payload(request, facility_user_id, target_date):
    payload = []
    for kind, record_id, url_name, object_id, _record_date in _notebook_pending(
        request, facility_user_id, target_date,
    ):
        if url_name == "bath-record-detail":
            url = reverse(url_name, args=(object_id,))
        elif url_name in {"health-measurements", "water-record-list"}:
            url = f"{reverse(url_name, args=(object_id,))}?date={target_date.isoformat()}"
        elif url_name in {"meal-record-list", "insight-record-list", "activity-observation-list"}:
            url = f"{reverse(url_name)}?facility_user_id={object_id}&date={target_date.isoformat()}"
        else:
            continue
        payload.append({"kind": kind, "id": record_id, "url": url})
    return payload


@require_http_methods(["GET"])
def notebook_list(request):
    _require_screen_permission(request, "NOTEBOOK_MANAGE", "view")
    today = timezone.localdate()
    if request.GET.get("history_search") == "1":
        selected_id = request.GET.get("facility_user_id", "").strip()
        try:
            start_raw = request.GET.get("start_date", "").strip()
            end_raw = request.GET.get("end_date", "").strip()
            start_date = date.fromisoformat(start_raw) if start_raw else None
            end_date = date.fromisoformat(end_raw) if end_raw else None
            page = int(request.GET.get("page", "0"))
            if page < 0:
                raise ValueError
        except (TypeError, ValueError):
            raise PermissionDenied("検索日付または追加表示条件を確認してください。")
        selected_user = None
        notebooks, has_more, error = [], False, None
        if selected_id:
            if not selected_id.isdecimal():
                raise PermissionDenied("施設利用者を確認できません。")
            selected_user = get_object_or_404(FacilityUser, pk=int(selected_id))
            try:
                rows = search_notebook_history(facility_user_id=selected_user.pk,
                                               start_date=start_date, end_date=end_date)
                notebooks = list(rows[page * 10:(page + 1) * 10 + 1])
                has_more = len(notebooks) > 10
                notebooks = notebooks[:10]
            except NotebookOperationError as exc:
                error = str(exc)
        return render(request, "core/notebook_history_search.html", {
            "today": today, "facility_users": FacilityUser.objects.all().order_by("name_kana", "full_name", "pk"),
            "selected_user": selected_user, "notebooks": notebooks, "has_more": has_more,
            "page": page, "start_date": request.GET.get("start_date", ""),
            "end_date": request.GET.get("end_date", ""), "error": error,
        })
    state_order = {"未作成": 0, **{s: i for i, s in enumerate(Notebook.Status.values, 1)}}
    rows = []
    from core.services.visit_schedule import derive_daily_visit
    for user in FacilityUser.objects.all().order_by("name_kana", "full_name", "pk"):
        if derive_facility_user_status(user, today) != "利用中":
            continue
        daily = derive_daily_visit(user, today)
        if daily.status not in {"基本利用", "追加利用"}:
            continue
        notebook = Notebook.objects.filter(facility_user=user, target_date=today).select_related("confirmer").first()
        state = notebook.notebook_status if notebook else "未作成"
        pending_targets = _notebook_pending(request, user.pk, today)
        pending = len(pending_targets)
        last_updated = notebook.updated_at if notebook else None
        for kind, record_id, *_ in pending_targets:
            model = {"健康記録": HealthRecord, "入浴記録": BathRecord,
                     "食事記録": MealRecord, "水分記録": WaterRecord,
                     "気づき・その他記録": OtherRecord}.get(kind)
            if model is None:
                continue
            timestamp_field = "created_at" if kind in {"水分記録", "気づき・その他記録"} else "updated_at"
            timestamp = model.objects.filter(pk=record_id).values_list(timestamp_field, flat=True).first()
            if timestamp is not None and (last_updated is None or timestamp > last_updated):
                last_updated = timestamp
        rows.append({"facility_user": user, "notebook": notebook, "state": state,
                     "pending": pending, "last_updated": last_updated})
    rows.sort(key=lambda row: (state_order.get(row["state"], 9), row["pending"] == 0,
                               row["facility_user"].name_kana, row["facility_user"].pk))
    counts = {state: sum(row["state"] == state for row in rows)
              for state in ("未作成", *Notebook.Status.values)}
    from core.services.notebook_automation import schedule_display
    try:
        with transaction.atomic():
            schedule_today = schedule_display(today=today).get("today") or {}
    except DatabaseError:
        schedule_today = {}
    return render(request, "core/notebook_list.html", {
        "rows": rows, "counts": counts, "today": today, "schedule_today": schedule_today,
    })


@require_http_methods(["GET", "POST"])
def notebook_detail(request, facility_user_id):
    history_mode = request.GET.get("history") == "1"
    can_notebook_view = _can(request, "NOTEBOOK_MANAGE", "view")
    can_photo_publish = _can(request, "PHOTO_PUBLISH", "publish")
    photo_publish_only = not can_notebook_view
    if history_mode and (not can_notebook_view or request.method != "GET"):
        raise PermissionDenied("過去参照は閲覧権限のある職員の読み取り専用です。")
    if not can_notebook_view and (history_mode or not can_photo_publish):
        raise PermissionDenied("この画面を表示する権限がありません。")
    raw_date = request.POST.get("target_date") if request.method == "POST" else request.GET.get("date")
    try:
        target_date = date.fromisoformat(raw_date) if raw_date else timezone.localdate()
    except (TypeError, ValueError):
        raise PermissionDenied("対象日を確認できません。")
    user = get_object_or_404(FacilityUser, pk=facility_user_id)
    if not history_mode and derive_facility_user_status(user, target_date) != "利用中":
        raise PermissionDenied("対象日はNo.4の利用可能期間外です。")
    if history_mode and raw_date and not Notebook.objects.filter(facility_user=user, target_date=target_date).exists():
        raise Http404("指定日の連絡帳がありません。")
    if history_mode and not raw_date:
        try:
            start_raw = request.GET.get("start_date", "").strip()
            end_raw = request.GET.get("end_date", "").strip()
            start_date = date.fromisoformat(start_raw) if start_raw else None
            end_date = date.fromisoformat(end_raw) if end_raw else None
            page = int(request.GET.get("page", "0"))
            if page < 0:
                raise ValueError
        except (TypeError, ValueError):
            raise PermissionDenied("検索日付または追加表示条件を確認してください。")
        history_error = None
        try:
            rows = search_notebook_history(facility_user_id=user.pk,
                                           start_date=start_date, end_date=end_date)
            history_items = list(rows[page * 10:(page + 1) * 10 + 1])
            history_has_more = len(history_items) > 10
            history_items = history_items[:10]
        except NotebookOperationError as exc:
            history_error, history_items, history_has_more = str(exc), [], False
        return render(request, "core/notebook_history_detail.html", {
            "facility_user": user, "history_items": history_items,
            "history_has_more": history_has_more, "page": page,
            "start_date": request.GET.get("start_date", ""),
            "end_date": request.GET.get("end_date", ""), "history_error": history_error,
            "return_url": reverse("notebook-detail", args=(user.pk,)),
        })
    review_from = "list" if request.GET.get("review_from") == "list" else "detail"
    if request.method == "GET" and request.GET.get("partial") == "pending":
        pending_payload = _notebook_pending_payload(request, user.pk, target_date)
        return_url = reverse("notebook-list") if review_from == "list" else (
            f"{reverse('notebook-detail', args=(user.pk,))}?date={target_date.isoformat()}"
        )
        return JsonResponse({
            "pending": pending_payload,
            "pending_count": len(pending_payload),
            "return_url": return_url,
        })
    notebook = Notebook.objects.filter(facility_user=user, target_date=target_date).first()
    if photo_publish_only and notebook is None:
        raise PermissionDenied("連絡帳がない対象の写真公開画面は利用できません。")
    form = NotebookBodyForm(initial={"body": notebook.body if notebook else ""})
    error = None
    correction_root_permissions = {
        "health_notes": (("HEALTH_RECORD", "edit"), ("HEALTH_RECORD", "confirm"), ("HEALTH_RECORD", "publish")),
        "bath": (("BATH_RECORD", "edit"), ("BATH_RECORD", "confirm"), ("BATH_RECORD", "publish")),
        "meals": (("MEAL_RECORD", "edit"), ("MEAL_RECORD", "confirm"), ("MEAL_RECORD", "publish")),
        "water": (("WATER_RECORD", "edit"), ("WATER_RECORD", "confirm"), ("WATER_RECORD", "publish")),
        "observations": (("ACTIVITY_OBSERVATION", "edit"), ("ACTIVITY_OBSERVATION", "publish")),
        "insights": (("OTHER_RECORD", "edit"), ("OTHER_RECORD", "confirm"), ("OTHER_RECORD", "publish")),
    }
    allowed_correction_roots = {root for root, checks in correction_root_permissions.items()
                                if all(_can(request, code, operation) for code, operation in checks)}
    can_correct_body = _can(request, "NOTEBOOK_MANAGE", "edit") and _can(
        request, "NOTEBOOK_MANAGE", "publish")
    can_correct_vitals = _can(request, "NOTEBOOK_MANAGE", "confirm") and _can(
        request, "NOTEBOOK_MANAGE", "publish")
    can_correct_any = can_correct_body or can_correct_vitals or bool(allowed_correction_roots)
    correction_fields = set()
    if can_correct_body:
        correction_fields.add("body")
    if can_correct_vitals:
        correction_fields.update({"confirmed_temperature", "confirmed_systolic_blood_pressure",
                                  "confirmed_diastolic_blood_pressure", "confirmed_pulse",
                                  "confirmed_oxygen_saturation"})
    correction_form = PublishedNotebookCorrectionForm(
        targets=correction_targets(notebook, allowed_correction_roots)
        if notebook and notebook.notebook_status == Notebook.Status.PUBLISHED else ()
    )
    for field_name in tuple(correction_form.fields):
        if field_name in {"body", "confirmed_temperature", "confirmed_systolic_blood_pressure",
                          "confirmed_diastolic_blood_pressure", "confirmed_pulse",
                          "confirmed_oxygen_saturation"} and field_name not in correction_fields:
            correction_form.fields.pop(field_name)
    correction_preview = None
    if request.method == "POST":
        action = request.POST.get("action")
        if action == "photo_publication":
            if not can_photo_publish:
                raise PermissionDenied("連絡帳写真の公開権限がありません。")
            try:
                set_notebook_photo_publication(
                    request,
                    relation_id=int(request.POST.get("relation_id", "")),
                    facility_user_id=user.pk,
                    target_date=target_date,
                    publish_status=request.POST.get("publish_status", ""),
                    expected_status=request.POST.get("expected_status", ""),
                )
                return redirect(f"{request.path}?date={target_date.isoformat()}")
            except (PhotoOperationError, TypeError, ValueError) as exc:
                error = str(exc) or "写真の公開状態を確認できません。"
        elif action in {"correction_preview", "correction_confirm", "photo_correction_release",
                        "photo_correction_replace"}:
            if photo_publish_only and action not in {"photo_correction_release", "photo_correction_replace"}:
                raise PermissionDenied("公開済み連絡帳の訂正には連絡帳閲覧権限が必要です。")
            if not notebook or notebook.notebook_status != Notebook.Status.PUBLISHED:
                raise PermissionDenied("公開済み連絡帳だけを訂正できます。")
            if action == "photo_correction_release":
                try:
                    release_published_photo(
                        request, notebook_id=notebook.pk,
                        relation_id=int(request.POST.get("relation_id", "")),
                        reason=request.POST.get("reason", ""),
                        confirm_correction=request.POST.get("confirm_correction"),
                    )
                    return redirect(f"{request.path}?date={target_date.isoformat()}&corrected=1")
                except (NotebookCorrectionError, TypeError, ValueError) as exc:
                    error = str(exc)
            elif action == "photo_correction_replace":
                try:
                    replace_published_photo(
                        request, notebook_id=notebook.pk,
                        relation_id=int(request.POST.get("relation_id", "")),
                        uploaded=request.FILES.get("replacement_photo"),
                        reason=request.POST.get("reason", ""),
                        confirm_correction=request.POST.get("confirm_correction"),
                    )
                    return redirect(f"{request.path}?date={target_date.isoformat()}&corrected=1")
                except (NotebookCorrectionError, PhotoOperationError, TypeError, ValueError) as exc:
                    error = str(exc)
            elif action == "correction_preview":
                correction_form = PublishedNotebookCorrectionForm(
                    request.POST, targets=correction_targets(notebook, allowed_correction_roots))
                for field_name in tuple(correction_form.fields):
                    if field_name in {"body", "confirmed_temperature", "confirmed_systolic_blood_pressure",
                                      "confirmed_diastolic_blood_pressure", "confirmed_pulse",
                                      "confirmed_oxygen_saturation"} and field_name not in correction_fields:
                        correction_form.fields.pop(field_name)
                if correction_form.is_valid():
                    cleaned = correction_form.cleaned_data
                    fields = {key: str(cleaned[key]) for key in (
                        "body", "confirmed_temperature", "confirmed_systolic_blood_pressure",
                        "confirmed_diastolic_blood_pressure", "confirmed_pulse",
                        "confirmed_oxygen_saturation")
                        if key in cleaned and cleaned[key] not in (None, "")}
                    display_path = cleaned.get("display_path") or None
                    if fields or display_path:
                        from core.services.notebooks import _notebook_snapshot
                        state = {"notebook_id": notebook.pk, "updated_at": notebook.updated_at.isoformat(),
                                 "before": _notebook_snapshot(notebook), "fields": fields,
                                 "display_path": display_path,
                                 "display_value": cleaned.get("display_value", ""),
                                 "reason": cleaned["reason"],
                                 "correction_id": correction_status(notebook)["latest_id"]}
                        request.session[f"notebook-correction:{notebook.pk}"] = state
                        correction_preview = {"before": state["before"], "after": dict(state["before"]),
                                              "reason": state["reason"], "display_before": None,
                                              "display_after": None, "display_path": display_path, "items": []}
                        for key, value in fields.items():
                            correction_preview["items"].append({"name": key, "before": state["before"].get(key),
                                                                 "after": value})
                            correction_preview["after"][key] = value
                        if display_path:
                            payload = get_corrected_display(notebook)
                            from copy import deepcopy
                            after_payload = deepcopy(payload)
                            parts = display_path.split(".")
                            parent = after_payload
                            for part in parts[:-1]:
                                parent = parent[int(part)] if isinstance(parent, list) else parent[part]
                            correction_preview["display_before"] = parent[parts[-1]]
                            correction_preview["display_after"] = cleaned["display_value"]
                    else:
                        error = "訂正する本文・バイタル・掲載情報を指定してください。"
            else:
                state = request.session.get(f"notebook-correction:{notebook.pk}")
                if not state or not request.POST.get("confirm_correction"):
                    error = "訂正内容を再確認してから確定してください。"
                else:
                    try:
                        corrected = correct_published_notebook(
                            request, notebook_id=notebook.pk, reason=state["reason"],
                            expected_updated_at=state["updated_at"], expected_value=state["before"],
                            expected_correction_id=state["correction_id"],
                            field_values=state["fields"], display_path=state["display_path"],
                            display_value=state["display_value"],
                        )
                        request.session.pop(f"notebook-correction:{notebook.pk}", None)
                        return redirect(f"{request.path}?date={target_date.isoformat()}&corrected=1")
                    except NotebookCorrectionError as exc:
                        error = str(exc)
        elif photo_publish_only:
            raise PermissionDenied("連絡帳写真以外の操作権限がありません。")
        elif action in {"create", "save", "save_confirm"}:
            form = NotebookBodyForm(request.POST)
            permitted = _can(request, "NOTEBOOK_MANAGE", "create" if action == "create" else "edit")
            if not permitted:
                raise PermissionDenied("連絡帳の操作権限がありません。")
            if form.is_valid():
                try:
                    if action == "create":
                        create_notebook(request, facility_user_id=user.pk, target_date=target_date,
                                        body=form.cleaned_data["body"])
                        return redirect(f"{request.path}?date={target_date.isoformat()}")
                    if notebook is None:
                        raise NotebookOperationError("連絡帳はすでにありません。再読み込みしてください。")
                    if action == "save_confirm":
                        save_and_confirm_notebook(
                            request, notebook_id=notebook.pk, body=form.cleaned_data["body"],
                            expected_updated_at=request.POST.get("updated_at", ""),
                        )
                        return redirect("notebook-list")
                    edit_notebook(request, notebook_id=notebook.pk, body=form.cleaned_data["body"],
                                  expected_updated_at=request.POST.get("updated_at", ""))
                    return redirect("notebook-list")
                except NotebookOperationError as exc:
                    error = str(exc)
        elif action == "begin_edit" and notebook:
            try:
                start_notebook_edit(request, notebook_id=notebook.pk,
                                    expected_updated_at=request.POST.get("updated_at", ""))
                return redirect(f"{request.path}?date={target_date.isoformat()}")
            except NotebookOperationError as exc:
                error = str(exc)
        elif action == "publish" and notebook:
            if not _can(request, "NOTEBOOK_MANAGE", "publish"):
                raise PermissionDenied("連絡帳の公開権限がありません。")
            try:
                publish_notebook(
                    request, notebook_id=notebook.pk,
                    expected_updated_at=request.POST.get("updated_at", ""),
                )
                return redirect("notebook-list")
            except NotebookOperationError as exc:
                error = str(exc)
        elif action in {"confirm", "reconfirm"} and notebook:
            try:
                operation = confirm_notebook if action == "confirm" else reconfirm_notebook_vitals
                operation(request, notebook_id=notebook.pk,
                          expected_updated_at=request.POST.get("updated_at", ""))
                return redirect("notebook-list" if action == "confirm" else f"{request.path}?date={target_date.isoformat()}")
            except NotebookOperationError as exc:
                error = str(exc)
        else:
            raise PermissionDenied("操作または対象を確認できません。")
        notebook = Notebook.objects.filter(facility_user=user, target_date=target_date).first()

    permissions = {"health": _can(request, "HEALTH_RECORD", "view"),
                   "bath": _can(request, "BATH_RECORD", "view"),
                   "meal": _can(request, "MEAL_RECORD", "view"),
                   "water": _can(request, "WATER_RECORD", "view"),
                   "activity": _can(request, "ACTIVITY_RECORD", "view"),
                   "observation": _can(request, "ACTIVITY_OBSERVATION", "view"),
                   "photo": _can(request, "PHOTO_MANAGE", "view"),
                   "photo_publish": can_photo_publish}
    health = HealthRecord.objects.filter(facility_user=user, target_date=target_date).first() if permissions["health"] else None
    baths = list(BathPlan.objects.filter(facility_user=user, target_date=target_date)
                 .select_related("bath_slot", "bath_record").order_by("bath_slot__slot_number", "pk")
                 if permissions["bath"] else [])
    menus = list(MealMenu.objects.filter(target_date=target_date).order_by("meal_type", "pk")
                 if permissions["meal"] else [])
    meal_records = {row.meal_menu_id: row for row in MealRecord.objects.filter(
        facility_user=user, meal_menu__target_date=target_date
    ).select_related("meal_menu")} if permissions["meal"] else {}
    meals = [{"menu": menu, "record": meal_records.get(menu.pk)} for menu in menus]
    water = list(WaterRecord.objects.filter(facility_user=user, created_at__date=target_date)
                 if permissions["water"] else [])
    water_total_ml = sum((row.cup_count or 0) * (row.cup_ml or 0) for row in water)
    activities = list(ActivityRecord.objects.filter(facility_user=user).filter(
        Q(activity_plan__target_date=target_date) |
        Q(activity_plan__isnull=True, created_at__date=target_date)
    ).select_related("activity_plan", "activity_master") if permissions["activity"] else [])
    observations = list(ActivityObservationRecord.objects.filter(
        activity_record__facility_user=user, activity_record__activity_plan__target_date=target_date)
        if permissions["observation"] else [])
    insight_categories = allowed_insight_categories(request, "view")
    insights = list(OtherRecord.objects.filter(facility_user=user, created_at__date=target_date,
                     record_category__in=insight_categories) if insight_categories else [])
    photos = []
    if notebook is not None and can_photo_publish:
        for relation in NotebookPhotoRelation.objects.filter(notebook=notebook).select_related("photo").order_by("pk"):
            photo = relation.photo
            tagged = PhotoFacilityUserRelation.objects.filter(
                photo_id=photo.pk, facility_user_id=user.pk
            ).exists()
            if (tagged and timezone.localdate(photo.captured_at or photo.created_at) == target_date
                    and (photo_publish_only or not permissions["photo"])):
                photos.append({"photo": photo, "relation": relation})
    if permissions["photo"]:
        for tag in PhotoFacilityUserRelation.objects.filter(facility_user=user).select_related("photo"):
            photo = tag.photo
            if timezone.localdate(photo.captured_at or photo.created_at) == target_date:
                relation = NotebookPhotoRelation.objects.filter(notebook=notebook, photo=photo).first() if notebook else None
                if not any(item["photo"].pk == photo.pk for item in photos):
                    photos.append({"photo": photo, "relation": relation})
    pending = [] if photo_publish_only else _notebook_pending(request, user.pk, target_date)
    if review_from == "list" and not pending:
        return redirect("notebook-list")
    pending_refresh_url = f"{request.path}?date={target_date.isoformat()}&review_from={review_from}"
    latest = current_vitals(user.pk, target_date)
    vital_difference = bool(notebook and notebook.notebook_status == Notebook.Status.CONFIRMED
                            and any(getattr(notebook, k) != v for k, v in latest.items()))
    public_health = None
    if notebook and notebook.notebook_status in {
        Notebook.Status.CONFIRMED, Notebook.Status.PUBLISHED,
    }:
        public_health = {
            "temperature": notebook.confirmed_temperature,
            "systolic": notebook.confirmed_systolic_blood_pressure,
            "diastolic": notebook.confirmed_diastolic_blood_pressure,
            "pulse": notebook.confirmed_pulse,
            "oxygen_saturation": notebook.confirmed_oxygen_saturation,
            "notes": [],
        }
        if (permissions["health"] and health
                and health.special_note_publish_status == "公開" and health.special_note.strip()):
            public_health["notes"].append(("特記事項", health.special_note))
        if (permissions["health"] and health
                and health.confirmation_comment_publish_status == "公開"
                and health.confirmation_comment.strip()):
            public_health["notes"].append(("確認コメント", health.confirmation_comment))
    public_baths = []
    if permissions["bath"]:
        for plan in baths:
            try:
                record = plan.bath_record
            except BathRecord.DoesNotExist:
                record = None
            if not record:
                continue
            public_baths.append({
                "status": record.implementation_status,
                "skin": record.skin_status,
                "notes": [("特記事項", record.special_note)]
                         if record.special_note_publish_status == "公開" and record.special_note.strip() else [],
                "comments": [("確認コメント", record.confirmation_comment)]
                            if record.confirmation_comment_publish_status == "公開"
                            and record.confirmation_comment.strip() else [],
            })
    public_meals = []
    if permissions["meal"]:
        for item in meals:
            record = item["record"]
            if record:
                public_meals.append({
                    "menu": item["menu"].meal_type,
                    "menu_content": item["menu"].menu_content,
                    "main": record.main_portion,
                    "side": record.side_portion,
                    "notes": [("特記事項", record.special_note)]
                             if record.note_publish_status == "公開" and record.special_note.strip() else [],
                    "comments": [("確認コメント", record.confirmation_comment)]
                                if record.comment_publish_status == "公開" and record.confirmation_comment.strip() else [],
                })
    public_water = {
        "total_ml": water_total_ml,
        "notes": [(row.special_note, row.drink_type) for row in water
                  if row.note_publish_status == "公開" and row.special_note.strip()],
    } if permissions["water"] else None
    public_observations = [row for row in observations if row.publish_status == "公開"]
    public_insights = [row for row in insights if row.publish_status == "公開"]
    public_photos = [item for item in photos if item["relation"]
                     and item["relation"].publish_status == NotebookPhotoRelation.PublishStatus.PUBLISHED]
    public_display_error = None
    corrected_display = None
    if notebook and notebook.notebook_status == Notebook.Status.PUBLISHED:
        try:
            corrected_display = get_corrected_display(notebook)
            saved_display = corrected_display
        except (NotebookOperationError, NotebookCorrectionError, KeyError, TypeError, AttributeError, IndexError) as exc:
            saved_display = None
            corrected_display = None
            public_display_error = str(exc)
        if saved_display is not None:
            public_health = {
                "temperature": notebook.confirmed_temperature,
                "systolic": notebook.confirmed_systolic_blood_pressure,
                "diastolic": notebook.confirmed_diastolic_blood_pressure,
                "pulse": notebook.confirmed_pulse,
                "oxygen_saturation": notebook.confirmed_oxygen_saturation,
                "notes": [(item["label"], item["text"]) for item in saved_display["health_notes"]],
            }
            public_baths = [
                {"state": item["state"], "status": item.get("implementation_status", ""),
                 "skin": item.get("skin_status", ""),
                 "reason": item.get("not_performed_reason", ""),
                 "notes": [(note["label"], note["text"]) for note in item.get("notes", [])],
                 "comments": []}
                for item in saved_display["bath"]["items"]
            ]
            public_meals = [
                {"state": item["state"], "menu": item.get("meal_type", ""),
                 "menu_content": item.get("menu_content", ""),
                 "main": item.get("main_portion", ""), "side": item.get("side_portion", ""),
                 "notes": [(note["label"], note["text"]) for note in item.get("notes", [])],
                 "comments": []}
                for item in saved_display["meals"]["items"]
            ]
            public_water = {
                "state": saved_display["water"]["state"],
                "total_ml": saved_display["water"]["estimated_ml"],
                "notes": [(item["text"], item.get("drink_type", ""))
                          for item in saved_display["water"]["notes"]],
            }
            public_observations = [
                {**item, "record_category": item["category"]}
                for item in saved_display["observations"]
            ]
            public_insights = [
                {**item, "record_category": item["category"]}
                for item in saved_display["insights"]
            ]
            published_relation_ids = {item["relation_id"] for item in saved_display["photos"]}
            public_photos = [item for item in photos if item["relation"]
                             and item["relation"].pk in published_relation_ids
                             and item["relation"].publish_status == NotebookPhotoRelation.PublishStatus.PUBLISHED]
            if ((can_photo_publish or permissions["photo"])
                    and {item["relation"].pk for item in public_photos} != published_relation_ids):
                public_display_error = "公開時点の写真参照を確認できません。写真を除外して代用表示しません。"
            if not permissions["health"]:
                public_health = None
            if not permissions["bath"]:
                public_baths = []
            if not permissions["meal"]:
                public_meals = []
            if not permissions["water"]:
                public_water = None
            if not permissions["observation"]:
                public_observations = []
            if not insight_categories:
                public_insights = []
            if not permissions["photo"] and not can_photo_publish:
                public_photos = []
    context = {
        "facility_user": user, "target_date": target_date, "notebook": notebook, "form": form,
        "error": error, "permissions": permissions, "health": health, "baths": baths,
        "meals": meals, "water": water, "water_total_ml": water_total_ml,
        "activities": activities, "observations": observations,
        "insights": insights, "photos": photos, "pending": pending, "vital_difference": vital_difference,
        "review_from": review_from, "pending_refresh_url": pending_refresh_url,
        "review_storage_key": f"notebook-review-return:{user.pk}:{target_date.isoformat()}:{review_from}",
        "photo_publish_only": photo_publish_only,
        "can_publish_photo": can_photo_publish and bool(notebook)
                              and notebook.notebook_status != Notebook.Status.PUBLISHED,
        "can_correct_photo": can_photo_publish,
        "can_replace_photo": _can(request, "PHOTO_MANAGE", "create") and can_photo_publish,
        "publication_blocked": bool(notebook and notebook.notebook_status == Notebook.Status.PUBLISHED),
        "publication_preview_available": bool(notebook),
        "public_display_error": public_display_error,
        "corrected_display": corrected_display,
        "correction_form": correction_form,
        "correction_preview": correction_preview,
        "correction_status": correction_status(notebook) if notebook and notebook.notebook_status == Notebook.Status.PUBLISHED else None,
        "correction_success": request.GET.get("corrected") == "1",
        "saved_display": saved_display if notebook and notebook.notebook_status == Notebook.Status.PUBLISHED else None,
        "public_health": public_health, "public_baths": public_baths,
        "public_meals": public_meals, "public_water": public_water,
        "public_observations": public_observations, "public_insights": public_insights,
        "public_photos": public_photos,
        "can_create": _can(request, "NOTEBOOK_MANAGE", "create"),
        "can_edit": _can(request, "NOTEBOOK_MANAGE", "edit"),
        "can_confirm": _can(request, "NOTEBOOK_MANAGE", "confirm"),
        "can_publish": _can(request, "NOTEBOOK_MANAGE", "publish"),
        "can_correct_body": can_correct_body,
        "can_correct_vitals": can_correct_vitals,
        "can_correct_display": bool(allowed_correction_roots),
        "can_correct_any": can_correct_any,
    }
    if history_mode:
        context.update({
            "history_mode": True,
            "public_only": request.GET.get("public") == "1",
            "history_list_url": reverse("notebook-detail", args=(user.pk,)) + "?history=1",
            "history_return_url": reverse("notebook-detail", args=(user.pk,)),
        })
        return render(request, "core/notebook_history_detail.html", context)
    return render(request, "core/notebook_detail.html", context)


@require_http_methods(["GET"])
def notebook_photo_image(request, relation_id):
    if not getattr(getattr(request, "user", None), "is_authenticated", False) or not _can(
        request, "PHOTO_PUBLISH", "publish"
    ):
        raise PermissionDenied("写真公開判断の対象画像を参照する権限がありません。")
    relation = get_object_or_404(
        NotebookPhotoRelation.objects.select_related("notebook", "photo"), pk=relation_id
    )
    notebook = relation.notebook
    photo = relation.photo
    if (timezone.localdate(photo.captured_at or photo.created_at) != notebook.target_date
            or not PhotoFacilityUserRelation.objects.filter(
                photo_id=photo.pk, facility_user_id=notebook.facility_user_id
            ).exists()):
        raise Http404("写真がありません。")
    try:
        response = FileResponse(photo.file_reference.open("rb"), content_type=(
            "image/png" if photo.file_reference.name.lower().endswith(".png") else "image/jpeg"
        ))
    except (OSError, ValueError) as exc:
        raise Http404("写真ファイルがありません。") from exc
    response["Cache-Control"] = "private, no-store, max-age=0"
    response["Pragma"] = "no-cache"
    response["X-Content-Type-Options"] = "nosniff"
    response["Cross-Origin-Resource-Policy"] = "same-origin"
    response["Content-Disposition"] = content_disposition_header(False, f"photo-{photo.pk}")
    return response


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
        return _render_facility_operation_settings(request, current)

    if "notebook_automation_action" in request.POST:
        raise PermissionDenied("連絡帳自動処理時刻は連絡帳・公開設定から操作してください。")

    current = FacilityOperationVersion.objects.filter(
        version_status=FacilityOperationVersion.VersionStatus.REGISTERED
    ).order_by("-effective_date", "-pk").first()
    action = request.POST.get("operation_action")
    if action in {"preview", "confirm", "cancel_preview"}:
        if not _can(request, "FACILITY_OPERATION_SETTING", "manage"):
            raise PermissionDenied("施設営業設定を変更する権限がありません。")
        if action == "cancel_preview":
            request.session.pop("operation_change_token", None)
            request.session.pop("operation_change_values", None)
            return redirect("facility-operation-settings")
        from core.services.facility_operations import FacilityOperationError
        if action == "preview":
            operation_form = FacilityOperationChangeForm(request.POST)
            if operation_form.is_valid():
                try:
                    cleaned = dict(operation_form.cleaned_data)
                    plan, token = preview_operation_change(request, cleaned["action"], cleaned)
                    session_values = {key: value.isoformat() if isinstance(value, date) else value
                                      for key, value in cleaned.items()}
                    request.session["operation_change_values"] = session_values
                    request.session["operation_change_token"] = token
                    return _render_facility_operation_settings(
                        request, current, operation_form=operation_form,
                        operation_preview=plan, operation_preview_token=token,
                    )
                except FacilityOperationError as exc:
                    operation_form.add_error(None, str(exc))
            return _render_facility_operation_settings(request, current, operation_form=operation_form)

        submitted_token = request.POST.get("operation_preview_token", "")
        stored_token = request.session.get("operation_change_token", "")
        values = request.session.get("operation_change_values", {})
        if not submitted_token or submitted_token != stored_token:
            message = "設定変更プレビューの期限が切れたか、確認情報が一致しません。再確認してください。"
            operation_form = FacilityOperationChangeForm(initial=values) if values else None
            if values:
                try:
                    plan, fresh_token = preview_operation_change(request, values.get("action", ""), values)
                    request.session["operation_change_token"] = fresh_token
                    return _render_facility_operation_settings(
                        request, current, holiday_error=message, operation_form=operation_form,
                        operation_preview=plan, operation_preview_token=fresh_token,
                    )
                except FacilityOperationError:
                    pass
            return _render_facility_operation_settings(request, current, holiday_error=message, operation_form=operation_form)
        if request.POST.get("confirm_operation") != "yes":
            operation_form = FacilityOperationChangeForm(initial=values)
            try:
                plan, fresh_token = preview_operation_change(request, values.get("action", ""), values)
                request.session["operation_change_token"] = fresh_token
                return _render_facility_operation_settings(
                    request, current, holiday_error="変更内容を確認し、確定に同意してください。",
                    operation_form=operation_form, operation_preview=plan,
                    operation_preview_token=fresh_token,
                )
            except FacilityOperationError as exc:
                operation_form.add_error(None, str(exc))
                return _render_facility_operation_settings(request, current, operation_form=operation_form)
        request.session.pop("operation_change_token", None)
        try:
            result = confirm_operation_change(request, submitted_token)
            request.session.pop("operation_change_values", None)
            request.session["operation_change_notice"] = f"No.38設定版の操作を確定しました（版ID {result['version_id']}）。"
            return redirect("facility-operation-settings")
        except FacilityOperationError as exc:
            operation_form = FacilityOperationChangeForm(initial=values)
            operation_form.add_error(None, str(exc))
            try:
                plan, fresh_token = preview_operation_change(request, values.get("action", ""), values)
                request.session["operation_change_token"] = fresh_token
                return _render_facility_operation_settings(
                    request, current, operation_form=operation_form,
                    operation_preview=plan, operation_preview_token=fresh_token,
                )
            except FacilityOperationError:
                return _render_facility_operation_settings(request, current, operation_form=operation_form)

    action = request.POST.get("holiday_action")
    if action:
        if not _can(request, "FACILITY_OPERATION_SETTING", "manage"):
            raise PermissionDenied("この操作を実行する権限がありません。")
        if current is None:
            return _render_facility_operation_settings(
                request, current, holiday_error="No.38初回登録後に祝日CSVを操作してください。"
            )
        from core.services.holiday_import import (
            HolidayImportError,
            confirm_reimport,
            prepare_reimport_preview,
        )
        if action == "preview":
            try:
                plan, token = prepare_reimport_preview(request)
                request.session["holiday_import_preview_token"] = token
                return _render_facility_operation_settings(request, current, holiday_preview=plan, preview_token=token)
            except HolidayImportError as exc:
                return _render_facility_operation_settings(request, current, holiday_error=str(exc))
        if action == "confirm":
            submitted_token = request.POST.get("preview_token", "")
            stored_token = request.session.get("holiday_import_preview_token", "")
            if not submitted_token or not stored_token or submitted_token != stored_token:
                return _render_facility_operation_settings(
                    request, current, holiday_error="差分確認の有効期限が切れたか、確認情報が一致しません。CSVを再取得してください。"
                )
            if request.POST.get("confirm_import") != "yes":
                return _render_facility_operation_settings(
                    request, current, holiday_error="差分内容を確認し、確定に同意してください。"
                )
            request.session.pop("holiday_import_preview_token", None)
            try:
                result = confirm_reimport(request, submitted_token)
                counts = result["changes"]
                request.session["holiday_import_notice"] = (
                    f"祝日CSVの再取込を確定しました。追加{counts['追加']}件、変更{counts['変更']}件、削除{counts['削除']}件。"
                )
                return redirect("facility-operation-settings")
            except HolidayImportError as exc:
                return _render_facility_operation_settings(request, current, holiday_error=str(exc))
        return _render_facility_operation_settings(request, current, holiday_error="祝日CSVの操作を確認してください。")

    form = FacilityOperationInitialForm(request.POST)
    if form.is_valid():
        try:
            register_initial_operation_version(request, {
                key: form.cleaned_data[key]
                for key in ("effective_date", "sunday", "monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "holiday_policy")
            })
            from core.services.holiday_import import HolidayImportError
            try:
                result = import_initial_holidays_after_operation_registration(request)
                request.session["holiday_import_notice"] = (
                    f"施設営業設定を登録し、公開済み年の祝日CSVを確認しました（対象年{result['years']}年）。"
                    if result["years"] else
                    "施設営業設定を登録しました。公式CSVに当日以降の公開対象年がなく、祝日年は未確認のままです。"
                )
            except HolidayImportError as exc:
                request.session["holiday_import_notice"] = f"{exc} No.38登録は維持されています。"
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
    return _render_facility_operation_settings(request, current, form=form if current is None else None)


_A42_SESSION_DRAFTS = "notebook_public_settings_drafts"
_A42_PUBLIC_FIELDS = tuple(PUBLICATION_DEFAULTS_FORM_FIELDS)
_A42_TIME_FIELDS = ("generate_time", "publish_time")


def _a42_set_draft(request, section, values):
    drafts = request.session.get(_A42_SESSION_DRAFTS)
    drafts = dict(drafts) if isinstance(drafts, dict) else {}
    drafts[section] = dict(values)
    request.session[_A42_SESSION_DRAFTS] = drafts


def _a42_clear_draft(request, section):
    drafts = request.session.get(_A42_SESSION_DRAFTS)
    if not isinstance(drafts, dict):
        return
    drafts = dict(drafts)
    drafts.pop(section, None)
    if drafts:
        request.session[_A42_SESSION_DRAFTS] = drafts
    else:
        request.session.pop(_A42_SESSION_DRAFTS, None)


def _a42_capture_sibling_draft(request, section):
    """Persist only the other section's unsaved input; never include it in a save."""
    if section == "automation":
        names = {field: f"preserve_automation_{field}" for field in _A42_TIME_FIELDS}
        if not all(name in request.POST for name in names.values()):
            return
        values = {field: request.POST.get(name, "")[:16] for field, name in names.items()}
        _a42_set_draft(request, "automation", values)
    else:
        names = {field: f"preserve_public_{field}" for field in _A42_PUBLIC_FIELDS}
        if not all(name in request.POST for name in names.values()):
            return
        values = {field: request.POST.get(name, "") for field, name in names.items()}
        if all(value in {"非公開", "公開"} for value in values.values()):
            _a42_set_draft(request, "public_defaults", values)


@require_http_methods(["GET", "POST"])
def notebook_public_settings(request):
    from core.services.notebook_automation import (
        NotebookAutomationConflict, NotebookAutomationError, save_schedule, schedule_display,
    )

    automation_values_key = "notebook_automation_values"
    automation_preview_key = "notebook_automation_preview"
    defaults_preview_key = "notebook_public_defaults_preview"
    if request.method == "GET":
        _require_screen_permission(request, "NOTEBOOK_SYSTEM_SETTING", "view")
        # A confirmation is valid only for the POST response that created it.
        request.session.pop(automation_preview_key, None)
        request.session.pop(defaults_preview_key, None)
        return _render_notebook_public_settings(request)

    if not _can(request, "NOTEBOOK_SYSTEM_SETTING", "manage"):
        raise PermissionDenied("連絡帳・公開設定を変更する権限がありません。")

    action = request.POST.get("public_defaults_action")
    if action:
        _a42_capture_sibling_draft(request, "automation")
        preview = request.session.get(defaults_preview_key)
        if action == "preview":
            request.session.pop(defaults_preview_key, None)
            defaults_form = NotebookPublicDefaultsForm(request.POST)
            submitted_values = {
                field: request.POST.get(field, "") for field in _A42_PUBLIC_FIELDS
            }
            if all(value in {"非公開", "公開"} for value in submitted_values.values()):
                _a42_set_draft(request, "public_defaults", submitted_values)
            try:
                before = read_publication_defaults()
            except PublicationDefaultsError as exc:
                return _render_notebook_public_settings(
                    request, public_defaults_form=defaults_form,
                    public_defaults_error=str(exc), can_manage=True,
                )
            if not defaults_form.is_valid():
                return _render_notebook_public_settings(
                    request, public_defaults_form=defaults_form, can_manage=True,
                )
            after = dict(defaults_form.cleaned_data)
            requires_ai = requires_ai_reference_confirmation(before, after)
            preview_id = uuid.uuid4().hex
            preview = {
                "preview_id": preview_id, "actor_id": request.user.pk,
                "before": before, "after": after,
            }
            request.session[defaults_preview_key] = preview
            return _render_notebook_public_settings(
                request,
                public_defaults_form=defaults_form,
                public_defaults_preview=_public_defaults_preview(before, after, preview_id),
                public_defaults_confirm_form=NotebookPublicDefaultsConfirmForm(
                    requires_ai_reference=requires_ai,
                ),
                can_manage=True,
            )

        if action == "cancel":
            if isinstance(preview, dict) and isinstance(preview.get("after"), dict):
                _a42_set_draft(request, "public_defaults", preview["after"])
            request.session.pop(defaults_preview_key, None)
            return redirect("notebook-public-settings")

        if action == "confirm":
            submitted_preview_id = request.POST.get("public_defaults_preview_id", "")
            if (not isinstance(preview, dict)
                    or preview.get("actor_id") != request.user.pk
                    or not submitted_preview_id
                    or submitted_preview_id != preview.get("preview_id")):
                request.session.pop(defaults_preview_key, None)
                return _render_notebook_public_settings(
                    request, error="公開初期値の確認情報が失効しました。入力を保持しました。最新値を確認してやり直してください。",
                    can_manage=True,
                )
            before, after = preview.get("before"), preview.get("after")
            requires_ai = (isinstance(before, dict) and isinstance(after, dict)
                           and requires_ai_reference_confirmation(before, after))
            confirm_form = NotebookPublicDefaultsConfirmForm(
                request.POST, requires_ai_reference=requires_ai,
            )
            if not confirm_form.is_valid():
                return _render_notebook_public_settings(
                    request,
                    public_defaults_preview=_public_defaults_preview(before, after, submitted_preview_id),
                    public_defaults_confirm_form=confirm_form,
                    can_manage=True,
                )
            try:
                result = save_publication_defaults(
                    request,
                    expected_values=before,
                    values=after,
                    confirm_ai_reference=confirm_form.cleaned_data.get("confirm_ai_reference", False),
                )
            except PublicationDefaultsError as exc:
                # A failed confirmation is never reused; the draft remains available for a new preview.
                request.session.pop(defaults_preview_key, None)
                return _render_notebook_public_settings(
                    request, error=str(exc), can_manage=True,
                )
            request.session.pop(defaults_preview_key, None)
            _a42_clear_draft(request, "public_defaults")
            request.session["public_defaults_notice"] = (
                f"公開初期値を保存しました（変更{result['changed']}項目）。"
            )
            return redirect("notebook-public-settings")

        request.session.pop(defaults_preview_key, None)
        return _render_notebook_public_settings(
            request, error="公開初期値の操作を確認してください。", can_manage=True,
        )

    action = request.POST.get("notebook_automation_action")
    if action:
        _a42_capture_sibling_draft(request, "public_defaults")
        values = request.session.get(automation_values_key)
        if action == "preview":
            request.session.pop(automation_preview_key, None)
            form = NotebookAutomationScheduleForm(request.POST)
            submitted_values = {field: request.POST.get(field, "")[:16] for field in _A42_TIME_FIELDS}
            _a42_set_draft(request, "automation", submitted_values)
            if not form.is_valid():
                return _render_notebook_public_settings(request, form=form, can_manage=True)
            values = {
                "generate_time": form.cleaned_data["generate_time"].strftime("%H:%M"),
                "publish_time": form.cleaned_data["publish_time"].strftime("%H:%M"),
            }
            before = schedule_display()
            preview_id = uuid.uuid4().hex
            preview = {
                "preview_id": preview_id,
                "actor_id": request.user.pk,
                "effective_date": (timezone.localdate() + timedelta(days=1)).isoformat(),
                "before": before,
                "after": {"generate": values["generate_time"], "publish": values["publish_time"]},
                "comparison": before.get("pending") or before.get("today"),
                "comparison_label": (
                    "翌日適用予定値" if before.get("pending") else
                    "本日適用中の値" if before.get("today") else "未設定"
                ),
            }
            request.session[automation_values_key] = values
            request.session[automation_preview_key] = preview
            return _render_notebook_public_settings(
                request, form=form, preview=preview, can_manage=True,
            )

        preview = request.session.get(automation_preview_key)
        if action == "cancel":
            request.session.pop(automation_preview_key, None)
            return redirect("notebook-public-settings")

        if action == "confirm":
            submitted_preview_id = request.POST.get("notebook_automation_preview_id", "")
            expected_date = timezone.localdate() + timedelta(days=1)
            if (not isinstance(values, dict)
                    or set(values) != set(_A42_TIME_FIELDS)
                    or not isinstance(preview, dict)
                    or preview.get("actor_id") != request.user.pk
                    or preview.get("effective_date") != expected_date.isoformat()
                    or not submitted_preview_id
                    or submitted_preview_id != preview.get("preview_id")):
                request.session.pop(automation_preview_key, None)
                return _render_notebook_public_settings(
                    request, error="確認情報が失効しました。入力を保持しました。最新の設定を確認してやり直してください。",
                    can_manage=True,
                )
            confirm_form = NotebookAutomationConfirmForm(request.POST)
            if not confirm_form.is_valid():
                return _render_notebook_public_settings(
                    request, error="変更内容と適用日を確認してください。",
                    preview=preview, automation_confirm_form=confirm_form, can_manage=True,
                )
            try:
                save_schedule(
                    request, generate=values["generate_time"], publish=values["publish_time"],
                    expected_state=preview.get("before"),
                    expected_effective_date=preview.get("effective_date"),
                )
            except NotebookAutomationConflict as exc:
                request.session.pop(automation_preview_key, None)
                return _render_notebook_public_settings(
                    request, error=str(exc), can_manage=True,
                )
            except NotebookAutomationError as exc:
                request.session.pop(automation_preview_key, None)
                return _render_notebook_public_settings(
                    request, error=str(exc), can_manage=True,
                )
            request.session.pop(automation_values_key, None)
            request.session.pop(automation_preview_key, None)
            _a42_clear_draft(request, "automation")
            request.session["notebook_automation_notice"] = "連絡帳自動処理時刻を翌日適用として保存しました。"
            return redirect("notebook-public-settings")

    return _render_notebook_public_settings(
        request, error="設定操作を確認してください。", can_manage=True,
    )


def _public_defaults_preview(before, after, preview_id):
    rows = []
    if not isinstance(before, dict) or not isinstance(after, dict):
        return {"rows": rows, "preview_id": preview_id, "requires_ai_reference": False, "changed_count": 0}
    for entity, target, field, editable in PUBLICATION_DEFAULTS_DISPLAY_ROWS:
        changed = editable and before.get(field) != after.get(field)
        if changed:
            rows.append({
                "entity": entity.replace("No.16 ", "").replace("No.18 ", "")
                             .replace("No.19 ", "").replace("No.20 ", "")
                             .replace("No.22 ", "").replace("No.23 ", ""),
                "target": target,
                "before": before.get(field, ""),
                "after": after.get(field, ""),
                "changed": True,
            })
    return {
        "rows": rows,
        "preview_id": preview_id,
        "changed_count": len(rows),
        "requires_ai_reference": requires_ai_reference_confirmation(before, after),
    }


def _facility_operation_preview_display(plan):
    weekday_labels = (
        ("monday", "月曜日"), ("tuesday", "火曜日"), ("wednesday", "水曜日"),
        ("thursday", "木曜日"), ("friday", "金曜日"), ("saturday", "土曜日"),
        ("sunday", "日曜日"),
    )
    before_by_id = {row["id"]: row for row in plan["before"]}
    after_by_id = {row["id"]: row for row in plan["after"]}
    status_labels = dict(FacilityOperationVersion.VersionStatus.choices)
    changed_fields = {}
    changes = []
    field_labels = (("effective_date", "適用開始日"), ("version_status", "設定の状態"),
                    *((name, label) for name, label in weekday_labels),
                    ("holiday_policy", "祝日営業区分"))
    pairs = {version_id: version_id for version_id in set(before_by_id) & set(after_by_id)}
    action = plan.get("action")
    new_rows = [row for row in plan["after"] if row["id"] not in before_by_id]
    if action in {"create", "correct_today"} and new_rows:
        target_date = plan.get("values", {}).get("effective_date", "")
        prior_versions = [
            row for row in plan["before"]
            if row["version_status"] == FacilityOperationVersion.VersionStatus.REGISTERED
            and row["effective_date"] <= target_date
        ]
        if prior_versions:
            prior = max(prior_versions, key=lambda row: (row["effective_date"], row["id"] or 0))
            pairs[new_rows[-1]["id"]] = prior["id"]
    elif action == "change_future_date" and new_rows:
        prior_id = plan.get("values", {}).get("version_id")
        if prior_id in before_by_id:
            pairs[new_rows[-1]["id"]] = prior_id

    paired_before_ids = set()
    paired_after_ids = set()
    for after_id, before_id in pairs.items():
        before = before_by_id.get(before_id)
        after = after_by_id.get(after_id)
        if before is None or after is None:
            continue
        paired_before_ids.add(before_id)
        paired_after_ids.add(after_id)
        fields = set()
        for field, label in field_labels:
            old_value, new_value = before.get(field), after.get(field)
            if old_value == new_value:
                continue
            fields.add(field)
            if field == "version_status":
                old_value = status_labels.get(old_value, old_value)
                new_value = status_labels.get(new_value, new_value)
            changes.append(f"{label}：{old_value} → {new_value}")
        changed_fields[before_id] = changed_fields.get(before_id, set()) | fields
        changed_fields[after_id] = changed_fields.get(after_id, set()) | fields

    for version_id, row in before_by_id.items():
        if version_id not in paired_before_ids:
            changed_fields[version_id] = set()
            if version_id not in after_by_id:
                changes.append(f"適用開始日 {row['effective_date']} の設定版を一覧から除外します。")
    for version_id, row in after_by_id.items():
        if version_id not in paired_after_ids:
            changed_fields[version_id] = set(field for field, _label in field_labels)
            if version_id not in before_by_id:
                changes.append(f"適用開始日 {row['effective_date']} の設定版を追加します。")

    def display_rows(rows):
        result = []
        for row in rows:
            changed = changed_fields.get(row["id"], set())
            result.append({
                "effective_date": row["effective_date"],
                "status": status_labels.get(row["version_status"], row["version_status"]),
                "date_changed": "effective_date" in changed,
                "status_changed": "version_status" in changed,
                "holiday_policy": row["holiday_policy"],
                "holiday_policy_changed": "holiday_policy" in changed,
                "open_count": sum(row[name] == FacilityOperationVersion.DayValue.OPEN for name, _label in weekday_labels),
                "closed_count": sum(row[name] == FacilityOperationVersion.DayValue.CLOSED for name, _label in weekday_labels),
                "weekdays": [{
                    "label": label,
                    "value": row[name],
                    "changed": name in changed,
                } for name, label in weekday_labels],
            })
        return result

    before_rows = plan["before"]
    after_rows = plan["after"]
    schedule = []
    if action == "create" and new_rows:
        target_date = plan.get("values", {}).get("effective_date", "")
        prior_versions = [
            row for row in plan["before"]
            if row["version_status"] == FacilityOperationVersion.VersionStatus.REGISTERED
            and row["effective_date"] <= target_date
        ]
        if prior_versions:
            prior = max(prior_versions, key=lambda row: (row["effective_date"], row["id"] or 0))
            proposal = new_rows[-1]
            before_rows = [prior]
            after_rows = [proposal]
            current_start = date.fromisoformat(prior["effective_date"])
            proposal_start = date.fromisoformat(proposal["effective_date"])
            proposal_start_label = f"{proposal_start.year}年{proposal_start.month}月{proposal_start.day}日"
            current_start_label = f"{current_start.year}年{current_start.month}月{current_start.day}日"
            current_end = proposal_start - timedelta(days=1)
            current_end_label = f"{current_end.year}年{current_end.month}月{current_end.day}日"
            schedule = [
                {"label": f"{current_start_label}から{current_end_label}まで", "value": "現在の設定"},
                {"label": f"{proposal_start_label}以降", "value": "新しい設定"},
            ]

    return {
        "before": display_rows(before_rows),
        "after": display_rows(after_rows),
        "schedule": schedule,
        "changes": changes,
    }


def _render_facility_operation_settings(request, current, *, form=None, holiday_preview=None,
                                        preview_token="", holiday_error="", operation_form=None,
                                        operation_preview=None, operation_preview_token=""):
    today = timezone.localdate()
    years = HolidayYear.objects.order_by("target_year")
    operation_versions = list(FacilityOperationVersion.objects.order_by("effective_date", "pk"))
    registered_versions = [
        version for version in operation_versions
        if version.version_status == FacilityOperationVersion.VersionStatus.REGISTERED
    ]
    applicable_versions = [version for version in registered_versions if version.effective_date <= today]
    future_versions = [version for version in registered_versions if version.effective_date > today]
    current_version = max(applicable_versions, key=lambda version: (version.effective_date, version.pk)) if applicable_versions else None
    future_version = future_versions[0] if len(future_versions) == 1 else None
    active_operation_action = ""
    if operation_form is not None:
        source = operation_form.data if operation_form.is_bound else operation_form.initial
        active_operation_action = source.get("action", "") if source else ""

    base_values = {}
    if current_version:
        base_values.update({
            field: getattr(current_version, field)
            for field in (*FacilityOperationChangeForm.WEEKDAY_FIELDS, "holiday_policy")
        })
    actions = (
        {"key": "create", "title": "変更予定を登録", "show_date": True, "show_weekdays": True,
         "show_reason": True, "confirm_label": "変更内容と影響を確認", "initial": {"effective_date": today + timedelta(days=1), **base_values}},
        {"key": "edit_future", "title": "設定を編集", "show_date": False, "show_weekdays": True,
         "show_reason": True, "confirm_label": "変更内容と影響を確認", "initial": dict(base_values)},
        {"key": "change_future_date", "title": "適用日を変更", "show_date": True, "show_weekdays": False,
         "show_reason": True, "confirm_label": "変更内容と影響を確認", "initial": {}},
        {"key": "retract_future", "title": "変更予定を取り下げ", "show_date": False, "show_weekdays": False,
         "show_reason": True, "confirm_label": "変更内容と影響を確認", "initial": {}},
        {"key": "correct_today", "title": "当日の誤登録を訂正", "show_date": True, "show_weekdays": True,
         "show_reason": True, "confirm_label": "訂正内容と影響を確認", "initial": {"effective_date": today, **base_values}},
    )
    operation_actions = []
    weekday_labels = (
        ("monday", "月曜日"), ("tuesday", "火曜日"), ("wednesday", "水曜日"),
        ("thursday", "木曜日"), ("friday", "金曜日"), ("saturday", "土曜日"),
        ("sunday", "日曜日"),
    )
    reset_base_values = {
        field: getattr(current_version, field)
        for field in (*FacilityOperationChangeForm.WEEKDAY_FIELDS, "holiday_policy")
    } if current_version else {}
    reset_future_values = {
        field: getattr(future_version, field)
        for field in (*FacilityOperationChangeForm.WEEKDAY_FIELDS, "holiday_policy")
    } if future_version else reset_base_values
    for spec in actions:
        action_key = spec["key"]
        initial = {"action": action_key, **spec["initial"]}
        if action_key == "edit_future" and future_version:
            initial.update(reset_future_values)
        if action_key in {"edit_future", "change_future_date", "retract_future"} and future_version:
            initial["version_id"] = future_version.pk
        reset_values = {"effective_date": "", "reason": "", **reset_base_values}
        if action_key == "create":
            reset_values.update(reset_base_values)
            reset_values["effective_date"] = (today + timedelta(days=1)).isoformat()
        elif action_key == "edit_future":
            reset_values.update(reset_future_values)
        elif action_key == "change_future_date":
            reset_values.update({"version_id": future_version.pk if future_version else ""})
        elif action_key == "retract_future":
            reset_values.update({"version_id": future_version.pk if future_version else ""})
        elif action_key == "correct_today":
            reset_values.update(reset_base_values)
            reset_values["effective_date"] = today.isoformat()
        active_form = operation_form if active_operation_action == action_key else None
        action_form = active_form or FacilityOperationChangeForm(initial=initial)
        operation_actions.append({
            **spec,
            "reset_values": reset_values,
            "form": action_form,
            "version_id": action_form["version_id"].value(),
            "effective_date_value": action_form["effective_date"].value(),
            "effective_date_errors": action_form["effective_date"].errors,
            "reason_value": action_form["reason"].value(),
            "reason_errors": action_form["reason"].errors,
            "action_errors": action_form["action"].errors,
            "weekdays": [
                {"name": name, "label": label, "value": action_form[name].value(),
                 "reset_value": reset_values.get(name, ""),
                 "errors": action_form[name].errors}
                for name, label in weekday_labels
            ],
            "holiday_policy_value": action_form["holiday_policy"].value(),
            "holiday_policy_errors": action_form["holiday_policy"].errors,
            "holiday_policy_choices": list(action_form.fields["holiday_policy"].choices),
            "auto_open": active_operation_action == action_key and operation_preview is None,
        })

    current_days = [
        {"label": label, "value": getattr(current_version, name), "is_open": getattr(current_version, name) == FacilityOperationVersion.DayValue.OPEN}
        for name, label in weekday_labels
    ] if current_version else []
    future_days = [
        {"label": label, "value": getattr(future_version, name), "is_open": getattr(future_version, name) == FacilityOperationVersion.DayValue.OPEN}
        for name, label in weekday_labels
    ] if future_version else []
    excluded_history_ids = {version.pk for version in ([current_version] + future_versions) if version}
    history_versions = [version for version in operation_versions if version.pk not in excluded_history_ids]
    opened_days = sum(1 for day in current_days if day["is_open"])
    closed_days = len(current_days) - opened_days
    future_opened_days = sum(1 for day in future_days if day["is_open"])
    future_closed_days = len(future_days) - future_opened_days

    if form is None and not registered_versions:
        form = FacilityOperationInitialForm()
    if form is not None and not registered_versions:
        reset_initial_form = FacilityOperationInitialForm()
        for name in ("effective_date", "holiday_policy"):
            form.fields[name].widget.attrs["data-reset-value"] = reset_initial_form[name].value() or ""
    return render(request, "core/facility_operation_settings.html", {
        "current": current,
        "today": today,
        "current_version": current_version,
        "current_days": current_days,
        "current_opened_days": opened_days,
        "current_closed_days": closed_days,
        "future_version": future_version,
        "future_versions": future_versions,
        "future_days": future_days,
        "future_opened_days": future_opened_days,
        "future_closed_days": future_closed_days,
        "has_registered_versions": bool(registered_versions),
        "future_version_count": len(future_versions),
        "can_correct_today": bool(current_version and current_version.effective_date == today),
        "history_versions": history_versions,
        "operation_versions": operation_versions,
        "operation_actions": operation_actions,
        "active_operation_action": active_operation_action,
        "can_manage_operation_settings": _can(request, "FACILITY_OPERATION_SETTING", "manage"),
        "can_view_holidays": _can(request, "FACILITY_OPERATION_SETTING", "view"),
        "operation_form": operation_form,
        "operation_preview": operation_preview,
        "operation_preview_display": _facility_operation_preview_display(operation_preview) if operation_preview else None,
        "operation_preview_token": operation_preview_token,
        "operation_preview_action_label": dict(FacilityOperationChangeForm.ACTIONS).get(
            operation_preview["action"], "設定変更"
        ) if operation_preview else "",
        "operation_notice": request.session.pop("operation_change_notice", ""),
        "form": form,
        "holiday_years": [(year, year.details.count()) for year in years],
        "can_manage_holidays": _can(request, "FACILITY_OPERATION_SETTING", "manage"),
        "holiday_notice": request.session.pop("holiday_import_notice", ""),
        "holiday_error": holiday_error,
        "holiday_preview": holiday_preview,
        "preview_token": preview_token,
        "can_view_operation_history": _can(request, "OPERATION_HISTORY_VIEW", "view"),
    })


def _render_notebook_public_settings(
    request, *, form=None, preview=None, error="", can_manage=None,
    automation_confirm_form=None,
    public_defaults_form=None, public_defaults_preview=None,
    public_defaults_confirm_form=None, public_defaults_error="",
):
    from core.services.notebook_automation import latest_automation_results, schedule_display

    schedule = schedule_display()
    if schedule.get("pending"):
        pending = dict(schedule["pending"])
        effective_date = date.fromisoformat(pending["effective_date"])
        pending["effective_date_label"] = (
            f"{effective_date.year}年{effective_date.month}月{effective_date.day}日"
        )
        schedule = {**schedule, "pending": pending}
    if isinstance(preview, dict) and preview.get("effective_date"):
        preview = {
            **preview,
            "effective_date_label": _a42_date_label(preview["effective_date"]),
        }
    can_manage = _can(request, "NOTEBOOK_SYSTEM_SETTING", "manage") if can_manage is None else can_manage
    if form is None and can_manage:
        drafts = request.session.get(_A42_SESSION_DRAFTS)
        automation_draft = drafts.get("automation") if isinstance(drafts, dict) else None
        initial = automation_draft or request.session.get("notebook_automation_values")
        initial = initial if isinstance(initial, dict) else (schedule.get("pending") or schedule.get("today") or {})
        form = NotebookAutomationScheduleForm(initial={
            "generate_time": initial.get("generate_time", initial.get("generate", "")),
            "publish_time": initial.get("publish_time", initial.get("publish", "")),
        })
    public_defaults = {}
    if not public_defaults_error:
        try:
            public_defaults = read_publication_defaults()
        except PublicationDefaultsError as exc:
            public_defaults_error = str(exc)
    if public_defaults_form is None and can_manage and not public_defaults_error:
        drafts = request.session.get(_A42_SESSION_DRAFTS)
        public_draft = drafts.get("public_defaults") if isinstance(drafts, dict) else None
        public_defaults_form = NotebookPublicDefaultsForm(
            initial=public_draft if isinstance(public_draft, dict) else public_defaults,
        )
    public_default_rows = []
    for entity, target, field, editable in PUBLICATION_DEFAULTS_DISPLAY_ROWS:
        bound_field = public_defaults_form[field] if public_defaults_form is not None and field else None
        public_default_rows.append({
            "entity": entity,
            "display_entity": entity.replace("No.16 ", "").replace("No.18 ", "")
                                   .replace("No.19 ", "").replace("No.20 ", "")
                                   .replace("No.22 ", "").replace("No.23 ", ""),
            "target": target,
            "field": field,
            "value": "非公開" if field is None else public_defaults.get(field, ""),
            "editable": editable,
            "bound_field": bound_field,
        })
    return render(request, "core/notebook_public_settings.html", {
        "schedule": schedule,
        "form": form,
        "preview": preview,
        "automation_confirm_form": automation_confirm_form or NotebookAutomationConfirmForm(),
        "error": error,
        "notice": request.session.pop("notebook_automation_notice", ""),
        "public_defaults_notice": request.session.pop("public_defaults_notice", ""),
        "public_defaults_form": public_defaults_form,
        "public_default_rows": public_default_rows,
        "public_defaults_preview": public_defaults_preview,
        "public_defaults_confirm_form": public_defaults_confirm_form,
        "public_defaults_error": public_defaults_error,
        "can_manage_public_defaults": can_manage and not public_defaults_error,
        "can_manage": can_manage,
        "results": latest_automation_results(),
        "can_view_operation_history": _can(request, "OPERATION_HISTORY_VIEW", "view"),
    })


def _a42_date_label(value):
    try:
        target = date.fromisoformat(value)
    except (TypeError, ValueError):
        return value
    return f"{target.year}年{target.month}月{target.day}日"


_A43_CONFIRMATION_FEATURE_PERMISSIONS = {
    "water": "BATH_RECORD_SETTING",
    "health": "BATH_RECORD_SETTING",
    "bath_slots": "BATH_SLOT_SETTING",
}
_A43_CONFIRMATION_FEATURE_TTLS = {"water": 900, "health": 900, "bath_slots": 1800}
_A43_CONFIRMATION_SIGNING_SALT = "core.a43-setting-confirmation-record-v1"
_A43_CONFIRMATION_ADVISORY_NAMESPACE = 0x41343343
_A43_CONFIRMATION_CLEANUP_BATCH = 200


class A43SettingConfirmationError(Exception):
    """An A43 confirmation record is invalid, expired, or unavailable."""


class A43SettingConfirmationUnchecked(A43SettingConfirmationError):
    """The user has not accepted the final confirmation checkbox."""


def _a43_setting_context(request, feature):
    permission_code = _A43_CONFIRMATION_FEATURE_PERMISSIONS.get(feature)
    if permission_code is None:
        raise A43SettingConfirmationError("確認対象の設定機能が無効です。")
    if not getattr(getattr(request, "user", None), "is_authenticated", False):
        raise PermissionDenied("職員ログインが必要です。")
    if not _can(request, permission_code, "manage"):
        raise PermissionDenied("設定を管理する権限がありません。")
    login_session_key = getattr(request.session, "session_key", None)
    now = timezone.now()
    if (not login_session_key or not Session.objects.filter(
            session_key=login_session_key, expire_date__gt=now).exists()):
        raise A43SettingConfirmationError("ログインセッションが無効です。再度ログインしてください。")
    binding_message = f"a43-confirmation-session-v1:{login_session_key}".encode("utf-8")
    binding = hmac.new(str(settings.SECRET_KEY).encode("utf-8"), binding_message, hashlib.sha256).hexdigest()
    return request.user, login_session_key, binding


def _a43_confirmation_payload(feature, payload, login_session_key):
    if not isinstance(payload, dict):
        raise A43SettingConfirmationError("確認内容の形式が不正です。")
    if feature in {"water", "health"}:
        if set(payload) != {"values", "expected_state"} or not isinstance(payload["values"], dict) or not isinstance(payload["expected_state"], dict):
            raise A43SettingConfirmationError("設定値または確認時状態が不足しています。")
        expected_codes = ((WATER_CUP_ML_CODE,) if feature == "water" else
                          tuple(item[0] for item in HEALTH_THRESHOLD_FIELDS.values()))
        try:
            _validate_setting_state(payload["expected_state"], expected_codes)
        except FacilityOperationError as exc:
            raise A43SettingConfirmationError("確認時の設定状態または変更履歴が不正です。") from exc
        if feature == "water":
            if set(payload["values"]) != {"milliliters"}:
                raise A43SettingConfirmationError("水分設定の確認内容が不正です。")
            value = payload["values"]["milliliters"]
            if isinstance(value, bool) or not str(value).isdigit() or not 1 <= int(value) <= 1000:
                raise A43SettingConfirmationError("水分設定値が範囲外です。")
            payload = {"values": {"milliliters": str(int(value))}, "expected_state": payload["expected_state"]}
        else:
            if set(payload["values"]) != set(HEALTH_THRESHOLD_FIELDS):
                raise A43SettingConfirmationError("健康基準値9項目がそろっていません。")
    elif feature == "bath_slots":
        slot_fields = {"overall_start", "overall_end", "break_enabled", "break_start", "break_end", "standard_minutes"}
        if set(payload) != {"values", "preview_token"} or not isinstance(payload["values"], dict):
            raise A43SettingConfirmationError("入浴枠設定の確認内容が不正です。")
        if set(payload["values"]) != slot_fields or not isinstance(payload["preview_token"], str) or not payload["preview_token"]:
            raise A43SettingConfirmationError("入浴枠の生成条件または署名付きプレビューが不足しています。")
    else:
        raise A43SettingConfirmationError("確認対象の設定機能が無効です。")
    try:
        encoded = json.dumps(payload, cls=DjangoJSONEncoder, ensure_ascii=False, sort_keys=True, allow_nan=False)
        normalized = json.loads(encoded)
    except (TypeError, ValueError, json.JSONDecodeError) as exc:
        raise A43SettingConfirmationError("確認内容を安全なJSON形式に変換できません。") from exc
    if login_session_key in encoded:
        raise A43SettingConfirmationError("確認内容にログインセッション情報を含められません。")
    return normalized, hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _a43_confirmation_advisory_lock(actor_id, session_binding, feature):
    if connection.vendor != "postgresql":
        raise A43SettingConfirmationError("確認情報の排他制御を利用できません。")
    message = f"a43-confirmation-lock-v1:{actor_id}:{session_binding}:{feature}".encode("ascii")
    digest = hmac.new(str(settings.SECRET_KEY).encode("utf-8"), message, hashlib.sha256).digest()
    lock_key = int.from_bytes(digest[:4], "big", signed=True)
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT pg_advisory_xact_lock(%s, %s)",
            [_A43_CONFIRMATION_ADVISORY_NAMESPACE, lock_key],
        )


def delete_expired_a43_setting_confirmations(*, limit=_A43_CONFIRMATION_CLEANUP_BATCH):
    """Delete a bounded batch of expired A43 confirmation rows only."""
    if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= _A43_CONFIRMATION_CLEANUP_BATCH:
        raise A43SettingConfirmationError("期限切れ情報の削除件数が許容範囲外です。")
    if connection.vendor != "postgresql":
        raise A43SettingConfirmationError("確認情報の期限切れ削除を利用できません。")
    now = timezone.now()
    with transaction.atomic():
        rows = list(
            A43SettingConfirmation.objects.select_for_update(skip_locked=True)
            .filter(expires_at__lte=now).order_by("expires_at", "id")[:limit]
        )
        deleted = 0
        for row in rows:
            if row.expires_at <= timezone.now():
                row.delete()
                deleted += 1
    return deleted


def issue_a43_setting_confirmation(request, feature, payload):
    """Issue or replace a short-lived, server-only A43 confirmation record."""
    actor, _login_session_key, binding = _a43_setting_context(request, feature)
    delete_expired_a43_setting_confirmations()
    normalized, payload_digest = _a43_confirmation_payload(feature, payload, request.session.session_key)
    now = timezone.now()
    expires_at = now + timedelta(seconds=_A43_CONFIRMATION_FEATURE_TTLS[feature])
    confirmation_id = uuid.uuid4()
    token = signing.dumps({
        "confirmation_id": str(confirmation_id),
        "actor_id": actor.pk,
        "session_binding": binding,
        "feature": feature,
        "payload_digest": payload_digest,
    }, salt=_A43_CONFIRMATION_SIGNING_SALT)
    record_payload = {
        "confirmation_id": str(confirmation_id),
        "feature": feature,
        "payload": normalized,
        "payload_digest": payload_digest,
    }
    with transaction.atomic():
        _a43_confirmation_advisory_lock(actor.pk, binding, feature)
        actor, _login_session_key, current_binding = _a43_setting_context(request, feature)
        if not hmac.compare_digest(binding, current_binding):
            raise A43SettingConfirmationError("ログインセッションが変更されました。再確認してください。")
        A43SettingConfirmation.objects.select_for_update().filter(
            actor=actor, session_binding=binding, feature=feature,
        ).delete()
        A43SettingConfirmation.objects.create(
            actor=actor,
            session_binding=binding,
            feature=feature,
            payload=record_payload,
            issued_at=now,
            expires_at=expires_at,
        )
    return {
        "confirmation_id": str(confirmation_id),
        "token": token,
        "expires_at": expires_at,
        "payload": normalized,
    }


def _a43_load_confirmation_locked(request, feature, token):
    actor, _login_session_key, binding = _a43_setting_context(request, feature)
    if not isinstance(token, str) or not token:
        raise A43SettingConfirmationError("確認情報がありません。再度プレビューしてください。")
    try:
        signed = signing.loads(token, salt=_A43_CONFIRMATION_SIGNING_SALT,
                               max_age=_A43_CONFIRMATION_FEATURE_TTLS[feature])
    except (signing.BadSignature, signing.SignatureExpired) as exc:
        raise A43SettingConfirmationError("確認情報が無効または期限切れです。再度プレビューしてください。") from exc
    if (not isinstance(signed, dict) or signed.get("actor_id") != actor.pk
            or signed.get("feature") != feature
            or not isinstance(signed.get("session_binding"), str)
            or not hmac.compare_digest(signed["session_binding"], binding)):
        raise A43SettingConfirmationError("確認情報が現在の操作者・セッション・機能と一致しません。")
    row = A43SettingConfirmation.objects.select_for_update().filter(
        actor=actor, session_binding=binding, feature=feature, expires_at__gt=timezone.now(),
    ).first()
    if row is None:
        raise A43SettingConfirmationError("確認情報が見つからないか、期限切れです。")
    payload = row.payload
    if not isinstance(payload, dict) or payload.get("feature") != feature:
        raise A43SettingConfirmationError("保存された確認内容の形式が不正です。")
    confirmation_id = payload.get("confirmation_id")
    if (not isinstance(confirmation_id, str)
            or signed.get("confirmation_id") != confirmation_id
            or signed.get("payload_digest") != payload.get("payload_digest")):
        raise A43SettingConfirmationError("確認情報が現在の内容と一致しません。")
    data = payload.get("payload")
    normalized, digest = _a43_confirmation_payload(feature, data, request.session.session_key)
    if not hmac.compare_digest(digest, str(payload.get("payload_digest", ""))):
        raise A43SettingConfirmationError("確認内容の署名照合に失敗しました。")
    return row, normalized


def get_a43_setting_confirmation(request, feature, token):
    """Read and validate a confirmation without consuming or extending it."""
    actor, _login_session_key, binding = _a43_setting_context(request, feature)
    with transaction.atomic():
        _a43_confirmation_advisory_lock(actor.pk, binding, feature)
        _row, payload = _a43_load_confirmation_locked(request, feature, token)
        return payload


def consume_a43_setting_confirmation(request, feature, token, *, confirmed):
    """Consume once in its own committed transaction before a business save."""
    if connection.in_atomic_block:
        raise A43SettingConfirmationError("確認情報は独立トランザクションで消費する必要があります。")
    actor, _login_session_key, binding = _a43_setting_context(request, feature)
    with transaction.atomic():
        _a43_confirmation_advisory_lock(actor.pk, binding, feature)
        row, payload = _a43_load_confirmation_locked(request, feature, token)
        if not confirmed:
            raise A43SettingConfirmationUnchecked("確定前の確認チェックが必要です。")
        row.delete()
    return payload


def cancel_a43_setting_confirmation(request, feature, token):
    """Cancel only the currently stored confirmation matching this token."""
    actor, _login_session_key, binding = _a43_setting_context(request, feature)
    with transaction.atomic():
        _a43_confirmation_advisory_lock(actor.pk, binding, feature)
        try:
            row, _payload = _a43_load_confirmation_locked(request, feature, token)
        except A43SettingConfirmationError:
            return False
        row.delete()
    return True


@require_http_methods(["GET", "POST"])
def water_cup_setting(request):
    setting = SystemSetting.objects.filter(setting_code=WATER_CUP_ML_CODE, is_active=True).first()
    health_values = health_threshold_settings()
    health_form = HealthThresholdForm(initial=health_values)
    confirmation = None
    def canonical_health_values(values):
        return {
            key: ("" if value in (None, "") else format(value, "f") if hasattr(value, "as_tuple") else str(value))
            for key, value in values.items()
        }

    if request.method == "GET":
        _require_screen_permission(request, "BATH_RECORD_SETTING", "view")
        mark_a43_session_activity(request)
        form = WaterCupSettingForm(initial={"milliliters": setting.setting_value} if setting else None)
        return render(request, "core/water_cup_setting.html", {
            "form": form, "setting": setting, "health_form": health_form,
            "health_values": health_values, "can_manage_settings": _can(request, "BATH_RECORD_SETTING", "manage"),
            "can_view_bath_slot_settings": _can(request, "BATH_SLOT_SETTING", "view"),
            "can_view_operation_history": _can(request, "OPERATION_HISTORY_VIEW", "view"),
        })
    if not _can(request, "BATH_RECORD_SETTING", "manage"):
        raise PermissionDenied("この操作を実行する権限がありません。")
    action = request.POST.get("setting_action", "")
    step = request.POST.get("setting_step", request.POST.get("confirmation_step", "preview"))
    form = WaterCupSettingForm(initial={"milliliters": setting.setting_value} if setting else None)
    health_form = HealthThresholdForm(initial=health_values)

    if action in {"cancel", "edit"}:
        feature = request.POST.get("confirmation_feature", "")
        if feature not in {"water", "health"}:
            raise PermissionDenied("中止対象の設定機能が不正です。")
        target_form = WaterCupSettingForm(request.POST) if feature == "water" else HealthThresholdForm(request.POST)
        try:
            canceled = cancel_a43_setting_confirmation(
                request, feature, request.POST.get("confirmation_token", ""),
            )
            if not canceled:
                target_form.add_error(None, "確認内容は既に更新または失効しています。")
        except A43SettingConfirmationError as exc:
            target_form.add_error(None, str(exc))
        else:
            if canceled:
                mark_a43_session_activity(request)
        if feature == "water":
            form = target_form
        else:
            health_form = target_form
    elif action == "health":
        health_form = HealthThresholdForm(request.POST)
        if health_form.is_valid():
            after = canonical_health_values({
                key: health_form.cleaned_data[key] for key in health_values
            })
            if step == "confirm":
                token = request.POST.get("confirmation_token", "")
                try:
                    check_form = A43ConfirmationCheckForm(request.POST)
                    stored = get_a43_setting_confirmation(request, "health", token)
                    if stored["values"] != after:
                        raise A43SettingConfirmationError("提出された健康基準値が確認内容と一致しません。")
                    if not (check_form.is_valid() and check_form.cleaned_data["confirm_change"]):
                        rows = []
                        for key, (code, _label, _unit, _kind) in HEALTH_THRESHOLD_FIELDS.items():
                            row = stored["expected_state"]["settings"][code]
                            before = row["setting_value"] if row["exists"] and row["is_active"] else ""
                            rows.append({"label": health_form.fields[key].label,
                                         "before": before or "未設定",
                                         "after": stored["values"][key] or "未設定"})
                        confirmation = {"action": "health", "token": token, "rows": rows,
                                        "fields": [{"name": key, "value": value}
                                                   for key, value in stored["values"].items()]}
                        health_form.add_error(None, "確定前の確認チェックを選択してください。")
                    else:
                        payload = consume_a43_setting_confirmation(request, "health", token, confirmed=True)
                        if payload != stored or payload["values"] != after:
                            raise A43SettingConfirmationError("確認内容が取得後に更新されました。再度確認してください。")
                        save_health_thresholds(
                            request, payload["values"], expected_state=payload["expected_state"],
                        )
                        mark_a43_session_activity(request)
                        return redirect("water-cup-setting")
                except (A43SettingConfirmationError, FacilityOperationError) as exc:
                    health_form.add_error(None, f"{exc} 入力内容を確認して再度プレビューしてください。")
                    health_values = health_threshold_settings()
                    setting = SystemSetting.objects.filter(setting_code=WATER_CUP_ML_CODE, is_active=True).first()
                except Exception:
                    health_form.add_error(None, "設定を確定できませんでした。確認情報は使用済みです。入力を保持しました。")
                    health_values = health_threshold_settings()
                    setting = SystemSetting.objects.filter(setting_code=WATER_CUP_ML_CODE, is_active=True).first()
            elif step == "preview":
                try:
                    state = health_threshold_setting_state()
                    before = {
                        field: (row["setting_value"] if row["exists"] and row["is_active"] else "")
                        for field, (code, _name, _unit, _kind) in HEALTH_THRESHOLD_FIELDS.items()
                        for row in (state["settings"][code],)
                    }
                    rows = [
                        {"label": health_form.fields[key].label,
                         "before": before[key] or "未設定", "after": after[key] or "未設定"}
                        for key in health_values
                    ]
                    fields = [{"name": key, "value": after[key]} for key in health_values]
                    payload = issue_a43_setting_confirmation(
                        request, "health", {"values": after, "expected_state": state},
                    )
                    mark_a43_session_activity(request)
                    confirmation = {"action": "health", "token": payload["token"],
                                    "rows": rows, "fields": fields}
                except (A43SettingConfirmationError, FacilityOperationError) as exc:
                    health_form.add_error(None, str(exc))
            else:
                health_form.add_error(None, "操作内容を確認してください。")
        form = WaterCupSettingForm(initial={"milliliters": setting.setting_value} if setting else None)
    elif action == "water":
        form = WaterCupSettingForm(request.POST)
        if form.is_valid():
            after = str(form.cleaned_data["milliliters"])
            if step == "confirm":
                token = request.POST.get("confirmation_token", "")
                try:
                    check_form = A43ConfirmationCheckForm(request.POST)
                    stored = get_a43_setting_confirmation(request, "water", token)
                    if stored["values"] != {"milliliters": after}:
                        raise A43SettingConfirmationError("提出された水分換算量が確認内容と一致しません。")
                    if not (check_form.is_valid() and check_form.cleaned_data["confirm_change"]):
                        row = stored["expected_state"]["settings"][WATER_CUP_ML_CODE]
                        before = row["setting_value"] if row["exists"] and row["is_active"] else ""
                        confirmation = {
                            "action": "water", "token": token,
                            "rows": [{"label": "水分1杯の標準換算量（mL）",
                                      "before": before or "未設定",
                                      "after": stored["values"]["milliliters"]}],
                            "fields": [{"name": "milliliters", "value": stored["values"]["milliliters"]}],
                        }
                        form.add_error(None, "確定前の確認チェックを選択してください。")
                    else:
                        payload = consume_a43_setting_confirmation(request, "water", token, confirmed=True)
                        if payload != stored or payload["values"] != {"milliliters": after}:
                            raise A43SettingConfirmationError("確認内容が取得後に更新されました。再度確認してください。")
                        save_water_cup_ml(
                            request, payload["values"]["milliliters"],
                            expected_state=payload["expected_state"],
                        )
                        mark_a43_session_activity(request)
                        return redirect("water-cup-setting")
                except (A43SettingConfirmationError, FacilityOperationError) as exc:
                    form.add_error(None, f"{exc} 最新の設定を確認して再度プレビューしてください。")
                    setting = SystemSetting.objects.filter(setting_code=WATER_CUP_ML_CODE, is_active=True).first()
                    health_values = health_threshold_settings()
                except Exception:
                    form.add_error(None, "設定を確定できませんでした。確認情報は使用済みです。入力を保持しました。")
                    setting = SystemSetting.objects.filter(setting_code=WATER_CUP_ML_CODE, is_active=True).first()
                    health_values = health_threshold_settings()
            elif step == "preview":
                try:
                    state = water_cup_setting_state()
                    row = state["settings"][WATER_CUP_ML_CODE]
                    before = row["setting_value"] if row["exists"] and row["is_active"] else ""
                    presentation = {
                        "rows": [{"label": "水分1杯の標準換算量（mL）",
                                  "before": before or "未設定", "after": after}],
                        "fields": [{"name": "milliliters", "value": after}],
                    }
                    payload = issue_a43_setting_confirmation(
                        request, "water", {"values": {"milliliters": after}, "expected_state": state},
                    )
                    mark_a43_session_activity(request)
                    confirmation = {"action": "water", "token": payload["token"],
                                    **presentation}
                except A43SettingConfirmationError as exc:
                    form.add_error(None, str(exc))
            else:
                form.add_error(None, "操作内容を確認してください。")
        health_form = HealthThresholdForm(initial=health_values)
    else:
        form = WaterCupSettingForm(request.POST)
        health_form.add_error(None, "操作内容を確認してください。")
    return render(request, "core/water_cup_setting.html", {
        "form": form, "setting": setting, "health_form": health_form,
        "health_values": health_values, "can_manage_settings": True,
        "can_view_bath_slot_settings": _can(request, "BATH_SLOT_SETTING", "view"),
        "can_view_operation_history": _can(request, "OPERATION_HISTORY_VIEW", "view"),
        "confirmation": confirmation,
    })


@require_http_methods(["GET", "POST"])
def bath_slot_settings(request):
    """View, preview, and confirm a versioned No.35 slot configuration."""
    can_manage = _can(request, "BATH_SLOT_SETTING", "manage")
    if request.method == "GET":
        _require_screen_permission(request, "BATH_SLOT_SETTING", "view")
        mark_a43_session_activity(request)
        current = current_bath_slot_values()
        form = BathSlotSettingForm(initial=current or None)
        return render(request, "core/bath_slot_settings.html", {
            "form": form, "active_slots": active_slots(), "current": current,
            "can_manage": can_manage, "preview_slots": None,
            "saved": request.GET.get("saved") == "1",
            "can_view_operation_history": _can(request, "OPERATION_HISTORY_VIEW", "view"),
        })
    if not can_manage:
        raise PermissionDenied("入浴枠設定の管理権限がありません。")
    form = BathSlotSettingForm(request.POST)
    action = request.POST.get("action")
    preview_token = ""
    preview_slots = None
    try:
        if action == "cancel":
            preview_token = request.POST.get("preview_token", "")
            if not cancel_a43_setting_confirmation(request, "bath_slots", preview_token):
                form.add_error(None, "プレビューは既に更新または失効しています。")
            else:
                mark_a43_session_activity(request)
        elif action in {"preview", "save"} and form.is_valid():
            values = {key: form.cleaned_data[key] for key in form.fields}
            normalized, generated_slots = normalize_bath_slot_values(values)
            if action == "preview":
                normalized, preview_slots, internal_preview_token = create_bath_slot_preview(
                    actor_id=request.user.pk, values=values,
                )
                issued = issue_a43_setting_confirmation(
                    request, "bath_slots",
                    {"values": normalized, "preview_token": internal_preview_token},
                )
                preview_token = issued["token"]
                mark_a43_session_activity(request)
            else:
                preview_token = request.POST.get("preview_token", "")
                check_form = A43ConfirmationCheckForm(request.POST)
                stored = get_a43_setting_confirmation(request, "bath_slots", preview_token)
                if stored["values"] != normalized:
                    raise A43SettingConfirmationError("提出された入浴枠条件がプレビュー内容と一致しません。")
                if not (check_form.is_valid() and check_form.cleaned_data["confirm_change"]):
                    preview_slots = generated_slots
                    form.add_error(None, "確定前の確認チェックを選択してください。")
                else:
                    consumed = consume_a43_setting_confirmation(
                        request, "bath_slots", preview_token, confirmed=True,
                    )
                    if consumed != stored:
                        raise A43SettingConfirmationError("確認内容が取得後に更新されました。再度プレビューしてください。")
                    confirm_bath_slot_settings(
                        request, consumed["values"], consumed["preview_token"],
                    )
                    mark_a43_session_activity(request)
                    return redirect(f"{reverse('bath-slot-settings')}?saved=1")
        else:
            form.add_error(None, "操作内容を確認してください。")
    except (A43SettingConfirmationError, BathSlotOperationError) as exc:
        form.add_error(None, f"{exc} 入力内容を確認して再度プレビューしてください。")
        preview_token = ""
        preview_slots = None
    except Exception:
        form.add_error(None, "設定を保存できませんでした。変更は確定していません。もう一度プレビューしてください。")
        preview_token = ""
        preview_slots = None
    return render(request, "core/bath_slot_settings.html", {
        "form": form, "active_slots": active_slots(), "current": current_bath_slot_values(),
        "can_manage": can_manage, "preview_slots": preview_slots, "preview_token": preview_token,
        "saved": False,
        "can_view_operation_history": _can(request, "OPERATION_HISTORY_VIEW", "view"),
    })


def _facility_user_detail_context(
    request, facility_user, *, weekly_form=None, weekly_stage="input", review_form=None,
    review_token=None, review_values=None, start_form=None, message=None,
):
    today = timezone.localdate()
    status = derive_facility_user_status(facility_user, today)
    versions = list(facility_user.weekly_plan_versions.order_by("effective_date", "pk"))
    active_weekly = applicable_weekly_plan(facility_user, today)
    can_create_weekly = _can(request, "BASIC_WEEKLY_PLAN", "create")
    can_edit_client = _can(request, "CLIENT_MANAGE", "edit")
    can_view_family = _can(request, "FAMILY_ACCOUNT", "view")
    can_create_family = _can(request, "FAMILY_ACCOUNT", "create")
    family_contact_values = (
        facility_user.contact_name, facility_user.contact_relationship, facility_user.contact_phone,
        facility_user.contact_email, facility_user.contact_address,
    )
    family_contact_status = "未登録" if not any(family_contact_values) else "登録済み"
    system_account = SystemUser.objects.filter(facility_user=facility_user).first() if can_view_family else None
    if not can_view_family:
        account_status = "参照権限がありません"
    elif system_account is None:
        account_status = "アカウント未登録"
    else:
        account_status = f"登録済み（{system_account.account_type}・{system_account.account_status}）"
    bath_history = []
    if _can(request, "BATH_RECORD", "view"):
        bath_history = list(BathRecord.objects.filter(
            bath_plan__facility_user=facility_user, bath_plan__target_date__lt=today,
        ).select_related("bath_plan__bath_slot").order_by("-bath_plan__target_date", "-pk"))

    next_action = None
    next_action_target = None
    planned_changes = []
    for field_name, label in (
        ("start_date", "利用開始予定"), ("suspension_start_date", "休止開始予定"),
        ("resumption_date", "利用再開予定"), ("end_date", "最終利用予定日"),
    ):
        value = getattr(facility_user, field_name)
        if value and value > today:
            planned_changes.append({"date": value, "label": label})
    planned_changes.sort(key=lambda item: item["date"])
    status_key = {"利用開始前": "before", "利用中": "active", "休止": "paused", "利用終了": "ended"}.get(status, "before")
    same_day_plan = bool(facility_user.start_date and WeeklyPlanVersion.objects.filter(
        facility_user=facility_user, effective_date=facility_user.start_date,
        version_status=WeeklyPlanVersion.VersionStatus.REGISTERED,
    ).exists())
    if status != "利用終了":
        if facility_user.start_date is None and not versions:
            next_action = "基本通所・入浴曜日を登録してください。"
            next_action_target = "weekly-plan"
        elif facility_user.start_date is None and versions:
            dates = "、".join(version.effective_date.isoformat() for version in versions if version.version_status == WeeklyPlanVersion.VersionStatus.REGISTERED)
            next_action = f"利用開始日を登録してください。同じ適用開始日の曜日設定が必要です。登録済みの適用開始日：{dates or 'なし'}。日付は自動入力されません。"
            next_action_target = "start-date"
        elif facility_user.start_date is not None and not same_day_plan:
            next_action = "利用開始日と同日付のNo.37がありません。既存版の例外訂正は今回の対象外のため要確認です。"
            next_action_target = "weekly-plan"

    return {
        "facility_user": facility_user,
        "status": status,
        "status_key": status_key,
        "scheduled_changes": planned_changes,
        "versions": versions,
        "active_weekly": active_weekly,
        "attendance_days": weekday_labels(active_weekly, "attendance"),
        "bathing_days": weekday_labels(active_weekly, "bathing"),
        "attendance_week_values": [getattr(active_weekly, f"attendance_{day}") if active_weekly else "－" for day in ("sun", "mon", "tue", "wed", "thu", "fri", "sat")],
        "bathing_week_values": [getattr(active_weekly, f"bathing_{day}") if active_weekly else "－" for day in ("sun", "mon", "tue", "wed", "thu", "fri", "sat")],
        "weekly_form": weekly_form or (WeeklyPlanInitialForm() if can_create_weekly and not versions and facility_user.start_date is None else None),
        "start_form": start_form or (FacilityUserStartDateForm() if can_edit_client and facility_user.start_date is None and versions else None),
        "weekly_stage": weekly_stage,
        "review_form": review_form,
        "review_token": review_token,
        "review_values": review_values,
        "review_weekdays": [
            (label, weekly_form.cleaned_data[name])
            for name, label in WeeklyPlanInitialForm.DAY_FIELDS
            if weekly_form and hasattr(weekly_form, "cleaned_data") and name in weekly_form.cleaned_data
        ],
        "review_empty_days": weekly_form.empty_days if weekly_form else [],
        "review_mismatch_days": weekly_form.mismatch_days if weekly_form else [],
        "can_create_weekly": can_create_weekly,
        "can_edit_client": can_edit_client,
        "family_contact_status": family_contact_status,
        "account_status": account_status,
        "can_create_family_account": can_create_family,
        "family_account_detail_url": (
            reverse("family-account-detail", args=(system_account.pk,))
            if system_account is not None and can_view_family else None
        ),
        "family_account_new_url": (
            reverse("family-account-new") + f"?facility_user_id={facility_user.pk}"
            if system_account is None and can_create_family else None
        ),
        "family_deadline_stopped": bool(
            system_account and deadline_access_stopped(system_account, facility_user)
        ),
        "bath_history": bath_history,
        "next_action": next_action,
        "next_action_target": next_action_target,
        "message": message,
    }


def facility_user_list(request):
    _require_screen_permission(request, "CLIENT_MANAGE", "view")
    search_keys = set(FacilityUserListForm.base_fields) | {"columns_submitted"}
    has_search = bool(search_keys.intersection(request.GET))
    if has_search:
        form = FacilityUserListForm(request.GET)
    else:
        form = FacilityUserListForm()
    users = list(FacilityUser.objects.all())
    target_date = timezone.localdate()
    if has_search and form.is_valid():
        cleaned = form.cleaned_data
        if cleaned["full_name"]:
            users = [user for user in users if cleaned["full_name"].casefold() in user.full_name.casefold()]
        if cleaned["name_kana"]:
            users = [user for user in users if cleaned["name_kana"].casefold() in user.name_kana.casefold()]
        states = ["利用開始前"] if cleaned["before_start"] else cleaned["statuses"]
        if states:
            users = [user for user in users if derive_facility_user_status(user) in states]
        if cleaned["care_levels"]:
            users = [user for user in users if user.care_level in cleaned["care_levels"]]
        order = cleaned["kana_order"] or "asc"
    elif has_search:
        users = []
        order = "asc"
    else:
        users = [user for user in users if derive_facility_user_status(user) == "利用中"]
        order = "asc"
    users.sort(key=lambda user: (user.name_kana.casefold(), user.full_name.casefold(), user.pk), reverse=(order == "desc"))
    day_labels = {"sun": "日", "mon": "月", "tue": "火", "wed": "水", "thu": "木", "fri": "金", "sat": "土"}
    rows = []
    for user in users:
        plan = applicable_weekly_plan(user, target_date)
        row = {
            "user": user,
            "status": derive_facility_user_status(user),
            "status_key": {"利用開始前": "before", "利用中": "active", "休止": "paused", "利用終了": "ended"}.get(derive_facility_user_status(user), "before"),
            "attendance_days": weekday_labels(plan, "attendance"),
            "bathing_days": weekday_labels(plan, "bathing"),
            "attendance_filter_values": ({"__unset__"} if plan is None else ({"__none__"} if weekday_labels(plan, "attendance") == "設定なし" else {day for day in day_labels if getattr(plan, f"attendance_{day}") == WeeklyPlanVersion.DayValue.YES})),
            "bathing_filter_values": ({"__unset__"} if plan is None else ({"__none__"} if weekday_labels(plan, "bathing") == "設定なし" else {day for day in day_labels if getattr(plan, f"bathing_{day}") == WeeklyPlanVersion.DayValue.YES})),
        }
        if has_search and form.is_valid():
            cleaned = form.cleaned_data
            attendance_filter = set(cleaned["attendance_days"])
            bathing_filter = set(cleaned["bathing_days"])
            if attendance_filter and not attendance_filter.issubset(row["attendance_filter_values"]):
                continue
            if bathing_filter and not bathing_filter.issubset(row["bathing_filter_values"]):
                continue
        rows.append(row)
    base_columns = ["full_name", "name_kana", "care_level", "status", "attendance_days", "bathing_days"]
    column_filters = {
        "care_level": bool(form.is_valid() and form.cleaned_data.get("care_levels")),
        "attendance_days": bool(form.is_valid() and form.cleaned_data.get("attendance_days")),
        "bathing_days": bool(form.is_valid() and form.cleaned_data.get("bathing_days")),
        "status": bool(form.is_valid() and (form.cleaned_data.get("statuses") or form.cleaned_data.get("before_start"))),
        "full_name": bool(form.is_valid() and form.cleaned_data.get("full_name")),
        "name_kana": bool(form.is_valid() and form.cleaned_data.get("name_kana")),
    }
    if "columns_submitted" in request.GET and form.is_valid():
        visible_columns = list(form.cleaned_data["columns"])
    else:
        visible_columns = list(base_columns)
    forced_columns = {"full_name", "name_kana"} | {name for name, active in column_filters.items() if active}
    visible_columns = list(dict.fromkeys([*visible_columns, *forced_columns]))
    filter_summary = []
    if form.is_valid():
        if form.cleaned_data["before_start"]:
            filter_summary.append("利用開始前")
        elif form.cleaned_data["statuses"]:
            status_labels = dict(FacilityUserListForm.STATUS_CHOICES)
            filter_summary.append("利用状態：" + "・".join(status_labels[value] for value in form.cleaned_data["statuses"]))
        for field_name, label in (("full_name", "氏名"), ("name_kana", "氏名カナ")):
            if form.cleaned_data[field_name]:
                filter_summary.append(label + "：" + form.cleaned_data[field_name])
        if form.cleaned_data["care_levels"]:
            care_labels = dict(FacilityUser.CareLevel.choices)
            filter_summary.append("要介護度：" + "・".join(care_labels[value] for value in form.cleaned_data["care_levels"]))
        day_choice_labels = dict(FacilityUserListForm.DAY_FILTER_CHOICES)
        for field_name, label in (("attendance_days", "基本通所"), ("bathing_days", "基本入浴")):
            if form.cleaned_data[field_name]:
                filter_summary.append(label + "：" + "・".join(day_choice_labels[value] for value in form.cleaned_data[field_name]))
    return render(request, "core/facility_user_list.html", {
        "form": form,
        "rows": rows,
        "can_create": _can(request, "CLIENT_MANAGE", "create"),
        "visible_columns": visible_columns,
        "forced_columns": forced_columns,
        "filter_summary": filter_summary,
        "result_count": len(rows),
    })


@require_http_methods(["GET", "POST"])
def facility_user_new(request):
    if not _can(request, "CLIENT_MANAGE", "create"):
        raise PermissionDenied("施設利用者を登録する権限がありません。")
    form = FacilityUserCreateForm(request.POST or None)
    message = None
    if request.method == "POST" and form.is_valid():
        try:
            facility_user = create_facility_user(request, {
                key: form.cleaned_data[key]
                for key in (
                    "full_name", "name_kana", "care_level", "date_of_birth", "gender", "resident_address",
                    "body_condition", "cognitive_condition", "health_notes", "care_notes", "remarks",
                )
            })
            return redirect("facility-user-detail", facility_user_id=facility_user.pk)
        except FacilityUserOperationError as exc:
            form.add_error(None, str(exc))
    return render(request, "core/facility_user_detail.html", {
        "is_new": True,
        "create_form": form,
        "message": message,
    })


@require_http_methods(["GET"])
def facility_user_detail(request, facility_user_id):
    _require_screen_permission(request, "CLIENT_MANAGE", "view")
    facility_user = get_object_or_404(FacilityUser, pk=facility_user_id)
    return render(request, "core/facility_user_detail.html", {
        "is_new": False,
        **_facility_user_detail_context(request, facility_user),
    })


@require_http_methods(["GET"])
def family_account_list(request):
    _require_screen_permission(request, "FAMILY_ACCOUNT", "view")
    data = request.GET.copy()
    if "statuses" not in data and "search_submitted" not in data:
        data.setlist("statuses", ["利用開始前", "利用中", "休止"])
    form = FamilyAccountListForm(data)
    rows = list_family_account_rows(form.cleaned_data) if form.is_valid() else []
    return render(request, "core/family_account_list.html", {
        "rows": rows,
        "form": form,
        "result_count": len(rows),
        "can_create": _can(request, "FAMILY_ACCOUNT", "create"),
    })


@require_http_methods(["GET", "POST"])
def family_account_new(request):
    _require_screen_permission(request, "FAMILY_ACCOUNT", "create")
    facility_user_id = request.POST.get("facility_user_id") if request.method == "POST" else request.GET.get("facility_user_id")
    facility_user = get_object_or_404(FacilityUser, pk=facility_user_id)
    form = FamilyAccountRegistrationForm(request.POST or None)
    error = ""
    if request.method == "POST" and form.is_valid():
        try:
            account = register_family_account(request, facility_user.pk, form.cleaned_data)
            return redirect("family-account-detail", account_id=account.pk)
        except FamilyAccountError as exc:
            form.add_error(None, str(exc))
        except Exception:
            form.add_error(None, "アカウントと登録履歴を確定できませんでした。変更は保存されていません。")
    return render(request, "core/family_account_new.html", {
        "form": form,
        "facility_user": facility_user,
        "facility_status": derive_facility_user_status(facility_user),
    })


@require_http_methods(["GET", "POST"])
def family_account_detail(request, account_id):
    def result(success):
        if not _can(request, "FAMILY_ACCOUNT", "manage"):
            raise PermissionDenied("家族・本人アカウントの管理権限がありません。")
        response = render(request, "core/family_account_operation_result.html", {"success": success}, status=200 if success else 400)
        response["Cache-Control"] = "no-store, private"
        return response

    if request.method == "GET":
        _require_screen_permission(request, "FAMILY_ACCOUNT", "view")
    else:
        _require_screen_permission(request, "FAMILY_ACCOUNT", "manage")
        if request.POST.get("section") not in {"credential", "status"}:
            return result(False)

    can_view = _can(request, "FAMILY_ACCOUNT", "view")
    can_manage = _can(request, "FAMILY_ACCOUNT", "manage")
    account = SystemUser.objects.select_related("facility_user", "permission_role").filter(
        pk=account_id,
        account_type__in=(SystemUser.AccountType.FAMILY, SystemUser.AccountType.PERSON),
    ).first()
    if account is None:
        if request.method == "POST" and not can_view:
            return result(False)
        raise Http404("対象アカウントが見つかりません。")
    credential_form = FamilyCredentialManagementForm(initial={
        "credential_action": (
            "issue" if account.credential_status == SystemUser.CredentialStatus.NOT_ISSUED else "reissue"
        ),
        "recipient_category": account.account_type,
    })
    status_form = FamilyAccountStatusForm()
    if request.method == "POST":
        section = request.POST.get("section")
        if section == "credential":
            credential_form = FamilyCredentialManagementForm(request.POST)
            if credential_form.is_valid():
                try:
                    from core.services.credential_issuance import (
                        CredentialOperationError,
                        issue_family_credentials,
                        revoke_family_credentials,
                    )
                    action = credential_form.cleaned_data["credential_action"]
                    if action == "revoke":
                        revoke_family_credentials(request, account.pk, credential_form.to_evidence())
                    else:
                        issue_family_credentials(
                            request,
                            account.pk,
                            credential_form.to_evidence(),
                            reissue=(action == "reissue"),
                        )
                    if not _can(request, "FAMILY_ACCOUNT", "manage"):
                        raise PermissionDenied("家族・本人アカウントの管理権限がありません。")
                    if not _can(request, "FAMILY_ACCOUNT", "view"):
                        return result(True)
                    return redirect(f"{reverse('family-account-detail', args=(account.pk,))}?credential=updated")
                except CredentialOperationError as exc:
                    credential_form.add_error(None, str(exc))
                except Exception:
                    credential_form.add_error(None, "認証情報を安全に確定できませんでした。再送せず状態を確認してください。")
        elif section == "status":
            status_form = FamilyAccountStatusForm(request.POST)
            if status_form.is_valid():
                try:
                    change_family_account_status(
                        request,
                        account.pk,
                        action=status_form.cleaned_data["action"],
                        reason=status_form.cleaned_data["reason"],
                    )
                    if not _can(request, "FAMILY_ACCOUNT", "manage"):
                        raise PermissionDenied("家族・本人アカウントの管理権限がありません。")
                    if not _can(request, "FAMILY_ACCOUNT", "view"):
                        return result(True)
                    return redirect(f"{reverse('family-account-detail', args=(account.pk,))}?status=updated")
                except FamilyAccountError as exc:
                    status_form.add_error(None, str(exc))
                except Exception:
                    status_form.add_error(None, "状態とNo.29履歴を一体確定できませんでした。変更は保存されていません。")
        if not _can(request, "FAMILY_ACCOUNT", "manage"):
            raise PermissionDenied("家族・本人アカウントの管理権限がありません。")
        if not _can(request, "FAMILY_ACCOUNT", "view"):
            return result(False)

    facility_user = FacilityUser.objects.filter(pk=account.facility_user_id).first() if account.facility_user_id else None
    return render(request, "core/family_account_detail.html", {
        "account": account,
        "facility_user": facility_user,
        "facility_status": derive_facility_user_status(facility_user) if facility_user else "確認不可",
        "deadline_stopped": bool(facility_user and deadline_access_stopped(account, facility_user)),
        "can_view": can_view,
        "can_manage": can_manage,
        "credential_form": credential_form,
        "status_form": status_form,
        "credential_updated": request.GET.get("credential") == "updated",
        "status_updated": request.GET.get("status") == "updated",
    })


@require_POST
def facility_user_weekly_plan_new(request, facility_user_id):
    if not _can(request, "BASIC_WEEKLY_PLAN", "create"):
        raise PermissionDenied("基本利用曜日を登録する権限がありません。")
    if not _can(request, "CLIENT_MANAGE", "view"):
        raise PermissionDenied("施設利用者を参照する権限がありません。")
    facility_user = get_object_or_404(FacilityUser, pk=facility_user_id)
    action = request.POST.get("stage", "input")

    if action in {"edit", "confirm"}:
        try:
            payload = signing.loads(
                request.POST.get("review_token", ""), salt=WEEKLY_PLAN_REVIEW_SALT, max_age=900
            )
            if payload.get("facility_user_id") != facility_user.pk:
                raise signing.BadSignature("facility user mismatch")
            values = payload["values"]
        except (signing.BadSignature, KeyError, TypeError):
            return render(request, "core/facility_user_detail.html", {
                "is_new": False,
                **_facility_user_detail_context(
                    request, facility_user,
                    message="確認内容の有効期限が切れたか、内容を確認できません。最初から入力してください。",
                ),
            })

        form = WeeklyPlanInitialForm(values)
        if not form.is_valid():
            action = "input"
        elif action == "edit":
            return render(request, "core/facility_user_detail.html", {
                "is_new": False,
                **_facility_user_detail_context(request, facility_user, weekly_form=form),
            })
        else:
            review_form = WeeklyPlanReviewForm(
                request.POST,
                requires_all_empty=bool(form.empty_days),
                requires_mismatch=bool(form.mismatch_days),
            )
            if review_form.is_valid():
                try:
                    register_weekly_plan(request, facility_user, form.cleaned_data, initial_only=True)
                    return redirect("facility-user-detail", facility_user_id=facility_user.pk)
                except FacilityOperationError as exc:
                    form.add_error(None, str(exc))
                    return render(request, "core/facility_user_detail.html", {
                        "is_new": False,
                        **_facility_user_detail_context(request, facility_user, weekly_form=form, message=str(exc)),
                    })
            return render(request, "core/facility_user_detail.html", {
                "is_new": False,
                **_facility_user_detail_context(
                    request, facility_user, weekly_form=form, weekly_stage="review",
                    review_form=review_form, review_token=request.POST.get("review_token"),
                    review_values=form.cleaned_data,
                ),
            })

    form = WeeklyPlanInitialForm(request.POST)
    if form.is_valid():
        if facility_user.start_date is not None or WeeklyPlanVersion.objects.filter(facility_user=facility_user).exists():
            form.add_error(None, "初回登録条件を満たしません。最新状態を確認してください。")
        else:
            values = {
                key: value.isoformat() if hasattr(value, "isoformat") else value
                for key, value in form.cleaned_data.items()
            }
            token = signing.dumps(
                {"facility_user_id": facility_user.pk, "values": values}, salt=WEEKLY_PLAN_REVIEW_SALT
            )
            review_form = WeeklyPlanReviewForm(
                requires_all_empty=bool(form.empty_days),
                requires_mismatch=bool(form.mismatch_days),
            )
            return render(request, "core/facility_user_detail.html", {
                "is_new": False,
                **_facility_user_detail_context(
                    request, facility_user, weekly_form=form, weekly_stage="review",
                    review_form=review_form, review_token=token, review_values=form.cleaned_data,
                ),
            })
    return render(request, "core/facility_user_detail.html", {
        "is_new": False,
        **_facility_user_detail_context(
            request, facility_user, weekly_form=form,
            message="入力内容を確認してください。未選択の曜日は保存されません。",
        ),
    })

@require_POST
def facility_user_start_date(request, facility_user_id):
    if not _can(request, "CLIENT_MANAGE", "edit"):
        raise PermissionDenied("利用開始日を登録する権限がありません。")
    if not _can(request, "CLIENT_MANAGE", "view"):
        raise PermissionDenied("施設利用者を参照する権限がありません。")
    facility_user = get_object_or_404(FacilityUser, pk=facility_user_id)
    form = FacilityUserStartDateForm(request.POST)
    message = None
    if form.is_valid():
        try:
            register_facility_user_start_date(request, facility_user.pk, form.cleaned_data["start_date"])
            return redirect("facility-user-detail", facility_user_id=facility_user.pk)
        except FacilityUserOperationError as exc:
            form.add_error(None, str(exc))
            message = str(exc)
    else:
        message = "入力内容または同日付の曜日設定を確認してください。"
    facility_user.refresh_from_db()
    return render(request, "core/facility_user_detail.html", {
        "is_new": False,
        **_facility_user_detail_context(request, facility_user, start_form=form, message=message),
    })


@require_http_methods(["GET"])
def today_facility_users(request):
    if not _has_a1_access(request):
        raise PermissionDenied("A-1の日中業務を表示する権限がありません。")
    can_create_water = _can(request, "WATER_RECORD", "create")
    can_view_water = _can(request, "WATER_RECORD", "view")
    cup_ml = current_water_cup_ml()
    target_date = timezone.localdate()
    search_query = request.GET.get("q", "").strip()
    is_searching = bool(search_query)
    rows = []
    for facility_user in FacilityUser.objects.all().order_by("name_kana", "full_name", "pk"):
        if derive_facility_user_status(facility_user, target_date) != "利用中":
            continue
        visit = derive_daily_visit(facility_user, target_date)
        is_scheduled = visit.status in ("基本利用", "追加利用")
        matches_search = (
            search_query.casefold() in facility_user.full_name.casefold()
            or search_query.casefold() in facility_user.name_kana.casefold()
        )
        if (is_searching and not matches_search) or (not is_searching and not is_scheduled):
            continue
        summary = water_day_summary(facility_user, target_date) if can_view_water else None
        rows.append({
            "facility_user": facility_user,
            "visit_status": visit.status,
            "water_summary": summary,
            "water_token": issue_water_cup_token(actor_id=request.user.pk, facility_user_id=facility_user.pk)
            if can_create_water and cup_ml is not None else None,
            "can_access_health": _can(request, "HEALTH_RECORD", "view") or _can(request, "HEALTH_RECORD", "create"),
        })
    result_messages = {
        "saved": "水分1杯を記録しました。",
        "duplicate": "この送信操作は処理済みです。二重登録はしていません。",
        "error": "水分を記録できませんでした。対象利用者・利用期間・換算量設定を確認してください。",
    }
    return render(request, "core/today_facility_users.html", {
        "rows": rows,
        "is_searching": is_searching,
        "search_query": search_query,
        "today": target_date,
        "cup_ml": cup_ml,
        "can_create_water": can_create_water,
        "can_view_water": can_view_water,
        "can_view_health": _can(request, "HEALTH_RECORD", "view"),
        "can_create_health": _can(request, "HEALTH_RECORD", "create"),
        "can_access_insights": bool(allowed_insight_categories(request, "view") or
                                     allowed_insight_categories(request, "create")),
        "can_create_insights": bool(allowed_insight_categories(request, "create")),
        "can_access_activity_records": any(_can(request, "ACTIVITY_RECORD", op)
                                            for op in ("view", "create", "edit", "delete")),
        "can_access_activity_observations": any(
            _can(request, "ACTIVITY_OBSERVATION", operation)
            for operation in ("view", "create", "edit", "delete")
        ) or (_can(request, "ACTIVITY_OBSERVATION", "view")
              and _can(request, "ACTIVITY_OBSERVATION", "publish")),
        "can_access_photo_create": _can(request, "PHOTO_MANAGE", "create"),
        "can_access_bath_records": any(_can(request, "BATH_RECORD", operation)
                                        for operation in ("view", "create", "edit", "delete", "confirm", "publish")),
        "result_message": result_messages.get(request.GET.get("result")),
        "setting_message": "水分1杯の換算量が未設定または無効です。初回登録または設定確認を行ってください。" if cup_ml is None else None,
    })


@require_GET
def a1_user_records(request):
    raw_user_id = request.GET.get("facility_user_id", "").strip()
    if raw_user_id:
        try:
            facility_user_id = int(raw_user_id)
        except (TypeError, ValueError):
            raise PermissionDenied("対象利用者を確認できません。")
    else:
        facility_user_id = None

    raw_date = request.GET.get("target_date", "").strip()
    try:
        target_date = date.fromisoformat(raw_date) if raw_date else timezone.localdate()
    except (TypeError, ValueError):
        raise PermissionDenied("対象日を確認できません。")

    record_type = request.GET.get("record_type", "all") or "all"
    context = a1_user_records_context(
        request, facility_user_id=facility_user_id,
        target_date=target_date, record_type=record_type,
    )
    return render(request, "core/a1_user_records.html", context)


_FACILITY_CLOSED_OPERATION_ERRORS = frozenset({
    "施設が当日休業のため、健康測定を記録できません。",
    "施設が当日休業のため、健康記録を保存できません。",
    "施設が当日休業のため、水分を記録できません。",
    "施設が当日休業のため、食事記録を登録できません。",
    "施設が当日休業のため、記録を登録できません。",
})
_FACILITY_CLOSED_USER_MESSAGE = "施設休業日のため、記録できません。"
_HEALTH_ITEM_TOKEN_SALT = "project-a.health-measurement-item-ui"


def _issue_health_item_token(*, actor_id, facility_user_id, target_date, item):
    service_token = issue_health_measurement_token(
        actor_id=actor_id, facility_user_id=facility_user_id, target_date=target_date,
    )
    return signing.dumps({
        "actor_id": int(actor_id), "facility_user_id": int(facility_user_id),
        "target_date": target_date.isoformat(), "item": item,
        "service_token": service_token,
    }, salt=_HEALTH_ITEM_TOKEN_SALT)


def _decode_health_item_token(token, *, actor_id, facility_user_id, target_date, item):
    try:
        payload = signing.loads(token, salt=_HEALTH_ITEM_TOKEN_SALT, max_age=3600)
        if (payload.get("actor_id") != int(actor_id)
                or payload.get("facility_user_id") != int(facility_user_id)
                or payload.get("target_date") != target_date.isoformat()
                or payload.get("item") != item
                or not isinstance(payload.get("service_token"), str)):
            raise signing.BadSignature("item token binding mismatch")
        return payload["service_token"]
    except (signing.BadSignature, signing.SignatureExpired, KeyError, TypeError, ValueError) as exc:
        raise PermissionDenied("測定項目の確認情報が無効か期限切れです。画面を再読み込みしてください。") from exc


def _is_facility_closed_operation_error(error):
    """Recognize only known service rejections; never expose arbitrary exception text."""
    return str(error) in _FACILITY_CLOSED_OPERATION_ERRORS


@require_http_methods(["GET", "POST"])
def health_measurements(request, facility_user_id):
    can_view = _can(request, "HEALTH_RECORD", "view")
    can_create = _can(request, "HEALTH_RECORD", "create")
    can_edit = _can(request, "HEALTH_RECORD", "edit")
    can_delete = _can(request, "HEALTH_RECORD", "delete")
    can_confirm = _can(request, "HEALTH_RECORD", "confirm")
    if not (can_view or can_create or can_edit or can_delete or can_confirm):
        raise PermissionDenied("健康測定を利用する権限がありません。")

    raw_date = request.POST.get("target_date") if request.method == "POST" else request.GET.get("date")
    if raw_date:
        try:
            target_date = date.fromisoformat(raw_date)
        except (TypeError, ValueError):
            raise PermissionDenied("対象日を確認できません。")
    else:
        target_date = timezone.localdate()
    facility_user = get_object_or_404(FacilityUser, pk=facility_user_id)
    if derive_facility_user_status(facility_user, target_date) != "利用中":
        raise PermissionDenied("対象日はNo.4の利用可能期間外です。")

    item_fields = {
        "temperature": ("temperature",),
        "blood_pressure": ("systolic_blood_pressure", "diastolic_blood_pressure"),
        "pulse": ("pulse",),
        "oxygen_saturation": ("oxygen_saturation",),
        "weight": ("weight",),
        "height": ("height",),
    }
    item_labels = {
        "temperature": "体温", "blood_pressure": "血圧", "pulse": "脈拍",
        "oxygen_saturation": "SpO₂", "weight": "体重", "height": "身長",
    }
    item_tokens = {
        item: _issue_health_item_token(
            actor_id=request.user.pk, facility_user_id=facility_user.pk,
            target_date=target_date, item=item,
        ) for item in item_fields
    } if can_create else {}
    form = None
    active_measurement_item = ""
    token = None
    result_code = request.GET.get("result")
    message = {
        "saved": "健康測定を記録しました。",
        "duplicate": "この送信操作は処理済みです。二重登録はしていません。",
        "confirmed": "確定値を採用し、確認履歴を記録しました。",
        "confirm_error": "確認・採用できませんでした。画面を再読み込みして対象と権限を確認してください。",
        "error": "健康測定を記録できませんでした。権限・対象日・入力内容を確認してください。",
        "closed_day": _FACILITY_CLOSED_USER_MESSAGE,
        "operation_saved": "健康記録の操作を保存し、変更履歴を記録しました。",
        "operation_error": "操作を完了できませんでした。権限・対象・理由・最新状態を確認してください。",
        "note_saved": "健康記録の特記事項を保存しました。",
        "note_unchanged": "特記事項に変更はありません。",
    }.get(result_code)
    if result_code and result_code.startswith("saved_"):
        message = f"{item_labels.get(result_code[6:], '健康測定')}を記録しました。"

    if request.method == "POST":
        health_action = request.POST.get("health_action")
        if health_action == "register_measurement":
            if not can_create:
                raise PermissionDenied("健康測定を記録する権限がありません。")
            active_measurement_item = request.POST.get("measurement_item", "")
            selected_fields = item_fields.get(active_measurement_item)
            if selected_fields is None:
                raise PermissionDenied("測定項目を確認できません。")
            service_token = _decode_health_item_token(
                request.POST.get("health_token", ""), actor_id=request.user.pk,
                facility_user_id=facility_user.pk, target_date=target_date,
                item=active_measurement_item,
            )
            allowed_keys = {
                "csrfmiddlewaretoken", "target_date", "health_action", "measurement_item",
                "health_token", "measured_time", "measured_at", "selected_fields", *selected_fields,
            }
            submitted_selection = request.POST.getlist("selected_fields")
            selection_is_complete = (
                len(submitted_selection) == len(selected_fields)
                and set(submitted_selection) == set(selected_fields)
            )
            form = HealthMeasurementForm(request.POST, target_date=target_date)
            for field_name in set(HealthMeasurementForm.base_fields) - {"measured_at", "measured_time", *selected_fields}:
                form.fields.pop(field_name, None)
            unexpected_fields = set(request.POST.keys()) - allowed_keys
            is_valid_form = form.is_valid()
            if unexpected_fields:
                form.add_error(None, "選択した項目以外の測定値が含まれています。画面を再読み込みしてください。")
                is_valid_form = False
            if not selection_is_complete:
                form.add_error(None, "測定値をダイヤルまたは数値入力で明示的に選択してください。")
                is_valid_form = False
            if is_valid_form:
                values = {name: form.cleaned_data.get(name) for name in (
                    "temperature", "systolic_blood_pressure", "diastolic_blood_pressure",
                    "pulse", "oxygen_saturation", "weight", "height",
                )}
                measured_time = form.cleaned_data.get("measured_time")
                if measured_time is not None:
                    values["measured_at"] = timezone.make_aware(
                        datetime.combine(target_date, measured_time),
                        timezone.get_current_timezone(),
                    )
                else:
                    values["measured_at"] = form.cleaned_data["measured_at"]
                # Only the selected measurement (or the complete blood-pressure pair) may cross this boundary.
                if any(values.get(name) is not None for name in set(values) - set(selected_fields) - {"measured_at"}):
                    form.add_error(None, "選択した項目以外の測定値は登録できません。")
                else:
                    try:
                        result = register_health_measurement(
                            request, facility_user.pk, target_date, values,
                            service_token,
                        )
                        result_code = f"saved_{active_measurement_item}" if result.created else "duplicate"
                        return redirect(
                            f"/staff/facility-users/{facility_user.pk}/health/?date={target_date.isoformat()}&result={result_code}"
                        )
                    except HealthRecordOperationError as exc:
                        form.add_error(None, _FACILITY_CLOSED_USER_MESSAGE if _is_facility_closed_operation_error(exc) else str(exc))
            token = request.POST.get("health_token", "")
        if health_action == "save_special_note":
            note_form = HealthSpecialNoteForm(request.POST)
            if not note_form.is_valid():
                result_code = "operation_error"
            else:
                try:
                    result = save_health_special_note(
                        request,
                        facility_user_id=facility_user.pk,
                        target_date=target_date,
                        special_note=note_form.cleaned_data["special_note"],
                        token=request.POST.get("health_note_token", ""),
                    )
                    result_code = "note_saved" if result.changed else "note_unchanged"
                except HealthRecordOperationError as exc:
                    result_code = "closed_day" if _is_facility_closed_operation_error(exc) else "operation_error"
            if can_view:
                return redirect(f"/staff/facility-users/{facility_user.pk}/health/?date={target_date.isoformat()}&result={result_code}")
            return redirect("/staff/today/?result=health_saved")
        if health_action in {"correct_measurement", "replace_source", "release_source", "delete_measurement", "delete_health_record"}:
            if not can_view:
                raise PermissionDenied("健康記録を閲覧する権限がありません。")
            try:
                if health_action in {"release_source", "delete_measurement", "delete_health_record"} and request.POST.get("confirm_action") != "yes":
                    raise HealthRecordOperationError("確認チェックが必要です。")
                action_token = request.POST.get("operation_token", "")
                record = HealthRecord.objects.get(facility_user=facility_user, target_date=target_date)
                if health_action == "correct_measurement":
                    form = HealthMeasurementCorrectionForm(request.POST)
                    if not form.is_valid():
                        raise HealthRecordOperationError("訂正値を確認してください。")
                    correct_health_measurement(request, health_record_id=record.pk,
                        measurement_id=int(request.POST.get("measurement_id", "")), token=action_token,
                        values=form.cleaned_data, reason=form.cleaned_data.get("reason", ""))
                elif health_action == "replace_source":
                    change_health_measurement_source(request, health_record_id=record.pk,
                        measurement_id=int(request.POST.get("measurement_id", "")), group=request.POST.get("group", ""),
                        action="replace", token=action_token, replacement_id=int(request.POST.get("replacement_id", "")),
                        reason=request.POST.get("reason", ""))
                elif health_action == "release_source":
                    change_health_measurement_source(request, health_record_id=record.pk,
                        measurement_id=int(request.POST.get("measurement_id", "")), group=request.POST.get("group", ""),
                        action="release", token=action_token, reason=request.POST.get("reason", ""))
                elif health_action == "delete_measurement":
                    delete_health_measurement(request, health_record_id=record.pk,
                        measurement_id=int(request.POST.get("measurement_id", "")), token=action_token,
                        reason=request.POST.get("reason", ""))
                else:
                    delete_empty_health_record(request, health_record_id=record.pk, token=action_token,
                                               reason=request.POST.get("reason", ""))
                result_code = "operation_saved"
            except (HealthRecord.DoesNotExist, HealthMeasurementRecord.DoesNotExist, ValueError, HealthRecordOperationError):
                result_code = "operation_error"
            return redirect(f"/staff/facility-users/{facility_user.pk}/health/?date={target_date.isoformat()}&result={result_code}")
        if request.POST.get("health_action") == "bulk_adopt":
            if not can_view or not _can(request, "HEALTH_RECORD", "confirm"):
                raise PermissionDenied("健康記録を閲覧・確認する権限がありません。")
            selections = []
            try:
                for raw in request.POST.getlist("bulk_item"):
                    record_id, measurement_id, group, token = raw.split("|", 3)
                    selections.append((record_id, measurement_id, group, token))
                bulk_adopt_health_measurements(request, selections)
                result_code = "confirmed"
            except (ValueError, HealthRecordOperationError):
                result_code = "confirm_error"
            return redirect(f"/staff/facility-users/{facility_user.pk}/health/?date={target_date.isoformat()}&result={result_code}")
        if request.POST.get("health_action") == "adopt":
            if not can_view or not _can(request, "HEALTH_RECORD", "confirm"):
                raise PermissionDenied("健康記録を閲覧・確認する権限がありません。")
            try:
                record = HealthRecord.objects.get(facility_user=facility_user, target_date=target_date)
                adopt_health_measurement(
                    request, health_record_id=record.pk,
                    measurement_id=int(request.POST.get("measurement_id", "")),
                    group=request.POST.get("group", ""), token=request.POST.get("adoption_token", ""),
                    confirmation_comment=request.POST.get("confirmation_comment"),
                )
                result_code = "confirmed"
            except (HealthRecord.DoesNotExist, ValueError, HealthRecordOperationError):
                result_code = "confirm_error"
            return redirect(f"/staff/facility-users/{facility_user.pk}/health/?date={target_date.isoformat()}&result={result_code}")
        if health_action != "register_measurement" and health_action not in {
            "save_special_note", "correct_measurement", "replace_source", "release_source",
            "delete_measurement", "delete_health_record", "bulk_adopt", "adopt",
        }:
            raise PermissionDenied("健康測定の操作を確認できません。")

    history = health_measurements_for_day(facility_user, target_date) if can_view else ()
    thresholds = health_threshold_settings() if can_view else {}
    latest_values = {item: None for item in item_fields}
    latest_measurements = {}
    if can_view:
        for measurement in history:
            for item, fields in item_fields.items():
                if all(getattr(measurement, field) is not None for field in fields):
                    latest_values[item] = tuple(getattr(measurement, field) for field in fields)
                    latest_measurements[item] = measurement
    item_specs = [
        ("temperature", "体温", "℃", "core/staff-health/icons/temperature.svg", "primary"),
        ("blood_pressure", "血圧", "mmHg", "core/staff-health/icons/blood-pressure.svg", "primary"),
        ("pulse", "脈拍", "回/分", "core/staff-health/icons/pulse.svg", "primary"),
        ("oxygen_saturation", "SpO₂", "%", "core/staff-health/icons/spo2.svg", "primary"),
        ("weight", "体重", "kg", "core/staff-health/icons/weight.svg", "secondary"),
        ("height", "身長", "cm", "core/staff-health/icons/height.svg", "secondary"),
    ]
    measurement_cards = []
    for key, label, unit, icon, group in item_specs:
        latest = latest_values[key]
        display_value = "未測定"
        if latest is not None:
            display_value = "/".join(str(value) for value in latest) if key == "blood_pressure" else str(latest[0])
        flags = health_measurement_review_flags(latest_measurements[key], thresholds) if can_view and key in latest_measurements else ()
        review_group = {"temperature": "temperature", "blood_pressure": "blood_pressure", "pulse": "pulse", "oxygen_saturation": "oxygen_saturation"}.get(key)
        needs_review = review_group in flags if review_group else False
        measurement_cards.append({
            "key": key, "label": label, "unit": unit, "icon": icon, "group": group,
            "display_value": display_value, "is_measured": latest is not None,
            "needs_review": needs_review,
            "token": item_tokens.get(key),
        })
    health_record = HealthRecord.objects.filter(facility_user=facility_user, target_date=target_date).first() if can_view else None
    can_save_health_note = (
        (can_view and bool(health_record) and can_edit)
        or (can_create and (not can_view or health_record is None))
    )
    health_note_form = HealthSpecialNoteForm(
        initial={"special_note": health_record.special_note if health_record else ""}
    ) if can_save_health_note else None
    health_note_token = issue_health_special_note_token(
        actor_id=request.user.pk,
        facility_user_id=facility_user.pk,
        target_date=target_date,
        health_record=health_record if can_view else None,
    ) if can_save_health_note else None
    adoption_state = health_record_adoption_state(health_record) if can_view else None
    can_confirm = can_view and can_confirm
    measurement_rows = []
    bulk_candidates = []
    bulk_ineligible_reasons = []
    group_fields = {
        "temperature": ("temperature",),
        "blood_pressure": ("systolic_blood_pressure", "diastolic_blood_pressure"),
        "pulse": ("pulse",), "oxygen_saturation": ("oxygen_saturation",),
    }
    group_labels = {"temperature": "体温", "blood_pressure": "血圧", "pulse": "脈拍", "oxygen_saturation": "SpO₂"}
    source_fields = {
        "temperature": "confirmed_temperature_source_id", "blood_pressure": "confirmed_blood_pressure_source_id",
        "pulse": "confirmed_pulse_source_id", "oxygen_saturation": "confirmed_oxygen_saturation_source_id",
    }
    flag_labels = {"temperature": "体温", "blood_pressure": "血圧（収縮期・拡張期のいずれか）",
                   "pulse": "脈拍", "oxygen_saturation": "SpO₂"}
    for item in history:
        flags = health_measurement_review_flags(item, thresholds)
        measurement_rows.append({
            "item": item,
            "adoption_label": measurement_adoption_label(health_record, item),
            "review_flags": flags,
            "review_reasons": [flag_labels[flag] for flag in flags],
            "adoption_tokens": {
                group: issue_health_adoption_token(actor_id=request.user.pk, health_record=health_record,
                                                   measurement=item, group=group)
                for group, value_fields in {
                    "temperature": ("temperature",), "blood_pressure": ("systolic_blood_pressure", "diastolic_blood_pressure"),
                    "pulse": ("pulse",), "oxygen_saturation": ("oxygen_saturation",),
                }.items() if can_confirm and all(getattr(item, field) is not None for field in value_fields)
            },
            "operation_tokens": {
                operation: issue_health_record_operation_token(actor_id=request.user.pk, health_record=health_record,
                    measurement=item, operation=operation)
                for operation, allowed in (("correct", can_edit), ("delete_measurement", can_delete))
                if health_record and allowed
            },
            "source_operations": [
                {"group": group, "label": group_labels[group],
                 "replace_token": issue_health_record_operation_token(actor_id=request.user.pk, health_record=health_record,
                    measurement=item, operation="replace"),
                 "release_token": issue_health_record_operation_token(actor_id=request.user.pk, health_record=health_record,
                    measurement=item, operation="release"),
                 "replacements": [candidate for candidate in history if candidate.pk != item.pk and
                    all(getattr(candidate, field) is not None for field in group_fields[group])]
                }
                for group in source_fields if can_confirm and health_record and getattr(health_record, source_fields[group]) == item.pk
            ],
        })
        if can_confirm and health_record:
            for group, value_fields in group_fields.items():
                if (all(getattr(item, field) is not None for field in value_fields)
                        and group not in flags
                        and getattr(health_record, source_fields[group]) is None):
                    bulk_candidates.append({
                        "label": f"{timezone.localtime(item.measured_at):%H:%M} No.17 #{item.pk}・{group_labels[group]}",
                        "value": f"{health_record.pk}|{item.pk}|{group}|" + issue_health_adoption_token(
                            actor_id=request.user.pk, health_record=health_record, measurement=item, group=group
                        ),
                    })
    if can_confirm and health_record:
        any_measurement = list(history)
        for group, value_fields in group_fields.items():
            if getattr(health_record, source_fields[group]) is not None:
                bulk_ineligible_reasons.append(f"{group_labels[group]}：現在採用済みのため一括上書きしません")
            elif not any(all(getattr(row, field) is not None for field in value_fields) for row in any_measurement):
                bulk_ineligible_reasons.append(f"{group_labels[group]}：該当する測定値がありません")
            elif any(group in health_measurement_review_flags(row, thresholds) and all(
                    getattr(row, field) is not None for field in value_fields) for row in any_measurement):
                bulk_ineligible_reasons.append(f"{group_labels[group]}：基準値に該当する要確認値は一括対象外です")
    return render(request, "core/health_measurements.html", {
        "facility_user": facility_user,
        "target_date": target_date,
        "is_past_day": target_date < timezone.localdate(),
        "can_view_health": can_view,
        "can_create_health": can_create,
        "measurements": measurement_rows,
        "health_record": health_record,
        "adoption_state": adoption_state,
        "can_confirm_health": can_confirm,
        "bulk_candidates": bulk_candidates,
        "bulk_ineligible_reasons": bulk_ineligible_reasons,
        "form": form,
        "health_token": token,
        "measurement_cards": measurement_cards,
        "measurement_item_fields": item_fields,
        "active_measurement_item": active_measurement_item,
        "active_selected_fields": request.POST.getlist("selected_fields") if request.method == "POST" else (),
        "health_note_form": health_note_form,
        "health_note_token": health_note_token,
        "can_save_health_note": can_save_health_note,
        "message": message,
        "previous_date": target_date - timedelta(days=1),
        "next_date": target_date + timedelta(days=1),
        "today": timezone.localdate(),
        "now": timezone.localtime().replace(second=0, microsecond=0),
        "can_edit_health": can_view and can_edit,
        "can_delete_health": can_view and can_delete,
        "delete_health_record_token": issue_health_record_operation_token(actor_id=request.user.pk,
            health_record=health_record, measurement=None, operation="delete_health_record")
            if can_view and can_delete and health_record else None,
    })


@require_http_methods(["GET"])
def water_record_list(request, facility_user_id):
    can_view = _can(request, "WATER_RECORD", "view")
    can_create = _can(request, "WATER_RECORD", "create")
    if not (can_view or can_create):
        raise PermissionDenied("水分記録を閲覧または作成する権限がありません。")
    facility_user = get_object_or_404(FacilityUser, pk=facility_user_id)
    if derive_facility_user_status(facility_user, timezone.localdate()) != "利用中":
        raise PermissionDenied("本日のNo.4利用可能期間外の利用者記録は表示できません。")
    return render(request, "core/water_record_list.html", _water_record_page_context(
        request, facility_user, result_code=request.GET.get("result"),
    ))


def _water_record_page_context(request, facility_user, *, result_code=None, entry_form=None):
    can_view = _can(request, "WATER_RECORD", "view")
    can_create = _can(request, "WATER_RECORD", "create")
    cup_ml = current_water_cup_ml()
    summary = water_day_summary(facility_user) if can_view else None
    result_messages = {
        "saved": "水分1杯を記録しました。",
        "duplicate": "この送信操作は処理済みです。二重登録はしていません。",
        "cancelled": "水分記録1件を取り消しました。",
        "error": "水分記録を処理できませんでした。利用期間・換算量設定・権限を確認してください。",
        "entry_saved": "水分記録を登録しました。",
        "entry_duplicate": "この水分記録はすでに登録されています。",
        "entry_error": "水分記録を保存できませんでした。内容・利用期間・設定・権限を確認してください。",
        "closed_day": _FACILITY_CLOSED_USER_MESSAGE,
    }
    return {
        "facility_user": facility_user,
        "today": timezone.localdate(),
        "cup_ml": cup_ml,
        "summary": summary,
        "can_view_water": can_view,
        "can_create_water": can_create,
        "can_delete_water": _can(request, "WATER_RECORD", "delete"),
        "water_token": issue_water_cup_token(actor_id=request.user.pk, facility_user_id=facility_user.pk)
        if can_create and cup_ml is not None else None,
        "water_entry_token": issue_water_entry_token(
            actor_id=request.user.pk, facility_user_id=facility_user.pk,
        ) if can_create else None,
        "water_entry_form": entry_form or WaterRecordEntryForm(
            initial={"entry_type": WaterRecordEntryForm.ENTRY_NOTE_ONLY}
        ) if can_create else None,
        "result_message": result_messages.get(result_code),
        "setting_message": "水分1杯の換算量が未設定または無効です。換算量を設定するまで杯数記録はできません。" if cup_ml is None else None,
    }


@require_POST
def water_record_add(request, facility_user_id):
    if not _can(request, "WATER_RECORD", "create"):
        raise PermissionDenied("水分記録を作成する権限がありません。")
    if request.POST.get("record_action") == "create_entry":
        facility_user = get_object_or_404(FacilityUser, pk=facility_user_id)
        if derive_facility_user_status(facility_user, timezone.localdate()) != "利用中":
            raise PermissionDenied("本日のNo.4利用可能期間外の利用者記録は保存できません。")
        form = WaterRecordEntryForm(request.POST)
        result_code = "entry_error"
        if form.is_valid():
            try:
                result = register_water_entry(
                    request,
                    facility_user_id,
                    request.POST.get("water_entry_token", ""),
                    entry_type=form.cleaned_data["entry_type"],
                    cup_count=form.cleaned_data["cup_count"],
                    drink_type=form.cleaned_data["drink_type"],
                    special_note=form.cleaned_data["special_note"],
                )
                result_code = "entry_saved" if result.created else "entry_duplicate"
                return redirect(f"/staff/water-records/{facility_user_id}/?result={result_code}")
            except WaterRecordOperationError as exc:
                if _is_facility_closed_operation_error(exc):
                    result_code = "closed_day"
        return render(request, "core/water_record_list.html", _water_record_page_context(
            request, facility_user, result_code=result_code, entry_form=form,
        ))

    try:
        result = register_water_cup(request, facility_user_id, request.POST.get("water_token", ""))
        result_code = "saved" if result.created else "duplicate"
    except WaterRecordOperationError as exc:
        result_code = "closed_day" if _is_facility_closed_operation_error(exc) else "error"
    if _can(request, "WATER_RECORD", "view"):
        return redirect(f"/staff/water-records/{facility_user_id}/?result={result_code}")
    return redirect(f"/staff/today/?result={result_code}")


@require_POST
def water_record_cancel(request, facility_user_id, record_id):
    if not _can(request, "WATER_RECORD", "delete"):
        raise PermissionDenied("水分記録を取り消す権限がありません。")
    try:
        cancel_water_record(request, facility_user_id, record_id)
        result_code = "cancelled"
    except WaterRecordOperationError as exc:
        result_code = "closed_day" if _is_facility_closed_operation_error(exc) else "error"
    if _can(request, "WATER_RECORD", "view"):
        return redirect(f"/staff/water-records/{facility_user_id}/?result={result_code}")
    return redirect(f"/staff/today/?result={result_code}")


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
    search_keys = {"full_name", "name_kana", "position", "permission_role", "status"}
    explicit_search = "search_submitted" in request.GET or any(key in request.GET for key in search_keys)
    form_data = request.GET.copy()
    if not explicit_search:
        form_data.setlist("status", [SystemUser.AccountStatus.ENABLED])
    if "search_submitted" not in form_data:
        form_data["search_submitted"] = "1"
    form = StaffAccountListForm(form_data)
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
    sort_params = form_data.copy()
    sort_params["sort"] = "asc" if request.GET.get("sort") == "desc" else "desc"
    sort_params.pop("page", None)
    previous_params = form_data.copy()
    previous_params["page"] = str(page.previous_page_number()) if page.has_previous() else "1"
    next_params = form_data.copy()
    next_params["page"] = str(page.next_page_number()) if page.has_next() else str(page.number)
    return render(request, "core/staff_account_list.html", {
        "form": form,
        "page": page,
        "query": form_data,
        "explicit_search": explicit_search,
        "role_options": [
            {"role": role, "selected": str(role.pk) in form_data.getlist("permission_role")}
            for role in form.fields["permission_role"].queryset
        ],
        "sort_query": sort_params.urlencode(),
        "previous_query": previous_params.urlencode(),
        "next_query": next_params.urlencode(),
        "can_create": _can(request, "STAFF_ACCOUNT", "create"),
    })


@require_http_methods(["GET", "POST"])
def staff_account_new(request):
    _require_screen_permission(request, "STAFF_ACCOUNT", "create")
    can_view_staff = _can(request, "STAFF_ACCOUNT", "view")
    registration_data = request.POST.copy() if request.method == "POST" else None
    if registration_data is not None and not _safe_positive_model_pk(registration_data.get("permission_role", "")):
        registration_data["permission_role"] = ""
    form = StaffAccountForm(registration_data)
    candidates = []
    message = ""
    duplicate_modal_open = False
    if request.method == "POST" and form.is_valid():
        resolution = form.cleaned_data.get("duplicate_resolution") or None
        if can_view_staff and resolution == "same_person":
            candidates = list(find_duplicate_staff_candidates(form.cleaned_data))
            message = "同一人物と判断したため登録していません。既存アカウントの詳細を確認してください。"
            duplicate_modal_open = bool(candidates)
        elif can_view_staff and resolution == "undetermined":
            candidates = list(find_duplicate_staff_candidates(form.cleaned_data))
            message = "同一人物か判断できないため、登録を保留しました。"
            duplicate_modal_open = bool(candidates)
        else:
            try:
                user = create_staff_account(request, form.cleaned_data, duplicate_resolution=resolution)
                if _can(request, "STAFF_ACCOUNT", "view"):
                    return redirect("staff-account-detail", user_id=user.pk)
                return render(request, "core/staff_account_operation_result.html", {
                    "result_message": "職員アカウントの登録が完了しました。",
                    "can_create": _can(request, "STAFF_ACCOUNT", "create"),
                })
            except DuplicateStaffCandidates as exc:
                if can_view_staff:
                    candidates = exc.candidates
                    message = str(exc)
                    duplicate_modal_open = bool(candidates)
                else:
                    form.add_error(None, "入力内容について管理担当者による確認が必要です。管理担当者に確認を依頼してください。")
            except ManagementOperationError as exc:
                form.add_error(None, str(exc))
    role_summaries = []
    if request.method == "GET" or can_view_staff:
        from core.models import FunctionPermission
        permitted = FunctionPermission.PermissionValue.ALLOW
        for role in form.fields["permission_role"].queryset:
            function_codes = list(FunctionPermission.objects.filter(
                permission_role=role, view_permission=permitted,
            ).order_by("business_function").values_list("business_function", flat=True))
            functions = [STAFF_BUSINESS_FUNCTION_LABELS[code] for code in function_codes]
            role_summaries.append({"id": role.pk, "name": role.role_name, "description": role.description, "functions": functions})
    return render(request, "core/staff_account_detail.html", {
        "form": form,
        "is_new": True,
        "candidates": candidates,
        "candidate_message": message,
        "duplicate_modal_open": duplicate_modal_open,
        "role_summaries": role_summaries,
        "can_view_staff": can_view_staff,
        "can_create": True,
    })


@require_http_methods(["GET", "POST"])
def staff_account_detail(request, user_id):
    if request.method == "POST":
        action = request.POST.get("action", "")
        operation = "edit" if action == "save_basic" else "manage" if action in {
            "change_role", "initial_enable", "suspend", "resume", "credential", "confirm_in_person_delivery",
        } else None
        if operation is None:
            raise PermissionDenied("操作内容を確認できません。")
        _require_screen_permission(request, "STAFF_ACCOUNT", operation)
    _require_screen_permission(request, "STAFF_ACCOUNT", "view")
    if user_id > 9223372036854775807:
        raise Http404
    user = get_object_or_404(
        SystemUser.objects.select_related("permission_role"),
        pk=user_id,
        account_type=SystemUser.AccountType.STAFF,
    )
    is_self = user.pk == request.user.pk
    if request.method == "POST" and is_self and request.POST.get("action") in {
        "change_role", "suspend", "credential", "confirm_in_person_delivery",
    }:
        raise PermissionDenied("自分自身に対するこの管理操作はできません。")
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
    credential_action_choices = staff_credential_action_choices(user)
    credential_form = StaffCredentialManagementForm(action_choices=credential_action_choices)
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
                    mark_staff_session_activity(request)
                    message = "職員情報を保存しました。"
            elif action == "change_role":
                role_data = request.POST.copy()
                safe_role_value = _safe_positive_model_pk(role_data.get("permission_role", ""))
                if not safe_role_value:
                    role_data["permission_role"] = ""
                role_form = StaffRoleAssignmentForm(role_data)
                if not safe_role_value:
                    role_form.add_error("permission_role", "変更先ロールを確認できません。")
                if role_form.is_valid():
                    user = change_staff_role(
                        request, user.pk, role_form.cleaned_data["permission_role"].pk,
                        reason=role_form.cleaned_data["reason"],
                        expected_updated_at=role_form.cleaned_data["expected_updated_at"],
                    )
                    mark_staff_session_activity(request)
                    message = "権限ロールを変更しました。"
            elif action in {"initial_enable", "suspend", "resume"}:
                reason_form = ReasonForm(request.POST)
                if reason_form.is_valid():
                    set_staff_status(
                        request, user.pk, enabled=(action != "suspend"),
                        reason=("" if action == "initial_enable" else reason_form.cleaned_data["reason"]),
                        expected_updated_at=reason_form.cleaned_data["expected_updated_at"],
                    )
                    mark_staff_session_activity(request)
                    message = "職員アカウントの状態を変更しました。"
            elif action == "credential":
                credential_form = StaffCredentialManagementForm(
                    request.POST,
                    action_choices=staff_credential_action_choices(user),
                )
                if credential_form.is_valid():
                    evidence = credential_form.to_evidence()
                    if credential_form.cleaned_data["credential_action"] == "revoke":
                        result = revoke_credentials(request, user.pk, evidence)
                        mark_staff_session_activity(request)
                        message = f"認証情報を失効しました（状態：{result['credential_status']}）。"
                    elif not user.email.strip():
                        result = prepare_staff_credentials_for_in_person(
                            request,
                            user.pk,
                            evidence,
                            reissue=credential_form.cleaned_data["credential_action"] == "reissue",
                        )
                        one_time_credentials = result
                        mark_staff_session_activity(request)
                        delivery_confirm_form = InPersonDeliveryConfirmationForm(initial={
                            "issuance_id": result["issuance_id"],
                        })
                        message = "発行準備が確定しました。対面交付を完了し、最後の確認を行うまで認証は有効になりません。"
                    else:
                        result = issue_credentials(
                            request, user.pk, evidence,
                            reissue=credential_form.cleaned_data["credential_action"] == "reissue",
                        )
                        mark_staff_session_activity(request)
                        message = f"認証情報発行処理の結果を確認してください（状態：{result['credential_status']}）。"
            elif action == "confirm_in_person_delivery":
                delivery_confirm_form = InPersonDeliveryConfirmationForm(request.POST)
                if delivery_confirm_form.is_valid():
                    result = confirm_staff_in_person_delivery(
                        request,
                        user.pk,
                        delivery_confirm_form.cleaned_data["issuance_id"],
                    )
                    mark_staff_session_activity(request)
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
    role_selection_error = ""
    if request.method == "POST" and request.POST.get("action") == "change_role":
        selected_role = role_form.cleaned_data.get("permission_role") if role_form.is_valid() else None
    elif "permission_role" in request.GET:
        raw_role_id = request.GET.get("permission_role", "")
        if _safe_positive_model_pk(raw_role_id):
            selected_role = PermissionRole.objects.filter(
                pk=int(raw_role_id), target_account_group=PermissionRole.AccountGroup.STAFF,
                status=PermissionRole.Status.ENABLED,
            ).first()
        else:
            selected_role = None
        if selected_role is None:
            role_selection_error = "変更先ロールを確認できません。"
    else:
        selected_role = user.permission_role
    if selected_role and not role_form.is_bound:
        role_form.initial["permission_role"] = selected_role.pk
    current_rights = list(FunctionPermission.objects.filter(permission_role=user.permission_role).order_by("business_function"))
    current_role_function_codes = list(FunctionPermission.objects.filter(
        permission_role=user.permission_role,
        view_permission=FunctionPermission.PermissionValue.ALLOW,
    ).order_by("business_function").values_list("business_function", flat=True))
    current_role_functions = [STAFF_BUSINESS_FUNCTION_LABELS[code] for code in current_role_function_codes]
    selected_rights = list(FunctionPermission.objects.filter(permission_role=selected_role).order_by("business_function")) if selected_role else []
    role_comparison = [
        {
            **change,
            "business_function_label": STAFF_BUSINESS_FUNCTION_LABELS[change["business_function"]],
            "increased_labels": [STAFF_PERMISSION_OPERATION_LABELS[field] for field in change["increased"]],
            "decreased_labels": [STAFF_PERMISSION_OPERATION_LABELS[field] for field in change["decreased"]],
        }
        for change in _permission_difference(current_rights, selected_rights)
    ]
    try:
        was_enabled = _staff_status_history(user)
    except ManagementOperationError:
        was_enabled = None
    expanded_panel = ""
    if request.method == "POST":
        expanded_panel = {
            "save_basic": "basic", "change_role": "role", "credential": "credential",
            "confirm_in_person_delivery": "credential", "initial_enable": "status",
            "suspend": "status", "resume": "status",
        }.get(request.POST.get("action", ""), "")
    if role_selection_error or (role_form.is_bound and role_form.errors) or role_comparison:
        expanded_panel = "role"
    response = render(request, "core/staff_account_detail.html", {
        "user": user,
        "basic_form": basic_form,
        "role_form": role_form,
        "selected_role": selected_role,
        "role_comparison": role_comparison,
        "current_role_functions": current_role_functions,
        "expanded_panel": expanded_panel,
        "role_selection_error": role_selection_error,
        "version_token": user.updated_at.isoformat(),
        "can_edit": _can(request, "STAFF_ACCOUNT", "edit"),
        "can_manage": _can(request, "STAFF_ACCOUNT", "manage"),
        "can_view_roles": _can(request, "ROLE_MANAGE", "view"),
        "can_view_operation_history": _can(request, "OPERATION_HISTORY_VIEW", "view"),
        "was_enabled": was_enabled,
        "message": message,
        "message_level": message_level,
        "can_manage_credentials": _can(request, "STAFF_ACCOUNT", "manage"),
        "is_self": is_self,
        "credential_action_choices": credential_action_choices,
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
    form_data = request.GET.copy()
    if "group" not in form_data:
        form_data["group"] = StaffRoleListForm.GROUP_STAFF
    raw_statuses = request.GET.getlist("status")
    if not raw_statuses or raw_statuses == [""]:
        # Keep the initial choice and result unfiltered unless status is explicit.
        form_data["status"] = StaffRoleListForm.STATUS_ALL
    elif len(raw_statuses) > 1:
        legacy_statuses = set(raw_statuses)
        valid_statuses = {value for value, _label in PermissionRole.Status.choices}
        if legacy_statuses == valid_statuses:
            form_data["status"] = StaffRoleListForm.STATUS_ALL
        elif len(legacy_statuses) == 1:
            form_data["status"] = raw_statuses[-1]
        else:
            form_data["status"] = "__invalid_legacy_status__"
    form = StaffRoleListForm(form_data)
    roles = PermissionRole.objects.all().annotate()
    if form.is_valid():
        name = form.cleaned_data["name"]
        group = form.cleaned_data["group"]
        status = form.cleaned_data["status"]
        if group != StaffRoleListForm.GROUP_ALL:
            if group == StaffRoleListForm.GROUP_STAFF:
                group = PermissionRole.AccountGroup.STAFF
            roles = roles.filter(target_account_group=group)
        if status != StaffRoleListForm.STATUS_ALL:
            roles = roles.filter(status=status)
        if name:
            roles = roles.filter(role_name__icontains=name)
        roles = roles.order_by("role_name", "pk")
    else:
        roles = roles.none()
    page = Paginator(roles, 50).get_page(request.GET.get("page"))
    for role in page.object_list:
        if role.target_account_group == PermissionRole.AccountGroup.STAFF:
            role.group_label = "職員系"
            role.assignment_count = role.system_users.filter(
                account_type=SystemUser.AccountType.STAFF,
            ).count()
            role.enabled_staff_count = role.system_users.filter(
                account_type=SystemUser.AccountType.STAFF,
                account_status=SystemUser.AccountStatus.ENABLED,
            ).count()
        else:
            role.group_label = "家族・本人系"
            role.assignment_count = role.system_users.filter(
                account_type__in=(SystemUser.AccountType.FAMILY, SystemUser.AccountType.PERSON),
            ).count()
            role.enabled_staff_count = None
        role.is_family_fixed = (
            role.target_account_group == PermissionRole.AccountGroup.FAMILY_AND_PERSON
            and role.role_name == "家族・本人"
        )
    return render(request, "core/staff_role_list.html", {
        "form": form,
        "page": page,
        "query": request.GET,
        "can_create": _can(request, "ROLE_MANAGE", "create"),
    })


@require_http_methods(["GET", "POST"])
def staff_role_new(request):
    _require_screen_permission(request, "ROLE_MANAGE", "create")
    success_key = "staff_role_create_success"
    if request.method == "GET" and request.session.pop(success_key, False) and not _can(request, "ROLE_MANAGE", "view"):
        return render(request, "core/staff_role_detail.html", {
            "is_result": True,
            "result_message": "権限ロールの登録が正常に完了しました。",
            "can_create": True,
        })
    form = StaffRoleForm(request.POST or None)
    message = ""
    if request.method == "POST" and form.is_valid():
        if not form.cleaned_data["confirm_change"]:
            form.add_error(None, "ロール名・説明・初期状態を確認してから登録してください。")
        else:
            try:
                role = create_staff_role(request, form.cleaned_data)
                if _can(request, "ROLE_MANAGE", "view"):
                    return redirect("staff-role-detail", role_id=role.pk)
                request.session[success_key] = True
                return redirect("staff-role-new")
            except ManagementOperationError as exc:
                form.add_error(None, str(exc))
    return render(request, "core/staff_role_detail.html", {
        "is_new": True,
        "form": form,
        "message": message,
        "can_edit": False,
        "can_manage": False,
        "can_view_roles": _can(request, "ROLE_MANAGE", "view"),
    })


@require_http_methods(["GET", "POST"])
def staff_role_detail(request, role_id):
    _require_screen_permission(request, "ROLE_MANAGE", "view")
    if request.method == "POST":
        action = request.POST.get("action", "")
        if action == "save_role":
            _require_screen_permission(request, "ROLE_MANAGE", "edit")
        elif action in {"role_enable", "role_disable", "role_reactivate", "save_permissions"}:
            _require_screen_permission(request, "ROLE_MANAGE", "manage")
    role = get_object_or_404(PermissionRole, pk=role_id)
    message = ""
    message_level = "info"
    def fresh_role_forms(current_role):
        current_version = current_role.updated_at.isoformat()
        return (
            StaffRoleForm(initial={
                "role_name": current_role.role_name,
                "description": current_role.description,
                "expected_updated_at": current_version,
            }),
            ReasonForm(initial={"expected_updated_at": current_version}),
            RolePermissionForm(initial={"permission_version": role_permission_version(current_role)}),
        )

    role_form, status_form, permission_form = fresh_role_forms(role)
    current_rows = list(FunctionPermission.objects.filter(permission_role=role).order_by("business_function"))
    state_action = ""
    save_succeeded = False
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
                    save_succeeded = True
            elif action in {"role_enable", "role_disable", "role_reactivate"}:
                state_action = action
                status_form = ReasonForm(request.POST)
                if status_form.is_valid():
                    role = set_staff_role_status(
                        request, role.pk, enabled=action in {"role_enable", "role_reactivate"},
                        reason=status_form.cleaned_data["reason"],
                        expected_updated_at=status_form.cleaned_data["expected_updated_at"],
                    )
                    message = "ロール状態を変更しました。"
                    save_succeeded = True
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
                    save_succeeded = True
            else:
                raise ManagementOperationError("操作内容を確認できません。")
        except ManagementOperationError as exc:
            message = str(exc)
            message_level = "error"
        role.refresh_from_db()
        if save_succeeded:
            role_form, status_form, permission_form = fresh_role_forms(role)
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
        row = permission_map.get(code)
        matrix.append({
            "code": code,
            "label": STAFF_BUSINESS_FUNCTION_LABELS.get(code, code),
            "row": row,
            "applicable": APPLICABLE_OPERATIONS.get(code, frozenset()),
            "fields": [{
                "name": field,
                "label": labels[field],
                "bound": permission_form[f"{code}__{field}"],
                "value": getattr(row, field) if row else None,
                "applicable": field in APPLICABLE_OPERATIONS.get(code, frozenset()),
            } for field in OPERATION_FIELDS],
        })
    try:
        from core.services.staff_account_management import _role_was_enabled

        was_enabled = _role_was_enabled(role)
    except ManagementOperationError:
        was_enabled = None
    is_family_role = role.target_account_group == PermissionRole.AccountGroup.FAMILY_AND_PERSON
    fixed_permissions_valid = False
    if is_family_role:
        from core.services.family_roles import get_valid_family_role

        valid_family_role = get_valid_family_role()
        fixed_permissions_valid = bool(valid_family_role and valid_family_role.pk == role.pk)
        assignment_count = role.system_users.filter(
            account_type__in=(SystemUser.AccountType.FAMILY, SystemUser.AccountType.PERSON),
        ).count()
        enabled_staff_count = None
    else:
        assignment_count = role.system_users.filter(account_type=SystemUser.AccountType.STAFF).count()
        enabled_staff_count = role.system_users.filter(
            account_type=SystemUser.AccountType.STAFF,
            account_status=SystemUser.AccountStatus.ENABLED,
        ).count()
    all_permissions_exist = (
        len(rows) == len(FUNCTION_CODES)
        and {row.business_function for row in rows} == set(FUNCTION_CODES)
    )
    if is_family_role:
        all_permissions_exist = fixed_permissions_valid
    permission_edit_mode = (
        request.method == "POST"
        and request.POST.get("action") == "save_permissions"
        and permission_form.is_bound
        and message_level == "error"
    )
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
        "operation_labels": tuple(STAFF_PERMISSION_OPERATION_LABELS.values()),
        "assignment_count": assignment_count,
        "enabled_staff_count": enabled_staff_count,
        "can_edit": _can(request, "ROLE_MANAGE", "edit") and role.target_account_group == PermissionRole.AccountGroup.STAFF,
        "can_manage": _can(request, "ROLE_MANAGE", "manage") and role.target_account_group == PermissionRole.AccountGroup.STAFF,
        "can_view_staff": _can(request, "STAFF_ACCOUNT", "view"),
        "can_view_operation_history": _can(request, "OPERATION_HISTORY_VIEW", "view"),
        "was_enabled": was_enabled,
        "message": message,
        "message_level": message_level,
        "all_permissions_exist": all_permissions_exist,
        "is_family_role": is_family_role,
        "fixed_permissions_valid": fixed_permissions_valid,
        "permission_edit_mode": permission_edit_mode,
        "state_action": state_action or (request.POST.get("action", "") if request.method == "POST" else ""),
        "version_token": role.updated_at.isoformat(),
        "permission_version": role_permission_version(role),
    })


def _meal_menu_page_context(request, *, target_date, can_view, can_create, can_edit, can_delete,
                            form=None, message=None, existing_menu_id=None):
    raw_month = request.GET.get("month") or target_date.strftime("%Y-%m")
    try:
        if len(raw_month) != 7 or raw_month[4] != "-":
            raise ValueError
        month_start = date.fromisoformat(raw_month + "-01")
        target_month = month_start.strftime("%Y-%m")
    except (TypeError, ValueError):
        target_month = target_date.strftime("%Y-%m")
        month_start = target_date.replace(day=1)
    rows = []
    month_days = []
    if can_view:
        type_order = {value: index for index, (value, _label) in enumerate(MealMenu.MealType.choices)}
        menus = sorted(list(list_meal_menus(target_date)), key=lambda item: (type_order[item.meal_type], item.pk))
        rows = [{
            "item": item,
            "edit_token": issue_meal_menu_record_token(actor_id=request.user.pk, meal_menu=item, operation="edit")
                if can_edit else None,
            "delete_token": issue_meal_menu_record_token(actor_id=request.user.pk, meal_menu=item, operation="delete")
                if can_delete else None,
        } for item in menus]
        last_day = calendar.monthrange(month_start.year, month_start.month)[1]
        start_date = month_start
        end_date = month_start.replace(day=last_day)
        month_menus = MealMenu.objects.filter(target_date__gte=start_date, target_date__lte=end_date).order_by("target_date", "meal_type")
        per_day = {}
        for item in month_menus:
            per_day.setdefault(item.target_date, []).append(item)
        for week in calendar.Calendar(firstweekday=6).monthdatescalendar(month_start.year, month_start.month):
            month_days.append([{
                "date": day,
                "in_month": day.month == month_start.month,
                "items": per_day.get(day, []),
                "selected": day == target_date,
            } for day in week])
    if form is None and can_create:
        form = MealMenuCreateForm()
    return {
        "target_date": target_date,
        "target_month": target_month,
        "month_days": month_days,
        "can_view_sources": can_view,
        "can_create_sources": can_create,
        "can_view_meal_menus": can_view,
        "can_create_meal_menus": can_create,
        "can_edit_meal_menus": can_edit,
        "can_delete_meal_menus": can_delete,
        "menus": rows,
        "form": form,
        "create_token": issue_meal_menu_create_token(actor_id=request.user.pk, target_date=target_date)
            if can_create else None,
        "message": message,
        "existing_menu_id": existing_menu_id,
        "meal_types": MealMenu.MealType.choices,
        "ai_mock_ui_enabled": _meal_menu_ai_mock_ui_enabled() and can_create,
    }


MEAL_MENU_AI_MOCK_SESSION_KEY = "meal_menu_ai_mock_reviews_v1"
MEAL_MENU_AI_MOCK_SALT = "project-a.meal-menu-ai-mock-review"
MEAL_MENU_AI_MOCK_MAX_AGE = 1800


def _meal_menu_ai_mock_ui_enabled():
    return bool(settings.DEBUG and os.environ.get("PROJECT_A_ENABLE_MEAL_MENU_AI_MOCK_UI") == "1")


def _require_meal_menu_ai_mock_ui():
    if not _meal_menu_ai_mock_ui_enabled():
        raise Http404("開発用の模擬候補画面は無効です。")


def _meal_menu_ai_mock_source_request(request, source_id):
    if not _can(request, "MEAL_MENU", "view"):
        raise PermissionDenied("献立表資料を参照する権限がありません。")
    try:
        source, handle = open_meal_menu_source(request, source_id=source_id)
    except MealMenuSourceError as exc:
        raise Http404("献立表原本を確認できません。") from exc
    extension = Path(source.original_file_reference).suffix.lower()
    formats = {".pdf": "pdf", ".jpg": "jpeg", ".jpeg": "jpeg", ".png": "png"}
    if source.registration_method == MealMenuSource.RegistrationMethod.CSV or extension not in formats:
        handle.close()
        raise Http404("模擬候補確認の対象外形式です。")
    try:
        original_bytes = handle.read()
    finally:
        handle.close()
    if not original_bytes:
        raise Http404("献立表原本が空です。")
    filename = source.document_name
    if Path(filename).suffix.lower() not in formats:
        filename = f"{filename}{extension}"
    from core.services.meal_menu_ai_interface import MealMenuReadRequest
    return source, MealMenuReadRequest(
        original_bytes=original_bytes,
        filename=filename,
        file_format=formats[extension],
        target_month=source.target_month,
    )


def _meal_menu_ai_mock_response(target_month):
    # This fixed demonstration output is deliberately incomplete and must be
    # corrected against the original. It is never produced by an AI service.
    payload = {"records": [{
        "target_date": None,
        "meal_type": None,
        "menu_content": None,
        "notes": None,
        "needs_review": True,
        "review_reason": "これは固定の模擬応答です。原本を目視して食事区分と料理内容を入力してください。",
    }]}
    return {
        "status": "completed",
        "output": [{"type": "message", "status": "completed", "content": [{
            "type": "output_text", "text": json.dumps(payload, ensure_ascii=False),
        }]}],
    }


def _meal_menu_ai_mock_serialize_review(review):
    return [{
        "target_date": row.check.candidate.target_date.isoformat()
            if isinstance(row.check.candidate.target_date, date) else None,
        "meal_type": row.check.candidate.meal_type,
        "menu_content": row.check.candidate.menu_content,
        "notes": row.check.candidate.notes,
        "review_required": row.check.candidate.review.required,
        "review_reason": row.check.candidate.review.reason,
        "disposition": row.disposition,
        "duplicate_action": row.duplicate_action,
    } for row in review.rows]


def _meal_menu_ai_mock_build_review(request, source, state):
    from datetime import date as date_type
    from core.services.meal_menu_ai_interface import MealMenuCandidate, MealMenuReviewInfo
    from core.services.meal_menu_ai_review import prepare_candidate_review, set_candidate_choice

    candidates = []
    for row in state.get("rows", []):
        raw_date = row.get("target_date")
        try:
            target_date = date_type.fromisoformat(raw_date) if raw_date else None
        except (TypeError, ValueError):
            target_date = None
        candidates.append(MealMenuCandidate(
            target_date=target_date,
            meal_type=row.get("meal_type"),
            menu_content=row.get("menu_content"),
            notes=row.get("notes"),
            review=MealMenuReviewInfo(
                required=bool(row.get("review_required")),
                reason=row.get("review_reason"),
            ),
        ))
    review = prepare_candidate_review(request, tuple(candidates), target_month=source.target_month)
    for index, row in enumerate(state.get("rows", [])):
        review = set_candidate_choice(
            review, index,
            disposition=row.get("disposition", "include"),
            duplicate_action=row.get("duplicate_action"),
        )
    return review


def _meal_menu_ai_mock_render(request, source, state, *, error=None):
    review = _meal_menu_ai_mock_build_review(request, source, state)
    return render(request, "core/meal_menu_ai_mock_review.html", {
        "source": source,
        "state": state,
        "review": review,
        "mock_label": "固定の模擬応答です。実AIは原本を解析していません。原本を目視確認して修正してください。",
        "review_url": reverse("meal-menu-ai-mock-review", args=(source.pk, state["review_id"])),
        "original_url": reverse("meal-menu-source-file", args=(source.pk,)),
        "meal_types": MealMenu.MealType.choices,
        "can_revise_candidates": _can(request, "MEAL_MENU", "create"),
        "can_create": _can(request, "MEAL_MENU", "create"),
        "error": error,
    })


@require_GET
def meal_menu_ai_mock_start(request, source_id):
    _require_meal_menu_ai_mock_ui()
    source, source_request = _meal_menu_ai_mock_source_request(request, source_id)
    from core.services.meal_menu_ai_api import prepare_review_from_mock_response
    from core.services.meal_menu_ai_review import MealMenuAIReviewError
    try:
        preparation = prepare_review_from_mock_response(
            source_request,
            review_request=request,
            response=_meal_menu_ai_mock_response(source.target_month),
        )
    except (MealMenuAIReviewError, ValueError) as exc:
        raise Http404("模擬候補を準備できません。") from exc
    review_id = uuid.uuid4().hex
    token = signing.dumps({
        "review_id": review_id, "source_id": source.pk, "actor_id": request.user.pk,
    }, salt=MEAL_MENU_AI_MOCK_SALT)
    state = {
        "review_id": review_id,
        "source_id": source.pk,
        "actor_id": request.user.pk,
        "token": token,
        "target_month": source.target_month,
        "confirmed": False,
        "rows": _meal_menu_ai_mock_serialize_review(preparation.review),
    }
    session_reviews = request.session.get(MEAL_MENU_AI_MOCK_SESSION_KEY, {})
    session_reviews[review_id] = state
    request.session[MEAL_MENU_AI_MOCK_SESSION_KEY] = session_reviews
    request.session.set_expiry(MEAL_MENU_AI_MOCK_MAX_AGE)
    return redirect("meal-menu-ai-mock-review", source_id=source.pk, review_id=review_id)


def _meal_menu_ai_mock_state(request, source_id, review_id):
    _require_meal_menu_ai_mock_ui()
    session_reviews = request.session.get(MEAL_MENU_AI_MOCK_SESSION_KEY, {})
    state = session_reviews.get(review_id) if isinstance(session_reviews, dict) else None
    if (not isinstance(state, dict) or state.get("source_id") != source_id
            or state.get("actor_id") != request.user.pk):
        raise Http404("候補確認が期限切れか、職員・原本が一致しません。")
    try:
        signed = signing.loads(
            request.POST.get("review_token", state.get("token", "")) if request.method == "POST"
            else state.get("token", ""),
            salt=MEAL_MENU_AI_MOCK_SALT,
            max_age=MEAL_MENU_AI_MOCK_MAX_AGE,
        )
    except signing.BadSignature as exc:
        raise Http404("候補確認の識別情報を確認できません。") from exc
    if signed != {"review_id": review_id, "source_id": source_id, "actor_id": request.user.pk}:
        raise Http404("候補確認の識別情報が一致しません。")
    try:
        source = get_meal_menu_source(request, source_id=source_id)
    except MealMenuSourceError as exc:
        raise Http404("献立表原本を確認できません。") from exc
    if source.target_month != state.get("target_month"):
        raise Http404("候補確認の対象月が一致しません。")
    return source, state, session_reviews


@require_http_methods(["GET", "POST"])
def meal_menu_ai_mock_review(request, source_id, review_id):
    from core.services.meal_menu_ai_review import (
        MealMenuAIReviewError, confirm_candidate_review, revise_candidate, set_candidate_choice,
    )
    source, state, session_reviews = _meal_menu_ai_mock_state(request, source_id, review_id)
    if request.method == "GET":
        return _meal_menu_ai_mock_render(request, source, state)
    action = request.POST.get("action")
    if action in ("revise", "confirm") and not _can(request, "MEAL_MENU", "create"):
        raise PermissionDenied("献立候補を修正・確認する権限がありません。")
    try:
        review = _meal_menu_ai_mock_build_review(request, source, state)
        if action in ("revise", "confirm"):
            for index in range(len(review.rows)):
                raw_date = request.POST.get(f"target_date_{index}", "").strip()
                target_date = date.fromisoformat(raw_date) if raw_date else None
                meal_type = request.POST.get(f"meal_type_{index}", "") or None
                if meal_type not in MealMenu.MealType.values and meal_type is not None:
                    raise MealMenuAIReviewError("食事区分を選択してください。")
                review = revise_candidate(
                    review, index,
                    target_date=target_date,
                    meal_type=meal_type,
                    menu_content=request.POST.get(f"menu_content_{index}", ""),
                    notes=request.POST.get(f"notes_{index}", ""),
                    acknowledge_review=request.POST.get(f"acknowledge_review_{index}") == "yes",
                )
                disposition = request.POST.get(f"disposition_{index}", "include")
                duplicate_action = request.POST.get(f"duplicate_action_{index}") or None
                review = set_candidate_choice(
                    review, index, disposition=disposition, duplicate_action=duplicate_action,
                )
            state["rows"] = _meal_menu_ai_mock_serialize_review(review)
            state["confirmed"] = False
        if action == "confirm":
            review = confirm_candidate_review(review)
            state["confirmed"] = True
        elif action == "edit":
            state["confirmed"] = False
        elif action != "revise":
            raise MealMenuAIReviewError("操作を選択してください。")
    except (MealMenuAIReviewError, ValueError) as exc:
        return _meal_menu_ai_mock_render(request, source, state, error=str(exc))
    session_reviews[review_id] = state
    request.session[MEAL_MENU_AI_MOCK_SESSION_KEY] = session_reviews
    return _meal_menu_ai_mock_render(request, source, state)


@require_POST
def meal_menu_ai_mock_finalize(request, source_id, review_id):
    from core.services.meal_menu_ai_review import (
        MealMenuAIReviewError, confirm_candidate_review, finalize_candidate_review,
    )
    source, state, session_reviews = _meal_menu_ai_mock_state(request, source_id, review_id)
    if not _can(request, "MEAL_MENU", "create"):
        raise PermissionDenied("食事メニューを確定登録する権限がありません。")
    if not state.get("confirmed"):
        return _meal_menu_ai_mock_render(request, source, state, error="確定前に［確認完了］を行ってください。")
    try:
        review = confirm_candidate_review(_meal_menu_ai_mock_build_review(request, source, state))
        result = finalize_candidate_review(
            request, review, source_document=source, document_name=source.document_name,
            provider_name=source.provider_name, source_notes=source.notes,
        )
    except MealMenuAIReviewError as exc:
        state["confirmed"] = False
        session_reviews[review_id] = state
        request.session[MEAL_MENU_AI_MOCK_SESSION_KEY] = session_reviews
        return _meal_menu_ai_mock_render(request, source, state, error=str(exc))
    session_reviews.pop(review_id, None)
    request.session[MEAL_MENU_AI_MOCK_SESSION_KEY] = session_reviews
    if result.no_change:
        return redirect("meal-menu-source-detail", source_id=source.pk)
    first_date = next((row["target_date"] for row in state["rows"] if row.get("target_date")), None)
    destination = reverse("meal-menu-list")
    if first_date:
        destination = f"{destination}?date={first_date}&result=created"
    return redirect(destination)


@require_http_methods(["GET", "POST"])
def meal_menu_list(request):
    can_view = _can(request, "MEAL_MENU", "view")
    can_create = _can(request, "MEAL_MENU", "create")
    can_edit = _can(request, "MEAL_MENU", "edit")
    can_delete = _can(request, "MEAL_MENU", "delete")
    if not (can_view or can_create):
        raise PermissionDenied("食事メニューの参照・登録権限がありません。")
    raw_date = request.GET.get("date") or timezone.localdate().isoformat()
    try:
        target_date = date.fromisoformat(raw_date)
    except (TypeError, ValueError):
        raise PermissionDenied("対象日を確認できません。")

    message = {
        "created": "食事メニューを登録しました。",
        "replayed": "この登録操作はすでに処理されています。重複登録はしていません。",
        "updated": "食事メニューを変更しました。",
        "deleted": "食事メニューを削除しました。",
        "delete_error": "削除できませんでした。権限・参照状態・最新状態を確認してください。",
        "csv_created": "CSV内容を献立表原本として保存し、対象メニューへ反映しました。",
        "csv_no_change": "反映対象なしのため、献立表原本・食事メニューは登録していません。",
        "csv_replayed": "このCSV確定操作は処理済みです。重複登録・上書きはしていません。",
    }.get(request.GET.get("result"))
    existing_menu_id = None

    if request.method == "POST":
        if not can_create:
            raise PermissionDenied("食事メニューを登録する権限がありません。")
        form = MealMenuCreateForm(request.POST)
        if form.is_valid():
            try:
                result = create_meal_menu(
                    request, token=request.POST.get("menu_token", ""),
                    meal_type=form.cleaned_data["meal_type"],
                    menu_content=form.cleaned_data["menu_content"],
                    notes=form.cleaned_data["notes"],
                )
                status = "replayed" if result.replay else "created"
                return redirect(f"{request.path}?date={result.meal_menu.target_date.isoformat()}&result={status}")
            except DuplicateMealMenuError as exc:
                form.add_error(None, str(exc))
                if can_view:
                    existing_menu_id = exc.existing.pk
            except MealMenuOperationError as exc:
                form.add_error(None, str(exc))
        else:
            # Check create permission before validating POST so an invalid payload never bypasses authorization.
            pass
        context = _meal_menu_page_context(
            request, target_date=target_date, can_view=can_view, can_create=can_create,
            can_edit=can_edit, can_delete=can_delete, form=form,
            existing_menu_id=existing_menu_id,
        )
        return render(request, "core/meal_menu_list.html", context)

    context = _meal_menu_page_context(
        request, target_date=target_date, can_view=can_view, can_create=can_create,
        can_edit=can_edit, can_delete=can_delete, message=message,
    )
    return render(request, "core/meal_menu_list.html", context)


@require_http_methods(["GET", "POST"])
def meal_menu_source_list(request):
    can_view = _can(request, "MEAL_MENU", "view")
    can_create = _can(request, "MEAL_MENU", "create")
    if not (can_view or can_create):
        raise PermissionDenied("献立表資料を参照・登録する権限がありません。")
    raw_month = request.GET.get("month", "")
    if raw_month:
        try:
            date.fromisoformat(raw_month + "-01")
        except ValueError as exc:
            raise PermissionDenied("対象年月を確認できません。") from exc
    form = MealMenuSourceCreateForm(include_provider_candidates=can_view)
    message = {
        "created": "献立表原本を登録しました。",
        "replayed": "この登録操作はすでに処理されています。重複登録はしていません。",
    }.get(request.GET.get("result"))
    if request.method == "POST":
        if not can_create:
            raise PermissionDenied("献立表原本を登録する権限がありません。")
        form = MealMenuSourceCreateForm(request.POST, request.FILES, include_provider_candidates=can_view)
        if form.is_valid():
            try:
                result = create_meal_menu_source(
                    request, token=request.POST.get("source_token", ""),
                    target_month=form.cleaned_data["target_month"],
                    document_name=form.cleaned_data["document_name"],
                    provider_name=form.cleaned_data["resolved_provider_name"],
                    uploaded=form.cleaned_data["original_file"],
                    registration_method=form.cleaned_data["registration_method"],
                    notes=form.cleaned_data["notes"],
                )
                result_code = "replayed" if result.replay else "created"
                if can_view:
                    return redirect(f"/staff/meal-menu-sources/{result.source.pk}/?result={result_code}")
                return redirect(f"/staff/meal-menu-sources/?result={result_code}")
            except MealMenuSourceError as exc:
                form.add_error(None, str(exc))
    sources = list_meal_menu_sources(target_month=raw_month or None) if can_view else []
    return render(request, "core/meal_menu_source_list.html", {
        "form": form if can_create else None,
        "sources": sources,
        "can_view": can_view,
        "can_create": can_create,
        "source_token": issue_source_create_token(actor_id=request.user.pk) if can_create else None,
        "target_month": raw_month,
        "message": message,
        "ai_mock_ui_enabled": _meal_menu_ai_mock_ui_enabled() and can_create,
    })


@require_http_methods(["GET"])
def meal_menu_source_detail(request, source_id):
    if not _can(request, "MEAL_MENU", "view"):
        raise PermissionDenied("献立表資料を参照する権限がありません。")
    try:
        source = get_meal_menu_source(request, source_id=source_id)
    except MealMenuSourceError as exc:
        raise Http404("献立表資料がありません。") from exc
    return render(request, "core/meal_menu_source_detail.html", {
        "source": source,
        "ai_mock_ui_enabled": _meal_menu_ai_mock_ui_enabled() and _can(request, "MEAL_MENU", "create"),
        "ai_mock_source_supported": (
            source.registration_method != MealMenuSource.RegistrationMethod.CSV
            and Path(source.original_file_reference).suffix.lower() in (".pdf", ".jpg", ".jpeg", ".png")
        ),
        "message": {
            "created": "献立表原本を登録しました。",
            "replayed": "この登録操作はすでに処理されています。重複登録はしていません。",
        }.get(request.GET.get("result")),
    })


@require_http_methods(["GET"])
def meal_menu_source_file(request, source_id):
    if not _can(request, "MEAL_MENU", "view"):
        raise PermissionDenied("献立表原本を参照する権限がありません。")
    try:
        source, file_handle = open_meal_menu_source(request, source_id=source_id)
    except MealMenuSourceError as exc:
        if not MealMenuSource.objects.filter(pk=source_id).exists():
            raise Http404("献立表原本がありません。") from exc
        raise Http404("献立表原本を開けません。") from exc
    extension = source.original_file_reference.rsplit(".", 1)[-1].lower()
    content_type = {
        "pdf": "application/pdf", "jpg": "image/jpeg", "jpeg": "image/jpeg",
        "png": "image/png", "csv": "text/csv",
    }.get(extension)
    if not content_type:
        file_handle.close()
        raise Http404("献立表原本を開けません。")
    response = FileResponse(file_handle, content_type=content_type)
    response["Cache-Control"] = "private, no-store, max-age=0"
    response["Pragma"] = "no-cache"
    response["X-Content-Type-Options"] = "nosniff"
    response["Cross-Origin-Resource-Policy"] = "same-origin"
    response["Content-Security-Policy"] = "sandbox"
    response["Content-Disposition"] = content_disposition_header(
        extension == "csv", f"meal-menu-source-{source.pk}.{extension}"
    )
    return response


@require_http_methods(["GET", "POST"])
def meal_menu_csv_start(request):
    if not _can(request, "MEAL_MENU", "create"):
        raise PermissionDenied("CSV取込を開始する権限がありません。")
    can_view = _can(request, "MEAL_MENU", "view")
    can_edit = _can(request, "MEAL_MENU", "edit")
    form_ready_key = "meal_menu_csv_form_ready"
    raw_month = request.GET.get("month") or timezone.localdate().strftime("%Y-%m")
    try:
        date.fromisoformat(raw_month + "-01")
    except (TypeError, ValueError) as exc:
        raise PermissionDenied("対象年月を確認できません。") from exc
    form = MealMenuCSVImportForm(
        include_provider_candidates=can_view,
        initial={"target_month": raw_month, "encoding": "auto"},
    )
    error_message = None
    stage = request.GET.get("stage", "start")
    if request.method == "POST":
        action = request.POST.get("action")
        if action == "begin":
            request.session[form_ready_key] = True
            request.session.modified = True
            return redirect(f"/staff/meal-menu-csv/?month={raw_month}&stage=conditions")
        if action == "back":
            request.session.pop(form_ready_key, None)
            request.session.modified = True
            return redirect(f"/staff/meal-menu-csv/?month={raw_month}")
    elif stage != "conditions":
        request.session.pop(form_ready_key, None)
        request.session.modified = True
    form_ready = bool(request.session.get(form_ready_key)) and (
        request.method == "POST" or stage == "conditions"
    )
    if not form_ready:
        return render(request, "core/meal_menu_csv_import.html", {
            "form": None,
            "import_token": None,
            "target_month": raw_month,
            "form_ready": False,
        })
    if request.method == "POST":
        form = MealMenuCSVImportForm(
            request.POST, request.FILES, include_provider_candidates=can_view,
        )
        if form.is_valid():
            try:
                state = start_meal_menu_csv_import(
                    request, token=request.POST.get("import_token", ""),
                    uploaded=form.cleaned_data["csv_file"],
                    target_month=form.cleaned_data["target_month"],
                    meal_type=form.cleaned_data["meal_type"],
                    provider_name=form.cleaned_data["resolved_provider_name"],
                    document_name=form.cleaned_data["document_name"],
                    notes=form.cleaned_data["notes"], encoding=form.cleaned_data["encoding"],
                    can_view=can_view, can_edit=can_edit,
                )
                return redirect("meal-menu-csv-review")
            except CSVEncodingAmbiguous as exc:
                form.add_error("encoding", str(exc))
            except MealMenuCSVImportError as exc:
                error_message = str(exc)
    return render(request, "core/meal_menu_csv_import.html", {
        "form": form,
        "import_token": issue_meal_menu_csv_import_token(actor_id=request.user.pk),
        "target_month": raw_month,
        "error_message": error_message,
        "form_ready": True,
    })


@require_http_methods(["GET", "POST"])
def meal_menu_csv_review(request):
    can_view = _can(request, "MEAL_MENU", "view")
    can_edit = _can(request, "MEAL_MENU", "edit")
    if not (_can(request, "MEAL_MENU", "create") or can_view):
        raise PermissionDenied("CSV取込内容を確認する権限がありません。")
    try:
        state = get_meal_menu_csv_state(request)
    except MealMenuCSVImportError as exc:
        raise Http404("CSV取込状態がありません。ファイルを再読み込みしてください。") from exc
    error_message = None
    if request.method == "POST":
        action = request.POST.get("action", "review")
        try:
            state = update_meal_menu_csv_review(
                request, action=action,
                token=request.POST.get("confirm_token", "") if action == "confirm" else request.POST.get("review_token", ""),
                can_view=can_view, can_edit=can_edit,
            )
        except MealMenuCSVImportError as exc:
            error_message = str(exc)
            state = request.session.get(MEAL_MENU_CSV_SESSION_KEY, state)
    elif not state.get("confirmed"):
        classify_meal_menu_csv_rows(request, state, can_view=can_view, can_edit=can_edit)
        state["revision"] += 1
        request.session[MEAL_MENU_CSV_SESSION_KEY] = state
        request.session.modified = True
    mode = "confirm" if state.get("confirmed") else "review"
    return render(request, "core/meal_menu_csv_review.html", {
        "state": state,
        "rows": state["rows"],
        "mode": mode,
        "error_message": error_message,
        "errors": meal_menu_csv_state_errors(state),
        "counts": meal_menu_csv_final_counts(state),
        "can_view": can_view,
        "can_edit": can_edit,
        "review_token": issue_meal_menu_csv_review_token(actor_id=request.user.pk, state=state, action="review"),
        "confirm_token": issue_meal_menu_csv_review_token(actor_id=request.user.pk, state=state, action="confirm"),
        "back_token": issue_meal_menu_csv_review_token(actor_id=request.user.pk, state=state, action="back"),
        "commit_token": issue_meal_menu_csv_commit_token(actor_id=request.user.pk, state=state) if state.get("confirmed") else None,
    })


@require_POST
def meal_menu_csv_commit(request):
    if not _can(request, "MEAL_MENU", "create"):
        raise PermissionDenied("CSV取込を確定する権限がありません。")
    try:
        state = get_meal_menu_csv_state(request)
        result = commit_meal_menu_csv_import(
            request, token=request.POST.get("commit_token", ""), can_edit=_can(request, "MEAL_MENU", "edit"),
        )
        result_code = "csv_replayed" if result.get("replay") else "csv_no_change" if result.get("no_change") else "csv_created"
        return redirect(f"/staff/meal-menus/?date={state['target_month']}-01&month={state['target_month']}&result={result_code}")
    except MealMenuCSVImportError as exc:
        state = request.session.get(MEAL_MENU_CSV_SESSION_KEY)
        if isinstance(state, dict) and state.get("actor_id") == request.user.pk:
            state["confirmed"] = False
            state["revision"] += 1
            request.session[MEAL_MENU_CSV_SESSION_KEY] = state
            request.session.modified = True
            classify_meal_menu_csv_rows(request, state, can_view=_can(request, "MEAL_MENU", "view"),
                                        can_edit=_can(request, "MEAL_MENU", "edit"))
            state["revision"] += 1
            request.session.modified = True
            return render(request, "core/meal_menu_csv_review.html", {
                "state": state, "rows": state["rows"], "mode": "review", "error_message": str(exc),
                "errors": meal_menu_csv_state_errors(state), "counts": meal_menu_csv_final_counts(state),
                "can_view": _can(request, "MEAL_MENU", "view"), "can_edit": _can(request, "MEAL_MENU", "edit"),
                "review_token": issue_meal_menu_csv_review_token(actor_id=request.user.pk, state=state, action="review"),
                "confirm_token": issue_meal_menu_csv_review_token(actor_id=request.user.pk, state=state, action="confirm"),
                "back_token": issue_meal_menu_csv_review_token(actor_id=request.user.pk, state=state, action="back"),
                "commit_token": None,
            })
        raise Http404("CSV取込状態がありません。ファイルを再読み込みしてください。") from exc


@require_http_methods(["GET", "POST"])
def meal_menu_edit(request, meal_menu_id):
    if not _can(request, "MEAL_MENU", "edit"):
        raise PermissionDenied("食事メニューを編集する権限がありません。")
    meal_menu = get_object_or_404(MealMenu, pk=meal_menu_id)
    message = "食事メニューを変更しました。" if request.GET.get("result") == "updated" else None
    if request.method == "POST":
        form = MealMenuEditForm(request.POST)
        if form.is_valid():
            try:
                edit_meal_menu(
                    request, meal_menu_id=meal_menu.pk,
                    token=request.POST.get("menu_token", ""),
                    menu_content=form.cleaned_data["menu_content"],
                    notes=form.cleaned_data["notes"],
                )
                return redirect(f"{request.path}?result=updated")
            except MealMenuOperationError as exc:
                form.add_error(None, str(exc))
        else:
            # Edit permission is checked before validation for every attempted update.
            pass
        meal_menu.refresh_from_db()
    else:
        form = MealMenuEditForm(initial={"menu_content": meal_menu.menu_content, "notes": meal_menu.notes})
    return render(request, "core/meal_menu_edit.html", {
        "meal_menu": meal_menu,
        "form": form,
        "menu_token": issue_meal_menu_record_token(actor_id=request.user.pk, meal_menu=meal_menu, operation="edit"),
        "message": message,
    })


@require_POST
def meal_menu_delete(request, meal_menu_id):
    if not _can(request, "MEAL_MENU", "delete"):
        raise PermissionDenied("食事メニューを削除する権限がありません。")
    meal_menu = get_object_or_404(MealMenu, pk=meal_menu_id)
    form = MealMenuDeleteForm(request.POST)
    try:
        delete_meal_menu(
            request, meal_menu_id=meal_menu.pk,
            token=request.POST.get("menu_token", ""),
            confirmed=form.is_valid() and form.cleaned_data["confirm_delete"],
        )
        destination = f"/staff/meal-menus/?date={meal_menu.target_date.isoformat()}&result=deleted"
    except MealMenuOperationError:
        destination = f"/staff/meal-menus/?date={meal_menu.target_date.isoformat()}&result=delete_error"
    return redirect(destination)


@require_http_methods(["GET", "POST"])
def meal_record_list(request):
    operations = ("view", "create", "edit", "delete", "confirm", "publish")
    permissions = {operation: _can(request, "MEAL_RECORD", operation) for operation in operations}
    if not any(permissions.values()):
        raise PermissionDenied("食事記録を利用する権限がありません。")
    raw_date = request.POST.get("target_date") if request.method == "POST" else request.GET.get("date")
    try:
        target_date = date.fromisoformat(raw_date) if raw_date else timezone.localdate()
    except (TypeError, ValueError):
        raise PermissionDenied("対象日を確認できません。")

    menus = list(MealMenu.objects.filter(target_date=target_date).order_by("meal_type", "pk"))
    raw_menu_id = request.POST.get("meal_menu_id") if request.method == "POST" else request.GET.get("menu_id")
    menu_selection_error = None
    selected_menu_id = None
    if raw_menu_id:
        if not raw_menu_id.isdecimal() or not any(str(menu.pk) == raw_menu_id for menu in menus):
            menu_selection_error = "選択した食事区分を確認できません。対象日を再選択してください。"
            selected_menu_id = menus[0].pk if menus else None
        else:
            selected_menu_id = int(raw_menu_id)
    elif menus:
        selected_menu_id = menus[0].pk

    def list_url(result):
        suffix = f"&menu_id={selected_menu_id}" if selected_menu_id else ""
        return f"{request.path}?date={target_date.isoformat()}{suffix}&result={result}"

    message = menu_selection_error
    if request.method == "POST" and menu_selection_error:
        pass
    elif request.method == "POST":
        action = request.POST.get("meal_action", "create")
        try:
            if action == "create":
                if not permissions["create"]:
                    raise PermissionDenied("食事記録を作成する権限がありません。")
                form = MealRecordInputForm(request.POST)
                if form.is_valid():
                    create_meal_record(
                        request, token=request.POST.get("operation_token", ""),
                        main_portion=form.cleaned_data["main_portion"],
                        side_portion=form.cleaned_data["side_portion"],
                        special_note=form.cleaned_data["special_note"],
                    )
                    return redirect(list_url("saved"))
                message = "主食・副食の摂取量を両方選択してください。"
            elif action == "edit":
                if not permissions["edit"]:
                    raise PermissionDenied("食事記録を編集する権限がありません。")
                form = MealRecordEditForm(request.POST)
                if form.is_valid():
                    update_meal_record(
                        request, record_id=int(request.POST.get("record_id", "")),
                        token=request.POST.get("operation_token", ""), **form.cleaned_data,
                    )
                    return redirect(list_url("updated"))
                message = "入力内容を確認してください。"
            elif action == "confirm":
                if not permissions["confirm"]:
                    raise PermissionDenied("食事記録を確認する権限がありません。")
                form = MealRecordConfirmForm(request.POST)
                if form.is_valid():
                    confirm_meal_record(
                        request, record_id=int(request.POST.get("record_id", "")),
                        token=request.POST.get("operation_token", ""),
                        confirmation_comment=form.cleaned_data["confirmation_comment"],
                    )
                    return redirect(list_url("confirmed"))
                message = "確認コメントを確認してください。"
            elif action == "publish":
                if not permissions["publish"]:
                    raise PermissionDenied("食事記録を公開変更する権限がありません。")
                form = MealRecordPublicationForm(request.POST)
                if form.is_valid():
                    change_meal_record_publication(
                        request, record_id=int(request.POST.get("record_id", "")),
                        token=request.POST.get("operation_token", ""), **form.cleaned_data,
                    )
                    return redirect(list_url("published"))
                message = "公開状態を確認してください。"
            elif action == "delete":
                if not permissions["delete"]:
                    raise PermissionDenied("食事記録を削除する権限がありません。")
                form = MealRecordDeleteForm(request.POST)
                if form.is_valid():
                    delete_meal_record(
                        request, record_id=int(request.POST.get("record_id", "")),
                        token=request.POST.get("operation_token", ""),
                        reason=form.cleaned_data["reason"], confirmed=True,
                    )
                    return redirect(list_url("deleted"))
                message = "誤登録理由と削除確認を入力してください。"
            elif action == "bulk_confirm":
                if not permissions["confirm"]:
                    raise PermissionDenied("食事記録を確認する権限がありません。")
                ids = request.POST.getlist("bulk_record_ids")
                bulk_confirm_meal_records(
                    request,
                    operations=[(int(record_id), request.POST.get(f"confirm_token_{record_id}", "")) for record_id in ids],
                )
                return redirect(list_url("confirmed"))
            else:
                raise PermissionDenied("操作を確認できません。")
        except (MealRecordOperationError, ValueError, TypeError) as exc:
            # Do not reveal whether a record exists to callers without view permission.
            message = (
                _FACILITY_CLOSED_USER_MESSAGE
                if isinstance(exc, MealRecordOperationError) and _is_facility_closed_operation_error(exc)
                else "操作を完了できませんでした。権限・対象・最新状態を確認してください。"
            )
        except PermissionDenied:
            raise
    else:
        message = menu_selection_error or {
            "saved": "食事記録を登録しました。",
            "updated": "食事記録を変更しました。",
            "confirmed": "食事記録を確認しました。",
            "published": "公開状態を変更しました。",
            "deleted": "誤登録を削除しました。",
        }.get(request.GET.get("result"))

    # Without view permission, deliberately do not query/display stored records or their existence.
    users = FacilityUser.objects.all().order_by("name_kana", "full_name", "pk")
    eligible_users = [
        user for user in users
        if derive_facility_user_status(user, target_date) == "利用中"
        and derive_daily_visit(user, target_date).status in {"基本利用", "追加利用"}
    ]
    rows = list_meal_record_rows(
        target_date, include_records=permissions["view"], facility_users=eligible_users,
    )
    submitted_user_id = request.POST.get("facility_user_id", "") if request.method == "POST" else ""
    submitted_menu_id = request.POST.get("meal_menu_id", "") if request.method == "POST" else ""
    for row in rows:
        user, menu, record = row["user"], row["menu"], row["record"]
        row["submitted_values"] = (
            request.POST if request.method == "POST" and request.POST.get("meal_action") in {"create", "edit"}
            and submitted_user_id == str(user.pk) and submitted_menu_id == str(menu.pk) else None
        )
        row["create_token"] = issue_meal_record_token(
            actor_id=request.user.pk, facility_user_id=user.pk, meal_menu_id=menu.pk,
        ) if permissions["create"] else None
        if record is not None:
            row["edit_token"] = issue_meal_record_token(actor_id=request.user.pk, facility_user_id=user.pk,
                                                        meal_menu_id=menu.pk, operation="edit", record=record)
            row["confirm_token"] = issue_meal_record_token(actor_id=request.user.pk, facility_user_id=user.pk,
                                                           meal_menu_id=menu.pk, operation="confirm", record=record)
            row["publish_token"] = issue_meal_record_token(actor_id=request.user.pk, facility_user_id=user.pk,
                                                           meal_menu_id=menu.pk, operation="publish", record=record)
            row["delete_token"] = issue_meal_record_token(actor_id=request.user.pk, facility_user_id=user.pk,
                                                          meal_menu_id=menu.pk, operation="delete", record=record)
    return render(request, "core/meal_record_list.html", {
        "target_date": target_date, "rows": rows, "menus": menus, "selected_menu_id": selected_menu_id,
        "permissions": permissions, "message": message, "input_form": MealRecordInputForm(),
        "can_add_meal_menu": _can(request, "MEAL_MENU", "create"),
        "edit_form": MealRecordEditForm(), "confirm_form": MealRecordConfirmForm(),
        "publication_form": MealRecordPublicationForm(), "delete_form": MealRecordDeleteForm(),
        "side_choices": MealRecord.Portion.choices,
        "can_create_meal_insight": OtherRecord.RecordCategory.MEAL in allowed_insight_categories(request, "create"),
        "can_create_photo": _can(request, "PHOTO_MANAGE", "create"),
        "today": timezone.localdate(),
    })


@require_http_methods(["GET", "POST"])
def insight_record_list(request):
    operations = ("view", "create", "edit", "delete", "confirm", "publish")
    permissions = {op: allowed_insight_categories(request, op) for op in operations}
    if not any(permissions.values()):
        raise PermissionDenied("気づき記録を利用する権限がありません。")
    raw_date = request.POST.get("target_date") if request.method == "POST" else request.GET.get("date")
    try:
        target_date = date.fromisoformat(raw_date) if raw_date else timezone.localdate()
    except (TypeError, ValueError):
        raise PermissionDenied("対象日を確認できません。")
    raw_user_id = request.POST.get("facility_user_id") if request.method == "POST" else request.GET.get("facility_user_id")
    try:
        selected_user_id = int(raw_user_id) if raw_user_id else None
    except (TypeError, ValueError):
        raise PermissionDenied("対象利用者を確認できません。")

    messages = {
        "created": "気づき記録を登録しました。", "updated": "気づき内容を訂正しました。",
        "confirmed": "気づき記録を確認しました。", "published": "公開状態を変更しました。",
        "deleted": "誤登録の気づき記録を削除しました。",
    }
    message = messages.get(request.GET.get("result"))
    form = None
    error_action = None
    error_record_id = None
    if request.method == "POST":
        action = request.POST.get("insight_action", "create")
        error_action = action
        try:
            if action == "create":
                form = InsightCreateForm(
                    request.POST, target_date=target_date, categories=permissions["create"],
                    auto_id=f"insight-create-{selected_user_id or 'target'}-%s",
                )
                if not permissions["create"]:
                    raise PermissionDenied("気づき記録を作成する権限がありません。")
                if form.is_valid():
                    create_insight(
                        request, token=request.POST.get("operation_token", ""), target_date=target_date,
                        record_category=form.cleaned_data["record_category"],
                        meal_menu_id=form.cleaned_data["meal_menu"].pk if form.cleaned_data["meal_menu"] else None,
                        content=form.cleaned_data["content"],
                    )
                    suffix = f"&facility_user_id={selected_user_id}" if selected_user_id else ""
                    return redirect(f"{request.path}?date={target_date.isoformat()}{suffix}&result=created")
                message = "記録分類・食事メニュー・記録内容を確認してください。"
            else:
                record_id = int(request.POST.get("record_id", ""))
                error_record_id = record_id
                token = request.POST.get("operation_token", "")
                if action == "edit":
                    if not permissions["edit"]:
                        raise PermissionDenied("気づき内容を訂正する権限がありません。")
                    form = InsightContentForm(request.POST)
                    if form.is_valid():
                        correct_insight(request, record_id=record_id, token=token, **form.cleaned_data)
                        return redirect(f"{request.path}?date={target_date.isoformat()}&result=updated")
                elif action == "confirm":
                    if not permissions["confirm"]:
                        raise PermissionDenied("気づき記録を確認する権限がありません。")
                    confirm_insight(request, record_id=record_id, token=token)
                    return redirect(f"{request.path}?date={target_date.isoformat()}&result=confirmed")
                elif action == "publish":
                    if not permissions["publish"]:
                        raise PermissionDenied("公開状態を変更する権限がありません。")
                    form = InsightPublicationForm(request.POST)
                    if form.is_valid():
                        change_insight_publication(request, record_id=record_id, token=token, **form.cleaned_data)
                        return redirect(f"{request.path}?date={target_date.isoformat()}&result=published")
                elif action == "delete":
                    if not permissions["delete"]:
                        raise PermissionDenied("気づき記録を削除する権限がありません。")
                    form = InsightDeleteForm(request.POST)
                    if form.is_valid():
                        delete_insight(request, record_id=record_id, token=token,
                                       reason=form.cleaned_data["reason"])
                        return redirect(f"{request.path}?date={target_date.isoformat()}&result=deleted")
                else:
                    raise PermissionDenied("操作を確認できません。")
                message = "入力内容を確認してください。"
        except InsightOperationError as exc:
            message = (
                _FACILITY_CLOSED_USER_MESSAGE if _is_facility_closed_operation_error(exc)
                else "操作を完了できませんでした。権限・対象・設定・最新状態を確認してください。"
            )
        except (ValueError, TypeError):
            message = "操作を完了できませんでした。対象と入力内容を確認してください。"

    all_users = list(FacilityUser.objects.all().order_by("name_kana", "full_name", "pk"))
    users = []
    visit_statuses = {}
    for user in all_users:
        if derive_facility_user_status(user, target_date) != "利用中":
            continue
        visit = derive_daily_visit(user, target_date)
        visit_statuses[user.pk] = visit.status
        if visit.status in {"基本利用", "追加利用"}:
            users.append(user)

    selected_user_notice = None
    if selected_user_id is not None:
        selected_user = next((user for user in all_users if user.pk == selected_user_id), None)
        if selected_user is None:
            selected_user_notice = "対象利用者を確認できません。"
        elif derive_facility_user_status(selected_user, target_date) != "利用中":
            selected_user_notice = "対象利用者は対象日の利用可能期間外のため、表示・新規登録できません。"
        else:
            selected_visit_status = visit_statuses.get(selected_user_id)
            if selected_visit_status == "休業":
                selected_user_notice = "施設休業日のため、対象利用者を表示・新規登録できません。"
            elif selected_visit_status not in {"基本利用", "追加利用"}:
                selected_user_notice = "対象利用者は対象日の来所予定者ではないため、表示・新規登録できません。"
    if selected_user_id is not None:
        users = [user for user in users if user.pk == selected_user_id]
    visible = visible_insights(request, target_date) if permissions["view"] else []
    records_by_user = {}
    for record in visible:
        records_by_user.setdefault(record.facility_user_id, []).append(record)
    rows = []
    for user in users:
        records = records_by_user.get(user.pk, [])
        row_records = []
        for record in records:
            category = record.record_category
            is_error_record = error_record_id == record.pk
            row_records.append({
                "item": record,
                "edit_token": issue_insight_record_token(actor_id=request.user.pk, record=record, operation="edit")
                    if category in permissions["edit"] else None,
                "confirm_token": issue_insight_record_token(actor_id=request.user.pk, record=record, operation="confirm")
                    if category in permissions["confirm"] else None,
                "publish_token": issue_insight_record_token(actor_id=request.user.pk, record=record, operation="publish")
                    if category in permissions["publish"] else None,
                "delete_token": issue_insight_record_token(actor_id=request.user.pk, record=record, operation="delete")
                    if category in permissions["delete"] else None,
                "edit_form": (form if is_error_record and isinstance(form, InsightContentForm)
                              else InsightContentForm(
                                  initial={"content": record.content},
                                  auto_id=f"insight-edit-{record.pk}-%s",
                              )),
                "publish_form": (form if is_error_record and isinstance(form, InsightPublicationForm)
                                 else InsightPublicationForm(
                                     initial={"publish_status": record.publish_status},
                                     auto_id=f"insight-publish-{record.pk}-%s",
                                 )),
                "delete_form": (form if is_error_record and isinstance(form, InsightDeleteForm)
                                else InsightDeleteForm(auto_id=f"insight-delete-{record.pk}-%s")),
            })
        rows.append({
            "facility_user": user,
            "records": row_records,
            "summary": ("未確認あり" if any(r.confirmation_status == OtherRecord.ConfirmationStatus.UNCONFIRMED
                                           for r in records)
                        else "確認済み" if records else "－") if permissions["view"] else None,
            "requires_review": any(r.confirmation_status == OtherRecord.ConfirmationStatus.UNCONFIRMED
                                    for r in records) if permissions["view"] else None,
            "create_token": issue_insight_create_token(
                actor_id=request.user.pk, facility_user_id=user.pk, categories=permissions["create"],
                target_date=target_date,
            ) if permissions["create"] and target_date == timezone.localdate() else None,
            "create_form": (form if isinstance(form, InsightCreateForm) and selected_user_id == user.pk
                            else InsightCreateForm(target_date=target_date, categories=permissions["create"],
                                initial={"record_category": request.GET.get("category", ""),
                                         "meal_menu": request.GET.get("meal_menu_id", "")},
                                auto_id=f"insight-create-{user.pk}-%s")),
        })
    create_form = form if isinstance(form, InsightCreateForm) else InsightCreateForm(
        target_date=target_date, categories=permissions["create"],
        initial={"record_category": request.GET.get("category", ""),
                 "meal_menu": request.GET.get("meal_menu_id", "")},
        auto_id="insight-create-selected-%s",
    )
    return render(request, "core/insight_record_list.html", {
        "target_date": target_date, "today": timezone.localdate(), "rows": rows,
        "permissions": permissions, "view_categories": permissions["view"],
        "create_categories": permissions["create"], "create_form": create_form,
        "menu_choices": list(MealMenu.objects.filter(target_date=target_date).order_by("meal_type", "pk")),
        "insight_publish_choices": OtherRecord.PublishStatus.choices,
        "view_scope_partial": bool(permissions["view"])
            and len(permissions["view"]) < len(OtherRecord.RecordCategory.values),
        "selected_user_id": selected_user_id, "message": message,
        "selected_user_notice": selected_user_notice,
        "modal_error": ({"action": error_action, "user_id": selected_user_id,
                         "record_id": error_record_id}
                        if error_action and message else None),
    })


@require_http_methods(["GET", "POST"])
def activity_master_list(request):
    permissions = {operation: _can(request, "ACTIVITY_MASTER", operation)
                   for operation in ("view", "create", "edit", "manage")}
    if not any(permissions.values()):
        raise PermissionDenied("活動マスタを利用する権限がありません。")
    message = {"created": "活動を登録しました。", "updated": "活動を変更しました。",
               "disabled": "活動を無効化しました。", "enabled": "活動を再有効化しました。",
               "ordered": "活動の表示順を保存しました。"}.get(request.GET.get("result"))
    form = None
    if request.method == "POST":
        if not permissions["create"]:
            raise PermissionDenied("活動を登録する権限がありません。")
        create_data = request.POST.copy()
        # Preserve the established HTTP contract: omitted status means active.
        if permissions["manage"] and not create_data.get("is_active"):
            create_data["is_active"] = ActivityMaster.Status.ACTIVE
        form = ActivityMasterForm(create_data)
        if not permissions["manage"]:
            form.fields.pop("is_active", None)
        if form.is_valid():
            try:
                record = create_activity(
                    request, token=request.POST.get("operation_token", ""),
                    activity_name=form.cleaned_data["activity_name"],
                    activity_category=form.cleaned_data["activity_category"],
                    activity_description=form.cleaned_data["activity_description"],
                    is_active=form.cleaned_data.get("is_active") or ActivityMaster.Status.ACTIVE,
                )
                return redirect(f"{request.path}?result=created&record={record.pk}")
            except ActivityMasterOperationError as exc:
                form.add_error(None, str(exc))
    rows = []
    if permissions["view"]:
        qs = ActivityMaster.objects.all()
        query = request.POST.get("q", "") if request.method == "POST" else request.GET.get("q", "")
        category = request.GET.get("category", "")
        status = request.GET.get("status", ActivityMaster.Status.ACTIVE)
        if query.strip():
            qs = qs.filter(activity_name__icontains=query.strip())
        if category in ActivityMaster.Category.values:
            qs = qs.filter(activity_category=category)
        if status in ActivityMaster.Status.values:
            qs = qs.filter(is_active=status)
        elif status != "all":
            status = ActivityMaster.Status.ACTIVE
            qs = qs.filter(is_active=status)
        rows = list(qs.order_by("sort_order", "pk"))
        for row in rows:
            row.edit_token = issue_activity_record_token(actor_id=request.user.pk, record=row, operation="edit") \
                if permissions["edit"] else None
            row.status_token = issue_activity_record_token(actor_id=request.user.pk, record=row, operation="status") \
                if permissions["manage"] else None
    if form is None and permissions["create"]:
        form = ActivityMasterForm()
        if not permissions["manage"]:
            form.fields.pop("is_active", None)
    return render(request, "core/activity_master_list.html", {
        "rows": rows, "form": form, "permissions": permissions,
        "create_token": issue_activity_create_token(actor_id=request.user.pk) if permissions["create"] else None,
        "categories": ActivityMaster.Category.choices, "statuses": ActivityMaster.Status.choices,
        "selected_query": request.GET.get("q", ""),
        "selected_category": request.GET.get("category", ""),
        "selected_status": request.GET.get("status", ActivityMaster.Status.ACTIVE),
        "message": message, "status_error": request.GET.get("result") == "status_error",
    })


@require_http_methods(["GET", "POST"])
def activity_master_edit(request, record_id):
    can_view = _can(request, "ACTIVITY_MASTER", "view")
    can_edit = _can(request, "ACTIVITY_MASTER", "edit")
    can_manage = _can(request, "ACTIVITY_MASTER", "manage")
    if not can_view or not (can_edit or can_manage):
        raise PermissionDenied("活動の詳細参照・変更権限がありません。")
    record = get_object_or_404(ActivityMaster, pk=record_id)
    if request.method == "POST":
        form = ActivityMasterForm(request.POST)
        if not can_manage:
            form.fields.pop("is_active", None)
        if not can_edit:
            for field in ("activity_name", "activity_category", "activity_description"):
                form.fields.pop(field, None)
        if form.is_valid():
            try:
                edit_activity(
                    request, record_id=record.pk, token=request.POST.get("operation_token", ""),
                    activity_name=form.cleaned_data.get("activity_name", record.activity_name),
                    activity_category=form.cleaned_data.get("activity_category", record.activity_category),
                    activity_description=form.cleaned_data.get("activity_description", record.activity_description),
                    is_active=form.cleaned_data.get("is_active") if can_manage else None,
                )
                return redirect(f"/staff/activity-masters/?result=updated")
            except ActivityMasterOperationError as exc:
                form.add_error(None, str(exc))
        record.refresh_from_db()
    else:
        initial = {"activity_name": record.activity_name, "activity_category": record.activity_category,
                   "activity_description": record.activity_description, "is_active": record.is_active}
        form = ActivityMasterForm(initial=initial)
        if not can_manage:
            form.fields.pop("is_active", None)
        if not can_edit:
            for field in ("activity_name", "activity_category", "activity_description"):
                form.fields.pop(field, None)
    return render(request, "core/activity_master_edit.html", {
        "record": record, "form": form, "can_edit": can_edit, "can_manage": can_manage,
        "operation_token": issue_activity_record_token(actor_id=request.user.pk, record=record, operation="edit"),
    })


@require_POST
def activity_master_status(request, record_id):
    if not _can(request, "ACTIVITY_MASTER", "manage"):
        raise PermissionDenied("活動の有効状態を変更する管理権限がありません。")
    requested = request.POST.get("is_active")
    if requested not in ActivityMaster.Status.values:
        raise PermissionDenied("変更後の有効状態を確認できません。")
    record = get_object_or_404(ActivityMaster, pk=record_id)
    try:
        change_activity_status(request, record_id=record.pk,
                               token=request.POST.get("operation_token", ""), is_active=requested)
        result = "enabled" if requested == ActivityMaster.Status.ACTIVE else "disabled"
    except ActivityMasterOperationError:
        result = "status_error"
    return redirect(f"/staff/activity-masters/?result={result}")


@require_http_methods(["GET", "POST"])
def activity_master_order(request):
    if not (_can(request, "ACTIVITY_MASTER", "view") and _can(request, "ACTIVITY_MASTER", "manage")):
        raise PermissionDenied("表示順管理には閲覧権限と管理権限が必要です。")
    records = list(active_activities())
    message = None
    token = issue_activity_order_token(actor_id=request.user.pk, records=records)
    if request.method == "POST":
        form = ActivityOrderForm(request.POST)
        if form.is_valid():
            try:
                ordered_ids = request.POST.getlist("ordered_ids")
                save_activity_order(request, token=request.POST.get("operation_token", ""), ordered_ids=ordered_ids)
                return redirect("/staff/activity-masters/?result=ordered")
            except ActivityMasterOperationError as exc:
                message = str(exc)
        else:
            message = "表示順を確認してください。"
    return render(request, "core/activity_master_order.html", {
        "records": records, "operation_token": token, "message": message,
        "order_form": ActivityOrderForm(),
    })


def _activity_plan_period(anchor, mode):
    if mode == "day":
        return anchor, anchor
    if mode == "week":
        first = anchor - timedelta(days=anchor.weekday())
        return first, first + timedelta(days=6)
    last_day = calendar.monthrange(anchor.year, anchor.month)[1]
    return anchor.replace(day=1), anchor.replace(day=last_day)


def _activity_plan_shift(anchor, mode, amount):
    if mode == "day":
        return anchor + timedelta(days=amount)
    if mode == "week":
        return anchor + timedelta(days=7 * amount)
    month = anchor.month - 1 + amount
    year = anchor.year + month // 12
    month = month % 12 + 1
    day = min(anchor.day, calendar.monthrange(year, month)[1])
    return date(year, month, day)


def _activity_birthday_map(start, end):
    from core.services.facility_user_management import derive_facility_user_status

    result = {}
    for person in FacilityUser.objects.exclude(date_of_birth__isnull=True).order_by("name_kana", "pk"):
        if derive_facility_user_status(person) not in ("利用中", "休止"):
            continue
        for offset in range((end - start).days + 1):
            day = start + timedelta(days=offset)
            if (person.date_of_birth.month, person.date_of_birth.day) == (day.month, day.day):
                result.setdefault(day.isoformat(), []).append(person.full_name)
    return result


@require_http_methods(["GET", "POST"])
def activity_plan_calendar(request):
    permissions = {operation: _can(request, "ACTIVITY_PLAN", operation)
                   for operation in ("view", "create", "edit", "delete")}
    if not any(permissions.values()):
        raise PermissionDenied("活動予定を利用する権限がありません。")
    mode = request.POST.get("mode", request.GET.get("mode", "week"))
    if mode not in ("day", "week", "month"):
        mode = "week"
    raw_anchor = request.POST.get("anchor", request.GET.get("date", ""))
    try:
        anchor = date.fromisoformat(raw_anchor) if raw_anchor else timezone.localdate()
    except ValueError:
        anchor = timezone.localdate()
    start, end = _activity_plan_period(anchor, mode)
    message = {"created": "活動予定を登録しました。", "updated": "活動予定を更新しました。",
               "deleted": "活動予定を削除しました。"}.get(request.GET.get("result"))
    if message == "活動予定を更新しました。" and request.GET.get("changed_date"):
        try:
            changed_date = date.fromisoformat(request.GET["changed_date"])
            message += f" {changed_date:%m月%d日}に変更しました。"
        except ValueError:
            pass
    form = None
    modal = None
    selected_plan = None
    form_error = None
    category_options = ActivityMaster.Category.choices
    query_plan_id = request.POST.get("plan_id") if request.method == "POST" else request.GET.get("plan_id")

    if request.method == "POST":
        intent = request.POST.get("intent")
        if intent == "create":
            _require_screen_permission(request, "ACTIVITY_PLAN", "create")
            form = ActivityPlanForm(request.POST)
            modal = "form"
            if form.is_valid():
                values = form.cleaned_data
                try:
                    record = create_activity_plan(
                        request, token=request.POST.get("operation_token", ""),
                        activity_master_id=values["activity_master"].pk, target_date=values["target_date"],
                        start_time=values["start_time"], end_time=values["end_time"],
                        plan_description=values["plan_description"], place=values["place"],
                        assigned_staff_id=values["assigned_staff"].pk if values["assigned_staff"] else None,
                        notes=values["notes"],
                    )
                    return redirect(f"{request.path}?mode={mode}&date={anchor.isoformat()}&result=created&plan_id={record.pk}")
                except ActivityPlanOperationError as exc:
                    form.add_error(None, str(exc))
            elif form.errors:
                form.add_error(None, "入力内容を確認してください。")
        elif intent in ("edit", "delete") and query_plan_id:
            operation = intent
            _require_screen_permission(request, "ACTIVITY_PLAN", operation)
            selected_plan = get_object_or_404(ActivityPlan.objects.select_related("activity_master", "assigned_staff"), pk=query_plan_id)
            if intent == "delete":
                if request.POST.get("confirm_delete") != "yes":
                    form_error = "削除確認を完了してください。"
                    modal = "detail"
                else:
                    try:
                        delete_activity_plan(request, record_id=selected_plan.pk,
                                             token=request.POST.get("operation_token", ""))
                        return redirect(f"{request.path}?mode={mode}&date={anchor.isoformat()}&result=deleted")
                    except ActivityPlanOperationError as exc:
                        form_error = str(exc)
                        modal = "detail"
            else:
                initial = {
                    "target_date": selected_plan.target_date,
                    "activity_category": selected_plan.activity_master.activity_category,
                    "activity_master": selected_plan.activity_master_id,
                    "start_time": selected_plan.start_time,
                    "end_time": selected_plan.end_time,
                    "plan_description": selected_plan.plan_description,
                    "place": selected_plan.place,
                    "assigned_staff": selected_plan.assigned_staff_id,
                    "notes": selected_plan.notes,
                }
                form = ActivityPlanForm(request.POST, preserve_activity_id=selected_plan.activity_master_id,
                                        preserve_staff_id=selected_plan.assigned_staff_id)
                modal = "form"
                if form.is_valid():
                    values = form.cleaned_data
                    try:
                        record = update_activity_plan(
                            request, record_id=selected_plan.pk,
                            token=request.POST.get("operation_token", ""),
                            activity_master_id=values["activity_master"].pk, target_date=values["target_date"],
                            start_time=values["start_time"], end_time=values["end_time"],
                            plan_description=values["plan_description"], place=values["place"],
                            assigned_staff_id=values["assigned_staff"].pk if values["assigned_staff"] else None,
                            notes=values["notes"],
                        )
                        changed_date = (f"&changed_date={record.target_date.isoformat()}"
                                        if record.target_date != selected_plan.target_date else "")
                        return redirect(f"{request.path}?mode={mode}&date={anchor.isoformat()}&result=updated{changed_date}&plan_id={record.pk}")
                    except ActivityPlanOperationError as exc:
                        form.add_error(None, str(exc))
                        if "画面表示後に予定が変更" in str(exc):
                            selected_plan.refresh_from_db()
                            form = None
                            modal = "detail"
                else:
                    form.add_error(None, "入力内容を確認してください。")
            if form is not None and not form.is_bound:
                form = ActivityPlanForm(initial=initial, preserve_activity_id=selected_plan.activity_master_id,
                                        preserve_staff_id=selected_plan.assigned_staff_id)
        else:
            raise PermissionDenied("操作内容を確認できません。")
    elif request.GET.get("add") == "1":
        _require_screen_permission(request, "ACTIVITY_PLAN", "create")
        form = ActivityPlanForm(initial={
            "target_date": request.GET.get("target_date") or anchor,
            "start_time": request.GET.get("start", ""),
            "end_time": request.GET.get("end", ""),
            "place": "施設内",
        })
        modal = "form"
    elif query_plan_id:
        if not (permissions["view"] or permissions["edit"] or permissions["delete"]):
            raise PermissionDenied("活動予定の参照権限がありません。")
        selected_plan = get_object_or_404(ActivityPlan.objects.select_related("activity_master", "assigned_staff"), pk=query_plan_id)
        modal = "form" if request.GET.get("edit") == "1" else "detail"
        if modal == "form":
            _require_screen_permission(request, "ACTIVITY_PLAN", "edit")
            form = ActivityPlanForm(initial={
                "target_date": selected_plan.target_date,
                "activity_category": selected_plan.activity_master.activity_category,
                "activity_master": selected_plan.activity_master_id,
                "start_time": selected_plan.start_time,
                "end_time": selected_plan.end_time,
                "plan_description": selected_plan.plan_description,
                "place": selected_plan.place,
                "assigned_staff": selected_plan.assigned_staff_id,
                "notes": selected_plan.notes,
            }, preserve_activity_id=selected_plan.activity_master_id,
                preserve_staff_id=selected_plan.assigned_staff_id)

    if mode == "month":
        grid_start = start - timedelta(days=start.weekday())
        grid_end = end + timedelta(days=(6 - end.weekday()))
    else:
        grid_start, grid_end = start, end
    days = []
    birthdays = _activity_birthday_map(grid_start, grid_end) if permissions["view"] else {}
    plans = ActivityPlan.objects.filter(target_date__range=(start, end)).select_related(
        "activity_master", "assigned_staff"
    ).order_by("target_date", "start_time", "activity_master__sort_order", "pk") if permissions["view"] else []
    by_day = {}
    for plan in plans:
        by_day.setdefault(plan.target_date.isoformat(), []).append(plan)
    period_length = (grid_end - grid_start).days + 1
    for offset in range(period_length):
        day = grid_start + timedelta(days=offset)
        rows = by_day.get(day.isoformat(), [])
        month_rows = sorted(rows, key=lambda item: (item.start_time is None, item.start_time or time.min, item.pk))
        hour_rows = []
        for hour in range(24):
            hour_plans = [item for item in rows if item.start_time and item.start_time.hour == hour]
            visible_limit = 1 if mode == "week" else (
                len(hour_plans) if request.GET.get("list") == "1" else 3
            )
            hour_rows.append({
                "hour": hour, "next_hour": f"{hour + 1:02d}:00", "plans": hour_plans[:visible_limit],
                "hidden_count": max(0, len(hour_plans) - visible_limit),
            })
        days.append({
            "date": day, "in_period": start <= day <= end,
            "plans": rows, "timed": [item for item in rows if item.start_time],
            "month_plans": month_rows[:3], "month_hidden_count": max(0, len(rows) - 3),
            "untimed": [item for item in rows if not item.start_time],
            "birthdays": birthdays.get(day.isoformat(), []), "hour_rows": hour_rows,
        })
    if mode == "day":
        day_rows = days[0]
        days = [day_rows]
    label = f"{anchor:%Y年%m月}" if mode == "month" else (
        f"{start:%Y/%m/%d}〜{end:%m/%d}" if mode == "week" else f"{anchor:%Y年%m月%d日}"
    )
    return render(request, "core/activity_plan_calendar.html", {
        "mode": mode, "anchor": anchor, "start": start, "end": end, "days": days,
        "label": label, "permissions": permissions, "message": message, "form": form,
        "modal": modal, "selected_plan": selected_plan, "form_error": form_error,
        "today": timezone.localdate(),
        "create_token": issue_activity_plan_create_token(actor_id=request.user.pk) if permissions["create"] else None,
        "edit_token": issue_activity_plan_record_token(actor_id=request.user.pk, record=selected_plan, operation="edit")
            if selected_plan and permissions["edit"] else None,
        "delete_token": issue_activity_plan_record_token(actor_id=request.user.pk, record=selected_plan, operation="delete")
            if selected_plan and permissions["delete"] else None,
        "can_view": permissions["view"],
        "month_picker": calendar.Calendar(firstweekday=0).monthdatescalendar(anchor.year, anchor.month),
        "previous_anchor": _activity_plan_shift(anchor, mode, -1),
        "next_anchor": _activity_plan_shift(anchor, mode, 1), "weekdays": ("月", "火", "水", "木", "金", "土", "日"),
    })


@require_http_methods(["GET"])
def activity_plan_activity_options(request):
    if not (_can(request, "ACTIVITY_PLAN", "create") or _can(request, "ACTIVITY_PLAN", "edit")):
        raise PermissionDenied("活動予定を登録・編集する権限がありません。")
    category = request.GET.get("category", "")
    if category not in ActivityMaster.Category.values:
        return JsonResponse({"activities": []})
    activities = ActivityMaster.objects.filter(
        activity_category=category, is_active=ActivityMaster.Status.ACTIVE
    ).order_by("sort_order", "pk")
    return JsonResponse({"activities": [{"id": row.pk, "name": row.activity_name} for row in activities]})


@require_http_methods(["GET", "POST"])
def activity_record_list(request):
    permissions = {op: _can(request, "ACTIVITY_RECORD", op) for op in ("view", "create", "edit", "delete")}
    if not any(permissions.values()):
        raise PermissionDenied("活動記録を利用する権限がありません。")
    today = timezone.localdate()
    raw_day = request.POST.get("target_date") if request.method == "POST" else request.GET.get("date")
    try:
        target_date = date.fromisoformat(raw_day) if raw_day else today
    except (TypeError, ValueError):
        target_date = today
    form_error = None
    selected_plan_id = request.POST.get("activity_plan") if request.method == "POST" else request.GET.get("plan_id")
    if request.method == "GET" and request.GET.get("plan_id"):
        try:
            selected_plan = ActivityPlan.objects.select_related("activity_master").get(pk=selected_plan_id)
            if not raw_day:
                target_date = selected_plan.target_date
            elif selected_plan.target_date != target_date:
                selected_plan = None
                form_error = "選択した活動予定と対象日が一致しません。"
        except (ActivityPlan.DoesNotExist, TypeError, ValueError):
            selected_plan = None
    else:
        selected_plan = None
    eligible = [
        user for user in FacilityUser.objects.all().order_by("name_kana", "full_name", "pk")
        if derive_facility_user_status(user, target_date) == "利用中"
        and derive_daily_visit(user, target_date).status in {"基本利用", "追加利用"}
    ]
    eligible_queryset = FacilityUser.objects.filter(pk__in=[user.pk for user in eligible])
    form = None
    confirmation = None
    selected_record = None
    modal = None
    delete_warning = None
    result_message = {
        "created": "活動記録を登録しました。",
        "updated": "活動記録を更新しました。",
        "deleted": "活動記録を削除しました。",
    }.get(request.GET.get("result"))

    if request.method == "POST":
        action = request.POST.get("action")
        if action == "confirm_batch":
            if not permissions["create"]:
                raise PermissionDenied("活動記録を作成する権限がありません。")
            try:
                made = create_activity_records(request, token=request.POST.get("batch_token", ""))
                return redirect(f"{request.path}?date={target_date.isoformat()}&result=created")
            except ActivityRecordOperationError as exc:
                form_error = str(exc)
                modal = "create"
        elif action in ("edit", "delete"):
            if not permissions[action]:
                raise PermissionDenied("活動記録の操作権限がありません。")
            if not permissions["view"]:
                raise PermissionDenied("活動記録を閲覧する権限がありません。")
            try:
                selected_record = ActivityRecord.objects.select_related(
                    "facility_user", "activity_plan__activity_master", "activity_master", "recorder"
                ).get(pk=request.POST.get("record_id"))
                if action == "edit":
                    edit_form = ActivityRecordEditForm(request.POST)
                    if edit_form.is_valid():
                        update_activity_record(request, record_id=selected_record.pk,
                            token=request.POST.get("operation_token", ""),
                            attendance=edit_form.cleaned_data["attendance"],
                            supplement=edit_form.cleaned_data["supplement"])
                        return redirect(f"{request.path}?date={target_date.isoformat()}&result=updated")
                    form_error = "参加状態・活動内容補足を確認してください。"
                    modal = "edit"
                    form = edit_form
                else:
                    delete_form = ActivityRecordDeleteForm(request.POST)
                    if delete_form.is_valid():
                        delete_activity_record(request, record_id=selected_record.pk,
                            token=request.POST.get("operation_token", ""),
                            reason=delete_form.cleaned_data["reason"])
                        return redirect(f"{request.path}?date={target_date.isoformat()}&result=deleted")
                    form_error = "理由を入力し、1件の誤登録削除を確認してください。"
                    modal = "delete"
                    form = delete_form
            except (ActivityRecord.DoesNotExist, ActivityRecordOperationError, ValueError) as exc:
                form_error = str(exc) if isinstance(exc, ActivityRecordOperationError) else "操作を完了できません。記録を再読み込みしてください。"
                modal = action
        elif action == "prepare_batch":
            if not permissions["create"]:
                raise PermissionDenied("活動記録を作成する権限がありません。")
            form = ActivityRecordCreateForm(request.POST, eligible_users=eligible_queryset,
                                            target_date=target_date, allow_unplanned=target_date == today)
            if form.is_valid():
                values = form.cleaned_data
                planned = values["activity_type"] == "planned"
                activity = values["activity_plan"] if planned else values["activity_master"]
                token = issue_activity_batch_token(actor_id=request.user.pk,
                    facility_user_ids=[user.pk for user in values["facility_users"]], planned=planned,
                    activity_id=activity.pk, attendance=values["attendance"], supplement=values["supplement"],
                    target_date=target_date)
                confirmation = {
                    "token": token, "users": list(values["facility_users"]),
                    "activity": activity, "planned": planned, "attendance": values["attendance"],
                    "supplement": values["supplement"], "count": len(values["facility_users"]),
                    "target_date": target_date,
                }
            else:
                form_error = "入力内容と対象利用者を確認してください。"
                modal = "create"
        else:
            raise PermissionDenied("操作内容を確認できません。")
    elif request.GET.get("record_id"):
        if not permissions["view"]:
            raise PermissionDenied("活動記録を閲覧する権限がありません。")
        try:
            selected_record = ActivityRecord.objects.select_related(
                "facility_user", "activity_plan__activity_master", "activity_master", "recorder"
            ).get(pk=request.GET["record_id"])
        except (ActivityRecord.DoesNotExist, ValueError):
            raise PermissionDenied("活動記録を確認できません。")
        modal = "edit" if request.GET.get("edit") == "1" else "delete" if request.GET.get("delete") == "1" else "detail"
        if modal == "edit":
            form = ActivityRecordEditForm(initial={"attendance": selected_record.attendance, "supplement": selected_record.supplement})
        elif modal == "delete":
            form = ActivityRecordDeleteForm()
            try:
                delete_warning = preview_activity_record_delete(selected_record)
            except ActivityRecordOperationError as exc:
                form_error = str(exc)

    if form is None and permissions["create"] and not confirmation:
        form = ActivityRecordCreateForm(eligible_users=eligible_queryset, target_date=target_date,
                                        allow_unplanned=target_date == today)
    records = []
    if permissions["view"]:
        start = timezone.make_aware(datetime.combine(target_date, time.min), timezone.get_current_timezone())
        end = timezone.make_aware(datetime.combine(target_date + timedelta(days=1), time.min), timezone.get_current_timezone())
        flat_records = list(ActivityRecord.objects.filter(
            Q(activity_plan__target_date=target_date)
            | Q(activity_plan__isnull=True, created_at__gte=start, created_at__lt=end)
        ).select_related("facility_user", "activity_plan__activity_master", "activity_master", "recorder")
            .order_by("facility_user__name_kana", "facility_user__full_name", "pk"))
        groups_by_key = {}
        for record in flat_records:
            if record.activity_plan_id:
                key = ("planned", record.activity_plan_id)
                activity = record.activity_plan.activity_master
            else:
                key = ("unplanned", record.activity_master_id)
                activity = record.activity_master
            group = groups_by_key.setdefault(key, {
                "planned": key[0] == "planned", "activity": activity, "records": [],
            })
            group["records"].append(record)
        records = sorted(groups_by_key.values(), key=lambda group: (
            group["activity"].sort_order or 0, group["activity"].activity_name, group["activity"].pk,
            0 if group["planned"] else 1,
        ))
    if selected_record is None and modal in ("edit", "delete") and request.GET.get("record_id"):
        try:
            selected_record = ActivityRecord.objects.select_related(
                "facility_user", "activity_plan__activity_master", "activity_master", "recorder"
            ).get(pk=request.GET["record_id"])
        except (ActivityRecord.DoesNotExist, ValueError):
            selected_record = None
    return render(request, "core/activity_record_list.html", {
        "permissions": permissions, "target_date": target_date, "today": today,
        "eligible_users": eligible, "records": records, "form": form,
        "plans_for_day": ActivityPlan.objects.filter(target_date=target_date).select_related("activity_master").order_by("start_time", "pk"),
        "activity_masters": ActivityMaster.objects.filter(is_active=ActivityMaster.Status.ACTIVE).order_by("sort_order", "pk") if target_date == today else ActivityMaster.objects.none(),
        "selected_record": selected_record, "modal": modal, "confirmation": confirmation,
        "form_error": form_error, "result_message": result_message,
        "delete_warning": delete_warning,
        "create_token": None,
        "edit_token": issue_activity_data_token(actor_id=request.user.pk, record=selected_record, operation="edit")
            if selected_record and permissions["edit"] else None,
        "delete_token": issue_activity_data_token(actor_id=request.user.pk, record=selected_record, operation="delete")
            if selected_record and permissions["delete"] else None,
        "can_add_observation": permissions["view"] and _can(request, "ACTIVITY_OBSERVATION", "create"),
    })


def _activity_observation_parent_summary(parent):
    return {
        "id": parent.pk,
        "facility_user_name": parent.facility_user.full_name,
        "target_date": parent.activity_plan.target_date if parent.activity_plan_id else timezone.localdate(parent.created_at),
        "activity_name": parent.activity_plan.activity_master.activity_name if parent.activity_plan_id else parent.activity_master.activity_name,
        "activity_type": "予定" if parent.activity_plan_id else "予定外",
        "registered_at": parent.created_at,
    }


def _activity_observation_queryset():
    return ActivityObservationRecord.objects.select_related(
        "activity_record__facility_user", "activity_record__activity_plan__activity_master",
        "activity_record__activity_master", "recorder",
    )


@require_http_methods(["GET", "POST"])
def activity_observation_list(request):
    permissions = {op: _can(request, "ACTIVITY_OBSERVATION", op)
                   for op in ("view", "create", "edit", "delete", "publish")}
    permissions["publish"] = permissions["view"] and permissions["publish"]
    if not any(permissions.values()):
        raise PermissionDenied("活動観察記録を利用する権限がありません。")
    can_view_activity_records = _can(request, "ACTIVITY_RECORD", "view")
    today = timezone.localdate()
    raw_date = request.POST.get("target_date") if request.method == "POST" else request.GET.get("date")
    try:
        target_date = date.fromisoformat(raw_date) if raw_date else today
    except (TypeError, ValueError):
        raise PermissionDenied("対象日を確認できません。")

    result_message = {"created": "活動観察記録を登録しました。", "updated": "活動観察記録を訂正しました。",
                      "deleted": "活動観察記録を削除しました。", "published": "公開状態を変更しました。"}.get(
                          request.GET.get("result"))
    error = None
    modal = ""
    confirmation = None
    selection_form = ActivityObservationSelectionForm(initial={"target_date": target_date}) if permissions["create"] else None
    create_form = None
    parent_candidates = []
    limited_selection = None
    selected_parent = None
    selected_record = None
    edit_form = delete_form = publication_form = None
    operation_token = None

    if request.method == "GET" and permissions["create"]:
        direct_parent_id = request.GET.get("activity_record_id")
        if direct_parent_id and can_view_activity_records:
            try:
                parent = ActivityRecord.objects.select_related(
                    "facility_user", "activity_plan__activity_master", "activity_master",
                ).get(pk=direct_parent_id)
                selected_parent = _activity_observation_parent_summary(parent)
                if selected_parent["target_date"] != target_date:
                    error = "選択した活動記録と対象日が一致しません。"
                else:
                    create_form = ActivityObservationCreateForm()
            except (ActivityRecord.DoesNotExist, TypeError, ValueError):
                error = "活動記録を確認できません。"
        elif request.GET.get("facility_user") or request.GET.get("target_date"):
            selection_form = ActivityObservationSelectionForm(request.GET)
            if selection_form.is_valid():
                user, chosen_date = selection_form.cleaned_data["facility_user"], selection_form.cleaned_data["target_date"]
                limited_selection = {"facility_user_id": user.pk, "target_date": chosen_date}
                parent_candidates = limited_parent_candidates(
                    facility_user_id=user.pk, target_date=chosen_date,
                )
                if parent_candidates:
                    create_form = ActivityObservationCreateForm()
                else:
                    error = "指定した利用者・対象日に活動記録がありません。"

    if request.method == "POST":
        action = request.POST.get("action", "")
        if request.POST.getlist("record_ids"):
            raise PermissionDenied("活動観察記録は1件ずつ操作してください。")
        try:
            if action == "prepare_create":
                if not permissions["create"]:
                    raise PermissionDenied("活動観察記録を作成する権限がありません。")
                create_form = ActivityObservationCreateForm(request.POST)
                parent_id = request.POST.get("activity_record_id", "")
                if can_view_activity_records:
                    parent = ActivityRecord.objects.select_related(
                        "facility_user", "activity_plan__activity_master", "activity_master",
                    ).get(pk=parent_id)
                    selected_parent = _activity_observation_parent_summary(parent)
                    if selected_parent["target_date"] != target_date:
                        raise ActivityObservationOperationError("選択した活動記録と対象日が一致しません。")
                else:
                    user_id = int(request.POST.get("limited_facility_user_id", ""))
                    chosen_date = date.fromisoformat(request.POST.get("limited_target_date", ""))
                    parent_candidates = limited_parent_candidates(facility_user_id=user_id, target_date=chosen_date)
                    selected_parent = next((row for row in parent_candidates if str(row["id"]) == str(parent_id)), None)
                    if selected_parent is None:
                        raise ActivityObservationOperationError("選択対象の活動記録を確認できません。")
                    limited_selection = {"facility_user_id": user_id, "target_date": chosen_date}
                    parent = ActivityRecord.objects.get(pk=parent_id)
                if create_form.is_valid():
                    confirmation = {
                        "token": issue_activity_observation_create_token(
                            actor_id=request.user.pk, activity_record_id=parent.pk,
                            record_category=create_form.cleaned_data["record_category"],
                            content=create_form.cleaned_data["content"],
                            limited_selection=((limited_selection["facility_user_id"], limited_selection["target_date"])
                                               if limited_selection else None),
                        ),
                        "parent": selected_parent,
                        "record_category": create_form.cleaned_data["record_category"],
                        "content": create_form.cleaned_data["content"],
                    }
                    modal = "confirm_create"
                else:
                    error, modal = "記録区分と記録内容を確認してください。", "create"
            elif action == "confirm_create":
                if not permissions["create"]:
                    raise PermissionDenied("活動観察記録を作成する権限がありません。")
                create_observation(request, token=request.POST.get("operation_token", ""))
                return redirect(f"{request.path}?date={target_date.isoformat()}&result=created")
            elif action in ("edit", "delete", "publish"):
                record_id = request.POST.get("record_id")
                if action == "edit" and not permissions["edit"]:
                    raise PermissionDenied("活動観察記録を訂正する権限がありません。")
                if action == "edit" and any(
                    field in request.POST for field in ("activity_record_id", "recorder_id", "created_at")
                ):
                    raise PermissionDenied("変更できない属性を含む訂正要求です。画面を再読み込みしてください。")
                if action == "delete" and not permissions["delete"]:
                    raise PermissionDenied("活動観察記録を削除する権限がありません。")
                if action == "publish" and not permissions["publish"]:
                    raise PermissionDenied("閲覧権限と公開権限が必要です。")
                selected_record = _activity_observation_queryset().get(pk=record_id)
                operation_token = request.POST.get("operation_token", "")
                if action == "edit":
                    edit_form = ActivityObservationEditForm(request.POST)
                    if edit_form.is_valid():
                        update_observation(request, record_id=selected_record.pk, token=operation_token,
                                           record_category=edit_form.cleaned_data["record_category"],
                                           content=edit_form.cleaned_data["content"], reason=edit_form.cleaned_data["reason"])
                        return redirect(f"{request.path}?date={target_date.isoformat()}&result=updated")
                    error, modal = "訂正内容と理由を確認してください。", "edit"
                elif action == "delete":
                    delete_form = ActivityObservationDeleteForm(request.POST)
                    if delete_form.is_valid():
                        delete_observation(request, record_id=selected_record.pk, token=operation_token,
                                           reason=delete_form.cleaned_data["reason"])
                        return redirect(f"{request.path}?date={target_date.isoformat()}&result=deleted")
                    error, modal = "理由を入力し、この1件の削除を確認してください。", "delete"
                else:
                    publication_form = ActivityObservationPublicationForm(request.POST)
                    if publication_form.is_valid():
                        change_observation_publication(request, record_id=selected_record.pk, token=operation_token,
                                                       publish_status=publication_form.cleaned_data["publish_status"])
                        return redirect(f"{request.path}?date={target_date.isoformat()}&result=published")
                    error, modal = "公開状態を確認してください。", "publish"
            else:
                raise PermissionDenied("操作内容を確認できません。")
        except (ActivityObservationOperationError, ActivityRecord.DoesNotExist,
                ActivityObservationRecord.DoesNotExist, TypeError, ValueError) as exc:
            error = str(exc) if isinstance(exc, ActivityObservationOperationError) else "対象記録を確認できません。"
            modal = modal or action
            if request.POST.get("record_id"):
                try:
                    selected_record = _activity_observation_queryset().get(pk=request.POST["record_id"])
                    operation_token = request.POST.get("operation_token", "")
                except (ActivityObservationRecord.DoesNotExist, TypeError, ValueError):
                    selected_record = None

    if request.method == "GET" and request.GET.get("record_id"):
        record_id, modal = request.GET.get("record_id"), request.GET.get("operation", "detail")
        allowed = {"detail": permissions["view"], "edit": permissions["edit"],
                   "delete": permissions["delete"], "publish": permissions["publish"]}.get(modal, False)
        if not allowed:
            raise PermissionDenied("対象の活動観察記録を操作する権限がありません。")
        try:
            selected_record = _activity_observation_queryset().get(pk=record_id)
        except (ActivityObservationRecord.DoesNotExist, TypeError, ValueError):
            raise PermissionDenied("対象の活動観察記録を確認できません。")
        if modal == "edit":
            edit_form = ActivityObservationEditForm(initial={"record_category": selected_record.record_category,
                                                             "content": selected_record.content})
            operation_token = issue_activity_observation_token(actor_id=request.user.pk, record=selected_record, operation="edit")
        elif modal == "delete":
            delete_form = ActivityObservationDeleteForm()
            operation_token = issue_activity_observation_token(actor_id=request.user.pk, record=selected_record, operation="delete")
        elif modal == "publish":
            next_status = (ActivityObservationRecord.PublishStatus.PRIVATE
                           if selected_record.publish_status == ActivityObservationRecord.PublishStatus.PUBLISHED
                           else ActivityObservationRecord.PublishStatus.PUBLISHED)
            publication_form = ActivityObservationPublicationForm(initial={"publish_status": next_status})
            operation_token = issue_activity_observation_token(actor_id=request.user.pk, record=selected_record, operation="publish")

    observation_rows = []
    if permissions["view"]:
        start = timezone.make_aware(datetime.combine(target_date, time.min), timezone.get_current_timezone())
        end = timezone.make_aware(datetime.combine(target_date + timedelta(days=1), time.min), timezone.get_current_timezone())
        records = _activity_observation_queryset().filter(
            Q(activity_record__activity_plan__target_date=target_date)
            | Q(activity_record__activity_plan__isnull=True,
                activity_record__created_at__gte=start, activity_record__created_at__lt=end)
        ).order_by("activity_record__created_at", "pk")
        for record in records:
            observation_rows.append({
                "record": record,
                "edit_token": issue_activity_observation_token(actor_id=request.user.pk, record=record, operation="edit") if permissions["edit"] else None,
                "delete_token": issue_activity_observation_token(actor_id=request.user.pk, record=record, operation="delete") if permissions["delete"] else None,
                "publish_token": issue_activity_observation_token(actor_id=request.user.pk, record=record, operation="publish") if permissions["publish"] else None,
            })

    return render(request, "core/activity_observation_list.html", {
        "permissions": permissions, "can_view_activity_records": can_view_activity_records,
        "target_date": target_date, "today": today, "result_message": result_message,
        "error": error, "selection_form": selection_form, "create_form": create_form,
        "parent_candidates": parent_candidates, "limited_selection": limited_selection,
        "selected_parent": selected_parent, "confirmation": confirmation,
        "observation_rows": observation_rows, "selected_record": selected_record, "modal": modal,
        "edit_form": edit_form, "delete_form": delete_form, "publication_form": publication_form,
        "operation_token": operation_token,
    })


@require_http_methods(["GET", "POST"])
def photo_list(request):
    permissions = {operation: _can(request, "PHOTO_MANAGE", operation)
                   for operation in ("view", "create", "edit", "delete")}
    if not any(permissions.values()):
        raise PermissionDenied("写真を利用する権限がありません。")
    if request.method == "GET" and request.GET.get("action") == "tag-candidates":
        if not permissions["create"]:
            raise PermissionDenied("利用者候補を参照する権限がありません。")
        raw_date = request.GET.get("target_date", "")
        try:
            candidate_date = date.fromisoformat(raw_date)
        except (TypeError, ValueError):
            return JsonResponse({"error": "対象日を確認してください。"}, status=400)
        return JsonResponse({"results": [
            {"id": user.pk, "name": user.full_name}
            for user in photo_tag_candidates(candidate_date)
        ]})
    message = {"created": "写真を登録しました。", "updated": "内部コメントを変更しました。",
               "tagged": "利用者を関連付けました。", "untagged": "利用者タグを解除しました。",
               "deleted": "写真を削除しました。"}.get(request.GET.get("result"))
    error = None
    individual_raw = request.GET.get("facility_user_id")
    fixed_user = None
    today = timezone.localdate()
    raw_filter_date = request.GET.get("date", today.isoformat())
    selected_date = None
    if raw_filter_date != "all":
        try:
            selected_date = date.fromisoformat(raw_filter_date)
        except (TypeError, ValueError):
            selected_date = today
    search_query = request.GET.get("q", "").strip()[:100]
    tag_filter = request.GET.get("tag", "all")
    if tag_filter not in {"all", "tagged", "untagged"}:
        tag_filter = "all"
    return_params = request.GET.copy()
    for key in ("photo", "result", "action"):
        return_params.pop(key, None)
    return_to = request.path + ("?" + return_params.urlencode() if return_params else "")

    def result_redirect(result, photo_id=None):
        params = return_params.copy()
        params["result"] = result
        if photo_id is not None:
            params["photo"] = str(photo_id)
        query = params.urlencode()
        return redirect(request.path + ("?" + query if query else ""))

    if individual_raw is not None:
        if not permissions["create"] or not individual_raw.isdecimal() or request.GET.get("bathing_record_id"):
            raise PermissionDenied("対象利用者を確認できません。")
        fixed_user = get_object_or_404(FacilityUser, pk=int(individual_raw))
        if derive_facility_user_status(fixed_user, today) != "利用中":
            raise PermissionDenied("対象利用者を確認できません。")
    bathing_record = BathRecord.objects.filter(pk=request.GET.get("bathing_record_id")).first() if request.GET.get("bathing_record_id", "").isdigit() else None
    photo_mode = "individual" if fixed_user else "bath" if bathing_record else "normal"
    form_target_date = bathing_record.bath_plan.target_date if bathing_record else today
    create_form = PhotoCreateForm(target_date=form_target_date, initial={
        "photo_category": Photo.Category.BATHING_SKIN if bathing_record else Photo.Category.GENERAL,
        "bathing_record": bathing_record,
    }, fixed_user=fixed_user, fixed_bathing_record=bathing_record) if permissions["create"] else None
    create_token = issue_photo_create_token(actor_id=request.user.pk, mode=photo_mode,
        facility_user_id=fixed_user.pk if fixed_user else None, target_date=form_target_date,
        bathing_record_id=bathing_record.pk if bathing_record else None) if permissions["create"] and request.method == "GET" else None
    alternate_token = issue_photo_create_token(actor_id=request.user.pk,
        mode="normal" if photo_mode == "bath" else "bath") if permissions["create"] and request.method == "GET" and not fixed_user else None
    comment_form = PhotoCommentForm()
    tag_form = PhotoTagForm()
    delete_form = PhotoDeleteForm()
    if request.method == "POST":
        action = request.POST.get("action", "")
        if action == "create":
            if not permissions["create"]:
                raise PermissionDenied("写真を登録する権限がありません。")
            create_token = request.POST.get("operation_token", "")
            alternate_token = request.POST.get("alternate_operation_token", "")
            create_probe = PhotoCreateForm(request.POST, request.FILES, fixed_user=fixed_user,
                                           fixed_bathing_record=bathing_record)
            create_probe.is_valid()
            candidate_date = photo_target_date(captured_at=create_probe.cleaned_data.get("captured_at"))
            create_form = PhotoCreateForm(request.POST, request.FILES, fixed_user=fixed_user,
                                          fixed_bathing_record=bathing_record,
                                          target_date=candidate_date)
            if create_form.is_valid():
                try:
                    selected_mode = photo_mode if fixed_user else (
                        "bath" if create_form.cleaned_data["photo_category"] == Photo.Category.BATHING_SKIN else "normal")
                    selected_token = create_token if selected_mode == photo_mode else alternate_token
                    photo = create_photo(
                        request, token=selected_token,
                        uploaded=create_form.cleaned_data["photo_file"],
                        facility_users=create_form.cleaned_data["facility_users"],
                        comment=create_form.cleaned_data["comment"],
                        captured_at=create_form.cleaned_data["captured_at"],
                        photo_category=create_form.cleaned_data["photo_category"],
                        bathing_record_id=(create_form.cleaned_data["bathing_record"].pk
                                           if create_form.cleaned_data["bathing_record"] else None),
                        expected_mode=selected_mode,
                        expected_facility_user_id=fixed_user.pk if fixed_user else None,
                        expected_bathing_record_id=bathing_record.pk if bathing_record else None,
                    )
                    return result_redirect("created", photo.pk)
                except PhotoOperationError as exc:
                    create_form.add_error(None, str(exc))
            else:
                create_form.add_error(None, "写真ファイルと入力内容を確認してください。")
        else:
            try:
                photo_id = int(request.POST.get("photo_id", ""))
                if action == "comment":
                    if not permissions["edit"]:
                        raise PermissionDenied("内部コメントを変更する権限がありません。")
                    comment_form = PhotoCommentForm(request.POST)
                    if not comment_form.is_valid():
                        raise PhotoOperationError("内部コメントを確認してください。")
                    edit_photo_comment(request, photo_id=photo_id,
                                       token=request.POST.get("operation_token", ""),
                                       comment=comment_form.cleaned_data["comment"])
                    return result_redirect("updated", photo_id)
                if action == "tag_add":
                    if not permissions["edit"]:
                        raise PermissionDenied("利用者タグを変更する権限がありません。")
                    photo_for_tag = Photo.objects.prefetch_related("facility_user_relations").get(pk=photo_id)
                    tag_form = PhotoTagForm(
                        request.POST,
                        target_date=photo_target_date(captured_at=photo_for_tag.captured_at,
                                                      created_at=photo_for_tag.created_at),
                        exclude_ids=photo_for_tag.facility_user_relations.values_list(
                            "facility_user_id", flat=True
                        ),
                    )
                    if not tag_form.is_valid():
                        raise PhotoOperationError("関連利用者を選択してください。")
                    add_photo_tag(request, photo_id=photo_id,
                                  token=request.POST.get("operation_token", ""),
                                  facility_user_id=tag_form.cleaned_data["facility_user"].pk)
                    return result_redirect("tagged", photo_id)
                if action == "tag_remove":
                    if not permissions["edit"]:
                        raise PermissionDenied("利用者タグを変更する権限がありません。")
                    remove_photo_tag(request, photo_id=photo_id, tag_id=request.POST.get("tag_id"),
                                     token=request.POST.get("operation_token", ""))
                    return result_redirect("untagged", photo_id)
                if action == "delete":
                    if not permissions["delete"]:
                        raise PermissionDenied("写真を削除する権限がありません。")
                    delete_form = PhotoDeleteForm(request.POST)
                    if not delete_form.is_valid():
                        raise PhotoOperationError("理由を入力し、削除対象と関連利用者への影響を確認してください。")
                    delete_photo(request, photo_id=photo_id,
                                 token=request.POST.get("operation_token", ""),
                                 reason=delete_form.cleaned_data["reason"])
                    return result_redirect("deleted")
                raise PermissionDenied("操作内容を確認できません。")
            except PhotoOperationError as exc:
                error = str(exc)
            except (TypeError, ValueError, Photo.DoesNotExist):
                error = "対象写真を確認できません。"

    photos = []
    visible_count = 0
    candidate_cache = {}
    if permissions["view"]:
        source_photos = Photo.objects.select_related("recorder").prefetch_related(
            "facility_user_relations__facility_user"
        ).order_by("-created_at", "-pk")
        for photo in source_photos:
            tags = sorted(
                photo.facility_user_relations.all(),
                key=lambda relation: (
                    relation.facility_user.name_kana,
                    relation.facility_user.full_name,
                    relation.facility_user_id,
                    relation.pk,
                ),
            )
            target_day = photo_target_date(captured_at=photo.captured_at, created_at=photo.created_at)
            if selected_date is not None and target_day != selected_date:
                continue
            if tag_filter == "tagged" and not tags or tag_filter == "untagged" and tags:
                continue
            if search_query:
                searchable = " ".join([photo.comment, *(tag.facility_user.full_name for tag in tags)])
                if search_query.casefold() not in searchable.casefold():
                    continue
            visible_count += 1
            if target_day not in candidate_cache:
                candidate_cache[target_day] = photo_tag_candidates(target_day)
            all_candidates = candidate_cache[target_day]
            excluded_ids = {relation.facility_user_id for relation in tags}
            candidate_users = [user for user in all_candidates if user.pk not in excluded_ids] if permissions["edit"] else []
            has_published_no27 = NotebookPhotoRelation.objects.filter(
                photo_id=photo.pk, publish_status=NotebookPhotoRelation.PublishStatus.PUBLISHED
            ).exists()
            tag_views = [{
                "relation": relation,
                "user": relation.facility_user,
                "can_remove": permissions["edit"] and not has_published_no27,
                "token": issue_photo_token(
                    actor_id=request.user.pk, photo=photo, operation="tag_remove", tag_id=relation.pk
                ) if permissions["edit"] and not has_published_no27 else None,
            } for relation in tags]
            per_photo_tag_form = PhotoTagForm(
                target_date=target_day, exclude_ids=excluded_ids, candidate_users=candidate_users
            ) if permissions["edit"] else None
            photos.append({
                "record": photo,
                "target_date": target_day,
                "capture_time_known": photo.captured_at is not None,
                "related_count": len(tag_views),
                "preview_tags": tag_views[:2],
                "tag_remainder_count": max(0, len(tag_views) - 2),
                "can_remove_tags": any(tag["can_remove"] for tag in tag_views),
                "has_published_no27": has_published_no27,
                "image_url": reverse("photo-image", args=(photo.pk,)),
                "comment_form": PhotoCommentForm(initial={"comment": photo.comment}),
                "tag_form": per_photo_tag_form,
                "candidate_count": len(candidate_users),
                "can_add_tag": bool(candidate_users),
                "comment_token": issue_photo_token(actor_id=request.user.pk, photo=photo, operation="comment")
                if permissions["edit"] else None,
                "tag_add_token": issue_photo_token(actor_id=request.user.pk, photo=photo, operation="tag_add")
                if permissions["edit"] else None,
                "delete_token": issue_photo_token(actor_id=request.user.pk, photo=photo, operation="delete")
                if permissions["delete"] else None,
                "tags": tag_views,
            })

    open_create_modal = request.method == "POST" and request.POST.get("action") == "create" and bool(error or create_form.errors)
    selected_photo_id = request.GET.get("photo")
    if request.method == "POST" and request.POST.get("action") != "create":
        selected_photo_id = request.POST.get("photo_id") or selected_photo_id
    all_date_params = return_params.copy()
    all_date_params["date"] = "all"
    all_dates_url = request.path + "?" + all_date_params.urlencode()
    return render(request, "core/photo_list.html", {
        "permissions": permissions,
        "photos": photos,
        "visible_count": visible_count,
        "today": today,
        "selected_date": raw_filter_date,
        "search_query": search_query,
        "tag_filter": tag_filter,
        "create_form": create_form,
        "create_token": create_token,
        "alternate_token": alternate_token,
        "fixed_user": fixed_user,
        "bathing_record": bathing_record,
        "comment_form": comment_form,
        "delete_form": delete_form,
        "error": error,
        "message": message,
        "selected_photo_id": selected_photo_id,
        "open_create_modal": open_create_modal,
        "photo_target_date": form_target_date,
        "return_to": return_to,
        "all_dates_url": all_dates_url,
    })


@require_http_methods(["GET"])
def photo_image(request, photo_id):
    if not getattr(getattr(request, "user", None), "is_authenticated", False):
        raise PermissionDenied("写真を参照する権限がありません。")
    try:
        photo = get_photo_for_image(request, photo_id=photo_id)
        response = FileResponse(photo.file_reference.open("rb"), content_type=(
            "image/png" if photo.file_reference.name.lower().endswith(".png") else "image/jpeg"
        ))
    except PhotoOperationError as exc:
        if not _can(request, "PHOTO_MANAGE", "view"):
            raise PermissionDenied("写真を参照する権限がありません。") from exc
        raise Http404("写真がありません。") from exc
    except (OSError, ValueError) as exc:
        raise Http404("写真ファイルがありません。") from exc
    response["Cache-Control"] = "private, no-store, max-age=0"
    response["Pragma"] = "no-cache"
    response["X-Content-Type-Options"] = "nosniff"
    response["Cross-Origin-Resource-Policy"] = "same-origin"
    response["Content-Disposition"] = content_disposition_header(False, f"photo-{photo.pk}")
    return response


@require_http_methods(["GET"])
def bath_plan_calendar(request):
    _require_screen_permission(request, "BATH_PLAN", "view")
    today = timezone.localdate()
    raw_date = request.GET.get("date")
    try:
        target_date = date.fromisoformat(raw_date) if raw_date else today
    except (TypeError, ValueError):
        target_date = today
    opening = evaluate_facility_opening(target_date)
    can_view_records = _can(request, "BATH_RECORD", "view")
    weeks = calendar.Calendar(firstweekday=0).monthdatescalendar(target_date.year, target_date.month)
    all_dates = [day for week in weeks for day in week]
    records = {}
    if can_view_records:
        grouped = BathRecord.objects.filter(
            bath_plan__target_date__range=(min(all_dates), max(all_dates)),
            bath_plan__facility_user__isnull=False,
        ).values("bath_plan__target_date", "implementation_status").annotate(total=Count("pk"))
        for item in grouped:
            counts = records.setdefault(item["bath_plan__target_date"], {"total": 0, "performed": 0})
            counts["total"] += item["total"]
            if item["implementation_status"] == BathRecord.ImplementationStatus.PERFORMED:
                counts["performed"] += item["total"]
    calendar_weeks = []
    for week in weeks:
        days = []
        for day in week:
            day_opening = evaluate_facility_opening(day)
            counts = records.get(day, {"total": 0, "performed": 0})
            days.append({"date": day, "opening": day_opening,
                         "count": counts["performed"] if day < today and can_view_records else len(bath_plan_candidates(day)) if day >= today else None,
                         "has_records": bool(counts["total"]), "past": day < today})
        calendar_weeks.append(days)
    month_start = target_date.replace(day=1)
    previous_month = month_start - timedelta(days=1)
    next_month = (month_start + timedelta(days=32)).replace(day=1)
    origin = request.GET.get("origin", "")
    if origin not in {"a1", "a3"}:
        origin = "a1" if urlsplit(request.META.get("HTTP_REFERER", "")).path == reverse("bath-record-list") else "a3"
    form = BathPlanDateForm(initial={"target_date": target_date})
    return render(request, "core/bath_plan_calendar.html", {
        "form": form, "target_date": target_date, "opening": opening, "today": today,
        "weeks": calendar_weeks, "previous_month": previous_month, "next_month": next_month,
        "origin": origin, "can_view_records": can_view_records,
    })


@require_http_methods(["GET", "POST"])
def bath_plan_day(request):
    permissions = {op: _can(request, "BATH_PLAN", op) for op in ("view", "create", "edit", "delete")}
    if not any(permissions.values()):
        raise PermissionDenied("入浴予定を利用する権限がありません。")
    _require_screen_permission(request, "BATH_PLAN", "view")
    today = timezone.localdate()
    raw_date = request.POST.get("target_date") if request.method == "POST" else request.GET.get("date")
    try:
        target_date = date.fromisoformat(raw_date) if raw_date else today
    except (TypeError, ValueError):
        target_date = today
    mode = "past" if target_date < today else "future" if target_date > today else "today"
    message = ""
    save_form = BathPlanSaveForm()
    if request.method == "POST":
        if mode != "today":
            raise PermissionDenied("当日分だけを確定できます。")
        save_form = BathPlanSaveForm(request.POST)
        if save_form.is_valid():
            try:
                save_bath_plan_day(
                    request, target_date=target_date,
                    posted_rows=save_form.cleaned_data["planned_rows"],
                    state_token=save_form.cleaned_data["state_token"],
                    confirm_deletions=save_form.cleaned_data["confirm_deletions"],
                    operation_sequence=save_form.cleaned_data["operation_sequence"] or None,
                )
                return redirect(f"{reverse('bath-plan-day')}?date={target_date.isoformat()}&result=saved&origin={request.POST.get('origin', 'a3') if request.POST.get('origin') in {'a1', 'a3'} else 'a3'}")
            except BathPlanError as exc:
                message = str(exc)
        else:
            message = "入力内容を確認してください。"
    if request.GET.get("result") == "saved":
        message = "入浴予定を確定しました。"
    try:
        version_id, slots, by_slot, candidates = bath_plan_day_display(target_date)
    except BathPlanError as exc:
        version_id, slots, by_slot, candidates = None, [], {}, bath_plan_candidates(target_date)
        message = message or str(exc)
    rows = []
    can_view_bath_records = _can(request, "BATH_RECORD", "view")
    can_view_notebooks = _can(request, "NOTEBOOK_MANAGE", "view")
    past_summary = None
    candidate_ids = {item["id"] for item in candidates}
    if mode == "past":
        assigned_plans = [plan for plan in by_slot.values() if plan.facility_user_id]
        records_by_plan = {}
        if can_view_bath_records and assigned_plans:
            records_by_plan = {
                record.bath_plan_id: record
                for record in BathRecord.objects.filter(
                    bath_plan_id__in=[plan.pk for plan in assigned_plans]
                )
            }
        notebooks_by_user = {}
        if can_view_notebooks and assigned_plans:
            notebooks_by_user = dict(Notebook.objects.filter(
                facility_user_id__in=[plan.facility_user_id for plan in assigned_plans],
                target_date=target_date,
            ).values_list("facility_user_id", "pk"))
        for plan in sorted(assigned_plans, key=lambda row: (row.bath_slot.slot_number, row.pk)):
            record = records_by_plan.get(plan.pk)
            notebook_id = notebooks_by_user.get(plan.facility_user_id)
            rows.append({
                "slot": plan.bath_slot, "plan": plan, "user": plan.facility_user,
                "staff": plan.assigned_staff, "record": record,
                "notebook_url": (
                    f"{reverse('notebook-detail', args=(plan.facility_user_id,))}"
                    f"?history=1&date={target_date.isoformat()}"
                ) if notebook_id else "",
            })
        if can_view_bath_records:
            past_summary = {
                "assigned": len(rows),
                "performed": sum(
                    row["record"] is not None and row["record"].implementation_status == BathRecord.ImplementationStatus.PERFORMED
                    for row in rows
                ),
                "not_performed": sum(
                    row["record"] is not None and row["record"].implementation_status == BathRecord.ImplementationStatus.NOT_PERFORMED
                    for row in rows
                ),
                "no_record": sum(row["record"] is None for row in rows),
            }
    else:
        from core.services.bath_plans import _has_bath_record_or_deleted_record
        for slot in slots:
            plan = by_slot.get(slot.pk)
            user_options = list(candidates)
            if plan and plan.facility_user_id and plan.facility_user_id not in candidate_ids:
                user_options.append({"id": plan.facility_user_id,
                                     "name": plan.facility_user.full_name + "（候補外・既存割当）",
                                     "kind": "既存割当", "bathing_preference": "要確認"})
            locked = bool(plan and _has_bath_record_or_deleted_record(plan.pk)) if mode == "today" else False
            rows.append({"slot": slot, "plan": plan, "locked": locked,
                         "user": getattr(plan, "facility_user", None),
                         "staff": getattr(plan, "assigned_staff", None), "user_options": user_options})
    active_staff = list(SystemUser.objects.filter(
        account_type=SystemUser.AccountType.STAFF,
        account_status=SystemUser.AccountStatus.ENABLED,
        credential_status=SystemUser.CredentialStatus.REGULAR,
    ).order_by("full_name", "pk"))
    active_staff_ids = {staff.pk for staff in active_staff}
    assigned_staff_ids = {row.assigned_staff_id for row in by_slot.values() if row.assigned_staff_id}
    retired_staff = list(SystemUser.objects.filter(pk__in=assigned_staff_ids - active_staff_ids).order_by("full_name", "pk"))
    for staff in active_staff:
        staff.display_name = staff.full_name
    for staff in retired_staff:
        staff.display_name = f"{staff.full_name}（無効・既存割当）"
    staff_options = active_staff + retired_staff
    state_token = issue_bath_plan_token(request, target_date, version_id, list(by_slot.values())) if mode == "today" and version_id else ""
    opening = evaluate_facility_opening(target_date)
    origin = request.POST.get("origin", "a3") if request.method == "POST" else request.GET.get("origin", "a3")
    if origin not in {"a1", "a3"}:
        origin = "a3"
    return render(request, "core/bath_plan_day.html", {
        "target_date": target_date, "today": today, "mode": mode, "rows": rows,
        "candidates": candidates, "staff_options": staff_options,
        "active_staff_options": active_staff,
        "basic_count": sum(item["kind"] == "基本利用" for item in candidates),
        "additional_count": sum(item["kind"] == "追加利用" for item in candidates),
        "holiday_unconfirmed": opening.holiday_unconfirmed,
        "opening": opening,
        "state_token": state_token, "message": message, "version_id": version_id,
        "permissions": permissions, "save_form": save_form,
        "can_edit_today": mode == "today" and opening.operating is True and bool(version_id) and any(permissions[op] for op in ("create", "edit", "delete")),
        "can_view_bath_records": can_view_bath_records,
        "can_view_notebooks": can_view_notebooks,
        "past_summary": past_summary,
        "origin": origin, "previous_date": target_date - timedelta(days=1),
        "next_date": target_date + timedelta(days=1),
    })


@require_http_methods(["GET"])
def bath_record_list(request):
    permissions = {op: _can(request, "BATH_RECORD", op)
                   for op in ("view", "create", "edit", "delete", "confirm", "publish")}
    if not any(permissions.values()):
        raise PermissionDenied("本日の入浴を利用する権限がありません。")
    today = timezone.localdate()
    plans = (BathPlan.objects.filter(target_date=today, facility_user__isnull=False)
             .select_related("bath_slot", "facility_user", "assigned_staff", "bath_record")
             .order_by("bath_slot__slot_number", "pk"))
    rows = []
    for plan in plans:
        actual_record = getattr(plan, "bath_record", None)
        has_record = actual_record is not None
        record = actual_record if permissions["view"] else None
        is_assigned_staff = plan.assigned_staff_id == request.user.pk
        rows.append({
            "plan": plan, "record": record, "has_record": has_record,
            "can_create": permissions["create"] and is_assigned_staff and not has_record
                and plan.assigned_staff_id is not None,
            "can_edit": record is not None and (permissions["edit"] or permissions["confirm"]),
            "is_assigned_staff": is_assigned_staff,
        })
    staff_only_count = BathPlan.objects.filter(
        target_date=today, facility_user__isnull=True, assigned_staff__isnull=False,
    ).count()
    user_only_count = BathPlan.objects.filter(
        target_date=today, facility_user__isnull=False, assigned_staff__isnull=True,
    ).count()
    return render(request, "core/bath_record_list.html", {
        "today": today, "rows": rows, "permissions": permissions,
        "staff_only_count": staff_only_count, "user_only_count": user_only_count,
    })


@require_http_methods(["GET", "POST"])
def bath_record_detail(request, plan_id=None, record_id=None):
    permissions = {op: _can(request, "BATH_RECORD", op)
                   for op in ("view", "create", "edit", "delete", "confirm", "publish")}
    if not any(permissions.values()):
        raise PermissionDenied("入浴記録を利用する権限がありません。")
    message = ""
    record = BathRecord.objects.select_related(
        "bath_plan__bath_slot", "bath_plan__facility_user", "bath_plan__assigned_staff",
        "recorded_by", "confirmed_by",
    ).filter(pk=record_id).first() if record_id else None
    if record_id and record is None:
        raise Http404("入浴記録がありません。")
    plan = record.bath_plan if record else get_object_or_404(
        BathPlan.objects.select_related("bath_slot", "facility_user", "assigned_staff"), pk=plan_id
    )
    form = None
    delete_form = BathRecordDeleteForm()
    publish_form = None
    if request.method == "POST":
        action = request.POST.get("action")
        try:
            if action == "create":
                form = BathRecordForm(request.POST)
                if not form.is_valid():
                    raise BathRecordError("入力内容を確認してください。")
                data = form.cleaned_data
                created = create_bath_record(
                    request, plan_id=plan.pk, implementation_status=data["implementation_status"],
                    started_at=data["started_at"], ended_at=data["ended_at"],
                    not_performed_reason=data["not_performed_reason"], skin_status=data["skin_status"],
                    special_note=data["special_note"],
                )
                return redirect("bath-record-detail", record_id=created.pk) if permissions["view"] else redirect("bath-record-list")
            if not record:
                raise BathRecordError("対象の入浴記録を確認できません。")
            if action == "edit":
                form = BathRecordForm(request.POST, instance=record)
                if not form.is_valid():
                    raise BathRecordError("入力内容を確認してください。")
                data = form.cleaned_data
                edit_bath_record(
                    request, record_id=record.pk,
                    implementation_status=data["implementation_status"], started_at=data["started_at"],
                    ended_at=data["ended_at"], not_performed_reason=data["not_performed_reason"],
                    skin_status=data["skin_status"], special_note=data["special_note"],
                    confirmation_comment=data["confirmation_comment"],
                )
                return redirect("bath-record-detail", record_id=record.pk) if permissions["view"] else redirect("bath-record-list")
            if action == "confirm":
                confirm_bath_record(request, record_id=record.pk,
                                    confirmation_comment=request.POST.get("confirmation_comment", ""))
                return redirect("bath-record-detail", record_id=record.pk) if permissions["view"] else redirect("bath-record-list")
            if action == "publish":
                publish_form = BathRecordPublishForm(request.POST)
                if not publish_form.is_valid():
                    raise BathRecordError("公開状態を確認してください。")
                change_bath_record_publication(
                    request, record_id=record.pk,
                    special_note_publish_status=publish_form.cleaned_data["special_note_publish_status"],
                    confirmation_comment_publish_status=publish_form.cleaned_data["confirmation_comment_publish_status"],
                )
                return redirect("bath-record-detail", record_id=record.pk) if permissions["view"] else redirect("bath-record-list")
            if action == "delete":
                delete_form = BathRecordDeleteForm(request.POST)
                if not delete_form.is_valid():
                    raise BathRecordError("削除理由と確認チェックを入力してください。")
                delete_bath_record(request, record_id=record.pk, reason=delete_form.cleaned_data["reason"])
                return redirect("bath-record-list")
            raise BathRecordError("操作内容を確認してください。")
        except BathRecordError as exc:
            message = str(exc)
    if form is None and not record and permissions["create"]:
        form = BathRecordForm(initial={
            "started_at": plan.bath_slot.start_time.strftime("%H:%M"),
            "ended_at": plan.bath_slot.end_time.strftime("%H:%M"),
        })
    if form is None and record and (permissions["edit"] or permissions["confirm"]):
        form = BathRecordForm(instance=record)
    if request.method == "GET" and not permissions["view"] and record:
        raise PermissionDenied("入浴記録を参照する権限がありません。")
    if request.method == "GET":
        publish_form = BathRecordPublishForm(initial={
            "special_note_publish_status": record.special_note_publish_status,
            "confirmation_comment_publish_status": record.confirmation_comment_publish_status,
        }) if record else None
    bath_photos = list(record.photos.order_by("-created_at", "-pk")) if record and _can(request, "PHOTO_MANAGE", "view") else []
    return render(request, "core/bath_record_detail.html", {
        "today": timezone.localdate(), "plan": plan, "record": record, "form": form,
        "delete_form": delete_form, "publish_form": publish_form,
        "permissions": permissions, "message": message,
        "can_correct": bool(record and (permissions["edit"] or permissions["confirm"])),
        "can_create_photo": _can(request, "PHOTO_MANAGE", "create"),
        "bath_photos": bath_photos,
    })


@require_http_methods(["GET", "POST"])
def visit_schedule(request):
    """A-3 daily visit/absence view; only authorized views can trigger catch-up."""
    _require_screen_permission(request, "VISIT_CHANGE", "view")
    today = timezone.localdate()
    raw_date = request.POST.get("target_date") if request.method == "POST" else request.GET.get("date")
    try:
        target_date = date.fromisoformat(raw_date) if raw_date else today
    except (TypeError, ValueError):
        target_date = today
        message = "対象日を読み取れなかったため、本日を表示しています。"
    else:
        message = ""

    facility_users = FacilityUser.objects.all().order_by("name_kana", "full_name", "pk")
    form = VisitPlanChangeForm(target_date=target_date)
    form.fields["facility_user_id"].queryset = facility_users
    form.fields["target_date"].initial = target_date
    active_modal = ""
    if request.method == "POST":
        action = request.POST.get("action")
        if action == "create":
            active_modal = request.POST.get("operation_type", "")
            post_data = request.POST.copy()
            category = None
            try:
                selected_user = facility_users.get(pk=post_data.get("facility_user_id"))
                selected_visit = derive_daily_visit(selected_user, target_date)
            except (FacilityUser.DoesNotExist, TypeError, ValueError):
                selected_user = selected_visit = None
            active_changes = selected_visit.changes if selected_visit else ()
            if active_modal == "additional":
                weekly = applicable_weekly_plan(selected_user, target_date) if selected_user else None
                base_attendance = getattr(weekly, f"attendance_{('mon', 'tue', 'wed', 'thu', 'fri', 'sat', 'sun')[target_date.weekday()]}", None) if weekly else None
                has_additional = any(
                    change.change_category == VisitPlanChange.ChangeCategory.ADDITIONAL_USE
                    for change in active_changes
                )
                if (selected_user and derive_facility_user_status(selected_user, target_date) == "利用中"
                        and base_attendance in (None, WeeklyPlanVersion.DayValue.NO) and not has_additional):
                    category = VisitPlanChange.ChangeCategory.ADDITIONAL_USE
            elif active_modal == "bathing":
                has_content_change = any(
                    change.change_category == VisitPlanChange.ChangeCategory.CONTENT_CHANGE
                    for change in active_changes
                )
                if selected_visit and selected_visit.status in {"基本利用", "追加利用"} and not has_content_change:
                    category = VisitPlanChange.ChangeCategory.CONTENT_CHANGE
            elif active_modal == "absence":
                if target_date == today and selected_visit and selected_visit.status in {"基本利用", "追加利用"}:
                    category = VisitPlanChange.ChangeCategory.SAME_DAY_ABSENCE
                elif target_date > today and selected_visit and selected_visit.status == "基本利用":
                    category = VisitPlanChange.ChangeCategory.SCHEDULED_ABSENCE
            if active_modal in {"additional", "absence", "bathing"} and category:
                # The operation button determines the category; submitted client values cannot switch operations.
                post_data["change_category"] = category
            form = VisitPlanChangeForm(post_data, target_date=target_date)
            form.fields["facility_user_id"].queryset = facility_users
            if active_modal not in {"additional", "absence", "bathing"} or category is None:
                post_data["change_category"] = ""
                form = VisitPlanChangeForm(post_data, target_date=target_date)
                form.fields["facility_user_id"].queryset = facility_users
                form.add_error(None, "対象日の来所状態を確認できないため、この操作は登録できません。")
            if form.is_valid():
                values = form.cleaned_data
                try:
                    create_visit_change(
                        request,
                        facility_user_id=values["facility_user_id"].pk,
                        target_date=values["target_date"],
                        category=values["change_category"],
                        applicant_type=values["applicant_type"],
                        applicant_name=values["applicant_name"],
                        reason=values["reason"],
                        supplement=values["supplement"],
                        bathing_preference=values["bathing_preference"] or None,
                    )
                    return redirect(f"{reverse('visit-schedule')}?date={target_date.isoformat()}")
                except VisitScheduleOperationError as exc:
                    form.add_error(None, str(exc))
        elif action == "cancel":
            if not _can(request, "VISIT_CHANGE", "delete"):
                raise PermissionDenied("利用予定変更を取り消す権限がありません。")
            try:
                cancel_visit_change(
                    request,
                    change_id=int(request.POST.get("change_id", "")),
                    reason=request.POST.get("cancel_reason", ""),
                )
                return redirect(f"{reverse('visit-schedule')}?date={target_date.isoformat()}")
            except (VisitScheduleOperationError, TypeError, ValueError) as exc:
                message = str(exc) if isinstance(exc, VisitScheduleOperationError) else "対象の利用予定変更を確認してください。"
        else:
            message = "操作内容を確認してください。"

    if target_date == today:
        try:
            recheck_target_day()
        except Exception as exc:
            message = message or "本日の予定再判定を完了できませんでした。画面を再読み込みしてください。"
            try:
                log_recheck_failure(exc, target_date=today)
            except Exception:
                pass

    visits = [derive_daily_visit(user, target_date) for user in facility_users]
    attendance_visits = [visit for visit in visits if visit.status in {"基本利用", "追加利用"}]
    absence_visits = [visit for visit in visits if visit.status in {"予定欠席", "当日欠席"}]
    review_visits = [
        visit for visit in visits
        if visit.review_required and visit.status not in {"基本利用", "追加利用", "予定欠席", "当日欠席"}
    ]
    weekday = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")[target_date.weekday()]
    additional_candidates = []
    for visit in visits:
        if derive_facility_user_status(visit.facility_user, target_date) != "利用中":
            continue
        weekly = applicable_weekly_plan(visit.facility_user, target_date)
        base_attendance = getattr(weekly, f"attendance_{weekday}") if weekly else None
        has_active_additional = any(
            change.change_category == VisitPlanChange.ChangeCategory.ADDITIONAL_USE
            for change in visit.changes
        )
        if (base_attendance in (None, WeeklyPlanVersion.DayValue.NO)
                and not has_active_additional):
            additional_candidates.append(visit)
    absence_candidates = [
        visit for visit in attendance_visits
        if (target_date == today or (target_date > today and visit.status == "基本利用"))
    ]
    bathing_candidates = [
        visit for visit in attendance_visits
        if not any(change.change_category == VisitPlanChange.ChangeCategory.CONTENT_CHANGE
                   for change in visit.changes)
    ]
    query = request.GET.get("q", "").strip() if request.method == "GET" else ""
    active_tab = request.GET.get("tab", "attendance") if request.method == "GET" else "attendance"
    if active_tab not in {"attendance", "absence"}:
        active_tab = "attendance"
    if query:
        needle = query.casefold()
        matches = lambda visit: needle in visit.facility_user.full_name.casefold() or needle in visit.facility_user.name_kana.casefold()
        attendance_visits = [visit for visit in attendance_visits if matches(visit)]
        absence_visits = [visit for visit in absence_visits if matches(visit)]
    modal_selected_visit = None
    if active_modal and form.is_bound:
        selected_id = form.data.get("facility_user_id")
        modal_selected_visit = next(
            (visit for visit in visits if str(visit.facility_user.pk) == str(selected_id)), None,
        )
    candidate_lists = {
        "additional": additional_candidates,
        "absence": absence_candidates,
        "bathing": bathing_candidates,
    }
    modal_selected_missing = bool(
        modal_selected_visit and active_modal in candidate_lists
        and all(visit.facility_user.pk != modal_selected_visit.facility_user.pk
                for visit in candidate_lists[active_modal])
    )
    opening = evaluate_facility_opening(target_date)
    calendar_exception = opening.calendar_exception
    operating_label = (
        "営業" if opening.operating is True else "休業" if opening.operating is False
        else "基本営業設定未登録／適用開始日前"
    )
    return render(request, "core/visit_schedule.html", {
        "target_date": target_date,
        "today": today,
        "previous_date": target_date - timedelta(days=1),
        "next_date": target_date + timedelta(days=1),
        "visits": visits,
        "attendance_visits": attendance_visits,
        "absence_visits": absence_visits,
        "review_visits": review_visits,
        "additional_candidates": additional_candidates,
        "absence_candidates": absence_candidates,
        "bathing_candidates": bathing_candidates,
        "basic_count": sum(visit.status == "基本利用" for visit in visits),
        "additional_count": sum(visit.status == "追加利用" for visit in visits),
        "attendance_count": sum(visit.status in {"基本利用", "追加利用"} for visit in visits),
        "bathing_count": sum(visit.status in {"基本利用", "追加利用"}
                              and visit.bathing_preference == VisitPlanChange.BathingPreference.YES
                              for visit in visits),
        "scheduled_absence_count": sum(visit.status == "予定欠席" for visit in visits),
        "same_day_absence_count": sum(visit.status == "当日欠席" for visit in visits),
        "form": form,
        "active_modal": active_modal,
        "source_detail": request.method == "POST" and request.POST.get("source_detail") == "1",
        "modal_selected_visit": modal_selected_visit,
        "modal_selected_missing": modal_selected_missing,
        "search_query": query,
        "active_tab": active_tab,
        "can_create": _can(request, "VISIT_CHANGE", "create"),
        "can_delete": _can(request, "VISIT_CHANGE", "delete"),
        "message": message,
        "is_past": target_date < today,
        "operating_label": operating_label,
        "calendar_exception": calendar_exception,
        "operating_reason": opening.reason,
        "holiday_unconfirmed": opening.holiday_unconfirmed,
        "holiday_name": opening.holiday_name,
    })
