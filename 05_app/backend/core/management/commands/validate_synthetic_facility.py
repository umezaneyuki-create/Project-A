"""Read-only validation for the synthetic-facility foundation dataset."""

from __future__ import annotations

import json
from datetime import date, timedelta
from pathlib import Path

from django.conf import settings
from django.db.models import Q
from django.core.management.base import BaseCommand, CommandError
from django.db import connection
from django.utils import timezone
from django.contrib.auth.hashers import identify_hasher

from core.management.commands.generate_synthetic_facility import (
    ROLE_GENERAL,
    ROLE_MANAGER,
    ROLE_REVIEWER,
    SYNTHETIC_DATABASE_PREFIX,
    WEEKDAY_FIELDS,
    validate_synthetic_database_name,
)
from core.models import (
    ActivityPlan,
    ActivityRecord,
    ActivityObservationRecord,
    BathPlan,
    BathRecord,
    ContactMessage,
    FacilityOperationVersion,
    FacilityUser,
    HealthRecord,
    HealthMeasurementRecord,
    MealMenu,
    MealRecord,
    Notebook,
    OperationHistory,
    Photo,
    OtherRecord,
    PhotoFacilityUserRelation,
    NotebookPhotoRelation,
    PermissionRole,
    SystemUser,
    SystemSetting,
    WeeklyPlanVersion,
    WaterRecord,
)
from core.services.facility_operations import evaluate_facility_opening
from core.services.facility_operations import OPERATION_FIELDS
from core.services.facility_user_management import derive_facility_user_status
from core.services.record_publication_defaults import (
    PUBLICATION_DEFAULTS_FORM_FIELDS,
    PUBLICATION_DEFAULTS_DISPLAY_ROWS,
    PUBLICATION_SETTING_CATEGORY,
    PUBLICATION_STATUS_VALUES,
)


NOT_GENERATED = {
    "past_daily_records_outside_eligible_facility_days": (
        "No.4・37・38の利用可能性または営業状態が確認できない日、施設休業日は生成しない",
    ),
    "water_insight_bath_and_visit_changes": (
        "既存サービスが当日操作に限定する記録のため、過去実績は生成しない",
    ),
    "family_messages_and_replies": (
        "実送受信日時を過去に偽装できず、家族の通常認証も必要なため当日受入操作に残す",
    ),
    "confirmed_or_published_notebooks": (
        "既存の確認・公開条件を満たす確認者操作を自動生成せず、生成連絡帳は下書きに限定する",
    ),
}

