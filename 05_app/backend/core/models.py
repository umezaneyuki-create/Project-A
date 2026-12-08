from django.contrib.auth.base_user import AbstractBaseUser
from django.core.exceptions import ValidationError
from django.core.validators import RegexValidator
from django.db import models
from django.db.models import F, Q, Value
from django.db.models.functions import Trim
from django.db.models.lookups import Exact
from django.utils import timezone
from uuid import uuid4

from .managers import SystemUserManager
from .photo_storage import private_photo_storage


BUSINESS_FUNCTION_CODES = (
    "HEALTH_RECORD", "BATH_RECORD", "MEAL_RECORD", "WATER_RECORD", "ACTIVITY_RECORD",
    "ACTIVITY_OBSERVATION", "OTHER_RECORD", "PHOTO_MANAGE", "NOTEBOOK_MANAGE",
    "MESSAGE_MANAGE", "PHOTO_PUBLISH", "ACTIVITY_PLAN", "MEAL_MENU", "VISIT_CHANGE",
    "BATH_PLAN", "CALENDAR_EXCEPTION", "STAFF_ACCOUNT", "ROLE_MANAGE",
    "OPERATION_HISTORY_VIEW", "SYSTEM_LOG_VIEW", "RECORD_DATA_EXPORT",
    "NOTEBOOK_SYSTEM_SETTING", "FACILITY_OPERATION_SETTING", "BATH_RECORD_SETTING",
    "FAMILY_EXPIRY_SETTING", "BATH_SLOT_SETTING", "CLIENT_MANAGE", "BASIC_WEEKLY_PLAN",
    "FAMILY_ACCOUNT", "ACTIVITY_MASTER", "PAST_SCHEDULE_CORRECTION",
)
PERMISSION_VALUES = ("ALLOW", "DENY", "NOT_APPLICABLE")
HISTORY_OPERATION_TYPES = ("登録", "変更", "削除", "状態変更", "関連追加", "関連削除", "確認")
HISTORY_ACTOR_TYPES = ("システム利用者", "システム")
SYSTEM_LOG_LEVELS = ("INFO", "WARN", "ERROR")


class TimestampedModel(models.Model):
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="作成日時")
    updated_at = models.DateTimeField(auto_now=True, verbose_name="更新日時")

    class Meta:
        abstract = True


class A43SettingConfirmation(models.Model):
    """Short-lived confirmation state for the A43 staff settings screens."""

    id = models.UUIDField(primary_key=True, default=uuid4, editable=False, verbose_name="確認情報ID")
    actor = models.ForeignKey(
        "core.SystemUser",
        on_delete=models.CASCADE,
        db_column="actor_id",
        related_name="a43_setting_confirmations",
        verbose_name="操作者ID",
    )
    session_binding = models.CharField(max_length=64, verbose_name="ログインセッション束縛情報")
    feature = models.CharField(max_length=16, verbose_name="対象設定機能")
    payload = models.JSONField(verbose_name="確認内容")
    issued_at = models.DateTimeField(verbose_name="発行日時")
    expires_at = models.DateTimeField(verbose_name="有効期限")

    class Meta:
        db_table = "core_a43_setting_confirmation"
        verbose_name = "A43設定確認情報"
        verbose_name_plural = "A43設定確認情報"
        constraints = [
            models.UniqueConstraint(
                fields=("actor", "session_binding", "feature"),
                name="core_a43conf_actor_sess_feat_uniq",
            ),
            models.CheckConstraint(
                condition=Q(feature__in=("water", "health", "bath_slots")),
                name="core_a43conf_feature_valid",
            ),
            models.CheckConstraint(
                condition=Q(expires_at__gt=F("issued_at")),
                name="core_a43conf_expiry_after_issue",
            ),
        ]
        indexes = [models.Index(fields=("expires_at",), name="core_a43conf_exp_idx")]


class PermissionRole(TimestampedModel):
    class AccountGroup(models.TextChoices):
        STAFF = "職員系", "職員系"
        FAMILY_AND_PERSON = "家族・本人系", "家族・本人系"

    class Status(models.TextChoices):
        ENABLED = "有効", "有効"
        DISABLED = "無効", "無効"

    role_name = models.TextField(verbose_name="権限ロール名")
    description = models.TextField(blank=True, verbose_name="権限ロール説明")
    target_account_group = models.CharField(
        max_length=6,
        choices=AccountGroup,
        verbose_name="対象アカウントグループ",
    )
    status = models.CharField(max_length=2, choices=Status, verbose_name="有効状態")

    class Meta:
        verbose_name = "権限ロール"
        verbose_name_plural = "権限ロール"
        constraints = [
            models.CheckConstraint(
                condition=Q(target_account_group__in=["職員系", "家族・本人系"]),
                name="core_role_account_group_values",
            ),
            models.CheckConstraint(
                condition=Q(status__in=["有効", "無効"]),
                name="core_role_status_values",
            ),
            models.CheckConstraint(
                condition=~Exact(Trim("role_name"), Value("")),
                name="core_role_name_nonblank",
            ),
            models.CheckConstraint(
                condition=(
                    (Q(target_account_group="職員系") & ~Exact(Trim("role_name"), Value("家族・本人")))
                    | (Q(target_account_group="家族・本人系") & Exact(Trim("role_name"), Value("家族・本人")))
                ),
                name="core_role_name_reserved_fixed",
            ),
            models.UniqueConstraint(
                Trim("role_name"),
                name="core_role_name_trimmed_uniq",
            ),
        ]

    def save(self, *args, **kwargs):
        self.role_name = self.role_name.strip()
        return super().save(*args, **kwargs)


class FacilityUser(TimestampedModel):
    class CareLevel(models.TextChoices):
        SUPPORT_1 = "要支援1", "要支援1"
        SUPPORT_2 = "要支援2", "要支援2"
        CARE_1 = "要介護1", "要介護1"
        CARE_2 = "要介護2", "要介護2"
        CARE_3 = "要介護3", "要介護3"
        CARE_4 = "要介護4", "要介護4"
        CARE_5 = "要介護5", "要介護5"

    full_name = models.TextField(verbose_name="氏名")
    name_kana = models.TextField(verbose_name="氏名カナ")
    date_of_birth = models.DateField(null=True, blank=True, verbose_name="生年月日")
    gender = models.TextField(blank=True, verbose_name="性別")
    care_level = models.CharField(max_length=4, choices=CareLevel, verbose_name="要介護度")

    # 利用状態は承認済みの日付属性から導出し、DB列として重複保存しない。
    start_date = models.DateField(null=True, blank=True, verbose_name="利用開始日")
    suspension_start_date = models.DateField(null=True, blank=True, verbose_name="休止開始日")
    resumption_date = models.DateField(null=True, blank=True, verbose_name="利用再開日")
    end_date = models.DateField(null=True, blank=True, verbose_name="利用終了日")

    contact_name = models.TextField(blank=True, verbose_name="窓口者氏名")
    contact_relationship = models.TextField(blank=True, verbose_name="本人との続柄")
    contact_phone = models.CharField(
        max_length=13,
        blank=True,
        validators=[RegexValidator(r"^[0-9-]*$")],
        verbose_name="窓口電話番号",
    )
    contact_email = models.TextField(blank=True, verbose_name="窓口メールアドレス")
    resident_address = models.TextField(blank=True, verbose_name="利用者住所")
    contact_address = models.TextField(blank=True, verbose_name="窓口者住所")
    body_condition = models.TextField(blank=True, verbose_name="身体機能・状態")
    cognitive_condition = models.TextField(blank=True, verbose_name="認知機能・状態")
    health_notes = models.TextField(blank=True, verbose_name="健康状態・留意事項")
    care_notes = models.TextField(blank=True, verbose_name="介助上の注意事項")
    remarks = models.TextField(blank=True, verbose_name="備考")

    class Meta:
        verbose_name = "施設利用者"
        verbose_name_plural = "施設利用者"
        constraints = [
            models.CheckConstraint(
                condition=Q(care_level__in=["要支援1", "要支援2", "要介護1", "要介護2", "要介護3", "要介護4", "要介護5"]),
                name="core_facility_care_level_values",
            ),
            models.CheckConstraint(
                condition=(
                    Q(suspension_start_date__isnull=True)
                    | Q(start_date__isnull=True)
                    | Q(suspension_start_date__gte=F("start_date"))
                ),
                name="core_facility_pause_gte_start",
            ),
            models.CheckConstraint(
                condition=(
                    Q(resumption_date__isnull=True)
                    | Q(suspension_start_date__isnull=False, resumption_date__gt=F("suspension_start_date"))
                ),
                name="core_facility_resume_gt_pause",
            ),
            models.CheckConstraint(
                condition=(
                    Q(end_date__isnull=True)
                    | Q(start_date__isnull=True)
                    | Q(end_date__gte=F("start_date"))
                ),
                name="core_facility_end_gte_start",
            ),
            models.CheckConstraint(
                condition=(
                    Q(suspension_start_date__isnull=True)
                    | Q(end_date__isnull=True)
                    | Q(suspension_start_date__lte=F("end_date"))
                ),
                name="core_facility_pause_lte_end",
            ),
            models.CheckConstraint(
                condition=(
                    Q(resumption_date__isnull=True)
                    | Q(end_date__isnull=True)
                    | Q(resumption_date__lte=F("end_date"))
                ),
                name="core_facility_resume_lte_end",
            ),
            models.CheckConstraint(
                condition=Q(suspension_start_date__isnull=True) | Q(start_date__isnull=False),
                name="core_facility_pause_requires_start",
            ),
            models.CheckConstraint(
                condition=Q(resumption_date__isnull=True) | Q(suspension_start_date__isnull=False),
                name="core_facility_resume_requires_pause",
            ),
            models.CheckConstraint(
                condition=Q(contact_phone__regex=r"^[0-9-]*$"),
                name="core_facility_phone_digits_hyphens",
            ),
        ]


