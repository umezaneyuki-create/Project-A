"""Read or manually revoke/reissue the setup-created administrator credential."""

import ctypes
import sys

from django.core.management.base import BaseCommand, CommandError

from core.services.credential_issuance import (
    CredentialOperationError,
    VerificationEvidence,
    initial_admin_status,
    issue_initial_admin_credentials,
    revoke_initial_admin_credentials,
)


def _windows_process_identity():
    if sys.platform != "win32":
        raise CommandError("初回管理者の復旧はWindowsの保守端末から実行してください。")
    buffer = ctypes.create_unicode_buffer(512)
    size = ctypes.c_ulong(len(buffer))
    if not ctypes.windll.advapi32.GetUserNameW(buffer, ctypes.byref(size)):
        raise CommandError("Windowsの実行ユーザーを確認できません。")
    return buffer.value


class Command(BaseCommand):
    help = "Check status or perform a documented initial-admin credential recovery."

    def add_arguments(self, parser):
        parser.add_argument("action", choices=("status", "revoke", "reissue"))
        parser.add_argument("--verification-method", default="")
        parser.add_argument("--verification-result", choices=("一致", "不一致", "未確認"), default="")
        parser.add_argument("--recipient-authority-result", choices=("確認済み", "未確認"), default="")
        parser.add_argument("--maintenance-record-reference", default="")
        parser.add_argument("--facility-approval-reference", default="")
        parser.add_argument("--identity-confirmation-reference", default="")
        parser.add_argument("--identity-confirmation-reference", default="")
        parser.add_argument("--reason", default="")

    def handle(self, *args, **options):
        try:
            if options["action"] == "status":
                result = initial_admin_status()
                self.stdout.write(
                    f"system_user_id={result['system_user_id']} "
                    f"credential_status={result['credential_status']} "
                    f"temporary_expires_at={result['temporary_expires_at']} "
                    f"issuance_id={result['issuance_id']}"
                )
                return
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
            if options["action"] == "revoke":
                result = revoke_initial_admin_credentials(evidence)
            else:
                result = issue_initial_admin_credentials(evidence, reissue=True)
        except (CredentialOperationError, CommandError) as exc:
            raise CommandError(str(exc)) from None
        self.stdout.write(self.style.SUCCESS(
            f"初回管理者の復旧処理が完了しました。状態: {result['credential_status']}、"
            f"処理ID: {result['issuance_id']}"
        ))