# Classification describes the existing service contract. Historical No.4/37/38
# setup establishes the synthetic facility's state only for its approved window.
DATE_GENERATION_CLASSIFICATION = {
    "health_measurement": {
        "class": "A",
        "condition": "明示対象日を受け付ける。対象日にNo.4上の利用状態が利用中で、No.38営業日が確認できること。",
        "synthetic_history_limit": "No.38未適用の過去日は生成対象外。",
    },
    "meal_menu_and_meal_record": {
        "class": "A",
        "condition": "メニュー対象日を保持し、食事記録は対象日の利用状態を検証する。No.38営業日も確認する。",
        "synthetic_history_limit": "No.38未適用の過去日は生成対象外。",
    },
    "activity_plan_and_planned_activity_record": {
        "class": "A",
        "condition": "活動予定日は指定可能。予定に紐づく記録は対象日の利用状態を検証する。No.38営業日も確認する。",
        "synthetic_history_limit": "No.38未適用の過去日は生成対象外。",
    },
    "photo_capture": {
        "class": "A",
        "condition": "撮影日時captured_atを指定可能。作成日時は実際の登録時刻のまま。",
        "synthetic_history_limit": "営業日・No.4利用状態が確定する対象日だけ生成し、撮影時刻は生成日付の実時刻として記録する。",
    },
    "notebook_target_date": {
        "class": "A",
        "condition": "対象日を指定して既存サービスで作成可能。確認・公開は既存条件を満たすこと。",
        "synthetic_history_limit": "元記録の確認条件を満たさない連絡帳は下書きに限定し、確認済み・公開済みにしない。",
    },
    "water_record": {
        "class": "B",
        "condition": "既存登録サービスが当日分のみ作成する。",
        "synthetic_history_limit": "過去日実績は生成不可。",
    },
    "insight_other_record": {
        "class": "B",
        "condition": "既存登録サービスが実行日を記録対象日として扱う。",
        "synthetic_history_limit": "過去日実績は生成不可。",
    },
    "ad_hoc_activity_record": {
        "class": "B",
        "condition": "予定外活動の新規記録は当日のみ。",
        "synthetic_history_limit": "過去日実績は生成不可。",
    },
    "bath_plan_and_record": {
        "class": "B",
        "condition": "入浴予定割当と入浴記録は当日分のみ。",
        "synthetic_history_limit": "過去日実績は生成不可。",
    },
    "visit_plan_change": {
        "class": "B",
        "condition": "過去日の予定変更を拒否。今日・将来日のみ既存条件で登録可能。",
        "synthetic_history_limit": "過去日実績は生成不可。",
    },
    "family_messages_and_replies": {
        "class": "C",
        "condition": "送信時刻は実処理時刻で作成され、家族側は通常認証が必要。",
        "synthetic_history_limit": "過去日時の偽装不可。家族認証を準備できる場合のみ当日操作を検討。",
    },
    "activity_observation": {
        "class": "C",
        "condition": "対象日は親の活動記録から導出され、独立した日付指定を持たない。",
        "synthetic_history_limit": "親記録の作成可否・日付条件に依存。今回の過去日生成対象外。",
    },
}


