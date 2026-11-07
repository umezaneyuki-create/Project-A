"""Forms for the staff credential setup flow."""

from django import forms
from django.core.validators import RegexValidator

from core.models import FacilityOperationVersion, FunctionPermission, PermissionRole
from core.services.staff_account_management import FUNCTION_CODES, OPERATION_FIELDS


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


class StaffAccountListForm(forms.Form):
    full_name = forms.CharField(required=False, label="氏名", strip=True)
    name_kana = forms.CharField(required=False, label="氏名カナ", strip=True)
    position = forms.CharField(required=False, label="役職・立場", strip=True)
    permission_role = forms.ModelMultipleChoiceField(
        queryset=PermissionRole.objects.none(), required=False, label="権限ロール"
    )
    status = forms.MultipleChoiceField(
        choices=PermissionRole.Status.choices, required=False, label="状態"
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["permission_role"].queryset = PermissionRole.objects.filter(
            target_account_group=PermissionRole.AccountGroup.STAFF
        ).order_by("role_name")


class StaffAccountForm(forms.Form):
    full_name = forms.CharField(label="氏名", strip=True)
    name_kana = forms.CharField(label="氏名カナ", required=False, strip=True)
    position = forms.CharField(label="役職・立場", required=False, strip=True)
    email = forms.EmailField(label="メールアドレス", required=False)
    phone = forms.CharField(
        validators=[RegexValidator(r"^[0-9-]{0,13}$")], max_length=13, label="電話番号", required=False,
        error_messages={"invalid": "半角数字と半角ハイフンを13文字以内で入力してください。"},
    )
    permission_role = forms.ModelChoiceField(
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
    permission_role = forms.ModelChoiceField(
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


class ReasonForm(forms.Form):
    expected_updated_at = forms.CharField(widget=forms.HiddenInput(), required=True)
    reason = forms.CharField(label="理由", max_length=300, strip=True, required=False)
    confirm_change = forms.BooleanField(label="対象と変更内容を確認しました", required=True)


class StaffRoleListForm(forms.Form):
    name = forms.CharField(required=False, label="名称", strip=True)
    group = forms.ChoiceField(
        choices=(("", "すべて"), *PermissionRole.AccountGroup.choices), required=False, label="対象グループ"
    )
    status = forms.MultipleChoiceField(choices=PermissionRole.Status.choices, required=False, label="状態")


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


class WaterCupSettingForm(forms.Form):
    milliliters = forms.IntegerField(label="水分1杯の標準換算量（mL）", min_value=1, max_value=1000)