class FunctionPermission(TimestampedModel):
    class BusinessFunction(models.TextChoices):
        HEALTH_RECORD = "HEALTH_RECORD", "HEALTH_RECORD"
        BATH_RECORD = "BATH_RECORD", "BATH_RECORD"
        MEAL_RECORD = "MEAL_RECORD", "MEAL_RECORD"
        WATER_RECORD = "WATER_RECORD", "WATER_RECORD"
        ACTIVITY_RECORD = "ACTIVITY_RECORD", "ACTIVITY_RECORD"
        ACTIVITY_OBSERVATION = "ACTIVITY_OBSERVATION", "ACTIVITY_OBSERVATION"
        OTHER_RECORD = "OTHER_RECORD", "OTHER_RECORD"
        PHOTO_MANAGE = "PHOTO_MANAGE", "PHOTO_MANAGE"
        NOTEBOOK_MANAGE = "NOTEBOOK_MANAGE", "NOTEBOOK_MANAGE"
        MESSAGE_MANAGE = "MESSAGE_MANAGE", "MESSAGE_MANAGE"
        PHOTO_PUBLISH = "PHOTO_PUBLISH", "PHOTO_PUBLISH"
        ACTIVITY_PLAN = "ACTIVITY_PLAN", "ACTIVITY_PLAN"
        MEAL_MENU = "MEAL_MENU", "MEAL_MENU"
        VISIT_CHANGE = "VISIT_CHANGE", "VISIT_CHANGE"
        BATH_PLAN = "BATH_PLAN", "BATH_PLAN"
        CALENDAR_EXCEPTION = "CALENDAR_EXCEPTION", "CALENDAR_EXCEPTION"
        STAFF_ACCOUNT = "STAFF_ACCOUNT", "STAFF_ACCOUNT"
        ROLE_MANAGE = "ROLE_MANAGE", "ROLE_MANAGE"
        OPERATION_HISTORY_VIEW = "OPERATION_HISTORY_VIEW", "OPERATION_HISTORY_VIEW"
        SYSTEM_LOG_VIEW = "SYSTEM_LOG_VIEW", "SYSTEM_LOG_VIEW"
        RECORD_DATA_EXPORT = "RECORD_DATA_EXPORT", "RECORD_DATA_EXPORT"
        NOTEBOOK_SYSTEM_SETTING = "NOTEBOOK_SYSTEM_SETTING", "NOTEBOOK_SYSTEM_SETTING"
        FACILITY_OPERATION_SETTING = "FACILITY_OPERATION_SETTING", "FACILITY_OPERATION_SETTING"
        BATH_RECORD_SETTING = "BATH_RECORD_SETTING", "BATH_RECORD_SETTING"
        FAMILY_EXPIRY_SETTING = "FAMILY_EXPIRY_SETTING", "FAMILY_EXPIRY_SETTING"
        BATH_SLOT_SETTING = "BATH_SLOT_SETTING", "BATH_SLOT_SETTING"
        CLIENT_MANAGE = "CLIENT_MANAGE", "CLIENT_MANAGE"
        BASIC_WEEKLY_PLAN = "BASIC_WEEKLY_PLAN", "BASIC_WEEKLY_PLAN"
        FAMILY_ACCOUNT = "FAMILY_ACCOUNT", "FAMILY_ACCOUNT"
        ACTIVITY_MASTER = "ACTIVITY_MASTER", "ACTIVITY_MASTER"
        PAST_SCHEDULE_CORRECTION = "PAST_SCHEDULE_CORRECTION", "PAST_SCHEDULE_CORRECTION"

    class PermissionValue(models.TextChoices):
        ALLOW = "ALLOW", "ALLOW"
        DENY = "DENY", "DENY"
        NOT_APPLICABLE = "NOT_APPLICABLE", "NOT_APPLICABLE"

    permission_role = models.ForeignKey(
        PermissionRole,
        on_delete=models.PROTECT,
        related_name="function_permissions",
        verbose_name="権限ロール",
    )
    business_function = models.CharField(
        max_length=27,
        choices=BusinessFunction,
        verbose_name="対象業務機能",
    )
    view_permission = models.CharField(max_length=14, choices=PermissionValue, verbose_name="閲覧権限")
    create_permission = models.CharField(max_length=14, choices=PermissionValue, verbose_name="作成権限")
    edit_permission = models.CharField(max_length=14, choices=PermissionValue, verbose_name="編集権限")
    delete_permission = models.CharField(max_length=14, choices=PermissionValue, verbose_name="削除権限")
    confirm_permission = models.CharField(max_length=14, choices=PermissionValue, verbose_name="確認・確定権限")
    publish_permission = models.CharField(max_length=14, choices=PermissionValue, verbose_name="公開権限")
    manage_permission = models.CharField(max_length=14, choices=PermissionValue, verbose_name="管理権限")

    class Meta:
        verbose_name = "機能別権限設定"
        verbose_name_plural = "機能別権限設定"
        constraints = [
            models.CheckConstraint(
                condition=Q(business_function__in=BUSINESS_FUNCTION_CODES),
                name="core_funcperm_function_values",
            ),
            *[
                models.CheckConstraint(
                    condition=Q(**{f"{field}__in": PERMISSION_VALUES}),
                    name=f"core_funcperm_{field}_values",
                )
                for field in (
                    "view_permission",
                    "create_permission",
                    "edit_permission",
                    "delete_permission",
                    "confirm_permission",
                    "publish_permission",
                    "manage_permission",
                )
            ],
            models.UniqueConstraint(
                fields=("permission_role", "business_function"),
                name="core_funcperm_role_function_uniq",
            ),
        ]


class OperationHistory(models.Model):
    class OperationType(models.TextChoices):
        CREATE = "登録", "登録"
        UPDATE = "変更", "変更"
        DELETE = "削除", "削除"
        STATUS_CHANGE = "状態変更", "状態変更"
        RELATION_ADD = "関連追加", "関連追加"
        RELATION_DELETE = "関連削除", "関連削除"
        CONFIRM = "確認", "確認"

    class ActorType(models.TextChoices):
        SYSTEM_USER = "システム利用者", "システム利用者"
        SYSTEM = "システム", "システム"

    id = models.BigAutoField(primary_key=True, verbose_name="変更操作履歴ID")
    target_entity = models.TextField(verbose_name="対象エンティティ")
    target_record_id = models.TextField(verbose_name="対象レコードID")
    operation_type = models.CharField(max_length=5, choices=OperationType, verbose_name="操作種別")
    actor_type = models.CharField(max_length=7, choices=ActorType, verbose_name="実行主体区分")
    actor = models.ForeignKey(
        "SystemUser",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="operation_histories",
        verbose_name="操作者",
    )
    change_details = models.JSONField(null=True, blank=True, verbose_name="変更内容")
    operated_at = models.DateTimeField(verbose_name="操作日時")

    class Meta:
        verbose_name = "変更・操作履歴"
        verbose_name_plural = "変更・操作履歴"
        constraints = [
            models.CheckConstraint(
                condition=Q(operation_type__in=HISTORY_OPERATION_TYPES),
                name="core_history_operation_values",
            ),
            models.CheckConstraint(
                condition=Q(actor_type__in=HISTORY_ACTOR_TYPES),
                name="core_history_actor_type_values",
            ),
            models.CheckConstraint(
                condition=(
                    Q(actor_type="システム利用者", actor__isnull=False)
                    | Q(actor_type="システム", actor__isnull=True)
                ),
                name="core_history_actor_matches_type",
            ),
            models.CheckConstraint(
                condition=~Exact(Trim("target_entity"), Value("")),
                name="core_history_target_entity_nonblank",
            ),
            models.CheckConstraint(
                condition=~Exact(Trim("target_record_id"), Value("")),
                name="core_history_target_record_nonblank",
            ),
        ]
        indexes = [
            models.Index(
                fields=("target_entity", "target_record_id", "operated_at"),
                name="core_history_target_time_idx",
            ),
        ]


class SystemLog(models.Model):
    class LogLevel(models.TextChoices):
        INFO = "INFO", "INFO"
        WARN = "WARN", "WARN"
        ERROR = "ERROR", "ERROR"

    id = models.BigAutoField(primary_key=True, verbose_name="システムログID")
    occurred_at = models.DateTimeField(db_index=True, verbose_name="発生日時")
    log_level = models.CharField(max_length=5, choices=LogLevel, verbose_name="ログレベル")
    source = models.TextField(verbose_name="発生箇所・処理")
    event_details = models.TextField(verbose_name="事象内容")
    related_info = models.JSONField(null=True, blank=True, verbose_name="関連情報")
    error_info = models.JSONField(null=True, blank=True, verbose_name="エラー情報")

    class Meta:
        verbose_name = "システムログ"
        verbose_name_plural = "システムログ"
        constraints = [
            models.CheckConstraint(
                condition=Q(log_level__in=SYSTEM_LOG_LEVELS),
                name="core_syslog_level_values",
            ),
        ]


class LoginAttemptState(models.Model):
    class TargetType(models.TextChoices):
        LOGIN_ID = "LOGIN_ID", "LOGIN_ID"
        SOURCE = "SOURCE", "SOURCE"

    id = models.BigAutoField(primary_key=True)
    target_type = models.CharField(max_length=8, choices=TargetType)
    target_digest = models.CharField(max_length=64)
    failure_count = models.PositiveIntegerField(default=0)
    window_started_at = models.DateTimeField(null=True, blank=True)
    blocked_until = models.DateTimeField(null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True)
    failure_timestamps = models.JSONField(default=list)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=Q(target_type__in=("LOGIN_ID", "SOURCE")),
                name="core_login_attempt_target_type",
            ),
            models.CheckConstraint(
                condition=Q(target_digest__regex=r"^[0-9a-f]{64}$"),
                name="core_login_attempt_digest_format",
            ),
            models.UniqueConstraint(
                fields=("target_type", "target_digest"),
                name="core_login_attempt_target_uniq",
            ),
        ]