def validate_foundation(*, expected_users: int = 35, expected_family_accounts: int = 30,
                        expected_staff_accounts: int = 9,
                        demo_credentials: bool = False) -> dict:
    """Inspect foundation rows without creating, updating, or deleting data."""
    validate_synthetic_database_name(connection.settings_dict.get("NAME", ""))
    errors: list[str] = []
    warnings: list[str] = []

    residents = list(FacilityUser.objects.all())
    all_users = list(SystemUser.objects.select_related("permission_role", "facility_user"))
    staff = [u for u in all_users if u.account_type == SystemUser.AccountType.STAFF]
    family = [u for u in all_users if u.account_type in (SystemUser.AccountType.FAMILY, SystemUser.AccountType.PERSON)]
    plans = list(WeeklyPlanVersion.objects.filter(version_status=WeeklyPlanVersion.VersionStatus.REGISTERED).select_related("facility_user"))
    operations = list(FacilityOperationVersion.objects.filter(version_status=FacilityOperationVersion.VersionStatus.REGISTERED))
    all_operations = list(FacilityOperationVersion.objects.all())

    if len(residents) != expected_users:
        errors.append(f"施設利用者件数が期待値{expected_users}件と異なります: {len(residents)}")
    if len(family) != expected_family_accounts:
        errors.append(f"家族・本人アカウント件数が期待値{expected_family_accounts}件と異なります: {len(family)}")
    if len(staff) != expected_staff_accounts:
        errors.append(f"職員アカウント件数が期待値{expected_staff_accounts}件と異なります: {len(staff)}")
    if len(plans) != expected_users:
        errors.append(f"登録済みNo.37件数が期待値{expected_users}件と異なります: {len(plans)}")

    resident_ids = {resident.pk for resident in residents}
    plan_resident_ids = {plan.facility_user_id for plan in plans}
    if resident_ids != plan_resident_ids:
        errors.append("全施設利用者に有効なNo.37が1件ずつありません。")
    no37_history_count = 0
    no4_history_count = 0
    no38_history_count = 0
    for plan in plans:
        if plan.effective_date > timezone.localdate():
            errors.append(f"No.37の適用開始日が未来です（施設利用者ID {plan.facility_user_id}）。")
        resident = next((row for row in residents if row.pk == plan.facility_user_id), None)
        if resident and resident.start_date != plan.effective_date:
            errors.append(f"No.37と利用開始日の適用日が一致しません（施設利用者ID {plan.facility_user_id}）。")
        history = OperationHistory.objects.filter(
            target_entity="No.37", target_record_id=str(plan.pk),
            operation_type=OperationHistory.OperationType.CREATE,
        ).order_by("-operated_at").first()
        if (history is None or history.actor_type != OperationHistory.ActorType.SYSTEM_USER
                or history.actor_id is None or history.operated_at.date() > timezone.localdate()
                or not isinstance(history.change_details, dict)
                or history.change_details.get("after", {}).get("source") != "synthetic_facility_initial_setup"):
            errors.append(f"No.37初期生成の実操作者・実時刻履歴がありません（No.37 ID {plan.pk}）。")
        else:
            no37_history_count += 1
        no4_history = OperationHistory.objects.filter(
            target_entity="No.4", target_record_id=str(plan.facility_user_id),
            operation_type=OperationHistory.OperationType.STATUS_CHANGE,
        ).order_by("-operated_at").first()
        if (no4_history is None or no4_history.actor_type != OperationHistory.ActorType.SYSTEM_USER
                or no4_history.actor_id is None or no4_history.operated_at.date() > timezone.localdate()):
            errors.append(f"No.4開始日の実操作者・実時刻履歴がありません（施設利用者ID {plan.facility_user_id}）。")
        else:
            no4_history_count += 1
        for prefix in ("attendance", "bathing"):
            for day in WEEKDAY_FIELDS:
                if getattr(plan, f"{prefix}_{day}") not in WeeklyPlanVersion.DayValue.values:
                    errors.append(f"No.37の曜日値が不正です（施設利用者ID {plan.facility_user_id}）。")

    for resident in residents:
        if resident.start_date is None:
            errors.append(f"利用開始日がありません（施設利用者ID {resident.pk}）。")
        related_accounts = [user for user in family if user.facility_user_id == resident.pk]
        if len(related_accounts) > 1:
            errors.append(f"施設利用者に複数の家族・本人アカウントがあります（施設利用者ID {resident.pk}）。")
    linked_resident_ids = {user.facility_user_id for user in family if user.facility_user_id is not None}
    if len(linked_resident_ids) != expected_family_accounts:
        errors.append("家族・本人アカウントの利用者紐づけが重複または欠損しています。")
    if demo_credentials:
        if any(user.credential_status != SystemUser.CredentialStatus.REGULAR for user in family):
            errors.append("デモモードでは家族・本人アカウントが通常認証可能である必要があります。")
        if (sum(user.account_type == SystemUser.AccountType.FAMILY for user in family) != 27
                or sum(user.account_type == SystemUser.AccountType.PERSON for user in family) != 3):
            errors.append("デモモードの家族27件・本人3件の構成が一致しません。")
        if any(user.account_status != SystemUser.AccountStatus.ENABLED for user in family):
            errors.append("デモモードでは家族・本人アカウントが有効である必要があります。")
        if any(user.permission_role.target_account_group != PermissionRole.AccountGroup.FAMILY_AND_PERSON
               or user.facility_user_id is None for user in family):
            errors.append("デモモードの家族・本人アカウントに固定ロールまたは利用者紐づけの不整合があります。")
    elif any(user.credential_status != SystemUser.CredentialStatus.NOT_ISSUED for user in family):
        errors.append("家族・本人アカウントに未発行以外の認証状態があります。")

    if any(not user.email.endswith(".invalid") for user in all_users):
        errors.append(".invalid以外のメールアドレスが含まれます。")
    if any(not resident.contact_email.endswith(".invalid") for resident in residents if resident.contact_email):
        errors.append(".invalid以外の窓口メールアドレスが含まれます。")

    roles = {role.role_name: role for role in PermissionRole.objects.filter(
        role_name__in=(ROLE_GENERAL, ROLE_MANAGER, ROLE_REVIEWER),
        target_account_group=PermissionRole.AccountGroup.STAFF,
    )}
    if set(roles) != {ROLE_GENERAL, ROLE_MANAGER, ROLE_REVIEWER}:
        errors.append("承認済み職員ロール3種が揃っていません。")
    else:
        manager_users = [u for u in staff if u.permission_role_id == roles[ROLE_MANAGER].pk]
        if len(manager_users) != 1 or manager_users[0].credential_status != SystemUser.CredentialStatus.REGULAR:
            errors.append("管理者が1名の通常認証可能状態ではありません。")
        if sum(user.permission_role_id == roles[ROLE_GENERAL].pk for user in staff) != 4:
            errors.append("一般職員ロールのアカウント数が4件ではありません。")
        if sum(user.permission_role_id == roles[ROLE_REVIEWER].pk for user in staff) != 4:
            errors.append("記録確認担当ロールのアカウント数が4件ではありません。")
        for user in staff:
            if user.permission_role_id not in (roles[ROLE_MANAGER].pk, roles[ROLE_GENERAL].pk, roles[ROLE_REVIEWER].pk):
                errors.append(f"職員に未承認ロールが割り当てられています（No.1 ID {user.pk}）。")
        if demo_credentials:
            if any(user.credential_status != SystemUser.CredentialStatus.REGULAR for user in staff):
                errors.append("デモモードでは全職員が通常認証可能である必要があります。")
            if any(user.account_status != SystemUser.AccountStatus.ENABLED for user in staff):
                errors.append("デモモードでは全職員アカウントが有効である必要があります。")
        else:
            regular_staff = [u for u in staff if u.permission_role_id != roles[ROLE_MANAGER].pk
                             and u.credential_status == SystemUser.CredentialStatus.REGULAR]
            if (len(regular_staff) > 1
                    or any(user.permission_role_id != roles[ROLE_GENERAL].pk for user in regular_staff)):
                errors.append("通常認証可能な追加職員は、一般職員1名以下に限定してください。")
            unissued = sum(user.credential_status == SystemUser.CredentialStatus.NOT_ISSUED for user in staff)
            if unissued != expected_staff_accounts - 1 - len(regular_staff):
                errors.append("管理者・生成用職員以外の職員認証状態が未発行の想定と一致しません。")

    if demo_credentials:
        for user in all_users:
            try:
                if not user.has_usable_password() or identify_hasher(user.password) is None:
                    raise ValueError("unusable")
            except (ValueError, TypeError):
                errors.append(f"デモモードの認証ハッシュがDjango標準形式ではありません（No.1 ID {user.pk}）。")

    if len(operations) != 1 or len(all_operations) != 1:
        errors.append(f"登録済み施設営業設定が1件ではありません: {len(operations)}")
    else:
        operation = operations[0]
        expected_start_date = min((plan.effective_date for plan in plans), default=None)
        if operation.effective_date > timezone.localdate():
            errors.append("施設営業設定の適用開始日が未来です。")
        if expected_start_date is not None and operation.effective_date != expected_start_date:
            errors.append("No.38初回適用開始日がNo.4・37の初期日付と一致しません。")
        if any(getattr(operation, field) not in FacilityOperationVersion.DayValue.values
               for field in OPERATION_FIELDS):
            errors.append("No.38の基本営業曜日7項目に不正値があります。")
        if operation.holiday_policy not in FacilityOperationVersion.HolidayPolicy.values:
            errors.append("No.38の祝日営業区分が不正です。")
        history = OperationHistory.objects.filter(
            target_entity="No.38", target_record_id=str(operation.pk),
            operation_type=OperationHistory.OperationType.CREATE,
        ).order_by("-operated_at").first()
        manager_role = PermissionRole.objects.filter(
            role_name=ROLE_MANAGER,
            target_account_group=PermissionRole.AccountGroup.STAFF,
            status=PermissionRole.Status.ENABLED,
        ).first()
        manager_ids = {user.pk for user in staff
                       if manager_role is not None and user.permission_role_id == manager_role.pk}
        if (history is None or history.actor_type != OperationHistory.ActorType.SYSTEM_USER
                or history.actor_id not in manager_ids or history.operated_at > timezone.now()
                or not isinstance(history.change_details, dict)
                or history.change_details.get("after", {}).get("source") != "synthetic_facility_initial_setup"):
            errors.append("No.38初回設定の実操作者・実時刻履歴がありません。")
        else:
            no38_history_count += 1

    today = timezone.localdate()
    historical_start = min((plan.effective_date for plan in plans), default=today)
    window_start = max(historical_start, today - timedelta(days=13))
    historical_window = []
    eligible_open_dates = []
    for offset in range((today - window_start).days + 1):
        target_date = window_start + timedelta(days=offset)
        active_count = sum(derive_facility_user_status(resident, target_date) == "利用中" for resident in residents)
        weekly_count = sum(
            WeeklyPlanVersion.objects.filter(
                facility_user_id=resident.pk,
                effective_date__lte=target_date,
                version_status=WeeklyPlanVersion.VersionStatus.REGISTERED,
            ).exists()
            for resident in residents
        )
        opening = evaluate_facility_opening(target_date)
        historical_window.append({
            "date": target_date.isoformat(),
            "active_residents": active_count,
            "residents_with_applicable_no37": weekly_count,
            "facility_opening_known": opening.in_scope and opening.operating is not None,
            "facility_open": opening.operating,
        })
        if (active_count == len(residents) and weekly_count == len(residents)
                and opening.in_scope and opening.operating is True):
            eligible_open_dates.append(target_date.isoformat())
        has_date_records = any((
            HealthRecord.objects.filter(target_date=target_date).exists(),
            MealMenu.objects.filter(target_date=target_date).exists(),
            ActivityPlan.objects.filter(target_date=target_date).exists(),
            ActivityRecord.objects.filter(activity_plan__target_date=target_date).exists(),
            ActivityObservationRecord.objects.filter(activity_record__activity_plan__target_date=target_date).exists(),
            BathPlan.objects.filter(target_date=target_date).exists(),
            WaterRecord.objects.filter(created_at__date=target_date).exists(),
            OtherRecord.objects.filter(created_at__date=target_date).exists(),
            Notebook.objects.filter(target_date=target_date).exists(),
            Photo.objects.filter(
                Q(captured_at__date=target_date)
                | Q(captured_at__isnull=True, created_at__date=target_date)
            ).exists(),
            ContactMessage.objects.filter(sent_at__date=target_date).exists(),
        ))
        if has_date_records and not (opening.in_scope and opening.operating is not None):
            errors.append(f"記録がある日にNo.38施設営業判定がありません（{target_date.isoformat()}）。")
        if has_date_records and opening.operating is False:
            errors.append(f"施設休業日に日別データがあります（{target_date.isoformat()}）。")
        if active_count != len(residents) or weekly_count != len(residents):
            errors.append(f"No.4・37の利用状態が過去日窓内で整合しません（{target_date.isoformat()}）。")

    no38_uncovered = [item["date"] for item in historical_window if not item["facility_opening_known"]]
    if no38_uncovered:
        warnings.append(
            "No.38初回設定は通常条件どおり今日開始のため、過去日の営業状態は未判定です。"
            "営業日を要する記録は、該当日を確定できるまで生成対象にできません。"
        )

    activity_schedule_violations = []
    for record in ActivityRecord.objects.select_related("activity_plan", "facility_user"):
        if record.activity_plan_id is None:
            continue
        target_date = record.activity_plan.target_date
        weekday_field = WEEKDAY_FIELDS[(target_date.weekday() + 1) % 7]
        applicable_plan = WeeklyPlanVersion.objects.filter(
            facility_user_id=record.facility_user_id,
            version_status=WeeklyPlanVersion.VersionStatus.REGISTERED,
            effective_date__lte=target_date,
        ).order_by("-effective_date", "-pk").first()
        if (applicable_plan is None
                or getattr(applicable_plan, f"attendance_{weekday_field}") != WeeklyPlanVersion.DayValue.YES):
            activity_schedule_violations.append(record.pk)
            errors.append(
                f"活動記録の対象利用者が対象日のNo.37通所曜日に含まれていません（No.21 ID {record.pk}）。"
            )

    media_root = Path(settings.PROJECT_A_PRIVATE_PHOTO_ROOT).expanduser().resolve()
    media_errors = []
    if not media_root.is_dir():
        if Photo.objects.exists():
            media_errors.append("写真DB参照がありますが、プライベートメディアルートがありません。")
    else:
        for item in media_root.rglob("*"):
            if item.is_symlink():
                media_errors.append("プライベートメディアにシンボリックリンクがあります。")
                break
        for photo in Photo.objects.all():
            try:
                path = photo.file_reference.path
            except (NotImplementedError, ValueError):
                path = ""
            if not path or not Path(path).is_file():
                media_errors.append(f"写真DB参照に対応するファイルがありません（写真ID {photo.pk}）。")
    errors.extend(media_errors)

    photo_relation_count = PhotoFacilityUserRelation.objects.count()
    notebook_photo_count = NotebookPhotoRelation.objects.count()
    for relation in NotebookPhotoRelation.objects.select_related("notebook", "photo"):
        if relation.notebook.facility_user_id not in relation.photo.facility_user_relations.values_list(
                "facility_user_id", flat=True):
            errors.append(f"連絡帳写真に対応する利用者写真タグがありません（No.27 ID {relation.pk}）。")
        if relation.notebook.target_date != (
                timezone.localdate(relation.photo.captured_at)
                if relation.photo.captured_at else timezone.localdate(relation.photo.created_at)):
            errors.append(f"連絡帳写真と撮影対象日が一致しません（No.27 ID {relation.pk}）。")
        if (relation.notebook.notebook_status == Notebook.Status.DRAFT
                and relation.publish_status == NotebookPhotoRelation.PublishStatus.PUBLISHED):
            errors.append(f"未確認の連絡帳写真が公開状態です（No.27 ID {relation.pk}）。")

    data_counts = {
        "health_records": HealthRecord.objects.count(),
        "health_measurements": HealthMeasurementRecord.objects.count(),
        "meal_menus": MealMenu.objects.count(),
        "meal_records": MealRecord.objects.count(),
        "activity_plans": ActivityPlan.objects.count(),
        "activity_records": ActivityRecord.objects.count(),
        "activity_observations": ActivityObservationRecord.objects.count(),
        "bath_plans": BathPlan.objects.count(),
        "water_records": WaterRecord.objects.count(),
        "other_records": OtherRecord.objects.count(),
        "photos": Photo.objects.count(),
        "photo_user_relations": photo_relation_count,
        "notebooks": Notebook.objects.count(),
        "notebook_photo_relations": notebook_photo_count,
        "contact_messages": ContactMessage.objects.count(),
    }
    required_setting_codes = set(PUBLICATION_DEFAULTS_FORM_FIELDS.values())
    setting_rows = {
        row.setting_code: row for row in SystemSetting.objects.filter(
            setting_code__in=required_setting_codes,
        )
    }
    missing_or_invalid_settings = sorted(
        code for code in required_setting_codes
        if code not in setting_rows
        or not setting_rows[code].is_active
        or setting_rows[code].setting_category != PUBLICATION_SETTING_CATEGORY
        or setting_rows[code].value_type not in {"区分", "選択"}
        or setting_rows[code].setting_value not in PUBLICATION_STATUS_VALUES
    )
    if missing_or_invalid_settings:
        warnings.append(
            "No.32公開初期値が不足または不正のため、健康・食事等の一部記録生成と基準データ利用は未準備です: "
            + ", ".join(missing_or_invalid_settings)
        )
    non_private_settings = sorted(
        code for code in required_setting_codes
        if code in setting_rows and setting_rows[code].setting_value != "非公開"
    )
    if non_private_settings:
        warnings.append("No.32の架空施設初期公開値が非公開ではありません: " + ", ".join(non_private_settings))

    publication_defaults = []
    code_by_field = {field: code for field, code in PUBLICATION_DEFAULTS_FORM_FIELDS.items()}
    for record_name, item_name, field_name, configurable in PUBLICATION_DEFAULTS_DISPLAY_ROWS:
        if configurable:
            code = code_by_field[field_name]
            row = setting_rows.get(code)
            publication_defaults.append({
                "record": record_name,
                "item": item_name,
                "setting_code": code,
                "value": row.setting_value if row else None,
                "active": row.is_active if row else False,
                "configurable": True,
            })
        else:
            non_private_fixed_comments = BathRecord.objects.exclude(
                confirmation_comment_publish_status="非公開",
            ).count()
            if non_private_fixed_comments:
                errors.append("No.18確認コメントの固定非公開条件に反する入浴記録があります。")
            publication_defaults.append({
                "record": record_name,
                "item": item_name,
                "setting_code": None,
                "value": "非公開",
                "active": True,
                "configurable": False,
                "fixed_by_existing_contract": True,
                "records_checked": BathRecord.objects.count(),
            })

    non_private_health_records = HealthRecord.objects.filter(
        Q(special_note_publish_status="公開") | Q(confirmation_comment_publish_status="公開"),
    ).count()
    non_private_meal_records = MealRecord.objects.filter(note_publish_status="公開").count()
    if non_private_health_records or non_private_meal_records:
        errors.append(
            "架空基準データの健康・食事記録に非公開初期値以外があります: "
            f"健康={non_private_health_records}, 食事={non_private_meal_records}"
        )

    return {
        "database_name": connection.settings_dict.get("NAME"),
        "database_vendor": connection.vendor,
        "authentication_mode": "demo_shared_password" if demo_credentials else "standard",
        "status": "valid" if not errors else "invalid",
        "counts": {
            "facility_users": len(residents),
            "family_person_accounts": len(family),
            "staff_accounts": len(staff),
            "registered_weekly_plan_versions": len(plans),
            "registered_facility_operation_versions": len(operations),
            "no37_initial_setup_histories": no37_history_count,
            "no4_start_date_histories": no4_history_count,
            "no38_initial_setup_histories": no38_history_count,
        },
        "errors": errors,
        "warnings": warnings,
        "not_generated": NOT_GENERATED,
        "date_generation_classification": DATE_GENERATION_CLASSIFICATION,
        "historical_window": historical_window,
        "past_dates_without_applicable_no38": no38_uncovered,
        "eligible_open_dates": eligible_open_dates,
        "activity_schedule_violations": activity_schedule_violations,
        "data_counts": data_counts,
        "publication_defaults": publication_defaults,
        "media_file_errors": media_errors,
        "media_files_checked": sum(1 for photo in Photo.objects.all()
                                    if Path(photo.file_reference.path).is_file())
        if media_root.is_dir() else 0,
        "read_only": True,
        "baseline_ready": not errors and not missing_or_invalid_settings and not non_private_settings,
        "missing_or_invalid_publication_defaults": missing_or_invalid_settings,
        "non_private_publication_defaults": non_private_settings,
        "non_private_health_records": non_private_health_records,
        "non_private_meal_records": non_private_meal_records,
    }


class Command(BaseCommand):
    help = "Validate synthetic-facility foundation rows without modifying the database."

    def add_arguments(self, parser):
        parser.add_argument("--expected-users", type=int, default=35)
        parser.add_argument("--expected-family-accounts", type=int, default=30)
        parser.add_argument("--expected-staff-accounts", type=int, default=9)
        parser.add_argument(
            "--demo-credentials", action="store_true",
            help="デモ共通パスワード認証状態として検証する",
        )

    def handle(self, *args, **options):
        validate_synthetic_database_name(connection.settings_dict.get("NAME", ""))
        if connection.vendor != "postgresql":
            raise CommandError("架空施設データの検証にはPostgreSQLが必要です。")
        result = validate_foundation(
            expected_users=options["expected_users"],
            expected_family_accounts=options["expected_family_accounts"],
            expected_staff_accounts=options["expected_staff_accounts"],
            demo_credentials=options["demo_credentials"],
        )
        self.stdout.write(json.dumps(result, ensure_ascii=False, indent=2, default=str))
        if result["errors"]:
            raise CommandError("整合性検証に失敗しました。詳細はJSON結果を確認してください。")
