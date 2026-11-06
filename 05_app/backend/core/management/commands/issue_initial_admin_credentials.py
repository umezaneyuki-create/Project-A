"""Issue the first credential for the setup-created facility administrator."""

import ctypes
import sys

from django.core.management.base import BaseCommand, CommandError

from core.services.credential_issuance import (
    CredentialOperationError,
    VerificationEvidence,
    issue_initial_admin_credentials,
)


def _windows_process_identity():
    if sys.platform != "win32":
        raise CommandError("初回管理者の認証情報発行はWindowsの保守端末から実行してください。")
    buffer = ctypes.create_unicode_buffer(512)
    size = ctypes.c_ulong(len(buffer))
    if not ctypes.windll.advapi32.GetUserNameW(buffer, ctypes.byref(size)):
        raise CommandError("Windowsの実行ユーザーを確認できません。")
    return buffer.value


class Command(BaseCommand):
    help = "Issue the first temporary credential for the setup-created administrator."

    def add_arguments(self, parser):
        parser.add_argument("--verification-method", required=True)
        parser.add_argument("--verification-result", choices=("一致", "不一致", "未確認"), required=True)
        parser.add_argument("--recipient-authority-result", choices=("確認済み", "未確認"), required=True)
        parser.add_argument("--maintenance-record-reference", required=True)
        parser.add_argument("--facility-approval-reference", required=True)
        parser.add_argument("--identity-confirmation-reference", required=True)
        parser.add_argument("--reason", default="初回管理者の初回認証情報発行")

    def handle(self, *args, **options):
        operator = _windows_process_identity()
        evidence = VerificationEvidence(
            verification_method=options["verification_method"],
            verification_result=options["verification_result"],
            recipient_category="本人",
            recipient_authority_result=options["recipient_authority_result"],
            identity_confirmation_reference=options["identity_confirmation_reference"],
            maintenance_record_reference=options["maintenance_record_reference"],
            facility_approval_reference=options["facility_approval_reference"],
            operator_reference=operator,
            reason=options["reason"],
        )
        try:
            result = issue_initial_admin_credentials(evidence)
        except CredentialOperationError as exc:
            raise CommandError(str(exc)) from None
        self.stdout.write(self.style.SUCCESS(
            f"初回管理者の認証情報を発行しました。処理ID: {result['issuance_id']}。"
            "一時パスワードは登録済みのメールアドレスへ送信しました。"
        ))