class SystemUser(TimestampedModel, AbstractBaseUser):
    class AccountType(models.TextChoices):
        STAFF = "職員", "職員"
        FAMILY = "家族", "家族"
        PERSON = "本人", "本人"

    class AccountStatus(models.TextChoices):
        ENABLED = "有効", "有効"
        DISABLED = "無効", "無効"

    class AutoDisableSetting(models.TextChoices):
        ON = "ON", "ON"
        OFF = "OFF", "OFF"
        UNDETERMINED = "未判定", "未判定"

    class CredentialStatus(models.TextChoices):
        NOT_ISSUED = "未発行", "未発行"
        PREPARING = "発行準備中", "発行準備中"
        TEMPORARY = "一時認証可能", "一時認証可能"
        REGULAR = "通常認証可能", "通常認証可能"
        REVOKED = "失効", "失効"

    permission_role = models.ForeignKey(
        PermissionRole,
        on_delete=models.PROTECT,
        related_name="system_users",
        verbose_name="権限ロール",
    )
    facility_user = models.OneToOneField(
        FacilityUser,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="contact_account",
        verbose_name="施設利用者",
    )
    full_name = models.TextField(verbose_name="氏名")
    name_kana = models.TextField(blank=True, verbose_name="氏名カナ")
    account_type = models.CharField(max_length=2, choices=AccountType, verbose_name="アカウント種別")
    position = models.TextField(blank=True, verbose_name="役職・立場")
    login_identifier = models.CharField(
        max_length=15,
        unique=True,
        validators=[RegexValidator(r"^PA-[A-Z0-9]{12}$")],
        verbose_name="ログイン識別子",
    )
    email = models.TextField(blank=True, verbose_name="メールアドレス")
    phone = models.CharField(
        max_length=13,
        blank=True,
        validators=[RegexValidator(r"^[0-9-]*$")],
        verbose_name="電話番号",
    )
    user_relationship = models.TextField(blank=True, verbose_name="使用者続柄")
    account_status = models.CharField(max_length=2, choices=AccountStatus, verbose_name="アカウント状態")
    auto_disable_setting = models.CharField(
        max_length=3,
        choices=AutoDisableSetting,
        default=AutoDisableSetting.UNDETERMINED,
        verbose_name="適用自動無効化設定",
    )
    auto_disable_grace_days = models.PositiveSmallIntegerField(
        null=True,
        blank=True,
        verbose_name="適用猶予日数",
    )
    auto_disable_exempt = models.BooleanField(default=False, verbose_name="自動無効化対象外")

    credential_status = models.CharField(
        max_length=6,
        choices=CredentialStatus,
        default=CredentialStatus.NOT_ISSUED,
        verbose_name="認証状態",
    )
    temporary_expires_at = models.DateTimeField(null=True, blank=True, verbose_name="一時有効期限")
    issuance_id = models.UUIDField(null=True, blank=True, unique=True, verbose_name="発行処理ID")

    # AbstractBaseUser supplies this field; disabling it prevents a last_login DB column.
    last_login = None
    objects = SystemUserManager()

    USERNAME_FIELD = "login_identifier"

    class Meta:
        verbose_name = "システム利用者"
        verbose_name_plural = "システム利用者"
        constraints = [
            models.CheckConstraint(
                condition=Q(account_type__in=["職員", "家族", "本人"]),
                name="core_user_account_type_values",
            ),
            models.CheckConstraint(
                condition=Q(account_status__in=["有効", "無効"]),
                name="core_user_account_status_values",
            ),
            models.CheckConstraint(
                condition=Q(auto_disable_setting__in=["ON", "OFF", "未判定"]),
                name="core_user_auto_disable_values",
            ),
            models.CheckConstraint(
                condition=Q(credential_status__in=["未発行", "発行準備中", "一時認証可能", "通常認証可能", "失効"]),
                name="core_user_credential_status_values",
            ),
            models.CheckConstraint(
                condition=Q(login_identifier__regex=r"^PA-[A-Z0-9]{12}$"),
                name="core_user_login_identifier_format",
            ),
            models.CheckConstraint(
                condition=Q(auto_disable_grace_days__isnull=True)
                | Q(auto_disable_grace_days__gte=1, auto_disable_grace_days__lte=365),
                name="core_user_grace_days_range",
            ),
            models.CheckConstraint(
                condition=Q(phone__regex=r"^[0-9-]*$"),
                name="core_user_phone_digits_hyphens",
            ),
        ]

    @property
    def is_active(self):
        """Expose Django's expected flag from the existing business status only."""
        return self.account_status == self.AccountStatus.ENABLED


class WeeklyPlanVersion(models.Model):
    """No.37: versioned facility-user weekday settings."""

    class DayValue(models.TextChoices):
        YES = "○", "○"
        NO = "－", "－"

    class VersionStatus(models.TextChoices):
        REGISTERED = "登録済み", "登録済み"
        RETRACTED = "取下げ済み", "取下げ済み"

    facility_user = models.ForeignKey(FacilityUser, on_delete=models.PROTECT, related_name="weekly_plan_versions", verbose_name="施設利用者")
    effective_date = models.DateField(verbose_name="適用開始日")
    attendance_sun = models.CharField(max_length=1, choices=DayValue, verbose_name="基本通所_日")
    attendance_mon = models.CharField(max_length=1, choices=DayValue, verbose_name="基本通所_月")
    attendance_tue = models.CharField(max_length=1, choices=DayValue, verbose_name="基本通所_火")
    attendance_wed = models.CharField(max_length=1, choices=DayValue, verbose_name="基本通所_水")
    attendance_thu = models.CharField(max_length=1, choices=DayValue, verbose_name="基本通所_木")
    attendance_fri = models.CharField(max_length=1, choices=DayValue, verbose_name="基本通所_金")
    attendance_sat = models.CharField(max_length=1, choices=DayValue, verbose_name="基本通所_土")
    bathing_sun = models.CharField(max_length=1, choices=DayValue, verbose_name="基本入浴_日")
    bathing_mon = models.CharField(max_length=1, choices=DayValue, verbose_name="基本入浴_月")
    bathing_tue = models.CharField(max_length=1, choices=DayValue, verbose_name="基本入浴_火")
    bathing_wed = models.CharField(max_length=1, choices=DayValue, verbose_name="基本入浴_水")
    bathing_thu = models.CharField(max_length=1, choices=DayValue, verbose_name="基本入浴_木")
    bathing_fri = models.CharField(max_length=1, choices=DayValue, verbose_name="基本入浴_金")
    bathing_sat = models.CharField(max_length=1, choices=DayValue, verbose_name="基本入浴_土")
    version_status = models.CharField(max_length=6, choices=VersionStatus, default=VersionStatus.REGISTERED, verbose_name="版状態")

    class Meta:
        verbose_name = "基本利用曜日設定版"
        verbose_name_plural = "基本利用曜日設定版"
        constraints = [
            models.CheckConstraint(condition=Q(version_status__in=("登録済み", "取下げ済み")), name="core_weekly_version_status"),
            *[models.CheckConstraint(condition=Q(**{f"{field}__in": ("○", "－")}), name=f"core_weekly_{field}_values") for field in (
                "attendance_sun", "attendance_mon", "attendance_tue", "attendance_wed", "attendance_thu", "attendance_fri", "attendance_sat",
                "bathing_sun", "bathing_mon", "bathing_tue", "bathing_wed", "bathing_thu", "bathing_fri", "bathing_sat",
            )],
            models.UniqueConstraint(fields=("facility_user", "effective_date"), condition=Q(version_status="登録済み"), name="core_weekly_registered_date_uniq"),
        ]


class VisitPlanChange(TimestampedModel):
    """No.9: date-specific visit changes; daily attendance is always derived."""

    class ChangeCategory(models.TextChoices):
        ADDITIONAL_USE = "追加利用", "追加利用"
        SCHEDULED_ABSENCE = "予定欠席", "予定欠席"
        SAME_DAY_ABSENCE = "当日欠席", "当日欠席"
        CONTENT_CHANGE = "利用内容変更", "利用内容変更"

    class BathingPreference(models.TextChoices):
        YES = "希望あり", "希望あり"
        NO = "希望なし", "希望なし"

    class ApplicantType(models.TextChoices):
        FAMILY = "家族", "家族"
        PERSON = "本人", "本人"
        CARE_MANAGER = "ケアマネ等", "ケアマネ等"
        FACILITY_CORRECTION = "施設内訂正", "施設内訂正"

    facility_user = models.ForeignKey(
        FacilityUser, on_delete=models.PROTECT, related_name="visit_plan_changes", verbose_name="施設利用者ID"
    )
    target_date = models.DateField(verbose_name="対象日")
    change_category = models.CharField(max_length=8, choices=ChangeCategory, verbose_name="変更区分")
    bathing_preference = models.CharField(
        max_length=4, choices=BathingPreference, null=True, blank=True, verbose_name="入浴希望"
    )
    applicant_type = models.CharField(max_length=6, choices=ApplicantType, verbose_name="申請者区分")
    applicant_name = models.TextField(blank=True, default="", verbose_name="申請者名")
    reason = models.TextField(verbose_name="理由")
    supplement = models.TextField(blank=True, default="", verbose_name="補足")
    is_active = models.BooleanField(default=True, verbose_name="有効状態")

    class Meta:
        verbose_name = "利用予定変更履歴"
        verbose_name_plural = "利用予定変更履歴"
        constraints = [
            models.CheckConstraint(
                condition=Q(change_category__in=("追加利用", "予定欠席", "当日欠席", "利用内容変更")),
                name="core_visit_change_category_values",
            ),
            models.CheckConstraint(
                condition=Q(applicant_type__in=("家族", "本人", "ケアマネ等", "施設内訂正")),
                name="core_visit_applicant_type_values",
            ),
            models.CheckConstraint(
                condition=Q(bathing_preference__isnull=True)
                | Q(bathing_preference__in=("希望あり", "希望なし")),
                name="core_visit_bathing_preference_values",
            ),
            models.CheckConstraint(
                condition=(
                    Q(change_category__in=("追加利用", "利用内容変更"), bathing_preference__isnull=False)
                    | Q(change_category__in=("予定欠席", "当日欠席"), bathing_preference__isnull=True)
                ),
                name="core_visit_bathing_preference_required",
            ),
            models.UniqueConstraint(
                fields=("facility_user", "target_date", "change_category"),
                condition=Q(is_active=True),
                name="core_visit_active_user_day_category_uniq",
            ),
        ]


class FacilityOperationVersion(models.Model):
    """No.38: versioned facility operating-week settings."""

    class DayValue(models.TextChoices):
        OPEN = "営業", "営業"
        CLOSED = "休業", "休業"

    class HolidayPolicy(models.TextChoices):
        GENERALLY_OPEN = "原則営業", "原則営業"
        GENERALLY_CLOSED = "原則休業", "原則休業"

    class VersionStatus(models.TextChoices):
        REGISTERED = "登録済み", "登録済み"
        RETRACTED = "取下げ済み", "取下げ済み"

    effective_date = models.DateField(verbose_name="適用開始日")
    sunday = models.CharField(max_length=2, choices=DayValue, verbose_name="基本営業_日")
    monday = models.CharField(max_length=2, choices=DayValue, verbose_name="基本営業_月")
    tuesday = models.CharField(max_length=2, choices=DayValue, verbose_name="基本営業_火")
    wednesday = models.CharField(max_length=2, choices=DayValue, verbose_name="基本営業_水")
    thursday = models.CharField(max_length=2, choices=DayValue, verbose_name="基本営業_木")
    friday = models.CharField(max_length=2, choices=DayValue, verbose_name="基本営業_金")
    saturday = models.CharField(max_length=2, choices=DayValue, verbose_name="基本営業_土")
    holiday_policy = models.CharField(max_length=4, choices=HolidayPolicy, verbose_name="祝日営業区分")
    version_status = models.CharField(max_length=6, choices=VersionStatus, default=VersionStatus.REGISTERED, verbose_name="版状態")

    class Meta:
        verbose_name = "施設営業設定版"
        verbose_name_plural = "施設営業設定版"
        constraints = [
            models.CheckConstraint(condition=Q(version_status__in=("登録済み", "取下げ済み")), name="core_operation_version_status"),
            *[models.CheckConstraint(condition=Q(**{f"{field}__in": ("営業", "休業")}), name=f"core_operation_{field}_values") for field in (
                "sunday", "monday", "tuesday", "wednesday", "thursday", "friday", "saturday",
            )],
            models.CheckConstraint(condition=Q(holiday_policy__in=("原則営業", "原則休業")), name="core_operation_holiday_policy"),
            models.UniqueConstraint(fields=("effective_date",), condition=Q(version_status="登録済み"), name="core_operation_registered_date_uniq"),
        ]


