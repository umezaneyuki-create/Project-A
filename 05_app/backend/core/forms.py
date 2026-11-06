"""Forms for the staff credential setup flow."""

from django import forms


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
