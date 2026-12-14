"""Forms for the staff credential setup flow."""

import json
from decimal import Decimal

from django import forms
from django.core.validators import FileExtensionValidator
from django.core.validators import RegexValidator
from django.utils import timezone

from core.models import ActivityMaster, ActivityObservationRecord, ActivityPlan, ActivityRecord, BathRecord, FacilityCalendar, FacilityOperationVersion, FacilityUser, FunctionPermission, MealMenu, MealMenuSource, MealRecord, OtherRecord, PermissionRole, Photo, SystemUser, VisitPlanChange, WeeklyPlanVersion
from core.services.staff_account_management import FUNCTION_CODES, OPERATION_FIELDS
from core.services.operation_history_presentation import ENTITY_DISPLAY_CHOICES


class StaffLoginForm(forms.Form):
    login_identifier = forms.CharField(
        label="ログインID",
        max_length=15,
        strip=True,
        widget=forms.TextInput(attrs={"autocomplete": "username"}),
    )
    password = forms.CharField(
        label="パスワード",
        strip=False,
        widget=forms.PasswordInput(attrs={"autocomplete": "current-password"}),
    )


class FamilyLoginForm(StaffLoginForm):
    """Login form isolated to family/person entry points."""

    login_identifier = forms.CharField(
        label="ログイン識別子",
        max_length=15,
        strip=True,
        widget=forms.TextInput(attrs={"autocomplete": "username"}),
    )


class FamilyMessageDraftForm(forms.Form):
    """An explicitly submitted family/person message draft; never autosaved."""

    content = forms.CharField(
        label="メッセージ本文", required=False, strip=False,
        widget=forms.Textarea(attrs={"rows": 8, "autocomplete": "off"}),
    )


class StaffMessageSearchForm(forms.Form):
    tab = forms.ChoiceField(choices=(
        ("inbox", "受信トレイ"), ("sent", "送信済み"), ("drafts", "下書き"),
    ), required=False)
    status = forms.CharField(required=False, strip=True)
    facility_user_name = forms.CharField(required=False, strip=True, label="利用者名")
    start_date = forms.DateField(required=False, input_formats=("%Y-%m-%d",))
    end_date = forms.DateField(required=False, input_formats=("%Y-%m-%d",))
    ordering = forms.ChoiceField(choices=(("newest", "新しい順"), ("oldest", "古い順")), required=False)

    def clean(self):
        cleaned = super().clean()
        start, end = cleaned.get("start_date"), cleaned.get("end_date")
        if start and end and start > end:
            self.add_error("end_date", "終了日は開始日以降にしてください。")
        return cleaned