class FacilityCalendar(models.Model):
    """No.31: one calendar exception per date."""

    class DayType(models.TextChoices):
        CLOSED = "休業日", "休業日"
        EXTRA_OPEN = "臨時営業日", "臨時営業日"

    target_date = models.DateField(unique=True, verbose_name="対象日")
    day_type = models.CharField(max_length=5, choices=DayType, verbose_name="日区分")
    name_reason = models.TextField(blank=True, verbose_name="名称・理由")
    remarks = models.TextField(blank=True, verbose_name="備考")

    class Meta:
        verbose_name = "施設カレンダー"
        verbose_name_plural = "施設カレンダー"
        constraints = [models.CheckConstraint(condition=Q(day_type__in=("休業日", "臨時営業日")), name="core_calendar_day_type")]


class HolidayYear(models.Model):
    """No.39: confirmation state for one official holiday-data year."""

    class ConfirmationStatus(models.TextChoices):
        UNCONFIRMED = "未確認", "未確認"
        CONFIRMED = "確認済み", "確認済み"

    class ImportSource(models.TextChoices):
        OFFICIAL_CSV = "内閣府公式祝日CSV", "内閣府公式祝日CSV"
        MANUAL_SUPPLEMENT = "手動補完", "手動補完"

    id = models.BigAutoField(primary_key=True, verbose_name="祝日年管理ID")
    target_year = models.PositiveSmallIntegerField(unique=True, verbose_name="対象年")
    confirmation_status = models.CharField(
        max_length=4,
        choices=ConfirmationStatus.choices,
        default=ConfirmationStatus.UNCONFIRMED,
        verbose_name="公式データ確認状態",
    )
    last_confirmed_at = models.DateTimeField(null=True, blank=True, verbose_name="最終確認日時")
    import_source = models.CharField(
        max_length=20,
        choices=ImportSource.choices,
        null=True,
        blank=True,
        verbose_name="取込元情報",
    )

    class Meta:
        db_table = "core_holidayyear"
        verbose_name = "祝日年管理"
        verbose_name_plural = "祝日年管理"
        constraints = [
            models.CheckConstraint(
                condition=Q(target_year__gte=1, target_year__lte=9999),
                name="core_holidayyear_range",
            ),
            models.CheckConstraint(
                condition=Q(confirmation_status__in=("未確認", "確認済み")),
                name="core_holidayyear_confirmation_values",
            ),
            models.CheckConstraint(
                condition=(
                    Q(import_source__isnull=True)
                    | Q(import_source__in=("内閣府公式祝日CSV", "手動補完"))
                ),
                name="core_holidayyear_import_source_values",
            ),
        ]

    def save(self, *args, **kwargs):
        if self.pk is not None and not self._state.adding:
            previous_year = type(self).objects.filter(pk=self.pk).values_list("target_year", flat=True).first()
            if previous_year is not None and self.target_year != previous_year:
                raise ValidationError({"target_year": "登録済みの対象年は変更できません。"})
        self.full_clean()
        return super().save(*args, **kwargs)


class HolidayDetail(models.Model):
    """No.40: a dated holiday row belonging to one managed year."""

    id = models.BigAutoField(primary_key=True, verbose_name="祝日・休日明細ID")
    holiday_year = models.ForeignKey(
        HolidayYear,
        on_delete=models.PROTECT,
        related_name="details",
        verbose_name="祝日年管理ID",
    )
    target_date = models.DateField(unique=True, verbose_name="対象日")
    holiday_name = models.CharField(max_length=100, verbose_name="祝日・休日名称")

    class Meta:
        db_table = "core_holidaydetail"
        verbose_name = "祝日・休日明細"
        verbose_name_plural = "祝日・休日明細"
        constraints = [
            models.CheckConstraint(
                condition=~Q(holiday_name__regex=r"^[[:space:] 　]*$"),
                name="core_holidaydetail_name_nonblank",
            ),
        ]

    def clean(self):
        super().clean()
        errors = {}
        if self.holiday_name is not None and not self.holiday_name.strip():
            errors["holiday_name"] = "祝日・休日名称は空欄または空白のみにはできません。"
        if self.holiday_year_id and self.target_date:
            target_year = HolidayYear.objects.filter(pk=self.holiday_year_id).values_list(
                "target_year", flat=True
            ).first()
            if target_year is not None and self.target_date.year != target_year:
                errors["target_date"] = "対象日は親の祝日年管理の対象年と一致させてください。"
        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs):
        self.full_clean()
        return super().save(*args, **kwargs)


class SystemSetting(models.Model):
    """No.32: generic key/value setting; values are not seeded."""

    setting_code = models.CharField(max_length=100, unique=True, verbose_name="設定コード")
    setting_name = models.TextField(verbose_name="設定名")
    setting_category = models.TextField(verbose_name="設定カテゴリ")
    setting_value = models.TextField(verbose_name="設定値")
    value_type = models.TextField(verbose_name="設定値種別")
    unit = models.TextField(blank=True, verbose_name="単位")
    display_order = models.IntegerField(null=True, blank=True, verbose_name="表示順")
    description = models.TextField(blank=True, verbose_name="説明")
    is_active = models.BooleanField(default=True, verbose_name="有効状態")

    class Meta:
        verbose_name = "システム設定"
        verbose_name_plural = "システム設定"


class BathSlot(models.Model):
    """No.35: immutable slot rows grouped by a generated settings version."""

    class SlotType(models.TextChoices):
        AM = "午前", "午前"
        PM = "午後", "午後"
        NONE = "区分なし", "区分なし"

    id = models.BigAutoField(primary_key=True, verbose_name="入浴枠設定ID")
    setting_version_id = models.UUIDField(default=uuid4, db_index=True, verbose_name="設定版ID")
    slot_number = models.PositiveIntegerField(verbose_name="枠番号")
    start_time = models.TimeField(verbose_name="開始時刻")
    end_time = models.TimeField(verbose_name="終了時刻")
    slot_type = models.CharField(max_length=5, choices=SlotType.choices, verbose_name="入浴枠区分")
    is_active = models.BooleanField(default=True, verbose_name="有効状態")
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="作成日時")
    updated_at = models.DateTimeField(auto_now=True, verbose_name="更新日時")

    class Meta:
        verbose_name = "入浴枠設定"
        verbose_name_plural = "入浴枠設定"
        ordering = ("slot_number", "pk")
        constraints = [
            models.UniqueConstraint(fields=("setting_version_id", "slot_number"), name="core_bathslot_version_number_uniq"),
            models.UniqueConstraint(fields=("setting_version_id", "start_time"), name="core_bathslot_version_start_uniq"),
            models.CheckConstraint(condition=Q(slot_number__gte=1), name="core_bathslot_number_positive"),
            models.CheckConstraint(condition=Q(start_time__lt=F("end_time")), name="core_bathslot_time_order"),
            models.CheckConstraint(condition=Q(slot_type__in=("午前", "午後", "区分なし")), name="core_bathslot_type_values"),
        ]

    def clean(self):
        from django.core.exceptions import ValidationError
        if self.start_time and self.end_time and self.start_time >= self.end_time:
            raise ValidationError({"end_time": "終了時刻は開始時刻より後にしてください。"})


class BathPlan(TimestampedModel):
    """No.10: per-day assignment overlay on immutable No.35 bath slots."""

    id = models.BigAutoField(primary_key=True, verbose_name="日別入浴予定ID")
    target_date = models.DateField(verbose_name="対象日")
    bath_slot = models.ForeignKey(
        BathSlot, on_delete=models.PROTECT, related_name="daily_plans", verbose_name="入浴枠設定ID"
    )
    facility_user = models.ForeignKey(
        FacilityUser, null=True, blank=True, on_delete=models.PROTECT,
        related_name="bath_plans", verbose_name="施設利用者ID"
    )
    assigned_staff = models.ForeignKey(
        "SystemUser", null=True, blank=True, on_delete=models.PROTECT,
        related_name="assigned_bath_plans", verbose_name="担当職員ID"
    )

    class Meta:
        verbose_name = "日別入浴予定"
        verbose_name_plural = "日別入浴予定"
        ordering = ("bath_slot__slot_number", "pk")
        constraints = [
            models.UniqueConstraint(fields=("target_date", "bath_slot"), name="core_bathplan_day_slot_uniq"),
            models.UniqueConstraint(fields=("target_date", "facility_user"), condition=Q(facility_user__isnull=False), name="core_bathplan_day_user_uniq"),
            models.CheckConstraint(condition=Q(facility_user__isnull=False) | Q(assigned_staff__isnull=False), name="core_bathplan_nonempty_assignment"),
        ]


class BathRecord(TimestampedModel):
    """No.18: one bathing result for a single No.10 daily bath plan."""

    class ImplementationStatus(models.TextChoices):
        PERFORMED = "実施", "実施"
        NOT_PERFORMED = "未実施", "未実施"

    class SkinStatus(models.TextChoices):
        NORMAL = "異常なし", "異常なし"
        ABNORMAL = "異常あり", "異常あり"

    class PublishStatus(models.TextChoices):
        PUBLISHED = "公開", "公開"
        PRIVATE = "非公開", "非公開"

    class ConfirmationStatus(models.TextChoices):
        UNCONFIRMED = "未確認", "未確認"
        CONFIRMED = "確認済み", "確認済み"

    id = models.BigAutoField(primary_key=True, verbose_name="入浴記録ID")
    bath_plan = models.OneToOneField(
        BathPlan, on_delete=models.PROTECT, related_name="bath_record", verbose_name="日別入浴予定ID"
    )
    recorded_by = models.ForeignKey(
        "SystemUser", on_delete=models.PROTECT, related_name="bath_records", verbose_name="記録職員ID"
    )
    implementation_status = models.CharField(
        max_length=4, choices=ImplementationStatus, verbose_name="実施状態"
    )
    started_at = models.TimeField(null=True, blank=True, verbose_name="実施開始時刻")
    ended_at = models.TimeField(null=True, blank=True, verbose_name="実施終了時刻")
    not_performed_reason = models.TextField(blank=True, default="", verbose_name="未実施理由")
    skin_status = models.CharField(max_length=4, choices=SkinStatus, null=True, blank=True, verbose_name="皮膚状態")
    special_note = models.TextField(blank=True, default="", verbose_name="特記事項")
    special_note_publish_status = models.CharField(
        max_length=3, choices=PublishStatus, verbose_name="特記事項公開状態"
    )
    confirmation_status = models.CharField(
        max_length=4, choices=ConfirmationStatus, default=ConfirmationStatus.UNCONFIRMED, verbose_name="確認状態"
    )
    confirmed_by = models.ForeignKey(
        "SystemUser", on_delete=models.PROTECT, null=True, blank=True,
        related_name="confirmed_bath_records", verbose_name="確認職員ID"
    )
    confirmed_at = models.DateTimeField(null=True, blank=True, verbose_name="確認日時")
    confirmation_comment = models.TextField(blank=True, default="", verbose_name="確認コメント")
    confirmation_comment_publish_status = models.CharField(
        max_length=3, choices=PublishStatus, default=PublishStatus.PRIVATE, verbose_name="確認コメント公開状態"
    )
    recorded_at = models.DateTimeField(default=timezone.now, verbose_name="記録日時")

    class Meta:
        verbose_name = "入浴記録"
        verbose_name_plural = "入浴記録"
        constraints = [
            models.CheckConstraint(
                condition=Q(implementation_status__in=("実施", "未実施")),
                name="core_bathrecord_status_values",
            ),
            models.CheckConstraint(
                condition=(
                    Q(implementation_status="実施", started_at__isnull=False, ended_at__isnull=False,
                      not_performed_reason="")
                    | Q(implementation_status="未実施", started_at__isnull=True, ended_at__isnull=True)
                    & ~Exact(Trim("not_performed_reason"), Value(""))
                ),
                name="core_bathrecord_result_fields",
            ),
            models.CheckConstraint(
                condition=Q(skin_status__isnull=True) | Q(skin_status__in=("異常なし", "異常あり")),
                name="core_bathrecord_skin_values",
            ),
            models.CheckConstraint(
                condition=(
                    Q(skin_status__isnull=True) | ~Q(skin_status="異常あり")
                    | ~Exact(Trim("special_note"), Value(""))
                ),
                name="core_bathrecord_abnormal_note_required",
            ),
            models.CheckConstraint(
                condition=Q(special_note_publish_status__in=("公開", "非公開")),
                name="core_bathrecord_note_publish_values",
            ),
            models.CheckConstraint(
                condition=Q(confirmation_status__in=("未確認", "確認済み")),
                name="core_bathrecord_confirmation_values",
            ),
            models.CheckConstraint(
                condition=(
                    Q(confirmation_status="未確認", confirmed_by__isnull=True, confirmed_at__isnull=True)
                    | Q(confirmation_status="確認済み", confirmed_by__isnull=False, confirmed_at__isnull=False)
                ),
                name="core_bathrecord_confirmation_fields",
            ),
            models.CheckConstraint(
                condition=Q(confirmation_comment_publish_status__in=("公開", "非公開")),
                name="core_bathrecord_comment_publish_values",
            ),
        ]

    @property
    def requires_review(self):
        """Derived attention state from DEC-038; it is deliberately not stored."""
        return (
            self.confirmation_status == self.ConfirmationStatus.UNCONFIRMED
            and (
                self.skin_status == self.SkinStatus.ABNORMAL
                or bool((self.special_note or "").strip())
            )
        )


class WaterRecord(models.Model):
    """No.20: one water provision or water-related note per record."""

    class NotePublishStatus(models.TextChoices):
        PUBLISHED = "公開", "公開"
        PRIVATE = "非公開", "非公開"

    class NoteConfirmationStatus(models.TextChoices):
        UNCONFIRMED = "未確認", "未確認"
        CONFIRMED = "確認済み", "確認済み"

    facility_user = models.ForeignKey(
        FacilityUser, on_delete=models.PROTECT, related_name="water_records", verbose_name="施設利用者ID"
    )
    recorded_by = models.ForeignKey(
        "SystemUser", on_delete=models.PROTECT, related_name="water_records", verbose_name="記録職員ID"
    )
    cup_count = models.PositiveIntegerField(null=True, blank=True, verbose_name="提供杯数")
    cup_ml = models.PositiveSmallIntegerField(null=True, blank=True, verbose_name="1杯換算量")
    drink_type = models.TextField(blank=True, verbose_name="飲料種別")
    special_note = models.TextField(blank=True, verbose_name="特記事項")
    note_publish_status = models.CharField(
        max_length=3, choices=NotePublishStatus, null=True, blank=True, verbose_name="特記事項公開状態"
    )
    note_confirmation_status = models.CharField(
        max_length=4, choices=NoteConfirmationStatus, null=True, blank=True, verbose_name="特記事項確認状態"
    )
    note_confirmed_by = models.ForeignKey(
        "SystemUser", on_delete=models.PROTECT, null=True, blank=True,
        related_name="confirmed_water_records", verbose_name="特記事項確認職員ID",
    )
    note_confirmed_at = models.DateTimeField(null=True, blank=True, verbose_name="特記事項確認日時")
    created_at = models.DateTimeField(default=timezone.now, verbose_name="作成日時")

    class Meta:
        verbose_name = "水分記録"
        verbose_name_plural = "水分記録"
        indexes = [models.Index(fields=("facility_user", "created_at"), name="core_water_user_created_idx")]
        constraints = [
            models.CheckConstraint(
                condition=Q(cup_count__isnull=True) | Q(cup_count__gte=1),
                name="core_water_cup_count_positive",
            ),
            models.CheckConstraint(
                condition=(Q(cup_ml__isnull=True) | Q(cup_ml__gte=1, cup_ml__lte=1000)),
                name="core_water_cup_ml_range",
            ),
            models.CheckConstraint(
                condition=(
                    Q(cup_count__isnull=True, cup_ml__isnull=True)
                    | Q(cup_count__isnull=False, cup_ml__isnull=False)
                ),
                name="core_water_cups_require_conversion",
            ),
            models.CheckConstraint(
                condition=(
                    ~Exact(Trim("special_note"), Value(""))
                    | Q(cup_count__isnull=False)
                ),
                name="core_water_note_or_cups_required",
            ),
            models.CheckConstraint(
                condition=(
                    Q(
                        special_note="",
                        note_publish_status__isnull=True,
                        note_confirmation_status__isnull=True,
                        note_confirmed_by__isnull=True,
                        note_confirmed_at__isnull=True,
                    )
                    | (
                        ~Exact(Trim("special_note"), Value(""))
                        & Q(note_publish_status__in=("公開", "非公開"))
                        & (
                            Q(
                                note_confirmation_status="未確認",
                                note_confirmed_by__isnull=True,
                                note_confirmed_at__isnull=True,
                            )
                            | Q(
                                note_confirmation_status="確認済み",
                                note_confirmed_by__isnull=False,
                                note_confirmed_at__isnull=False,
                            )
                        )
                    )
                ),
                name="core_water_note_review_metadata",
            ),
        ]


class HealthRecord(TimestampedModel):
    """No.16: one health confirmation record per facility user and target day."""

    class PublishStatus(models.TextChoices):
        PUBLISHED = "公開", "公開"
        PRIVATE = "非公開", "非公開"

    class ConfirmationStatus(models.TextChoices):
        UNCONFIRMED = "未確認", "未確認"
        CONFIRMED = "確認済み", "確認済み"

    facility_user = models.ForeignKey(
        FacilityUser, on_delete=models.PROTECT, related_name="health_records", verbose_name="施設利用者ID"
    )
    target_date = models.DateField(verbose_name="対象日")
    confirmed_temperature = models.DecimalField(max_digits=5, decimal_places=1, null=True, blank=True, verbose_name="確定体温")
    confirmed_systolic_blood_pressure = models.PositiveIntegerField(null=True, blank=True, verbose_name="確定収縮期血圧")
    confirmed_diastolic_blood_pressure = models.PositiveIntegerField(null=True, blank=True, verbose_name="確定拡張期血圧")
    confirmed_pulse = models.PositiveIntegerField(null=True, blank=True, verbose_name="確定脈拍")
    confirmed_oxygen_saturation = models.PositiveSmallIntegerField(null=True, blank=True, verbose_name="確定酸素飽和度")
    special_note = models.TextField(blank=True, verbose_name="特記事項")
    special_note_publish_status = models.CharField(max_length=3, choices=PublishStatus, default=PublishStatus.PRIVATE, verbose_name="特記事項公開状態")
    confirmation_status = models.CharField(max_length=4, choices=ConfirmationStatus, default=ConfirmationStatus.UNCONFIRMED, verbose_name="確認状態")
    confirmed_by = models.ForeignKey(
        "SystemUser", on_delete=models.PROTECT, null=True, blank=True, related_name="confirmed_health_records", verbose_name="確認職員ID"
    )
    confirmed_at = models.DateTimeField(null=True, blank=True, verbose_name="確認日時")
    confirmation_comment = models.TextField(blank=True, verbose_name="確認コメント")
    confirmation_comment_publish_status = models.CharField(max_length=3, choices=PublishStatus, default=PublishStatus.PRIVATE, verbose_name="確認コメント公開状態")
    confirmed_temperature_source = models.ForeignKey(
        "HealthMeasurementRecord", on_delete=models.PROTECT, null=True, blank=True, related_name="temperature_adopted_by", verbose_name="確定体温元測定記録ID"
    )
    confirmed_blood_pressure_source = models.ForeignKey(
        "HealthMeasurementRecord", on_delete=models.PROTECT, null=True, blank=True, related_name="blood_pressure_adopted_by", verbose_name="確定血圧元測定記録ID"
    )
    confirmed_pulse_source = models.ForeignKey(
        "HealthMeasurementRecord", on_delete=models.PROTECT, null=True, blank=True, related_name="pulse_adopted_by", verbose_name="確定脈拍元測定記録ID"
    )
    confirmed_oxygen_saturation_source = models.ForeignKey(
        "HealthMeasurementRecord", on_delete=models.PROTECT, null=True, blank=True, related_name="oxygen_saturation_adopted_by", verbose_name="確定SpO₂元測定記録ID"
    )

    class Meta:
        verbose_name = "健康記録"
        verbose_name_plural = "健康記録"
        constraints = [
            models.UniqueConstraint(fields=("facility_user", "target_date"), name="core_health_user_day_uniq"),
            models.CheckConstraint(
                condition=(Q(confirmed_systolic_blood_pressure__isnull=True, confirmed_diastolic_blood_pressure__isnull=True)
                           | Q(confirmed_systolic_blood_pressure__isnull=False, confirmed_diastolic_blood_pressure__isnull=False)),
                name="core_health_confirmed_bp_pair",
            ),
            models.CheckConstraint(condition=Q(special_note_publish_status__in=("公開", "非公開")), name="core_health_note_publish_values"),
            models.CheckConstraint(condition=Q(confirmation_status__in=("未確認", "確認済み")), name="core_health_confirmation_values"),
            models.CheckConstraint(condition=Q(confirmation_comment_publish_status__in=("公開", "非公開")), name="core_health_comment_publish_values"),
            models.CheckConstraint(condition=Q(confirmed_oxygen_saturation__isnull=True) | Q(confirmed_oxygen_saturation__lte=100), name="core_health_confirmed_spo2_max"),
        ]