class OperationHistorySearchForm(forms.Form):
    """Read-only No.29 search filters; actor selection resolves to a user ID."""

    start_date = forms.DateField(required=False, input_formats=("%Y-%m-%d",), label="操作日時（開始）")
    end_date = forms.DateField(required=False, input_formats=("%Y-%m-%d",), label="操作日時（終了）")
    operation_types = forms.MultipleChoiceField(
        required=False, label="操作種別",
        widget=forms.CheckboxSelectMultiple(attrs={"class": "oh-operation-check-list"}),
        choices=tuple((value, value) for value in (
            "登録", "変更", "削除", "状態変更", "関連追加", "関連削除", "確認",
        )),
    )
    target_entity = forms.ChoiceField(
        required=False, label="対象Entity", choices=(("", "全て"), *ENTITY_DISPLAY_CHOICES),
    )
    actor_name = forms.CharField(required=False, strip=True, max_length=100, label="操作者氏名検索")
    actor_id = forms.ChoiceField(required=False, label="操作者（システム利用者ID）", choices=(("", "全て"),))
    actor_type = forms.ChoiceField(
        required=False, label="実行主体区分",
        choices=(("", "全て"), ("person", "システム利用者"), ("system", "システム")),
    )
    target_record_id = forms.CharField(required=False, strip=True, max_length=100, label="対象レコードID")

    def __init__(self, *args, actor_choices=(), **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["actor_id"].choices = (("", "全て"), *tuple(actor_choices))

    def clean(self):
        cleaned = super().clean()
        start, end = cleaned.get("start_date"), cleaned.get("end_date")
        if start and end and start > end:
            self.add_error("end_date", "終了日は開始日以降にしてください。")
        if cleaned.get("target_record_id") and not cleaned.get("target_entity"):
            self.add_error("target_entity", "対象レコードIDを指定する場合は対象Entityを選択してください。")
        if cleaned.get("actor_id") and not cleaned.get("actor_name"):
            self.add_error("actor_name", "操作者IDを選ぶ前に氏名を検索してください。")
        elif cleaned.get("actor_name") and not cleaned.get("actor_id"):
            self.add_error("actor_id", "氏名候補から操作者IDを選択してください。")
        return cleaned


class SystemLogSearchForm(forms.Form):
    """Read-only No.30 search filters."""

    start_date = forms.DateField(required=False, input_formats=("%Y-%m-%d",), label="発生日時（開始）")
    end_date = forms.DateField(required=False, input_formats=("%Y-%m-%d",), label="発生日時（終了）")
    log_levels = forms.MultipleChoiceField(
        required=False, label="ログレベル",
        choices=(("INFO", "INFO"), ("WARN", "WARN"), ("ERROR", "ERROR")),
        widget=forms.CheckboxSelectMultiple,
    )
    source = forms.CharField(required=False, strip=True, max_length=200, label="発生箇所・処理")
    system_log_id = forms.IntegerField(required=False, min_value=1, label="システムログID")

    def clean(self):
        cleaned = super().clean()
        start, end = cleaned.get("start_date"), cleaned.get("end_date")
        if start and end and start > end:
            self.add_error("end_date", "終了日は開始日以降にしてください。")
        return cleaned


class StaffMessageRecipientForm(forms.Form):
    facility_user_id = forms.IntegerField(required=False, min_value=1)
    facility_user_ids = forms.MultipleChoiceField(required=False, choices=())
    search = forms.CharField(required=False, strip=True)
    visit_date = forms.DateField(required=False, input_formats=("%Y-%m-%d",))

    def __init__(self, *args, recipient_choices=(), **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["facility_user_ids"].choices = recipient_choices


class StaffMessageDraftForm(forms.Form):
    content = forms.CharField(label="メッセージ本文", required=False, strip=False,
                              widget=forms.Textarea(attrs={"rows": 8, "autocomplete": "off"}))
    facility_user_id = forms.IntegerField(required=False, min_value=1)
    draft_id = forms.IntegerField(required=False, min_value=1)
    reply_to_message_id = forms.IntegerField(required=False, min_value=1)
    expected_last_updated_at = forms.CharField(required=False, strip=True)
    expected_response_status = forms.CharField(required=False, strip=True)
    response_status = forms.ChoiceField(
        required=False,
        choices=(("", "選択してください"), ("対応中", "対応中"), ("対応済み", "対応済み")),
    )


class TemporaryPasswordChangeForm(forms.Form):
    login_identifier = forms.CharField(
        label="ログインID",
        max_length=15,
        strip=True,
        widget=forms.TextInput(attrs={"autocomplete": "username"}),
    )
    temporary_password = forms.CharField(
        label="一時パスワード",
        strip=False,
        widget=forms.PasswordInput(attrs={"autocomplete": "current-password"}),
    )
    new_password = forms.CharField(
        label="新しいパスワード",
        strip=False,
        widget=forms.PasswordInput(attrs={"autocomplete": "new-password"}),
    )
    confirm_password = forms.CharField(
        label="新しいパスワード（確認）",
        strip=False,
        widget=forms.PasswordInput(attrs={"autocomplete": "new-password"}),
    )

    def clean(self):
        cleaned_data = super().clean()
        new_password = cleaned_data.get("new_password")
        confirm_password = cleaned_data.get("confirm_password")
        if new_password is not None and confirm_password is not None and new_password != confirm_password:
            self.add_error("confirm_password", "新しいパスワードと確認入力が一致しません。")
        return cleaned_data


class FamilyTemporaryPasswordChangeForm(TemporaryPasswordChangeForm):
    """Four-field first/reissued credential change for family/person users."""


class NotebookBodyForm(forms.Form):
    body = forms.CharField(label="連絡帳本文", strip=False, widget=forms.Textarea(attrs={"rows": 8}))

    def clean_body(self):
        body = self.cleaned_data["body"]
        if not body.strip():
            raise forms.ValidationError("連絡帳本文を入力してください。")
        return body


class PublishedNotebookCorrectionForm(forms.Form):
    reason = forms.CharField(label="訂正理由", max_length=1000, strip=True,
                             widget=forms.Textarea(attrs={"rows": 3}))
    body = forms.CharField(label="本文の訂正", required=False, max_length=5000,
                           widget=forms.Textarea(attrs={"rows": 6}))
    confirmed_temperature = forms.DecimalField(label="体温", required=False, max_digits=5,
                                               decimal_places=1)
    confirmed_systolic_blood_pressure = forms.IntegerField(label="収縮期血圧", required=False,
                                                            min_value=0)
    confirmed_diastolic_blood_pressure = forms.IntegerField(label="拡張期血圧", required=False,
                                                             min_value=0)
    confirmed_pulse = forms.IntegerField(label="脈拍", required=False, min_value=0)
    confirmed_oxygen_saturation = forms.IntegerField(label="SpO₂", required=False,
                                                      min_value=0, max_value=100)
    display_path = forms.ChoiceField(label="その他の掲載情報", required=False, choices=())
    display_value = forms.CharField(label="掲載情報の訂正内容", required=False, max_length=2000)
    confirm_correction = forms.BooleanField(label="訂正前後を確認し、訂正を確定する", required=False)

    def __init__(self, *args, targets=(), **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["display_path"].choices = (("", "選択してください"), *targets)


class NotebookAutomationScheduleForm(forms.Form):
    generate_time = forms.TimeField(
        label="AI下書き生成時刻", input_formats=("%H:%M",),
        widget=forms.TimeInput(format="%H:%M", attrs={"type": "time", "required": True}),
    )
    publish_time = forms.TimeField(
        label="自動公開時刻", input_formats=("%H:%M",),
        widget=forms.TimeInput(format="%H:%M", attrs={"type": "time", "required": True}),
    )

    def clean(self):
        cleaned = super().clean()
        generate, publish = cleaned.get("generate_time"), cleaned.get("publish_time")
        if generate and publish and generate >= publish:
            self.add_error("publish_time", "自動公開時刻はAI下書き生成時刻より後にしてください。")
        return cleaned


class NotebookAutomationConfirmForm(forms.Form):
    confirm_change = forms.BooleanField(label="変更内容と翌日適用を確認しました", required=True)


class NotebookPublicDefaultsForm(forms.Form):
    publication_choice = forms.RadioSelect(attrs={"class": "np-radio"})
    health_special_note = forms.ChoiceField(
        label="No.16 健康記録・特記事項", choices=(("非公開", "非公開"), ("公開", "公開")),
        widget=publication_choice,
    )
    health_confirmation_comment = forms.ChoiceField(
        label="No.16 健康記録・確認コメント", choices=(("非公開", "非公開"), ("公開", "公開")),
        widget=publication_choice,
    )
    bath_special_note = forms.ChoiceField(
        label="No.18 入浴記録・特記事項", choices=(("非公開", "非公開"), ("公開", "公開")),
        widget=publication_choice,
    )
    meal_special_note = forms.ChoiceField(
        label="No.19 食事記録・特記事項", choices=(("非公開", "非公開"), ("公開", "公開")),
        widget=publication_choice,
    )
    water_special_note = forms.ChoiceField(
        label="No.20 水分記録・特記事項", choices=(("非公開", "非公開"), ("公開", "公開")),
        widget=publication_choice,
    )
    activity_observation = forms.ChoiceField(
        label="No.22 活動観察記録・公開状態", choices=(("非公開", "非公開"), ("公開", "公開")),
        widget=publication_choice,
    )
    insight_other = forms.ChoiceField(
        label="No.23 その他記録（気づき）・公開状態", choices=(("非公開", "非公開"), ("公開", "公開")),
        widget=publication_choice,
    )

    def clean(self):
        cleaned = super().clean()
        if "bath_confirmation_comment" in self.data:
            raise forms.ValidationError("No.18確認コメントは非公開固定で、A-4から変更できません。")
        return cleaned


class NotebookPublicDefaultsConfirmForm(forms.Form):
    confirm_change = forms.BooleanField(label="変更内容を確認しました", required=True)
    confirm_ai_reference = forms.BooleanField(
        label="公開初期値がAI連絡帳の参照対象となる可能性を確認しました", required=False,
    )

    def __init__(self, *args, requires_ai_reference=False, **kwargs):
        self.requires_ai_reference = requires_ai_reference
        super().__init__(*args, **kwargs)

    def clean(self):
        cleaned = super().clean()
        if self.requires_ai_reference and not cleaned.get("confirm_ai_reference"):
            self.add_error("confirm_ai_reference", "公開への変更に伴うAI連絡帳の参照可能性を確認してください。")
        return cleaned


class StaffAccountListForm(forms.Form):
    search_submitted = forms.CharField(required=False, widget=forms.HiddenInput())
    full_name = forms.CharField(required=False, label="氏名", strip=True)
    name_kana = forms.CharField(required=False, label="氏名カナ", strip=True)
    position = forms.CharField(required=False, label="役職・立場", strip=True)
    permission_role = forms.ModelMultipleChoiceField(
        queryset=PermissionRole.objects.none(), required=False, label="権限ロール"
    )
    status = forms.MultipleChoiceField(
        choices=PermissionRole.Status.choices, required=False, label="状態",
        widget=forms.CheckboxSelectMultiple,
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["permission_role"].queryset = PermissionRole.objects.filter(
            target_account_group=PermissionRole.AccountGroup.STAFF
        ).order_by("role_name")

    def clean_search_submitted(self):
        value = self.cleaned_data.get("search_submitted", "")
        if value not in {"", "1"}:
            raise forms.ValidationError("検索条件を確認できません。")
        return value


class StaffPermissionRoleChoiceField(forms.ModelChoiceField):
    def label_from_instance(self, obj):
        return obj.role_name


class StaffAccountForm(forms.Form):
    full_name = forms.CharField(label="氏名", strip=True)
    name_kana = forms.CharField(label="氏名カナ", required=False, strip=True)
    position = forms.CharField(label="役職・立場", required=False, strip=True)
    email = forms.EmailField(label="メールアドレス", required=False)
    phone = forms.CharField(
        validators=[RegexValidator(r"^[0-9-]{0,13}$")], max_length=13, label="電話番号", required=False,
        error_messages={"invalid": "半角数字と半角ハイフンを13文字以内で入力してください。"},
    )
    permission_role = StaffPermissionRoleChoiceField(
        queryset=PermissionRole.objects.none(), label="権限ロール", empty_label="選択してください"
    )
    duplicate_resolution = forms.ChoiceField(
        choices=(("", "候補未確認"), ("same_person", "同一人物"), ("different_person", "別人"), ("undetermined", "判定できない")),
        required=False, label="重複候補の確認",
    )
    confirm_registration = forms.BooleanField(label="登録内容を確認しました", required=True)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["permission_role"].queryset = PermissionRole.objects.filter(
            target_account_group=PermissionRole.AccountGroup.STAFF,
            status=PermissionRole.Status.ENABLED,
        ).order_by("role_name")


class StaffBasicEditForm(forms.Form):
    expected_updated_at = forms.CharField(widget=forms.HiddenInput(), required=True)
    confirm_change = forms.BooleanField(label="変更前後を確認しました", required=True)
    full_name = forms.CharField(label="氏名", strip=True)
    name_kana = forms.CharField(label="氏名カナ", required=False, strip=True)
    position = forms.CharField(label="役職・立場", required=False, strip=True)
    email = forms.EmailField(label="メールアドレス", required=False)
    phone = forms.CharField(
        validators=[RegexValidator(r"^[0-9-]{0,13}$")], max_length=13, label="電話番号", required=False,
        error_messages={"invalid": "半角数字と半角ハイフンを13文字以内で入力してください。"},
    )


class StaffRoleAssignmentForm(forms.Form):
    expected_updated_at = forms.CharField(widget=forms.HiddenInput(), required=True)
    permission_role = StaffPermissionRoleChoiceField(
        queryset=PermissionRole.objects.none(), label="変更後の権限ロール", empty_label="選択してください"
    )
    reason = forms.CharField(label="理由（任意）", required=False, strip=True, max_length=300)
    confirm_change = forms.BooleanField(label="対象職員・変更先ロール・権限差分を確認しました", required=True)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["permission_role"].queryset = PermissionRole.objects.filter(
            target_account_group=PermissionRole.AccountGroup.STAFF,
            status=PermissionRole.Status.ENABLED,
        ).order_by("role_name")


class FamilyAccountListForm(forms.Form):
    STATUS_CHOICES = tuple((v, v) for v in ("利用開始前", "利用中", "休止", "利用終了"))
    facility_name = forms.CharField(label="施設利用者氏名", required=False, max_length=200)
    facility_kana = forms.CharField(label="施設利用者氏名カナ", required=False, max_length=200)
    account_name = forms.CharField(label="アカウント使用者氏名", required=False, max_length=200)
    statuses = forms.MultipleChoiceField(label="利用状態", choices=STATUS_CHOICES, required=False, widget=forms.CheckboxSelectMultiple)
    registration = forms.ChoiceField(label="登録状況", choices=(("all", "すべて"), ("registered", "登録済み"), ("unregistered", "未登録")), required=False)
    account_types = forms.MultipleChoiceField(label="アカウント種別", choices=(("家族", "家族"), ("本人", "本人")), required=False, widget=forms.CheckboxSelectMultiple)
    account_states = forms.MultipleChoiceField(label="アカウント状態", choices=(("有効", "有効"), ("無効", "無効")), required=False, widget=forms.CheckboxSelectMultiple)
    deadline_only = forms.BooleanField(label="期限により停止のみ", required=False)
    kana_order = forms.ChoiceField(label="氏名カナ順", choices=(("asc", "昇順"), ("desc", "降順")), required=False)


class FamilyAccountRegistrationForm(forms.Form):
    account_type = forms.ChoiceField(
        label="種別",
        choices=((SystemUser.AccountType.FAMILY, "家族"), (SystemUser.AccountType.PERSON, "本人")),
    )
    full_name = forms.CharField(label="氏名", strip=True)
    name_kana = forms.CharField(label="氏名カナ", required=False, strip=True)
    user_relationship = forms.CharField(label="使用者続柄（家族の場合・任意）", required=False, strip=True)
    email = forms.EmailField(label="No.1メールアドレス（任意・発行先には使用しません）", required=False)
    phone = forms.CharField(
        validators=[RegexValidator(r"^[0-9-]{0,13}$")], max_length=13, label="電話番号", required=False,
        error_messages={"invalid": "半角数字と半角ハイフンを13文字以内で入力してください。"},
    )
    confirm_registration = forms.BooleanField(label="登録内容と固定ロールを確認しました", required=True)

    def clean(self):
        cleaned = super().clean()
        if cleaned.get("account_type") == SystemUser.AccountType.PERSON:
            cleaned["user_relationship"] = "本人"
        return cleaned


class FamilyAccountStatusForm(forms.Form):
    action = forms.ChoiceField(choices=(("stop", "利用終了に伴う手動停止"), ("reactivate", "手動再有効化")), label="操作")
    reason = forms.CharField(label="再有効化の理由", required=False, max_length=300, strip=True)
    confirm_change = forms.BooleanField(label="対象者・利用終了状態・変更内容を確認しました", required=True)

    def clean(self):
        cleaned = super().clean()
        if cleaned.get("action") == "reactivate" and not cleaned.get("reason"):
            self.add_error("reason", "再有効化の理由を入力してください。")
        return cleaned


class ReasonForm(forms.Form):
    expected_updated_at = forms.CharField(widget=forms.HiddenInput(), required=True)
    reason = forms.CharField(label="理由", max_length=300, strip=True, required=False)
    confirm_change = forms.BooleanField(label="対象と変更内容を確認しました", required=True)


class VisitPlanChangeForm(forms.Form):
    facility_user_id = forms.ModelChoiceField(queryset=FacilityUser.objects.none(), label="利用者")
    target_date = forms.DateField(widget=forms.HiddenInput())
    change_category = forms.ChoiceField(label="変更内容", choices=VisitPlanChange.ChangeCategory.choices)
    bathing_preference = forms.ChoiceField(
        label="入浴希望", choices=VisitPlanChange.BathingPreference.choices,
        required=False, widget=forms.RadioSelect,
    )
    applicant_type = forms.ChoiceField(
        label="申請者区分",
        choices=tuple((value, label) for value, label in VisitPlanChange.ApplicantType.choices
                      if value != VisitPlanChange.ApplicantType.FACILITY_CORRECTION),
    )
    applicant_name = forms.CharField(label="申請者名", max_length=200, strip=True)
    reason = forms.CharField(
        label="理由", max_length=1000, strip=True,
        widget=forms.Textarea(attrs={"rows": 3, "class": "visit-autogrow"}),
    )
    supplement = forms.CharField(
        label="補足", max_length=2000, strip=True, required=False,
        widget=forms.Textarea(attrs={"rows": 3, "class": "visit-autogrow"}),
    )

    def __init__(self, *args, **kwargs):
        target_date = kwargs.pop("target_date", None)
        super().__init__(*args, **kwargs)
        if target_date is not None:
            if target_date == timezone.localdate():
                allowed = (VisitPlanChange.ChangeCategory.ADDITIONAL_USE,
                           VisitPlanChange.ChangeCategory.SAME_DAY_ABSENCE,
                           VisitPlanChange.ChangeCategory.CONTENT_CHANGE)
            elif target_date > timezone.localdate():
                allowed = (VisitPlanChange.ChangeCategory.ADDITIONAL_USE,
                           VisitPlanChange.ChangeCategory.SCHEDULED_ABSENCE,
                           VisitPlanChange.ChangeCategory.CONTENT_CHANGE)
            else:
                allowed = ()
            self.fields["change_category"].choices = tuple(
                choice for choice in VisitPlanChange.ChangeCategory.choices if choice[0] in allowed
            )

    def clean(self):
        cleaned = super().clean()
        category = cleaned.get("change_category")
        bathing = cleaned.get("bathing_preference")
        if category in (VisitPlanChange.ChangeCategory.ADDITIONAL_USE,
                        VisitPlanChange.ChangeCategory.CONTENT_CHANGE) and not bathing:
            self.add_error("bathing_preference", "入浴希望を選択してください。")
        if category in (VisitPlanChange.ChangeCategory.SCHEDULED_ABSENCE,
                        VisitPlanChange.ChangeCategory.SAME_DAY_ABSENCE) and bathing:
            self.add_error("bathing_preference", "欠席では入浴希望を入力できません。")
        return cleaned


class FacilityCalendarForm(forms.Form):
    action = forms.CharField(widget=forms.HiddenInput())
    target_date = forms.DateField(label="対象日", widget=forms.DateInput(attrs={"type": "date"}))
    source_date = forms.DateField(widget=forms.HiddenInput(), required=False)
    day_type = forms.ChoiceField(label="日区分", choices=FacilityCalendar.DayType.choices)
    name_reason = forms.CharField(label="名称・理由", required=False, widget=forms.Textarea(attrs={"rows": 2}))
    remarks = forms.CharField(label="備考", required=False, widget=forms.Textarea(attrs={"rows": 2}))
    nonce = forms.CharField(widget=forms.HiddenInput())
    expected = forms.CharField(widget=forms.HiddenInput(), required=False)
    reason = forms.CharField(label="操作理由", required=False, widget=forms.Textarea(attrs={"rows": 2}))
    confirm_change = forms.BooleanField(label="対象と変更内容を確認しました", required=False)
    before_open = forms.BooleanField(label="本日の営業開始前であることを確認しました", required=False)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if not self.is_bound:
            import uuid
            self.initial.setdefault("nonce", uuid.uuid4().hex)


class StaffRoleListForm(forms.Form):
    GROUP_STAFF = "__staff__"
    GROUP_ALL = "__all__"
    STATUS_ALL = "__all__"
    name = forms.CharField(required=False, label="名称", strip=True)
    group = forms.ChoiceField(
        choices=(
            (GROUP_STAFF, "職員系"),
            (GROUP_ALL, "すべて"),
            (PermissionRole.AccountGroup.FAMILY_AND_PERSON, "家族・本人系"),
        ), required=True, initial=GROUP_STAFF, label="対象グループ"
    )
    status = forms.ChoiceField(
        choices=((STATUS_ALL, "すべて"), *PermissionRole.Status.choices),
        required=True,
        initial=STATUS_ALL,
        label="状態",
    )


class StaffRoleForm(forms.Form):
    expected_updated_at = forms.CharField(widget=forms.HiddenInput(), required=False)
    role_name = forms.CharField(label="ロール名", strip=True)
    description = forms.CharField(label="説明", required=False, strip=True, widget=forms.Textarea)
    confirm_change = forms.BooleanField(label="変更内容を確認しました", required=False)


class RolePermissionForm(forms.Form):
    permission_version = forms.CharField(widget=forms.HiddenInput(), required=True)
    confirm_change = forms.BooleanField(label="変更前後・影響人数・管理権限者の維持を確認しました", required=True)
    reason = forms.CharField(label="変更理由", max_length=300, strip=True)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        choices = FunctionPermission.PermissionValue.choices
        for code in FUNCTION_CODES:
            for field in OPERATION_FIELDS:
                name = f"{code}__{field}"
                self.fields[name] = forms.ChoiceField(label=name, choices=choices, required=True)


class CredentialManagementForm(forms.Form):
    ACTIONS = (
        ("issue", "初回発行"),
        ("reissue", "再発行"),
        ("revoke", "緊急失効"),
    )
    credential_action = forms.ChoiceField(choices=ACTIONS, label="操作")
    verification_method = forms.CharField(max_length=300, label="本人確認方法")
    verification_result = forms.ChoiceField(choices=(("一致", "一致"), ("不一致", "不一致")), label="本人確認結果")
    recipient_category = forms.CharField(max_length=300, label="受取人区分")
    recipient_authority_result = forms.ChoiceField(choices=(("確認済み", "確認済み"), ("未確認", "未確認")), label="受取権限確認")
    identity_confirmation_reference = forms.CharField(max_length=300, label="本人確認記録参照")
    maintenance_record_reference = forms.CharField(max_length=300, label="保守作業記録参照")
    facility_approval_reference = forms.CharField(max_length=300, label="施設承認記録参照")
    operator_reference = forms.CharField(max_length=300, label="実施担当者参照")
    reason = forms.CharField(max_length=300, label="操作理由")
    confirm_change = forms.BooleanField(label="対象者・本人確認・受取権限・操作内容を確認しました", required=True)

    def to_evidence(self):
        from core.services.credential_issuance import VerificationEvidence

        return VerificationEvidence(**{
            field: self.cleaned_data[field]
            for field in (
                "verification_method", "verification_result", "recipient_category",
                "recipient_authority_result", "identity_confirmation_reference",
                "maintenance_record_reference", "facility_approval_reference",
                "operator_reference", "reason",
            )
        })


class StaffCredentialManagementForm(CredentialManagementForm):
    """A47 form with explicit, initially blank operation and verification choices."""

    credential_action = forms.ChoiceField(
        choices=(("", "選択してください"), *CredentialManagementForm.ACTIONS),
        label="操作",
        required=True,
    )
    verification_result = forms.ChoiceField(
        choices=(("", "選択してください"), ("一致", "一致"), ("不一致", "不一致"), ("確認不能", "確認不能")),
        label="本人確認結果",
        required=False,
    )
    recipient_authority_result = forms.ChoiceField(
        choices=(("", "選択してください"), ("確認済み", "確認済み"), ("未確認", "未確認")),
        label="受取権限確認",
        required=False,
    )

    def __init__(self, *args, action_choices=None, **kwargs):
        super().__init__(*args, **kwargs)
        if action_choices is not None:
            self.fields["credential_action"].choices = action_choices
        for name in (
            "verification_method", "recipient_category", "identity_confirmation_reference",
            "maintenance_record_reference", "facility_approval_reference", "operator_reference",
        ):
            self.fields[name].required = False
        action = self.data.get("credential_action") if self.is_bound else self.initial.get("credential_action")
        if action == "revoke":
            self.fields["confirm_change"].label = "対象職員・失効理由・認証情報の利用不能化を確認しました"

    def clean(self):
        cleaned = super().clean()
        action = cleaned.get("credential_action")
        if action in {"issue", "reissue"}:
            required = (
                "verification_method", "recipient_category", "identity_confirmation_reference",
                "maintenance_record_reference", "facility_approval_reference", "operator_reference",
            )
            for name in required:
                if not cleaned.get(name):
                    self.add_error(name, "発行・交付では必須です。")
            if cleaned.get("verification_result") != "一致":
                self.add_error("verification_result", "発行・交付では本人確認結果「一致」が必要です。")
            if cleaned.get("recipient_authority_result") != "確認済み":
                self.add_error("recipient_authority_result", "発行・交付では受取権限「確認済み」が必要です。")
        return cleaned


class FamilyCredentialManagementForm(CredentialManagementForm):
    recipient_category = forms.ChoiceField(
        label="受取人区分",
        choices=(
            ("", "選択してください"),
            (SystemUser.AccountType.FAMILY, "家族"),
            (SystemUser.AccountType.PERSON, "本人"),
        ),
    )
    verification_result = forms.ChoiceField(
        choices=(("", "選択してください"), ("一致", "一致"), ("不一致", "不一致")),
        label="本人確認結果",
    )
    recipient_authority_result = forms.ChoiceField(
        choices=(("", "選択してください"), ("確認済み", "確認済み"), ("未確認", "未確認")),
        label="受取権限確認",
    )
    verification_method = forms.CharField(
        max_length=300,
        label="No.4の窓口情報等、独立情報との照合方法",
        help_text="申告内容だけで確認せず、登録済みの独立情報と照合してください。不一致・確認不能時は発行しないでください。",
    )


class InPersonDeliveryConfirmationForm(forms.Form):
    issuance_id = forms.UUIDField(widget=forms.HiddenInput(), required=True)
    confirm_delivery = forms.BooleanField(
        label="対象者への実際の対面交付を完了しました",
        required=True,
    )


class FacilityOperationInitialForm(forms.Form):
    effective_date = forms.DateField(label="適用開始日", widget=forms.DateInput(attrs={"type": "date"}))
    sunday = forms.ChoiceField(label="日曜日", choices=(("", "選択してください"), *FacilityOperationVersion.DayValue.choices))
    monday = forms.ChoiceField(label="月曜日", choices=(("", "選択してください"), *FacilityOperationVersion.DayValue.choices))
    tuesday = forms.ChoiceField(label="火曜日", choices=(("", "選択してください"), *FacilityOperationVersion.DayValue.choices))
    wednesday = forms.ChoiceField(label="水曜日", choices=(("", "選択してください"), *FacilityOperationVersion.DayValue.choices))
    thursday = forms.ChoiceField(label="木曜日", choices=(("", "選択してください"), *FacilityOperationVersion.DayValue.choices))
    friday = forms.ChoiceField(label="金曜日", choices=(("", "選択してください"), *FacilityOperationVersion.DayValue.choices))
    saturday = forms.ChoiceField(label="土曜日", choices=(("", "選択してください"), *FacilityOperationVersion.DayValue.choices))
    holiday_policy = forms.ChoiceField(label="祝日営業区分", choices=(("", "選択してください"), *FacilityOperationVersion.HolidayPolicy.choices))
    confirm = forms.BooleanField(label="初回設定内容を確認しました")


class FacilityOperationChangeForm(forms.Form):
    WEEKDAY_FIELDS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
    ACTIONS = (
        ("create", "通常変更（翌日以降の新規版）"),
        ("edit_future", "将来版の設定値編集"),
        ("retract_future", "将来版の取下げ"),
        ("change_future_date", "将来版の適用開始日変更"),
        ("correct_today", "当日誤登録訂正"),
    )
    action = forms.ChoiceField(label="操作", choices=ACTIONS)
    version_id = forms.IntegerField(label="将来版ID", required=False, min_value=1)
    effective_date = forms.DateField(label="適用開始日", required=False,
                                     widget=forms.DateInput(attrs={"type": "date"}))
    sunday = forms.ChoiceField(label="日曜日", required=False, choices=(("", "選択してください"), *FacilityOperationVersion.DayValue.choices))
    monday = forms.ChoiceField(label="月曜日", required=False, choices=(("", "選択してください"), *FacilityOperationVersion.DayValue.choices))
    tuesday = forms.ChoiceField(label="火曜日", required=False, choices=(("", "選択してください"), *FacilityOperationVersion.DayValue.choices))
    wednesday = forms.ChoiceField(label="水曜日", required=False, choices=(("", "選択してください"), *FacilityOperationVersion.DayValue.choices))
    thursday = forms.ChoiceField(label="木曜日", required=False, choices=(("", "選択してください"), *FacilityOperationVersion.DayValue.choices))
    friday = forms.ChoiceField(label="金曜日", required=False, choices=(("", "選択してください"), *FacilityOperationVersion.DayValue.choices))
    saturday = forms.ChoiceField(label="土曜日", required=False, choices=(("", "選択してください"), *FacilityOperationVersion.DayValue.choices))
    holiday_policy = forms.ChoiceField(label="祝日営業区分", required=False,
                                       choices=(("", "選択してください"), *FacilityOperationVersion.HolidayPolicy.choices))
    reason = forms.CharField(label="操作理由（当日訂正では必須）", required=False, max_length=300, strip=True)

    def clean(self):
        cleaned = super().clean()
        action = cleaned.get("action")
        if action in {"create", "correct_today", "edit_future"}:
            missing = [field for field in (*self.WEEKDAY_FIELDS, "holiday_policy") if not cleaned.get(field)]
            if missing:
                raise forms.ValidationError("基本営業曜日7項目と祝日営業区分をすべて入力してください。")
        if action in {"create", "change_future_date", "correct_today"} and not cleaned.get("effective_date"):
            self.add_error("effective_date", "適用開始日を入力してください。")
        if action in {"edit_future", "retract_future", "change_future_date"} and not cleaned.get("version_id"):
            self.add_error("version_id", "対象の将来版IDを指定してください。")
        if action == "correct_today" and not cleaned.get("reason"):
            self.add_error("reason", "当日訂正の理由を入力してください。")
        return cleaned


class WaterCupSettingForm(forms.Form):
    milliliters = forms.IntegerField(label="水分1杯の標準換算量（mL）", min_value=1, max_value=1000)


class A43ConfirmationCheckForm(forms.Form):
    """Server-validated acknowledgement for A43 setting confirmation only."""
    confirm_change = forms.BooleanField(label="変更内容を確認しました", required=False)


class WaterRecordEntryForm(forms.Form):
    ENTRY_NOTE_ONLY = "note_only"
    ENTRY_CUPS_AND_NOTE = "cups_and_note"
    entry_type = forms.ChoiceField(
        label="入力方法",
        choices=((ENTRY_NOTE_ONLY, "特記事項のみ"), (ENTRY_CUPS_AND_NOTE, "杯数＋特記事項")),
    )
    cup_count = forms.IntegerField(
        label="提供杯数", required=False, min_value=1,
        widget=forms.NumberInput(attrs={"min": "1", "step": "1", "inputmode": "numeric", "disabled": "disabled"}),
    )
    drink_type = forms.CharField(
        label="飲料種別", required=False, strip=True,
        widget=forms.TextInput(attrs={"placeholder": "例：麦茶"}),
    )
    special_note = forms.CharField(
        label="特記事項", required=True, strip=True,
        widget=forms.Textarea(attrs={"rows": 3, "placeholder": "水分提供時の様子など"}),
    )

    def clean(self):
        cleaned = super().clean()
        entry_type = cleaned.get("entry_type")
        cup_count = cleaned.get("cup_count")
        if entry_type == self.ENTRY_NOTE_ONLY and cup_count is not None:
            self.add_error("cup_count", "特記事項のみの場合、杯数は入力できません。")
        elif entry_type == self.ENTRY_CUPS_AND_NOTE and cup_count is None:
            self.add_error("cup_count", "杯数＋特記事項では杯数を入力してください。")
        return cleaned


class BathSlotSettingForm(forms.Form):
    overall_start = forms.TimeField(label="入浴全体開始時刻", input_formats=("%H:%M",), widget=forms.TimeInput(format="%H:%M", attrs={"type": "time"}))
    overall_end = forms.TimeField(label="入浴全体終了時刻", input_formats=("%H:%M",), widget=forms.TimeInput(format="%H:%M", attrs={"type": "time"}))
    break_enabled = forms.BooleanField(label="昼休憩を設定する", required=False)
    break_start = forms.TimeField(label="昼休憩開始時刻", required=False, input_formats=("%H:%M",), widget=forms.TimeInput(format="%H:%M", attrs={"type": "time"}))
    break_end = forms.TimeField(label="昼休憩終了時刻", required=False, input_formats=("%H:%M",), widget=forms.TimeInput(format="%H:%M", attrs={"type": "time"}))
    standard_minutes = forms.IntegerField(label="標準入浴時間（分）", min_value=1)


class BathPlanDateForm(forms.Form):
    target_date = forms.DateField(label="対象日", widget=forms.DateInput(attrs={"type": "date"}))


class BathPlanSaveForm(forms.Form):
    planned_rows = forms.CharField(widget=forms.HiddenInput())
    state_token = forms.CharField(widget=forms.HiddenInput())
    operation_sequence = forms.CharField(widget=forms.HiddenInput(), required=False, max_length=100000)
    confirm_deletions = forms.BooleanField(required=False)


class BathRecordForm(forms.Form):
    implementation_status = forms.ChoiceField(label="実施状態", choices=BathRecord.ImplementationStatus.choices)
    started_at = forms.TimeField(label="実施開始時刻", required=False, widget=forms.TimeInput(attrs={"type": "time"}))
    ended_at = forms.TimeField(label="実施終了時刻", required=False, widget=forms.TimeInput(attrs={"type": "time"}))
    not_performed_reason = forms.CharField(label="未実施理由", required=False, strip=True, widget=forms.Textarea(attrs={"rows": 2}))
    skin_status = forms.ChoiceField(label="皮膚状態", choices=(("", "未選択"), *BathRecord.SkinStatus.choices), required=False)
    special_note = forms.CharField(label="特記事項", required=False, strip=True, widget=forms.Textarea(attrs={"rows": 3}))
    confirmation_comment = forms.CharField(label="確認コメント（非公開）", required=False, strip=True, widget=forms.Textarea(attrs={"rows": 2}))

    def __init__(self, *args, **kwargs):
        instance = kwargs.pop("instance", None)
        self.instance = instance
        super().__init__(*args, **kwargs)
        if instance:
            for field, value in {
                "implementation_status": instance.implementation_status,
                "started_at": instance.started_at, "ended_at": instance.ended_at,
                "not_performed_reason": instance.not_performed_reason,
                "skin_status": instance.skin_status or "", "special_note": instance.special_note,
                "confirmation_comment": instance.confirmation_comment,
            }.items():
                self.fields[field].initial = value

    def clean(self):
        data = super().clean()
        performed = data.get("implementation_status") == BathRecord.ImplementationStatus.PERFORMED
        if performed:
            if data.get("started_at") is None:
                self.add_error("started_at", "実施の場合は開始時刻を入力してください。")
            if data.get("ended_at") is None:
                self.add_error("ended_at", "実施の場合は終了時刻を入力してください。")
            if data.get("not_performed_reason"):
                self.add_error("not_performed_reason", "実施の場合、未実施理由は入力できません。")
        else:
            if not data.get("not_performed_reason"):
                self.add_error("not_performed_reason", "未実施理由を入力してください。")
            if data.get("started_at") is not None or data.get("ended_at") is not None:
                self.add_error("started_at", "未実施の場合、実施時刻は入力できません。")
        can_redact_confirmed_note = bool(
            self.instance
            and self.instance.confirmation_status == BathRecord.ConfirmationStatus.CONFIRMED
            and self.instance.special_note
        )
        if (data.get("skin_status") == BathRecord.SkinStatus.ABNORMAL
                and not data.get("special_note") and not can_redact_confirmed_note):
            self.add_error("special_note", "皮膚状態が異常ありの場合は特記事項を入力してください。")
        return data


class BathRecordDeleteForm(forms.Form):
    reason = forms.CharField(label="誤記録の削除理由", strip=True, widget=forms.Textarea(attrs={"rows": 2}))
    confirm_delete = forms.BooleanField(label="対象記録と関連情報を確認しました", required=True)


class BathRecordPublishForm(forms.Form):
    special_note_publish_status = forms.ChoiceField(label="特記事項公開状態", choices=BathRecord.PublishStatus.choices)
    confirmation_comment_publish_status = forms.ChoiceField(label="確認コメント公開状態", choices=BathRecord.PublishStatus.choices)

    def clean_planned_rows(self):
        value = self.cleaned_data["planned_rows"]
        try:
            parsed = json.loads(value)
        except (TypeError, ValueError) as exc:
            raise forms.ValidationError("入浴予定の入力内容を確認してください。") from exc
        if not isinstance(parsed, list) or any(not isinstance(row, dict) for row in parsed):
            raise forms.ValidationError("入浴予定の入力内容を確認してください。")
        return value


class HealthThresholdForm(forms.Form):
    temperature_lower = forms.DecimalField(required=False, max_digits=5, decimal_places=1, label="体温下限（℃）")
    temperature_upper = forms.DecimalField(required=False, max_digits=5, decimal_places=1, label="体温上限（℃）")
    systolic_lower = forms.IntegerField(required=False, min_value=1, label="収縮期血圧下限（mmHg）")
    systolic_upper = forms.IntegerField(required=False, min_value=1, label="収縮期血圧上限（mmHg）")
    diastolic_lower = forms.IntegerField(required=False, min_value=1, label="拡張期血圧下限（mmHg）")
    diastolic_upper = forms.IntegerField(required=False, min_value=1, label="拡張期血圧上限（mmHg）")
    pulse_lower = forms.IntegerField(required=False, min_value=1, label="脈拍下限（回/分）")
    pulse_upper = forms.IntegerField(required=False, min_value=1, label="脈拍上限（回/分）")
    oxygen_saturation_lower = forms.IntegerField(required=False, min_value=0, max_value=100, label="SpO₂下限（%）")

    def clean(self):
        cleaned = super().clean()
        for lower, upper, label in (
            ("temperature_lower", "temperature_upper", "体温"),
            ("systolic_lower", "systolic_upper", "収縮期血圧"),
            ("diastolic_lower", "diastolic_upper", "拡張期血圧"),
            ("pulse_lower", "pulse_upper", "脈拍"),
        ):
            low, high = cleaned.get(lower), cleaned.get(upper)
            if low is not None and high is not None and low >= high:
                self.add_error(upper, f"{label}の下限は上限より小さい値にしてください。")
        return cleaned


class HealthMeasurementForm(forms.Form):
    measured_time = forms.TimeField(
        label="測定時間",
        required=False,
        input_formats=("%H:%M",),
        widget=forms.TimeInput(format="%H:%M", attrs={"type": "time"}),
    )
    # Accept the legacy POST field only so that old clients cannot bypass the
    # date check. New screens submit measured_time and combine it with target_date.
    measured_at = forms.DateTimeField(
        label="測定日時", required=False,
        widget=forms.DateTimeInput(format="%Y-%m-%dT%H:%M", attrs={"type": "datetime-local"}),
    )
    temperature = forms.DecimalField(required=False, max_digits=5, decimal_places=1, label="体温（℃）")
    systolic_blood_pressure = forms.IntegerField(required=False, min_value=0, label="収縮期血圧（mmHg）")
    diastolic_blood_pressure = forms.IntegerField(required=False, min_value=0, label="拡張期血圧（mmHg）")
    pulse = forms.IntegerField(required=False, min_value=0, label="脈拍（回/分）")
    oxygen_saturation = forms.IntegerField(required=False, min_value=0, max_value=100, label="酸素飽和度（%）")
    weight = forms.DecimalField(required=False, max_digits=7, decimal_places=2, label="体重（kg）")
    height = forms.DecimalField(required=False, max_digits=7, decimal_places=2, label="身長（cm）")

    def __init__(self, *args, target_date=None, **kwargs):
        self.target_date = target_date
        super().__init__(*args, **kwargs)

    def clean_weight(self):
        value = self.cleaned_data.get("weight")
        if value is not None and value != value.quantize(Decimal("0.1")):
            raise forms.ValidationError("体重は0.1kg単位で入力してください。")
        return value

    def clean_height(self):
        value = self.cleaned_data.get("height")
        if value is not None and value != value.quantize(Decimal("0.1")):
            raise forms.ValidationError("身長は0.1cm単位で入力してください。")
        return value

    def clean(self):
        cleaned = super().clean()
        measured_time = cleaned.get("measured_time")
        measured_at = cleaned.get("measured_at")
        if measured_time is not None and measured_at is not None:
            raise forms.ValidationError("測定時間を確認してください。")
        if measured_time is None and measured_at is None:
            raise forms.ValidationError("測定時間を入力してください。")
        if measured_at is not None and self.target_date is not None:
            measured_local_date = timezone.localtime(measured_at).date()
            if measured_local_date != self.target_date:
                self.add_error(
                    "measured_at",
                    "測定日と対象日が一致していません。対象日を確認してください。",
                )
        fields = (
            "temperature", "systolic_blood_pressure", "diastolic_blood_pressure",
            "pulse", "oxygen_saturation", "weight", "height",
        )
        if not any(cleaned.get(name) is not None for name in fields):
            raise forms.ValidationError("測定値を1項目以上入力してください。")
        systolic = cleaned.get("systolic_blood_pressure")
        diastolic = cleaned.get("diastolic_blood_pressure")
        if (systolic is None) != (diastolic is None):
            raise forms.ValidationError("血圧を記録する場合は、収縮期・拡張期の両方を入力してください。")
        return cleaned


class HealthSpecialNoteForm(forms.Form):
    special_note = forms.CharField(
        label="特記事項", required=False, strip=True,
        widget=forms.Textarea(attrs={"rows": 3}),
    )


class HealthMeasurementCorrectionForm(forms.Form):
    temperature = forms.DecimalField(required=False, max_digits=5, decimal_places=1, label="体温（℃）")
    systolic_blood_pressure = forms.IntegerField(required=False, min_value=0, label="収縮期血圧（mmHg）")
    diastolic_blood_pressure = forms.IntegerField(required=False, min_value=0, label="拡張期血圧（mmHg）")
    pulse = forms.IntegerField(required=False, min_value=0, label="脈拍（回/分）")
    oxygen_saturation = forms.IntegerField(required=False, min_value=0, max_value=100, label="酸素飽和度（%）")
    weight = forms.DecimalField(required=False, max_digits=7, decimal_places=2, label="体重（kg）")
    height = forms.DecimalField(required=False, max_digits=7, decimal_places=2, label="身長（cm）")
    reason = forms.CharField(required=False, strip=True, label="訂正理由", widget=forms.Textarea(attrs={"rows": 2}))

    def clean(self):
        cleaned = super().clean()
        fields = ("temperature", "systolic_blood_pressure", "diastolic_blood_pressure", "pulse",
                  "oxygen_saturation", "weight", "height")
        if not any(cleaned.get(name) is not None for name in fields):
            raise forms.ValidationError("測定値を1項目以上入力してください。")
        if (cleaned.get("systolic_blood_pressure") is None) != (cleaned.get("diastolic_blood_pressure") is None):
            raise forms.ValidationError("血圧を記録する場合は、収縮期・拡張期の両方を入力してください。")
        return cleaned


class FacilityUserListForm(forms.Form):
    STATUS_CHOICES = (
        ("利用開始前", "利用開始前"),
        ("利用中", "利用中"),
        ("休止", "休止"),
        ("利用終了", "利用終了"),
    )
    DAY_FILTER_CHOICES = (
        ("sun", "日"), ("mon", "月"), ("tue", "火"), ("wed", "水"),
        ("thu", "木"), ("fri", "金"), ("sat", "土"),
        ("__unset__", "未設定"), ("__none__", "設定なし"),
    )
    COLUMN_CHOICES = (
        ("full_name", "氏名"), ("name_kana", "氏名カナ"), ("care_level", "要介護度"),
        ("status", "利用状態"), ("attendance_days", "基本通所曜日"),
        ("bathing_days", "基本入浴曜日"), ("facility_user_id", "施設利用者ID"),
    )
    full_name = forms.CharField(label="氏名", required=False, strip=True)
    name_kana = forms.CharField(label="氏名カナ", required=False, strip=True)
    statuses = forms.MultipleChoiceField(label="利用状態", required=False, choices=STATUS_CHOICES, widget=forms.CheckboxSelectMultiple)
    before_start = forms.BooleanField(label="利用開始前の利用者を表示", required=False)
    kana_order = forms.ChoiceField(label="氏名カナ順", choices=(("asc", "昇順"), ("desc", "降順")), required=False)
    care_levels = forms.MultipleChoiceField(
        label="要介護度", required=False, choices=FacilityUser.CareLevel.choices,
        widget=forms.CheckboxSelectMultiple,
    )
    attendance_days = forms.MultipleChoiceField(
        label="基本通所曜日", required=False, choices=DAY_FILTER_CHOICES,
        widget=forms.CheckboxSelectMultiple,
    )
    bathing_days = forms.MultipleChoiceField(
        label="基本入浴曜日", required=False, choices=DAY_FILTER_CHOICES,
        widget=forms.CheckboxSelectMultiple,
    )
    columns = forms.MultipleChoiceField(
        label="表示する列", required=False, choices=COLUMN_CHOICES,
        widget=forms.CheckboxSelectMultiple,
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if not self.is_bound:
            self.initial.setdefault("statuses", ["利用中"])
            self.initial.setdefault("kana_order", "asc")
            self.initial.setdefault("columns", [
                "full_name", "name_kana", "care_level", "status", "attendance_days", "bathing_days",
            ])


class FacilityUserCreateForm(forms.Form):
    full_name = forms.CharField(label="氏名", strip=True)
    name_kana = forms.CharField(label="氏名カナ", strip=True)
    care_level = forms.ChoiceField(label="要介護度", choices=(("", "選択してください"), *FacilityUser.CareLevel.choices))
    date_of_birth = forms.DateField(label="生年月日", required=False, widget=forms.DateInput(attrs={"type": "date"}))
    gender = forms.CharField(label="性別", required=False, strip=True)
    resident_address = forms.CharField(label="利用者住所", required=False, strip=True, widget=forms.Textarea)
    body_condition = forms.CharField(label="身体機能・状態", required=False, strip=True, widget=forms.Textarea)
    cognitive_condition = forms.CharField(label="認知機能・状態", required=False, strip=True, widget=forms.Textarea)
    health_notes = forms.CharField(label="健康状態・留意事項", required=False, strip=True, widget=forms.Textarea)
    care_notes = forms.CharField(label="介助上の注意事項", required=False, strip=True, widget=forms.Textarea)
    remarks = forms.CharField(label="備考", required=False, strip=True, widget=forms.Textarea)
    confirm_registration = forms.BooleanField(label="基本情報・ケア情報を確認して登録します", required=True)


class WeeklyPlanInitialForm(forms.Form):
    DAY_FIELDS = (
        ("attendance_sun", "基本通所・日曜日"), ("attendance_mon", "基本通所・月曜日"),
        ("attendance_tue", "基本通所・火曜日"), ("attendance_wed", "基本通所・水曜日"),
        ("attendance_thu", "基本通所・木曜日"), ("attendance_fri", "基本通所・金曜日"),
        ("attendance_sat", "基本通所・土曜日"), ("bathing_sun", "基本入浴・日曜日"),
        ("bathing_mon", "基本入浴・月曜日"), ("bathing_tue", "基本入浴・火曜日"),
        ("bathing_wed", "基本入浴・水曜日"), ("bathing_thu", "基本入浴・木曜日"),
        ("bathing_fri", "基本入浴・金曜日"), ("bathing_sat", "基本入浴・土曜日"),
    )
    effective_date = forms.DateField(label="適用開始日", widget=forms.DateInput(attrs={"type": "date"}))
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.warnings = []
        self.empty_days = []
        self.mismatch_days = []
        choices = (("", "選択してください"), *WeeklyPlanVersion.DayValue.choices)
        for name, label in self.DAY_FIELDS:
            self.fields[name] = forms.ChoiceField(label=label, choices=choices, required=True)

    def clean(self):
        cleaned = super().clean()
        if any(name not in cleaned for name, _ in self.DAY_FIELDS):
            return cleaned
        if all(cleaned[name] == WeeklyPlanVersion.DayValue.NO for name, _ in self.DAY_FIELDS):
            self.empty_days = ["日曜日", "月曜日", "火曜日", "水曜日", "木曜日", "金曜日", "土曜日"]
            self.warnings.append("通所・入浴の全曜日が「－」です。曜日設定なしで保存します。")
        for day in ("sun", "mon", "tue", "wed", "thu", "fri", "sat"):
            if (cleaned.get(f"attendance_{day}") == WeeklyPlanVersion.DayValue.NO
                    and cleaned.get(f"bathing_{day}") == WeeklyPlanVersion.DayValue.YES):
                self.mismatch_days.append(dict(self.DAY_FIELDS)[f"attendance_{day}"].replace("基本通所・", ""))
        if self.mismatch_days:
            self.warnings.append(
                "通所「－」・入浴「○」の曜日があります。この設定は保存できますが、該当曜日に通常の来所予定がない場合、"
                "基本入浴曜日の設定だけでは入浴候補になりません。内容を確認してください。"
            )
        return cleaned


class WeeklyPlanReviewForm(forms.Form):
    confirm_save = forms.BooleanField(label="対象利用者・適用開始日・14曜日・影響・注意事項を確認して確定します")
    confirm_all_empty = forms.BooleanField(label="全曜日－で曜日設定なしとして保存することを確認しました", required=False)
    confirm_mismatch = forms.BooleanField(label="通所－・入浴○の注意事項を確認しました", required=False)

    def __init__(self, *args, requires_all_empty=False, requires_mismatch=False, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["confirm_all_empty"].required = requires_all_empty
        self.fields["confirm_mismatch"].required = requires_mismatch


class FacilityUserStartDateForm(forms.Form):
    start_date = forms.DateField(label="利用開始日", widget=forms.DateInput(attrs={"type": "date"}))
    confirm_start = forms.BooleanField(label="同日付の基本利用曜日設定があることを確認しました", required=True)


class MealMenuCreateForm(forms.Form):
    meal_type = forms.ChoiceField(label="食事区分", choices=MealMenu.MealType.choices)
    menu_content = forms.CharField(label="料理名・内容", strip=True, widget=forms.Textarea(attrs={"rows": 4}))
    notes = forms.CharField(label="備考", required=False, strip=True, widget=forms.Textarea(attrs={"rows": 2}))


class MealMenuEditForm(forms.Form):
    menu_content = forms.CharField(label="料理名・内容", strip=True, widget=forms.Textarea(attrs={"rows": 4}))
    notes = forms.CharField(label="備考", required=False, strip=True, widget=forms.Textarea(attrs={"rows": 2}))


class MealMenuDeleteForm(forms.Form):
    confirm_delete = forms.BooleanField(label="対象の食事メニューを削除することを確認しました", required=True)


class MealMenuSourceCreateForm(forms.Form):
    target_month = forms.RegexField(
        regex=r"^\d{4}-(0[1-9]|1[0-2])$", label="対象年月",
        error_messages={"invalid": "対象年月はYYYY-MM形式で入力してください。"},
    )
    document_name = forms.CharField(label="資料名", strip=True, max_length=300)
    provider_name = forms.ChoiceField(label="提供元名称（候補）", required=False)
    provider_name_new = forms.CharField(label="提供元名称（新規入力）", required=False, strip=True, max_length=300)
    original_file = forms.FileField(label="原本ファイル（PDF・JPEG・PNG、20MB以下）")
    registration_method = forms.ChoiceField(
        label="原本登録方法",
        choices=tuple((value, label) for value, label in MealMenuSource.RegistrationMethod.choices
                      if value != MealMenuSource.RegistrationMethod.CSV),
    )
    notes = forms.CharField(label="備考", required=False, strip=True, widget=forms.Textarea(attrs={"rows": 2}))

    def __init__(self, *args, include_provider_candidates=True, **kwargs):
        super().__init__(*args, **kwargs)
        providers = (MealMenuSource.objects.exclude(provider_name="").values_list("provider_name", flat=True)
                     .distinct().order_by("provider_name") if include_provider_candidates else ())
        self.fields["provider_name"].choices = (("", "選択してください"), *((name, name) for name in providers))

    def clean_original_file(self):
        uploaded = self.cleaned_data["original_file"]
        if uploaded.size <= 0:
            raise forms.ValidationError("空のファイルは登録できません。")
        if uploaded.size > 20 * 1024 * 1024:
            raise forms.ValidationError("原本ファイルは20MB以下にしてください。")
        return uploaded

    def clean(self):
        cleaned = super().clean()
        choice = cleaned.get("provider_name", "")
        new_name = cleaned.get("provider_name_new", "")
        if choice and new_name:
            self.add_error("provider_name_new", "既存候補または新規入力のどちらか一方を指定してください。")
        cleaned["resolved_provider_name"] = new_name or choice
        return cleaned


class MealMenuCSVImportForm(forms.Form):
    target_month = forms.RegexField(
        regex=r"^\d{4}-(0[1-9]|1[0-2])$", label="対象年月",
        error_messages={"invalid": "対象年月はYYYY-MM形式で入力してください。"},
    )
    meal_type = forms.ChoiceField(label="食事区分", choices=MealMenu.MealType.choices)
    provider_name = forms.ChoiceField(label="提供元名称（候補）", required=False)
    provider_name_new = forms.CharField(label="提供元名称（新規入力）", required=False, strip=True, max_length=300)
    csv_file = forms.FileField(label="CSVファイル（UTF-8／BOM付きUTF-8／CP932、5MB以下）")
    document_name = forms.CharField(label="資料名", required=False, strip=True, max_length=300)
    notes = forms.CharField(label="備考", required=False, strip=True, widget=forms.Textarea(attrs={"rows": 2}))
    encoding = forms.ChoiceField(
        label="文字コード", required=False,
        choices=(
            ("auto", "自動判定（曖昧な場合は選択を求める）"),
            ("utf-8", "UTF-8"),
            ("utf-8-sig", "UTF-8 BOM付き"),
            ("cp932", "CP932"),
        ),
        initial="auto",
    )

    def __init__(self, *args, include_provider_candidates=True, **kwargs):
        super().__init__(*args, **kwargs)
        providers = (MealMenuSource.objects.exclude(provider_name="").values_list("provider_name", flat=True)
                     .distinct().order_by("provider_name") if include_provider_candidates else ())
        self.fields["provider_name"].choices = (("", "選択してください"), *((name, name) for name in providers))

    def clean_csv_file(self):
        uploaded = self.cleaned_data["csv_file"]
        if uploaded.size <= 0:
            raise forms.ValidationError("空のCSVファイルは読み込めません。")
        if uploaded.size > 5 * 1024 * 1024:
            raise forms.ValidationError("CSVファイルは5MB以下にしてください。")
        return uploaded

    def clean(self):
        cleaned = super().clean()
        choice = cleaned.get("provider_name", "")
        new_name = cleaned.get("provider_name_new", "")
        if choice and new_name:
            self.add_error("provider_name_new", "既存候補または新規入力のどちらか一方を指定してください。")
        cleaned["resolved_provider_name"] = new_name or choice
        return cleaned


class MealRecordInputForm(forms.Form):
    main_portion = forms.ChoiceField(label="主食摂取量", choices=MealRecord.Portion.choices)
    side_portion = forms.ChoiceField(label="副食摂取量", choices=MealRecord.Portion.choices)
    special_note = forms.CharField(label="特記事項", required=False, strip=True, widget=forms.Textarea(attrs={"rows": 2}))


class MealRecordEditForm(MealRecordInputForm):
    confirmation_comment = forms.CharField(label="確認コメント", required=False, strip=True, widget=forms.Textarea(attrs={"rows": 2}))


class MealRecordConfirmForm(forms.Form):
    confirmation_comment = forms.CharField(label="確認コメント", required=False, strip=True, widget=forms.Textarea(attrs={"rows": 2}))


class MealRecordPublicationForm(forms.Form):
    note_publish_status = forms.ChoiceField(label="特記事項公開状態", choices=MealRecord.PublishStatus.choices)
    comment_publish_status = forms.ChoiceField(label="確認コメント公開状態", choices=MealRecord.PublishStatus.choices)


class MealRecordDeleteForm(forms.Form):
    reason = forms.CharField(label="誤登録理由", strip=True, widget=forms.Textarea(attrs={"rows": 2}))
    confirm_delete = forms.BooleanField(label="この誤登録1件を削除することを確認しました", required=True)


class InsightCreateForm(forms.Form):
    record_category = forms.ChoiceField(
        label="記録分類", choices=[("", "分類を選択") , *OtherRecord.RecordCategory.choices]
    )
    meal_menu = forms.ModelChoiceField(label="食事メニュー", queryset=MealMenu.objects.none(), required=False)
    content = forms.CharField(label="気づき内容", strip=True, widget=forms.Textarea(attrs={
        "rows": 4, "placeholder": "利用者の様子や気づいたことを入力してください",
        "class": "insight-textarea",
    }))

    def __init__(self, *args, target_date=None, categories=None, **kwargs):
        super().__init__(*args, **kwargs)
        categories = set(categories or OtherRecord.RecordCategory.values)
        self.fields["record_category"].choices = [("", "分類を選択"), *[
            (value, label) for value, label in OtherRecord.RecordCategory.choices if value in categories
        ]]
        menus = MealMenu.objects.none()
        if target_date is not None:
            menus = MealMenu.objects.filter(target_date=target_date).order_by("meal_type", "pk")
        self.fields["meal_menu"].queryset = menus
        self.fields["meal_menu"].label_from_instance = (
            lambda menu: f"{menu.get_meal_type_display()}：{menu.menu_content}"
        )
        if self["record_category"].value() == OtherRecord.RecordCategory.MEAL:
            self.fields["meal_menu"].widget.attrs.pop("disabled", None)
        else:
            self.fields["meal_menu"].widget.attrs["disabled"] = "disabled"

    def clean(self):
        cleaned = super().clean()
        category = cleaned.get("record_category")
        menu = cleaned.get("meal_menu")
        if category == OtherRecord.RecordCategory.MEAL and menu is None:
            self.add_error("meal_menu", "食事分類では対象日の食事メニューを選択してください。")
        elif category in (OtherRecord.RecordCategory.HEALTH, OtherRecord.RecordCategory.OTHER) and menu is not None:
            self.add_error("meal_menu", "健康・その他分類では食事メニューを選択できません。")
        return cleaned


class InsightContentForm(forms.Form):
    content = forms.CharField(label="気づき内容", strip=True, widget=forms.Textarea(attrs={
        "rows": 4, "class": "insight-textarea",
    }))


class InsightPublicationForm(forms.Form):
    publish_status = forms.ChoiceField(label="公開状態", choices=OtherRecord.PublishStatus.choices)


class InsightDeleteForm(forms.Form):
    reason = forms.CharField(label="誤登録理由", strip=True, widget=forms.Textarea(attrs={
        "rows": 2, "class": "insight-textarea",
    }))
    confirm_delete = forms.BooleanField(label="この1件の誤登録を削除することを確認しました", required=True)


class ActivityMasterForm(forms.Form):
    activity_name = forms.CharField(label="活動名", strip=True)
    activity_category = forms.ChoiceField(
        label="活動区分", choices=[("", "活動区分を選択") , *ActivityMaster.Category.choices]
    )
    activity_description = forms.CharField(label="活動説明", required=False, strip=True, widget=forms.Textarea(attrs={"rows": 3}))
    is_active = forms.ChoiceField(label="有効状態", choices=ActivityMaster.Status.choices, initial=ActivityMaster.Status.ACTIVE)


class ActivityOrderForm(forms.Form):
    ordered_ids = forms.CharField(widget=forms.HiddenInput)


class ActivityPlanForm(forms.Form):
    target_date = forms.DateField(label="実施予定日", widget=forms.DateInput(attrs={"type": "date"}))
    activity_category = forms.ChoiceField(label="活動区分", choices=[("", "区分を選択") , *ActivityMaster.Category.choices])
    activity_master = forms.ModelChoiceField(label="活動名", queryset=ActivityMaster.objects.none())
    start_time = forms.TimeField(label="開始予定時刻", required=False, widget=forms.TimeInput(attrs={"type": "time", "step": "1800"}))
    end_time = forms.TimeField(label="終了予定時刻", required=False, widget=forms.TimeInput(attrs={"type": "time", "step": "1800"}))
    plan_description = forms.CharField(label="予定内容・説明", required=False, strip=True, widget=forms.Textarea(attrs={"rows": 2}))
    place = forms.CharField(label="実施場所", strip=True, initial="施設内")
    assigned_staff = forms.ModelChoiceField(label="担当職員", queryset=SystemUser.objects.none(), required=False)
    notes = forms.CharField(label="備考", required=False, strip=True, widget=forms.Textarea(attrs={"rows": 2}))

    def __init__(self, *args, preserve_activity_id=None, preserve_staff_id=None, **kwargs):
        super().__init__(*args, **kwargs)
        category = self.data.get("activity_category") if self.is_bound else self.initial.get("activity_category")
        activities = ActivityMaster.objects.filter(is_active=ActivityMaster.Status.ACTIVE)
        if category in ActivityMaster.Category.values:
            activities = activities.filter(activity_category=category).order_by("sort_order", "pk")
        if preserve_activity_id:
            activities = (activities | ActivityMaster.objects.filter(pk=preserve_activity_id)).distinct().order_by("sort_order", "pk")
        elif category not in ActivityMaster.Category.values:
            activities = ActivityMaster.objects.none()
        self.fields["activity_master"].queryset = activities
        self.fields["activity_master"].label_from_instance = lambda row: row.activity_name
        self.fields["assigned_staff"].queryset = SystemUser.objects.filter(
            account_type=SystemUser.AccountType.STAFF,
            account_status=SystemUser.AccountStatus.ENABLED,
        ).order_by("full_name", "pk")
        self.fields["assigned_staff"].label_from_instance = lambda staff: staff.full_name
        if preserve_staff_id:
            self.fields["assigned_staff"].queryset = (
                self.fields["assigned_staff"].queryset
                | SystemUser.objects.filter(pk=preserve_staff_id, account_type=SystemUser.AccountType.STAFF)
            ).distinct().order_by("full_name", "pk")

    def clean(self):
        cleaned = super().clean()
        start_time, end_time = cleaned.get("start_time"), cleaned.get("end_time")
        if (start_time is None) != (end_time is None):
            self.add_error("end_time", "開始・終了予定時刻は両方入力するか、両方未入力にしてください。")
        elif start_time is not None and end_time <= start_time:
            self.add_error("end_time", "終了予定時刻は開始予定時刻より後にしてください。")
        return cleaned


class ActivityRecordCreateForm(forms.Form):
    activity_type = forms.ChoiceField(
        label="活動区分",
        choices=(("", "選択してください"), ("planned", "予定活動"), ("unplanned", "予定外活動")),
        widget=forms.RadioSelect,
    )
    activity_plan = forms.ModelChoiceField(label="活動予定", queryset=ActivityPlan.objects.none(), required=False)
    activity_master = forms.ModelChoiceField(label="活動マスタ", queryset=ActivityMaster.objects.none(), required=False)
    facility_users = forms.ModelMultipleChoiceField(label="対象利用者", queryset=FacilityUser.objects.none(),
        widget=forms.CheckboxSelectMultiple, required=True)
    attendance = forms.ChoiceField(
        label="参加状態", choices=(("", "選択してください"), *ActivityRecord.Attendance.choices),
        required=True, widget=forms.RadioSelect,
    )
    supplement = forms.CharField(label="活動内容補足", required=False, strip=True, widget=forms.Textarea(attrs={"rows": 2}))

    def __init__(self, *args, eligible_users=None, target_date=None, allow_unplanned=True, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["facility_users"].queryset = eligible_users if eligible_users is not None else FacilityUser.objects.none()
        self.fields["facility_users"].label_from_instance = lambda row: row.full_name
        plans = ActivityPlan.objects.select_related("activity_master")
        self.fields["activity_plan"].queryset = (
            plans.filter(target_date=target_date).order_by("start_time", "pk")
            if target_date is not None else plans.none()
        )
        self.fields["activity_plan"].label_from_instance = lambda row: (
            f"{row.target_date:%Y-%m-%d} {row.activity_master.activity_name} "
            f"{row.start_time:%H:%M}" if row.start_time else f"{row.target_date:%Y-%m-%d} {row.activity_master.activity_name}（時刻未定）"
        )
        if not allow_unplanned:
            self.fields["activity_type"].choices = (
                ("", "選択してください"), ("planned", "予定活動"),
            )
        self.fields["activity_master"].queryset = ActivityMaster.objects.filter(
            is_active=ActivityMaster.Status.ACTIVE
        ).order_by("sort_order", "pk")
        self.fields["activity_master"].label_from_instance = lambda row: f"{row.activity_name}（{row.activity_category}）"

    def clean(self):
        cleaned = super().clean()
        planned = cleaned.get("activity_type") == "planned"
        if planned and (not cleaned.get("activity_plan") or cleaned.get("activity_master")):
            self.add_error("activity_plan", "予定活動は活動予定だけを選択してください。")
        if not planned and (not cleaned.get("activity_master") or cleaned.get("activity_plan")):
            self.add_error("activity_master", "予定外活動は活動マスタだけを選択してください。")
        return cleaned


class ActivityRecordEditForm(forms.Form):
    attendance = forms.ChoiceField(label="参加状態", choices=ActivityRecord.Attendance.choices)
    supplement = forms.CharField(label="活動内容補足", required=False, strip=True, widget=forms.Textarea(attrs={"rows": 2}))


class ActivityRecordDeleteForm(forms.Form):
    reason = forms.CharField(label="誤登録理由", strip=True, widget=forms.Textarea(attrs={"rows": 2}))
    confirm_delete = forms.BooleanField(label="この1件の誤登録を削除することを確認しました", required=True)


class ActivityObservationSelectionForm(forms.Form):
    facility_user = forms.ModelChoiceField(label="利用者", queryset=FacilityUser.objects.none())
    target_date = forms.DateField(label="対象日", widget=forms.DateInput(attrs={"type": "date"}))

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["facility_user"].queryset = FacilityUser.objects.order_by("name_kana", "full_name", "pk")
        self.fields["facility_user"].label_from_instance = lambda user: user.full_name


class ActivityObservationCreateForm(forms.Form):
    record_category = forms.ChoiceField(label="記録区分", choices=ActivityObservationRecord.RecordCategory.choices)
    content = forms.CharField(label="記録内容", strip=True, widget=forms.Textarea(attrs={"rows": 3}))


class ActivityObservationEditForm(forms.Form):
    record_category = forms.ChoiceField(label="記録区分", choices=ActivityObservationRecord.RecordCategory.choices)
    content = forms.CharField(label="記録内容", strip=True, widget=forms.Textarea(attrs={"rows": 3}))
    reason = forms.CharField(label="訂正理由", strip=True, widget=forms.Textarea(attrs={"rows": 2}))


class ActivityObservationPublicationForm(forms.Form):
    publish_status = forms.ChoiceField(label="公開状態", choices=ActivityObservationRecord.PublishStatus.choices)


class ActivityObservationDeleteForm(forms.Form):
    reason = forms.CharField(label="誤登録理由", strip=True, widget=forms.Textarea(attrs={"rows": 2}))
    confirm_delete = forms.BooleanField(label="この1件の誤登録を削除することを確認しました", required=True)


class PhotoCreateForm(forms.Form):
    photo_category = forms.ChoiceField(label="写真区分", choices=Photo.Category.choices, required=False,
                                       initial=Photo.Category.GENERAL)
    bathing_record = forms.ModelChoiceField(label="入浴記録", queryset=BathRecord.objects.none(), required=False)
    photo_file = forms.FileField(
        label="写真（JPEG・PNG、10MB以下）",
        validators=[FileExtensionValidator(allowed_extensions=("jpg", "jpeg", "png"))],
    )
    facility_users = forms.ModelMultipleChoiceField(
        label="関連利用者（任意）", queryset=FacilityUser.objects.none(), required=False,
        widget=forms.CheckboxSelectMultiple,
    )
    comment = forms.CharField(label="内部コメント（任意）", required=False, strip=True,
                              widget=forms.Textarea(attrs={"rows": 2}))
    captured_at = forms.DateTimeField(
        label="撮影日時（任意）", required=False,
        input_formats=("%Y-%m-%dT%H:%M", "%Y-%m-%dT%H:%M:%S"),
        widget=forms.DateTimeInput(attrs={"type": "datetime-local"}, format="%Y-%m-%dT%H:%M"),
    )

    def __init__(self, *args, **kwargs):
        fixed_user = kwargs.pop("fixed_user", None)
        fixed_bathing_record = kwargs.pop("fixed_bathing_record", None)
        target_date = kwargs.pop("target_date", None)
        super().__init__(*args, **kwargs)
        from core.services.photos import photo_tag_candidates

        target_date = target_date or timezone.localdate()
        self.fields["bathing_record"].queryset = BathRecord.objects.select_related(
            "bath_plan__facility_user", "bath_plan__bath_slot"
        ).order_by("-bath_plan__target_date", "-pk")
        self.fields["bathing_record"].label_from_instance = lambda row: (
            f"{row.bath_plan.target_date:%Y-%m-%d} {row.bath_plan.facility_user.full_name} "
            f"{row.bath_plan.bath_slot.slot_number}枠（No.18 ID:{row.pk}）"
        )
        candidate_ids = [user.pk for user in photo_tag_candidates(target_date)]
        self.fields["facility_users"].queryset = FacilityUser.objects.filter(
            pk__in=candidate_ids
        ).order_by("name_kana", "full_name", "pk")
        if fixed_user is not None:
            self.fields["facility_users"].queryset = self.fields["facility_users"].queryset.exclude(pk=fixed_user.pk)
            self.fields["photo_category"].choices = [(Photo.Category.GENERAL, Photo.Category.GENERAL.label)]
            self.fields["bathing_record"].queryset = BathRecord.objects.none()
        if fixed_bathing_record is not None:
            self.fields["photo_category"].choices = [(Photo.Category.BATHING_SKIN, Photo.Category.BATHING_SKIN.label)]
            self.fields["bathing_record"].queryset = BathRecord.objects.filter(pk=fixed_bathing_record.pk)
            self.fields["bathing_record"].initial = fixed_bathing_record
        self.fields["facility_users"].label_from_instance = lambda user: user.full_name

    def clean(self):
        cleaned = super().clean()
        category = cleaned.get("photo_category") or Photo.Category.GENERAL
        bathing_record = cleaned.get("bathing_record")
        if (category == Photo.Category.BATHING_SKIN) != (bathing_record is not None):
            self.add_error("bathing_record", "入浴・皮膚状態写真には対象の入浴記録を指定してください。")
        cleaned["photo_category"] = category
        return cleaned

    def clean_photo_file(self):
        uploaded = self.cleaned_data["photo_file"]
        if uploaded.size > 10 * 1024 * 1024:
            raise forms.ValidationError("写真は10MB以下のファイルを選択してください。")
        return uploaded


class PhotoCommentForm(forms.Form):
    comment = forms.CharField(label="内部コメント", required=False, strip=True,
                              widget=forms.Textarea(attrs={"rows": 2}))


class PhotoTagForm(forms.Form):
    facility_user = forms.ModelChoiceField(label="利用者", queryset=FacilityUser.objects.none())

    def __init__(self, *args, **kwargs):
        target_date = kwargs.pop("target_date", None)
        exclude_ids = kwargs.pop("exclude_ids", ())
        candidate_users = kwargs.pop("candidate_users", None)
        super().__init__(*args, **kwargs)
        from core.services.photos import photo_tag_candidates

        candidates = candidate_users
        if candidates is None:
            candidates = photo_tag_candidates(target_date or timezone.localdate(), exclude_ids=exclude_ids)
        self.fields["facility_user"].queryset = FacilityUser.objects.filter(
            pk__in=[user.pk for user in candidates]
        ).order_by("name_kana", "full_name", "pk")
        self.fields["facility_user"].label_from_instance = lambda user: user.full_name


class PhotoDeleteForm(forms.Form):
    reason = forms.CharField(label="誤登録理由", max_length=300, strip=True, required=True,
                             widget=forms.Textarea(attrs={"rows": 2}))
    confirm_delete = forms.BooleanField(label="対象写真と関連利用者への影響を確認しました", required=True)

    def clean_reason(self):
        reason = self.cleaned_data["reason"].strip()
        if not reason:
            raise forms.ValidationError("削除理由を入力してください。")
        return reason