class HealthMeasurementRecord(TimestampedModel):
    """No.17: one measurement event; multiple records per No.16 are allowed."""

    health_record = models.ForeignKey(
        HealthRecord, on_delete=models.PROTECT, related_name="measurements", verbose_name="健康記録ID"
    )
    measured_at = models.DateTimeField(verbose_name="測定日時")
    measured_by = models.ForeignKey(
        "SystemUser", on_delete=models.PROTECT, related_name="health_measurements", verbose_name="測定職員ID"
    )
    temperature = models.DecimalField(max_digits=5, decimal_places=1, null=True, blank=True, verbose_name="体温")
    systolic_blood_pressure = models.PositiveIntegerField(null=True, blank=True, verbose_name="収縮期血圧")
    diastolic_blood_pressure = models.PositiveIntegerField(null=True, blank=True, verbose_name="拡張期血圧")
    pulse = models.PositiveIntegerField(null=True, blank=True, verbose_name="脈拍")
    oxygen_saturation = models.PositiveSmallIntegerField(null=True, blank=True, verbose_name="酸素飽和度")
    weight = models.DecimalField(max_digits=7, decimal_places=2, null=True, blank=True, verbose_name="体重")
    height = models.DecimalField(max_digits=7, decimal_places=2, null=True, blank=True, verbose_name="身長")
    adopted_history = models.BooleanField(default=False, verbose_name="確定値採用履歴あり")

    class Meta:
        verbose_name = "健康測定記録"
        verbose_name_plural = "健康測定記録"
        constraints = [
            models.CheckConstraint(
                condition=(Q(systolic_blood_pressure__isnull=True, diastolic_blood_pressure__isnull=True)
                           | Q(systolic_blood_pressure__isnull=False, diastolic_blood_pressure__isnull=False)),
                name="core_measurement_bp_pair",
            ),
            models.CheckConstraint(
                condition=(Q(temperature__isnull=False) | Q(systolic_blood_pressure__isnull=False)
                           | Q(diastolic_blood_pressure__isnull=False) | Q(pulse__isnull=False)
                           | Q(oxygen_saturation__isnull=False) | Q(weight__isnull=False) | Q(height__isnull=False)),
                name="core_measurement_value_required",
            ),
            models.CheckConstraint(condition=Q(oxygen_saturation__isnull=True) | Q(oxygen_saturation__lte=100), name="core_measurement_spo2_max"),
        ]
        indexes = [models.Index(fields=("health_record", "measured_at"), name="core_measurement_time_idx")]


class MealMenuSource(TimestampedModel):
    """No.7: source document metadata and private original-file reference."""

    class RegistrationMethod(models.TextChoices):
        CSV = "CSVデータ取込", "CSVデータ取込"
        PDF = "PDFアップロード", "PDFアップロード"
        IMAGE = "画像アップロード", "画像アップロード"
        SCAN = "スキャン等", "スキャン等"

    target_month = models.CharField(
        max_length=7,
        validators=[RegexValidator(r"^\d{4}-(0[1-9]|1[0-2])$", "対象年月はYYYY-MM形式で入力してください。")],
        verbose_name="対象年月",
    )
    document_name = models.TextField(verbose_name="資料名")
    provider_name = models.TextField(blank=True, verbose_name="提供元名称")
    original_file_reference = models.TextField(verbose_name="原本ファイル参照")
    registration_method = models.CharField(
        max_length=12, choices=RegistrationMethod, verbose_name="原本登録方法"
    )
    notes = models.TextField(blank=True, verbose_name="備考")

    class Meta:
        verbose_name = "献立表資料"
        verbose_name_plural = "献立表資料"
        constraints = [
            models.CheckConstraint(
                condition=Q(registration_method__in=("CSVデータ取込", "PDFアップロード", "画像アップロード", "スキャン等")),
                name="core_mealmenusource_method_values",
            ),
        ]


class MealMenu(TimestampedModel):
    """No.8: one facility menu per target date and meal category."""

    class MealType(models.TextChoices):
        BREAKFAST = "朝食", "朝食"
        LUNCH = "昼食", "昼食"
        DINNER = "夕食", "夕食"
        SNACK = "おやつ", "おやつ"

    source_document = models.ForeignKey(
        MealMenuSource,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="meal_menus",
        verbose_name="献立表資料ID",
    )
    target_date = models.DateField(verbose_name="対象日")
    meal_type = models.CharField(max_length=3, choices=MealType, verbose_name="食事区分")
    menu_content = models.TextField(verbose_name="料理名・内容")
    notes = models.TextField(blank=True, verbose_name="備考")

    class Meta:
        verbose_name = "食事メニュー"
        verbose_name_plural = "食事メニュー"
        constraints = [
            models.UniqueConstraint(
                fields=("target_date", "meal_type"), name="core_mealmenu_date_type_uniq"
            ),
            models.CheckConstraint(
                condition=Q(meal_type__in=("朝食", "昼食", "夕食", "おやつ")),
                name="core_mealmenu_type_values",
            ),
        ]


class ActivityMaster(TimestampedModel):
    """No.5: reusable activity catalog referenced by future activity plans."""

    id = models.BigAutoField(primary_key=True, verbose_name="活動マスタID")

    class Category(models.TextChoices):
        EXERCISE = "体操", "体操"
        CRAFT = "創作", "創作"
        MUSIC = "音楽", "音楽"
        BRAIN_TRAINING = "脳トレ", "脳トレ"
        OUTING = "外出", "外出"
        SOCIAL = "交流", "交流"
        EVENT = "イベント", "イベント"
        OTHER = "その他", "その他"

    class Status(models.TextChoices):
        ACTIVE = "有効", "有効"
        INACTIVE = "無効", "無効"

    activity_name = models.TextField(verbose_name="活動名")
    activity_category = models.CharField(max_length=4, choices=Category, verbose_name="活動区分")
    activity_description = models.TextField(blank=True, verbose_name="活動説明")
    is_active = models.CharField(max_length=2, choices=Status, default=Status.ACTIVE, verbose_name="有効状態")
    sort_order = models.PositiveIntegerField(null=True, blank=True, verbose_name="表示順")

    class Meta:
        verbose_name = "活動マスタ"
        verbose_name_plural = "活動マスタ"
        constraints = [
            models.CheckConstraint(
                condition=Q(activity_category__in=("体操", "創作", "音楽", "脳トレ", "外出", "交流", "イベント", "その他")),
                name="core_activity_category_values",
            ),
            models.CheckConstraint(
                condition=Q(is_active__in=("有効", "無効")),
                name="core_activity_status_values",
            ),
            models.CheckConstraint(
                condition=~Exact(Trim("activity_name"), Value("")),
                name="core_activity_name_nonblank",
            ),
            models.UniqueConstraint(
                Trim("activity_name"),
                name="core_activity_name_trimmed_uniq",
            ),
        ]

    def save(self, *args, **kwargs):
        self.activity_name = self.activity_name.strip()
        return super().save(*args, **kwargs)


class ActivityPlan(TimestampedModel):
    """No.6: a scheduled activity using the shared No.5 catalog."""

    id = models.BigAutoField(primary_key=True, verbose_name="活動予定ID")
    activity_master = models.ForeignKey(
        ActivityMaster, on_delete=models.PROTECT, related_name="activity_plans", verbose_name="活動マスタID"
    )
    target_date = models.DateField(verbose_name="実施予定日")
    start_time = models.TimeField(null=True, blank=True, verbose_name="開始予定時刻")
    end_time = models.TimeField(null=True, blank=True, verbose_name="終了予定時刻")
    plan_description = models.TextField(blank=True, verbose_name="予定内容・説明")
    place = models.TextField(default="施設内", verbose_name="実施場所")
    assigned_staff = models.ForeignKey(
        "SystemUser", on_delete=models.PROTECT, null=True, blank=True,
        related_name="assigned_activity_plans", verbose_name="担当職員ID"
    )
    notes = models.TextField(blank=True, verbose_name="備考")

    class Meta:
        verbose_name = "活動予定"
        verbose_name_plural = "活動予定"
        constraints = [
            models.CheckConstraint(
                condition=(Q(start_time__isnull=True, end_time__isnull=True)
                           | Q(start_time__isnull=False, end_time__isnull=False, end_time__gt=F("start_time"))),
                name="core_activity_plan_time_pair",
            ),
            models.CheckConstraint(
                condition=~Exact(Trim("place"), Value("")), name="core_activity_plan_place_nonblank"
            ),
        ]


class ActivityRecord(TimestampedModel):
    """No.21: one facility user's participation in a planned or ad-hoc activity."""

    class Attendance(models.TextChoices):
        PARTICIPATED = "参加", "参加"
        ABSENT = "不参加", "不参加"

    id = models.BigAutoField(primary_key=True, verbose_name="活動記録ID")
    facility_user = models.ForeignKey(
        FacilityUser, on_delete=models.PROTECT, related_name="activity_records", verbose_name="施設利用者ID"
    )
    activity_plan = models.ForeignKey(
        ActivityPlan, on_delete=models.PROTECT, null=True, blank=True,
        related_name="activity_records", verbose_name="活動予定ID"
    )
    activity_master = models.ForeignKey(
        ActivityMaster, on_delete=models.PROTECT, null=True, blank=True,
        related_name="unplanned_activity_records", verbose_name="活動マスタID"
    )
    recorder = models.ForeignKey(
        "SystemUser", on_delete=models.PROTECT, related_name="activity_records", verbose_name="登録職員ID"
    )
    attendance = models.CharField(max_length=4, choices=Attendance, verbose_name="参加状態")
    supplement = models.TextField(blank=True, verbose_name="活動内容補足")

    class Meta:
        verbose_name = "活動記録"
        verbose_name_plural = "活動記録"
        constraints = [
            models.CheckConstraint(
                condition=(Q(activity_plan__isnull=False, activity_master__isnull=True)
                           | Q(activity_plan__isnull=True, activity_master__isnull=False)),
                name="core_activity_record_activity_xor",
            ),
            models.CheckConstraint(
                condition=Q(attendance__in=("参加", "不参加")), name="core_activity_record_attendance_values"
            ),
            models.UniqueConstraint(
                fields=("facility_user", "activity_plan"), condition=Q(activity_plan__isnull=False),
                name="core_activity_record_plan_user_uniq",
            ),
        ]


class ActivityObservationRecord(models.Model):
    """No.22: one observation record belonging to a No.21 activity record."""

    class RecordCategory(models.TextChoices):
        REACTION = "様子・反応", "様子・反応"
        SPECIAL = "特記事項", "特記事項"

    class PublishStatus(models.TextChoices):
        PUBLISHED = "公開", "公開"
        PRIVATE = "非公開", "非公開"

    id = models.BigAutoField(primary_key=True, verbose_name="活動観察記録ID")
    activity_record = models.ForeignKey(
        ActivityRecord, on_delete=models.PROTECT, related_name="observation_records", verbose_name="活動記録ID"
    )
    recorder = models.ForeignKey(
        "SystemUser", on_delete=models.PROTECT, related_name="activity_observation_records", verbose_name="記録職員ID"
    )
    record_category = models.CharField(max_length=8, choices=RecordCategory, verbose_name="記録区分")
    content = models.TextField(verbose_name="記録内容")
    publish_status = models.CharField(max_length=3, choices=PublishStatus, verbose_name="公開状態")
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="作成日時")

    class Meta:
        verbose_name = "活動観察記録"
        verbose_name_plural = "活動観察記録"
        constraints = [
            models.CheckConstraint(
                condition=Q(record_category__in=("様子・反応", "特記事項")),
                name="core_activity_observation_category_values",
            ),
            models.CheckConstraint(
                condition=Q(publish_status__in=("公開", "非公開")),
                name="core_activity_observation_publish_values",
            ),
            models.CheckConstraint(
                condition=~Exact(Trim("content"), Value("")),
                name="core_activity_observation_content_nonblank",
            ),
        ]


class Photo(models.Model):
    """No.24: one private photo file and its immutable capture metadata."""

    class Category(models.TextChoices):
        GENERAL = "一般写真", "一般写真"
        BATHING_SKIN = "入浴・皮膚状態写真", "入浴・皮膚状態写真"

    id = models.BigAutoField(primary_key=True, verbose_name="写真ID")
    recorder = models.ForeignKey(
        "SystemUser", on_delete=models.PROTECT, related_name="photos", verbose_name="撮影・登録職員ID"
    )
    bathing_record = models.ForeignKey(
        "BathRecord", on_delete=models.PROTECT, null=True, blank=True,
        related_name="photos", verbose_name="入浴記録ID"
    )
    photo_category = models.CharField(max_length=20, choices=Category, verbose_name="写真区分")
    file_reference = models.FileField(
        max_length=255, upload_to="photos/%Y/%m/", storage=private_photo_storage,
        verbose_name="ファイル参照先",
    )
    comment = models.TextField(blank=True, default="", verbose_name="コメント")
    captured_at = models.DateTimeField(null=True, blank=True, verbose_name="撮影日時")
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="作成日時")

    class Meta:
        verbose_name = "写真"
        verbose_name_plural = "写真"
        constraints = [
            models.CheckConstraint(
                condition=Q(photo_category__in=("一般写真", "入浴・皮膚状態写真")),
                name="core_photo_category_values",
            ),
        ]


class PhotoFacilityUserRelation(models.Model):
    """No.25: one tag between a private photo and a facility user."""

    id = models.BigAutoField(primary_key=True, verbose_name="写真施設利用者関連ID")
    photo = models.ForeignKey(
        Photo, on_delete=models.PROTECT, related_name="facility_user_relations", verbose_name="写真ID"
    )
    facility_user = models.ForeignKey(
        FacilityUser, on_delete=models.PROTECT, related_name="photo_relations", verbose_name="施設利用者ID"
    )

    class Meta:
        verbose_name = "写真－施設利用者関連"
        verbose_name_plural = "写真－施設利用者関連"
        constraints = [
            models.UniqueConstraint(
                fields=("photo", "facility_user"), name="core_photo_user_relation_uniq"
            ),
        ]


class Notebook(TimestampedModel):
    """No.26: one staff-created family notebook per facility user and day."""

    class Status(models.TextChoices):
        DRAFT = "下書き", "下書き"
        CONFIRMED = "確認済み", "確認済み"
        PUBLISHED = "公開済み", "公開済み"

    id = models.BigAutoField(primary_key=True, verbose_name="連絡帳ID")
    facility_user = models.ForeignKey(
        FacilityUser, on_delete=models.PROTECT, related_name="notebooks", verbose_name="施設利用者ID"
    )
    target_date = models.DateField(verbose_name="対象日")
    body = models.TextField(verbose_name="本文")
    notebook_status = models.CharField(
        max_length=4, choices=Status, default=Status.DRAFT, verbose_name="連絡帳状態"
    )
    confirmer = models.ForeignKey(
        "SystemUser", on_delete=models.PROTECT, null=True, blank=True,
        related_name="confirmed_notebooks", verbose_name="確認職員ID",
    )
    confirmed_at = models.DateTimeField(null=True, blank=True, verbose_name="確認日時")
    confirmed_temperature = models.DecimalField(
        max_digits=5, decimal_places=1, null=True, blank=True, verbose_name="確認時確定体温"
    )
    confirmed_systolic_blood_pressure = models.PositiveIntegerField(
        null=True, blank=True, verbose_name="確認時確定収縮期血圧"
    )
    confirmed_diastolic_blood_pressure = models.PositiveIntegerField(
        null=True, blank=True, verbose_name="確認時確定拡張期血圧"
    )
    confirmed_pulse = models.PositiveIntegerField(null=True, blank=True, verbose_name="確認時確定脈拍")
    confirmed_oxygen_saturation = models.PositiveSmallIntegerField(
        null=True, blank=True, verbose_name="確認時確定酸素飽和度"
    )

    class Meta:
        verbose_name = "連絡帳"
        verbose_name_plural = "連絡帳"
        constraints = [
            models.UniqueConstraint(
                fields=("facility_user", "target_date"), name="core_notebook_user_day_uniq"
            ),
            models.CheckConstraint(
                condition=Q(body__regex=r"[^[:space:]]"), name="core_notebook_body_nonblank"
            ),
            models.CheckConstraint(
                condition=Q(notebook_status__in=("下書き", "確認済み", "公開済み")),
                name="core_notebook_status_values",
            ),
            models.CheckConstraint(
                condition=(
                    Q(notebook_status="下書き", confirmer__isnull=True, confirmed_at__isnull=True)
                    | Q(notebook_status__in=("確認済み", "公開済み"),
                        confirmer__isnull=False, confirmed_at__isnull=False)
                ),
                name="core_notebook_confirmation_fields",
            ),
            models.CheckConstraint(
                condition=(Q(confirmed_systolic_blood_pressure__isnull=True,
                             confirmed_diastolic_blood_pressure__isnull=True)
                           | Q(confirmed_systolic_blood_pressure__isnull=False,
                               confirmed_diastolic_blood_pressure__isnull=False)),
                name="core_notebook_confirmed_bp_pair",
            ),
            models.CheckConstraint(
                condition=Q(confirmed_oxygen_saturation__isnull=True)
                | Q(confirmed_oxygen_saturation__lte=100),
                name="core_notebook_confirmed_spo2_max",
            ),
        ]


class NotebookPhotoRelation(models.Model):
    """No.27: per-notebook publication state for an existing No.24 photo."""

    class PublishStatus(models.TextChoices):
        PUBLISHED = "公開", "公開"
        PRIVATE = "非公開", "非公開"

    id = models.BigAutoField(primary_key=True, verbose_name="連絡帳写真関連ID")
    notebook = models.ForeignKey(
        Notebook, on_delete=models.PROTECT, related_name="photo_relations", verbose_name="連絡帳ID"
    )
    photo = models.ForeignKey(
        Photo, on_delete=models.PROTECT, related_name="notebook_relations", verbose_name="写真ID"
    )
    publish_status = models.CharField(
        max_length=3, choices=PublishStatus, default=PublishStatus.PRIVATE, verbose_name="公開状態"
    )

    class Meta:
        verbose_name = "連絡帳－写真関連"
        verbose_name_plural = "連絡帳－写真関連"
        constraints = [
            models.UniqueConstraint(fields=("notebook", "photo"), name="core_notebook_photo_uniq"),
            models.CheckConstraint(
                condition=Q(publish_status__in=("公開", "非公開")),
                name="core_notebook_photo_publish_values",
            ),
        ]


class ContactMessage(models.Model):
    """No.28: immutable sent message record."""

    class MessageType(models.TextChoices):
        NOTEBOOK_REPLY = "連絡帳返信", "連絡帳返信"
        GENERAL = "一般連絡", "一般連絡"

    class ResponseStatus(models.TextChoices):
        UNHANDLED = "未対応", "未対応"
        IN_PROGRESS = "対応中", "対応中"
        COMPLETED = "対応済み", "対応済み"

    class ConfirmationStatus(models.TextChoices):
        UNCONFIRMED = "未確認", "未確認"
        CONFIRMED = "確認済み", "確認済み"

    id = models.BigAutoField(primary_key=True, verbose_name="連絡メッセージID")
    facility_user = models.ForeignKey(
        FacilityUser, on_delete=models.PROTECT, related_name="contact_messages", verbose_name="施設利用者ID"
    )
    sender = models.ForeignKey(
        SystemUser, on_delete=models.PROTECT, related_name="sent_contact_messages", verbose_name="送信者ID"
    )
    notebook = models.ForeignKey(
        Notebook, on_delete=models.PROTECT, null=True, blank=True,
        related_name="contact_messages", verbose_name="連絡帳ID",
    )
    reply_to_message = models.ForeignKey(
        "self", on_delete=models.PROTECT, null=True, blank=True,
        related_name="replies", verbose_name="返信元メッセージID",
    )
    message_type = models.CharField(max_length=6, choices=MessageType, verbose_name="メッセージ区分")
    content = models.TextField(verbose_name="内容")
    response_status = models.CharField(
        max_length=4, choices=ResponseStatus, null=True, blank=True, verbose_name="対応状況"
    )
    confirmation_status = models.CharField(
        max_length=4, choices=ConfirmationStatus, null=True, blank=True, verbose_name="確認状態"
    )
    confirmed_at = models.DateTimeField(null=True, blank=True, verbose_name="確認日時")
    hidden_by_family = models.BooleanField(default=False, verbose_name="家族・本人側非表示")
    sent_at = models.DateTimeField(verbose_name="送信日時")
    broadcast_group_id = models.CharField(
        max_length=64, null=True, blank=True, verbose_name="一斉送信グループID"
    )

    class Meta:
        verbose_name = "連絡メッセージ"
        verbose_name_plural = "連絡メッセージ"
        constraints = [
            models.CheckConstraint(
                condition=Q(message_type__in=("連絡帳返信", "一般連絡")),
                name="core_message_type_values",
            ),
            models.CheckConstraint(
                condition=Q(content__regex=r"[^[:space:]]"), name="core_message_content_nonblank"
            ),
            models.CheckConstraint(
                condition=Q(response_status__isnull=True)
                | Q(response_status__in=("未対応", "対応中", "対応済み")),
                name="core_message_response_values",
            ),
            models.CheckConstraint(
                condition=Q(confirmation_status__isnull=True)
                | Q(confirmation_status__in=("未確認", "確認済み")),
                name="core_message_confirmation_values",
            ),
            models.CheckConstraint(
                condition=(
                    (Q(confirmation_status__isnull=True) & Q(confirmed_at__isnull=True))
                    | (Q(confirmation_status="未確認") & Q(confirmed_at__isnull=True))
                    | (Q(confirmation_status="確認済み") & Q(confirmed_at__isnull=False))
                ),
                name="core_message_confirmation_pair",
            ),
            models.CheckConstraint(
                condition=(
                    Q(response_status__isnull=False, confirmation_status__isnull=True)
                    | Q(response_status__isnull=True, confirmation_status__isnull=False)
                ),
                name="core_message_direction_status_exclusive",
            ),
            models.CheckConstraint(
                condition=(
                    Q(message_type="連絡帳返信", notebook__isnull=False, reply_to_message__isnull=True)
                    | Q(message_type="一般連絡", notebook__isnull=True)
                ),
                name="core_message_notebook_type_pair",
            ),
        ]


class ContactMessageDraft(models.Model):
    """No.33: owner-only unsent message draft."""

    id = models.BigAutoField(primary_key=True, verbose_name="連絡メッセージ下書きID")
    author = models.ForeignKey(
        SystemUser, on_delete=models.PROTECT, related_name="contact_message_drafts", verbose_name="作成者ID"
    )
    notebook = models.ForeignKey(
        Notebook, on_delete=models.PROTECT, null=True, blank=True,
        related_name="contact_message_drafts", verbose_name="連絡帳ID",
    )
    reply_to_message = models.ForeignKey(
        ContactMessage, on_delete=models.PROTECT, null=True, blank=True,
        related_name="reply_drafts", verbose_name="返信元メッセージID",
    )
    content = models.TextField(null=True, blank=True, verbose_name="内容")
    created_at = models.DateTimeField(default=timezone.now, verbose_name="作成日時")
    last_updated_at = models.DateTimeField(default=timezone.now, verbose_name="最終更新日時")

    class Meta:
        verbose_name = "連絡メッセージ下書き"
        verbose_name_plural = "連絡メッセージ下書き"
        constraints = [
            models.CheckConstraint(
                condition=Q(notebook__isnull=True) | Q(reply_to_message__isnull=True),
                name="core_message_draft_source_exclusive",
            ),
            models.UniqueConstraint(
                fields=("author", "reply_to_message"),
                condition=Q(reply_to_message__isnull=False),
                name="core_message_draft_author_reply_uniq",
            ),
        ]


class ContactMessageDraftRecipient(models.Model):
    """No.34: recipient relation for a No.33 draft."""

    id = models.BigAutoField(primary_key=True, verbose_name="連絡メッセージ下書き宛先ID")
    draft = models.ForeignKey(
        ContactMessageDraft, on_delete=models.PROTECT, related_name="recipients",
        verbose_name="連絡メッセージ下書きID",
    )
    facility_user = models.ForeignKey(
        FacilityUser, on_delete=models.PROTECT, related_name="contact_message_draft_recipients",
        verbose_name="施設利用者ID",
    )

    class Meta:
        verbose_name = "連絡メッセージ下書き宛先"
        verbose_name_plural = "連絡メッセージ下書き宛先"
        constraints = [
            models.UniqueConstraint(
                fields=("draft", "facility_user"), name="core_message_draft_recipient_uniq"
            ),
        ]


class MealRecord(TimestampedModel):
    """No.19: facility-user intake record for one No.8 meal menu."""

    class Portion(models.TextChoices):
        FULL = "完食", "完食"
        NINE_TENTHS = "9割", "9割"
        EIGHT_TENTHS = "8割", "8割"
        SEVEN_TENTHS = "7割", "7割"
        SIX_TENTHS = "6割", "6割"
        FIVE_TENTHS = "5割", "5割"
        FOUR_TENTHS = "4割", "4割"
        THREE_TENTHS = "3割", "3割"
        TWO_TENTHS = "2割", "2割"
        ONE_TENTH = "1割", "1割"
        NONE = "0割", "0割"
        NOT_SERVED = "提供なし", "提供なし"

    class PublishStatus(models.TextChoices):
        PUBLISHED = "公開", "公開"
        PRIVATE = "非公開", "非公開"

    class ConfirmationStatus(models.TextChoices):
        UNCONFIRMED = "未確認", "未確認"
        CONFIRMED = "確認済み", "確認済み"

    facility_user = models.ForeignKey(
        FacilityUser, on_delete=models.PROTECT, related_name="meal_records", verbose_name="施設利用者ID"
    )
    meal_menu = models.ForeignKey(
        MealMenu, on_delete=models.PROTECT, related_name="meal_records", verbose_name="食事メニューID"
    )
    recorder = models.ForeignKey(
        "SystemUser", on_delete=models.PROTECT, related_name="recorded_meals", verbose_name="記録職員ID"
    )
    main_portion = models.CharField(max_length=4, choices=Portion, verbose_name="主食摂取量")
    side_portion = models.CharField(max_length=4, choices=Portion, verbose_name="副食摂取量")
    special_note = models.TextField(blank=True, verbose_name="特記事項")
    note_publish_status = models.CharField(max_length=3, choices=PublishStatus, verbose_name="特記事項公開状態")
    confirmation_status = models.CharField(
        max_length=4, choices=ConfirmationStatus, default=ConfirmationStatus.UNCONFIRMED, verbose_name="確認状態"
    )
    confirmer = models.ForeignKey(
        "SystemUser", on_delete=models.PROTECT, null=True, blank=True,
        related_name="confirmed_meal_records", verbose_name="確認職員ID"
    )
    confirmed_at = models.DateTimeField(null=True, blank=True, verbose_name="確認日時")
    confirmation_comment = models.TextField(blank=True, verbose_name="確認コメント")
    comment_publish_status = models.CharField(
        max_length=3, choices=PublishStatus, default=PublishStatus.PRIVATE, verbose_name="確認コメント公開状態"
    )
    recorded_at = models.DateTimeField(default=timezone.now, verbose_name="記録日時")

    class Meta:
        verbose_name = "食事記録"
        verbose_name_plural = "食事記録"
        constraints = [
            models.UniqueConstraint(fields=("facility_user", "meal_menu"), name="core_mealrecord_user_menu_uniq"),
            models.CheckConstraint(
                condition=Q(main_portion__in=("完食", "9割", "8割", "7割", "6割", "5割", "4割", "3割", "2割", "1割", "0割", "提供なし")),
                name="core_mealrecord_main_portion_values",
            ),
            models.CheckConstraint(
                condition=Q(side_portion__in=("完食", "9割", "8割", "7割", "6割", "5割", "4割", "3割", "2割", "1割", "0割", "提供なし")),
                name="core_mealrecord_side_portion_values",
            ),
            models.CheckConstraint(
                condition=Q(note_publish_status__in=("公開", "非公開")), name="core_mealrecord_note_publish_values"
            ),
            models.CheckConstraint(
                condition=Q(comment_publish_status__in=("公開", "非公開")), name="core_mealrecord_comment_publish_values"
            ),
            models.CheckConstraint(
                condition=Q(confirmation_status="未確認", confirmer__isnull=True, confirmed_at__isnull=True)
                | Q(confirmation_status="確認済み", confirmer__isnull=False, confirmed_at__isnull=False),
                name="core_mealrecord_confirmation_fields",
            ),
        ]

    @property
    def requires_review(self):
        return bool(self.special_note.strip()) and self.confirmation_status == self.ConfirmationStatus.UNCONFIRMED


class OtherRecord(models.Model):
    """No.23: one independently recorded staff insight."""

    class RecordCategory(models.TextChoices):
        HEALTH = "健康", "健康"
        MEAL = "食事", "食事"
        OTHER = "その他", "その他"

    class PublishStatus(models.TextChoices):
        PUBLISHED = "公開", "公開"
        PRIVATE = "非公開", "非公開"

    class ConfirmationStatus(models.TextChoices):
        UNCONFIRMED = "未確認", "未確認"
        CONFIRMED = "確認済み", "確認済み"

    record_category = models.CharField(max_length=3, choices=RecordCategory, verbose_name="記録分類")
    meal_menu = models.ForeignKey(
        MealMenu, on_delete=models.PROTECT, null=True, blank=True,
        related_name="insight_records", verbose_name="食事メニューID"
    )
    facility_user = models.ForeignKey(
        FacilityUser, on_delete=models.PROTECT, related_name="insight_records", verbose_name="施設利用者ID"
    )
    recorder = models.ForeignKey(
        "SystemUser", on_delete=models.PROTECT, related_name="recorded_insights", verbose_name="記録職員ID"
    )
    content = models.TextField(verbose_name="記録内容")
    publish_status = models.CharField(max_length=3, choices=PublishStatus, verbose_name="公開状態")
    confirmation_status = models.CharField(
        max_length=4, choices=ConfirmationStatus, default=ConfirmationStatus.UNCONFIRMED, verbose_name="確認状態"
    )
    confirmer = models.ForeignKey(
        "SystemUser", on_delete=models.PROTECT, null=True, blank=True,
        related_name="confirmed_insight_records", verbose_name="確認職員ID"
    )
    confirmed_at = models.DateTimeField(null=True, blank=True, verbose_name="確認日時")
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="作成日時")

    class Meta:
        verbose_name = "その他記録"
        verbose_name_plural = "その他記録"
        constraints = [
            models.CheckConstraint(
                condition=Q(record_category__in=("健康", "食事", "その他")),
                name="core_otherrecord_category_values",
            ),
            models.CheckConstraint(
                condition=Q(record_category="食事", meal_menu__isnull=False)
                | Q(record_category__in=("健康", "その他"), meal_menu__isnull=True),
                name="core_otherrecord_meal_menu_matches_category",
            ),
            models.CheckConstraint(
                condition=Q(publish_status__in=("公開", "非公開")), name="core_otherrecord_publish_values"
            ),
            models.CheckConstraint(
                condition=Q(confirmation_status="未確認", confirmer__isnull=True, confirmed_at__isnull=True)
                | Q(confirmation_status="確認済み", confirmer__isnull=False, confirmed_at__isnull=False),
                name="core_otherrecord_confirmation_fields",
            ),
            models.CheckConstraint(
                condition=~Exact(Trim("content"), Value("")), name="core_otherrecord_content_nonblank"
            ),
        ]

    @property
    def requires_review(self):
        return self.confirmation_status == self.ConfirmationStatus.UNCONFIRMED
