"""Fail-closed staff credential issue, reissue, and revocation services."""

from __future__ import annotations

import secrets
import string
from urllib.parse import urlsplit, urlunsplit
from collections import Counter
from dataclasses import dataclass
from datetime import timedelta
from uuid import uuid4

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.mail import send_mail
from django.core.validators import validate_email
from django.db import transaction
from django.utils import timezone

from core.models import (
    FacilityUser,
    FunctionPermission,
    OperationHistory,
    PermissionRole,
    SystemLog,
    SystemUser,
)
from core.services.staff_permissions import has_staff_permission
from core.services.staff_account_management import (
    ManagementOperationError,
    _ensure_management_operators_remain,
    _lock_management,
    _management_operator_counts,
)


PASSWORD_ALPHABET = string.ascii_uppercase.replace("I", "").replace("L", "").replace("O", "") + string.ascii_lowercase.replace("i", "").replace("l", "").replace("o", "") + "23456789"
INITIAL_SETUP_ID_KEY = "initial_setup_id"
ISSUANCE_ID_KEY = "issuance_id"


class CredentialOperationError(Exception):
    """Credential operation was refused or could not be completed safely."""


@dataclass(frozen=True)
class VerificationEvidence:
    verification_method: str
    verification_result: str
    recipient_category: str
    recipient_authority_result: str
    identity_confirmation_reference: str
    maintenance_record_reference: str
    facility_approval_reference: str
    operator_reference: str
    reason: str


def _clean_evidence(evidence: VerificationEvidence, *, require_verified_recipient=True) -> dict[str, str]:
    if not isinstance(evidence, VerificationEvidence):
        raise CredentialOperationError("本人確認・承認記録が不足しています。")
    values = {
        "verification_method": evidence.verification_method,
        "verification_result": evidence.verification_result,
        "recipient_category": evidence.recipient_category,
        "recipient_authority_result": evidence.recipient_authority_result,
        "identity_confirmation_reference": evidence.identity_confirmation_reference,
        "maintenance_record_reference": evidence.maintenance_record_reference,
        "facility_approval_reference": evidence.facility_approval_reference,
        "operator_reference": evidence.operator_reference,
        "reason": evidence.reason,
    }
    if any(not isinstance(value, str) for value in values.values()):
        raise CredentialOperationError("確認記録の形式が不正です。")
    values = {key: value.strip() for key, value in values.items()}
    if require_verified_recipient:
        required = (
            "verification_method", "verification_result", "recipient_category",
            "recipient_authority_result", "identity_confirmation_reference",
            "maintenance_record_reference", "facility_approval_reference", "operator_reference", "reason",
        )
        if any(not values[field] for field in required):
            raise CredentialOperationError("本人確認・承認・保守記録・理由はすべて必須です。")
        if values["verification_result"] != "一致" or values["recipient_authority_result"] != "確認済み":
            raise CredentialOperationError("本人確認または受取権限を確認できません。")
    elif not values["reason"]:
        raise CredentialOperationError("緊急失効の理由が必要です。")
    if values["verification_result"] not in {"", "一致", "不一致", "確認不能"}:
        raise CredentialOperationError("本人確認結果が不正です。")
    if values["recipient_authority_result"] not in {"", "確認済み", "未確認"}:
        raise CredentialOperationError("受取権限確認の値が不正です。")
    if any(len(value) > 300 for value in values.values()):
        raise CredentialOperationError("確認記録の参照情報が長すぎます。")
    return values


def _email_configuration() -> tuple[str, str]:
    host = getattr(settings, "EMAIL_HOST", "")
    sender = getattr(settings, "DEFAULT_FROM_EMAIL", "")
    encrypted = bool(getattr(settings, "EMAIL_USE_TLS", False) or getattr(settings, "EMAIL_USE_SSL", False))
    if not host or not sender or not encrypted:
        raise CredentialOperationError("暗号化SMTP・送信元が設定されていないため発行を保留しました。")
    login_url = getattr(settings, "PROJECT_A_LOGIN_URL", "")
    support_contact = getattr(settings, "PROJECT_A_SUPPORT_CONTACT", "")
    if not login_url or not support_contact:
        raise CredentialOperationError("ログインURLまたは問い合わせ先が設定されていません。")
    return login_url, support_contact


def _new_temporary_password() -> str:
    return "".join(secrets.choice(PASSWORD_ALPHABET) for _ in range(16))


def _mail_body(user: SystemUser, password: str, expires_at) -> str:
    login_url, support_contact = _email_configuration()
    return (
        "職員向けログイン情報をお知らせします。\n\n"
        f"ログインURL: {login_url}\n"
        f"ログイン識別子: {user.login_identifier}\n"
        f"一時パスワード: {password}\n"
        f"有効期限: {timezone.localtime(expires_at).isoformat(timespec='minutes')}\n\n"
        "初回ログイン後、画面の案内に従ってパスワードを変更してください。\n"
        f"問い合わせ先: {support_contact}\n"
    )


def _write_history(user, before, after, *, actor, action, evidence, issuance_id, initial=False):
    OperationHistory.objects.create(
        target_entity="No.1",
        target_record_id=str(user.pk),
        operation_type=OperationHistory.OperationType.STATUS_CHANGE,
        actor_type=(OperationHistory.ActorType.SYSTEM if initial or actor is None else OperationHistory.ActorType.SYSTEM_USER),
        actor=None if initial else actor,
        operated_at=timezone.now(),
        change_details={
            "action": action,
            "before": before,
            "after": after,
            ISSUANCE_ID_KEY: str(issuance_id) if issuance_id else None,
            **evidence,
        },
    )


def _write_log(*, level, event, issuance_id, action, user_id, error_type=None):
    SystemLog.objects.create(
        occurred_at=timezone.now(),
        log_level=level,
        source="core.credential_issuance",
        event_details=event,
        related_info={
            ISSUANCE_ID_KEY: str(issuance_id) if issuance_id else None,
            "action": action,
            "system_user_id": user_id,
        },
        error_info={"exception_type": error_type} if error_type else None,
    )


def _snapshot(user):
    return {
        "credential_status": user.credential_status,
        "temporary_expires_at": user.temporary_expires_at.isoformat() if user.temporary_expires_at else None,
        ISSUANCE_ID_KEY: str(user.issuance_id) if user.issuance_id else None,
    }


def _eligible_staff(user, *, require_email=True):
    return (
        user.account_type == SystemUser.AccountType.STAFF
        and user.account_status == SystemUser.AccountStatus.ENABLED
        and PermissionRole.objects.filter(
            pk=user.permission_role_id,
            target_account_group=PermissionRole.AccountGroup.STAFF,
            status=PermissionRole.Status.ENABLED,
        ).exists()
        and (not require_email or bool(user.email.strip()))
    )


def staff_credential_action_choices(user):
    """Return A47 staff credential actions that the existing service can accept."""
    if user.account_type != SystemUser.AccountType.STAFF:
        return (("", "選択してください"),)

    choices = [("", "選択してください")]
    status = user.credential_status
    has_email = bool(user.email.strip())
    eligible = _eligible_staff(user, require_email=False)
    manual_delivery_allowed = False
    if eligible and not has_email:
        try:
            _reject_initial_admin_for_manual_delivery(user)
            manual_delivery_allowed = True
        except CredentialOperationError:
            pass

    if eligible and status == SystemUser.CredentialStatus.NOT_ISSUED and not user.has_usable_password():
        if has_email or manual_delivery_allowed:
            choices.append(("issue", "初回発行"))
    elif eligible and status in {
        SystemUser.CredentialStatus.TEMPORARY,
        SystemUser.CredentialStatus.REGULAR,
        SystemUser.CredentialStatus.REVOKED,
    }:
        if has_email or (status == SystemUser.CredentialStatus.REVOKED and manual_delivery_allowed):
            choices.append(("reissue", "再発行"))

    if status != SystemUser.CredentialStatus.REVOKED or user.has_usable_password():
        choices.append(("revoke", "緊急失効"))
    return tuple(choices)


def _reject_staff_self_credential_operation(actor, target):
    if actor.pk == target.pk:
        raise CredentialOperationError("自分自身の認証情報は発行・再発行・失効できません。")


def _authorized_actor(request):
    try:
        if not has_staff_permission(request, "STAFF_ACCOUNT", "view") or not has_staff_permission(request, "STAFF_ACCOUNT", "manage"):
            raise CredentialOperationError("職員アカウントの閲覧・管理権限がありません。")
        actor = SystemUser.objects.get(pk=request.user.pk)
    except CredentialOperationError:
        raise
    except Exception as exc:
        raise CredentialOperationError("操作者の権限を確認できません。") from exc
    return actor


def _prepare(user_id, *, actor, evidence, action, initial=False, allow_reissue=False, channel="email", request=None):
    if request is not None and not initial:
        current_actor = _authorized_actor(request)
        if current_actor.pk == user_id:
            raise CredentialOperationError("自分自身の認証情報は発行・再発行できません。")
    evidence_data = _clean_evidence(evidence)
    if channel == "email":
        _email_configuration()
    elif channel != "in_person":
        raise CredentialOperationError("認証情報の交付経路を確認できません。")
    elif "対面" not in evidence_data["verification_method"]:
        raise CredentialOperationError("メール未登録職員は対面で本人確認してください。")
    temporary_password = None
    issuance_id = None
    expires_at = None
    try:
        with transaction.atomic():
            before_operators = None
            if not initial:
                _lock_management()
                if request is not None:
                    actor = _authorized_actor(request)
                before_operators = _management_operator_counts()
            user = SystemUser.objects.select_for_update().get(pk=user_id)
            if request is not None:
                actor = _authorized_actor(request)
                if not initial:
                    _reject_staff_self_credential_operation(actor, user)
            if channel == "in_person":
                _reject_initial_admin_for_manual_delivery(user)
            if not _eligible_staff(user, require_email=channel == "email"):
                if channel == "email":
                    raise CredentialOperationError("有効な職員アカウントと確認済みメールアドレスが必要です。")
                raise CredentialOperationError("有効な職員アカウントと対象の交付条件を確認できません。")
            if channel == "in_person" and user.email.strip():
                raise CredentialOperationError("メール登録済み職員には既存のメール発行経路を使用してください。")
            if initial:
                initial_admin = find_initial_admin()
                if initial_admin.pk != user.pk or _has_regular_credential_history(user):
                    raise CredentialOperationError("初回管理者の初期復旧条件を確認できません。")
            if user.credential_status == SystemUser.CredentialStatus.PREPARING:
                raise CredentialOperationError("発行準備中のため重複発行できません。状態を確認してください。")
            permitted_states = {SystemUser.CredentialStatus.NOT_ISSUED}
            if allow_reissue:
                permitted_states |= {SystemUser.CredentialStatus.TEMPORARY, SystemUser.CredentialStatus.REGULAR, SystemUser.CredentialStatus.REVOKED}
            if user.credential_status not in permitted_states:
                raise CredentialOperationError("現在の認証状態では発行できません。")
            if user.credential_status == SystemUser.CredentialStatus.NOT_ISSUED and user.has_usable_password():
                raise CredentialOperationError("未発行状態に使用可能なパスワードが残っているため発行を拒否しました。")
            if initial and user.credential_status not in {SystemUser.CredentialStatus.NOT_ISSUED, SystemUser.CredentialStatus.REVOKED}:
                raise CredentialOperationError("初回管理者の初期復旧状態ではありません。")
            if (
                not initial
                and user.credential_status == SystemUser.CredentialStatus.REGULAR
                and user.has_usable_password()
            ):
                _ensure_management_operators_remain(before_operators, exclude_user_ids=(user.pk,))
            temporary_password = _new_temporary_password()
            issuance_id = uuid4()
            expires_at = timezone.now() + timedelta(hours=168)
            before = _snapshot(user)
            user.set_password(temporary_password)
            user.issuance_id = issuance_id
            user.temporary_expires_at = expires_at
            user.credential_status = SystemUser.CredentialStatus.PREPARING
            user.save(update_fields=("password", ISSUANCE_ID_KEY, "temporary_expires_at", "credential_status", "updated_at"))
            if not initial:
                _ensure_management_operators_remain(before_operators)
            _write_history(
                user,
                before,
                _snapshot(user),
                actor=actor,
                action=action + "_prepare",
                evidence=evidence_data,
                issuance_id=issuance_id,
                initial=initial,
            )
            _write_log(
                level=SystemLog.LogLevel.INFO,
                event="Credential issuance prepared; authentication remains unavailable.",
                issuance_id=issuance_id,
                action=action,
                user_id=user.pk,
            )
            recipient = user.email
            login_identifier = user.login_identifier
    except CredentialOperationError:
        raise
    except Exception as exc:
        if channel == "in_person":
            try:
                _write_log(
                    level=SystemLog.LogLevel.ERROR,
                    event="In-person credential preparation failed; authentication was not enabled.",
                    issuance_id=issuance_id,
                    action=action,
                    user_id=user_id,
                    error_type=type(exc).__name__,
                )
            except Exception:
                pass
        raise CredentialOperationError("発行準備を確定できませんでした。メールは送信していません。") from exc
    return temporary_password, issuance_id, expires_at, recipient, login_identifier, evidence_data


def _mark_failed(user_id, issuance_id, *, action, reason, initial):
    try:
        with transaction.atomic():
            _lock_management()
            user = SystemUser.objects.select_for_update().get(pk=user_id)
            if user.issuance_id != issuance_id or user.credential_status != SystemUser.CredentialStatus.PREPARING:
                return False
            before = _snapshot(user)
            user.set_unusable_password()
            user.credential_status = SystemUser.CredentialStatus.REVOKED
            user.temporary_expires_at = None
            user.save(update_fields=("password", "credential_status", "temporary_expires_at", "updated_at"))
            _write_history(
                user,
                before,
                _snapshot(user),
                actor=None,
                action=action + "_failed_revoke",
                evidence={"reason": reason},
                issuance_id=issuance_id,
                initial=initial,
            )
            _write_log(
                level=SystemLog.LogLevel.ERROR,
                event="Credential issuance failed; credentials were revoked where state could be confirmed.",
                issuance_id=issuance_id,
                action=action,
                user_id=user.pk,
                error_type=reason,
            )
        return True
    except Exception:
        # If audit or DB persistence fails, PREPARING remains unauthenticatable.
        return False


def _activate_after_send(user_id, issuance_id, expected_email, *, action, evidence, request=None, initial=False):
    with transaction.atomic():
        if not initial:
            _lock_management()
            if request is not None:
                _authorized_actor(request)
        user = SystemUser.objects.select_for_update().get(pk=user_id)
        if (
            user.issuance_id != issuance_id
            or user.credential_status != SystemUser.CredentialStatus.PREPARING
            or user.temporary_expires_at is None
            or user.temporary_expires_at <= timezone.now()
            or user.email != expected_email
            or not _eligible_staff(user)
        ):
            raise CredentialOperationError("送信後の状態が一致しないため認証を有効化しません。")
        before = _snapshot(user)
        user.credential_status = SystemUser.CredentialStatus.TEMPORARY
        user.save(update_fields=("credential_status", "updated_at"))
        _write_history(
            user,
            before,
            _snapshot(user),
            actor=None,
            action=action + "_smtp_accepted",
            evidence={**evidence, "result": "SMTP受付"},
            issuance_id=issuance_id,
            initial=False,
        )
        _write_log(
            level=SystemLog.LogLevel.INFO,
            event="SMTP accepted the credential email and temporary authentication was enabled.",
            issuance_id=issuance_id,
            action=action,
            user_id=user.pk,
        )


def _send_and_activate(user_id, prepared, *, action, initial, request=None):
    password, issuance_id, expires_at, recipient, login_identifier, evidence = prepared
    user = SystemUser.objects.get(pk=user_id)
    try:
        sent_count = send_mail(
            subject="Project A 職員ログイン情報",
            message=_mail_body(user, password, expires_at),
            from_email=settings.DEFAULT_FROM_EMAIL,
            recipient_list=[recipient],
            fail_silently=False,
        )
        if sent_count != 1:
            raise RuntimeError("SMTP did not accept exactly one message")
    except Exception as exc:
        _mark_failed(user_id, issuance_id, action=action, reason=type(exc).__name__, initial=initial)
        raise CredentialOperationError("メール送信に失敗または結果不明のため、認証を有効化しませんでした。") from None
    try:
        _activate_after_send(
            user_id, issuance_id, recipient, action=action, evidence=evidence,
            request=request, initial=initial,
        )
    except Exception as exc:
        # A commit may have succeeded despite a client-side error. Confirm by ID;
        # never resend. An unreadable state is reported as uncertain.
        try:
            current = SystemUser.objects.get(pk=user_id)
            if current.issuance_id == issuance_id and current.credential_status == SystemUser.CredentialStatus.TEMPORARY:
                return {"issuance_id": issuance_id, "credential_status": current.credential_status}
        except Exception:
            pass
        _mark_failed(user_id, issuance_id, action=action, reason=type(exc).__name__, initial=initial)
        raise CredentialOperationError("送信後のDB確定結果を確認できません。再送せず状態確認・手動失効へ移行してください。") from None
    # The plaintext exists only in this stack frame and the SMTP message.
    del password
    return {"issuance_id": issuance_id, "credential_status": SystemUser.CredentialStatus.TEMPORARY}


def issue_staff_credentials(request, target_user_id, evidence, *, reissue=False):
    """Issue/reissue credentials for a staff member under STAFF_ACCOUNT manage."""
    actor = _authorized_actor(request)
    action = "staff_reissue" if reissue else "staff_initial_issue"
    user = SystemUser.objects.filter(pk=target_user_id).first()
    if user is None or user.account_type != SystemUser.AccountType.STAFF:
        raise CredentialOperationError("対象職員を確認できません。")
    _reject_staff_self_credential_operation(actor, user)
    if not reissue and user.credential_status != SystemUser.CredentialStatus.NOT_ISSUED:
        raise CredentialOperationError("初回発行対象の認証状態ではありません。")
    if reissue and user.credential_status in {SystemUser.CredentialStatus.NOT_ISSUED, SystemUser.CredentialStatus.PREPARING}:
        raise CredentialOperationError("再発行には既存認証情報の失効確認が必要です。")
    prepared = _prepare(target_user_id, actor=actor, evidence=evidence, action=action, allow_reissue=reissue, request=request)
    return _send_and_activate(target_user_id, prepared, action=action, initial=False, request=request)


def _reject_initial_admin_for_manual_delivery(user):
    initial_admin = find_initial_admin()
    if initial_admin.pk == user.pk:
        raise CredentialOperationError("初回管理者は承認済みの専用発行・復旧手順を使用してください。")


def prepare_staff_credentials_for_in_person(request, target_user_id, evidence, *, reissue=False):
    """Prepare credentials for one-time display; do not enable authentication."""
    actor = _authorized_actor(request)
    user = SystemUser.objects.filter(pk=target_user_id).first()
    if user is None or user.account_type != SystemUser.AccountType.STAFF:
        raise CredentialOperationError("対象職員を確認できません。")
    _reject_staff_self_credential_operation(actor, user)
    _reject_initial_admin_for_manual_delivery(user)
    if not reissue and user.credential_status != SystemUser.CredentialStatus.NOT_ISSUED:
        raise CredentialOperationError("初回発行対象の認証状態ではありません。")
    if reissue and user.credential_status != SystemUser.CredentialStatus.REVOKED:
        raise CredentialOperationError("対面再発行には既存認証情報の失効確認が必要です。")
    prepared = _prepare(
        target_user_id,
        actor=actor,
        evidence=evidence,
        action="staff_in_person_reissue" if reissue else "staff_in_person_initial_issue",
        allow_reissue=reissue,
        channel="in_person",
        request=request,
    )
    password, issuance_id, expires_at, _recipient, login_identifier, _evidence_data = prepared
    return {
        "issuance_id": issuance_id,
        "credential_status": SystemUser.CredentialStatus.PREPARING,
        "temporary_expires_at": expires_at,
        "login_identifier": login_identifier,
        "temporary_password": password,
    }


def confirm_staff_in_person_delivery(request, target_user_id, issuance_id):
    """Activate a prepared no-email staff credential after explicit handoff confirmation."""
    actor = _authorized_actor(request)
    try:
        with transaction.atomic():
            _lock_management()
            user = SystemUser.objects.select_for_update().get(pk=target_user_id)
            actor = _authorized_actor(request)
            _reject_staff_self_credential_operation(actor, user)
            _reject_initial_admin_for_manual_delivery(user)
            if user.account_type != SystemUser.AccountType.STAFF:
                raise CredentialOperationError("職員アカウント以外は対象にできません。")
            if user.email.strip() or not _eligible_staff(user, require_email=False):
                raise CredentialOperationError("対象職員または割当ロールの状態を確認できません。")
            if not PermissionRole.objects.select_for_update().filter(
                pk=user.permission_role_id,
                target_account_group=PermissionRole.AccountGroup.STAFF,
                status=PermissionRole.Status.ENABLED,
            ).exists():
                raise CredentialOperationError("対象職員または割当ロールの状態を確認できません。")
            if user.issuance_id != issuance_id or user.credential_status != SystemUser.CredentialStatus.PREPARING:
                raise CredentialOperationError("発行処理が一致しないか、既に状態が変更されています。")
            if user.temporary_expires_at is None or user.temporary_expires_at <= timezone.now():
                raise CredentialOperationError("一時パスワードの有効期限が切れています。失効後に再発行してください。")
            if not user.has_usable_password():
                raise CredentialOperationError("発行準備状態を確認できません。")
            before = _snapshot(user)
            user.credential_status = SystemUser.CredentialStatus.TEMPORARY
            user.save(update_fields=("credential_status", "updated_at"))
            _write_history(
                user,
                before,
                _snapshot(user),
                actor=actor,
                action="staff_in_person_delivery_completed",
                evidence={"delivery_method": "対面", "delivery_confirmation": "管理者確認済み"},
                issuance_id=issuance_id,
            )
            _write_log(
                level=SystemLog.LogLevel.INFO,
                event="In-person credential delivery confirmed; temporary authentication enabled.",
                issuance_id=issuance_id,
                action="staff_in_person_delivery_completed",
                user_id=user.pk,
            )
    except CredentialOperationError:
        raise
    except Exception as exc:
        try:
            _write_log(
                level=SystemLog.LogLevel.ERROR,
                event="In-person credential delivery confirmation failed; authentication was not enabled.",
                issuance_id=issuance_id,
                action="staff_in_person_delivery_completed",
                user_id=target_user_id,
                error_type=type(exc).__name__,
            )
        except Exception:
            pass
        raise CredentialOperationError("交付完了を確定できませんでした。状態を確認してください。") from exc
    return {"issuance_id": issuance_id, "credential_status": user.credential_status}


def revoke_staff_credentials(request, target_user_id, evidence):
    """Revoke a staff credential and invalidate password-derived sessions."""
    actor = _authorized_actor(request)
    with transaction.atomic():
        _lock_management()
        before_operators = _management_operator_counts()
        user = SystemUser.objects.select_for_update().get(pk=target_user_id)
        actor = _authorized_actor(request)
        if user.account_type != SystemUser.AccountType.STAFF:
            raise CredentialOperationError("職員アカウント以外は対象にできません。")
        _reject_staff_self_credential_operation(actor, user)
        evidence_data = _clean_evidence(evidence, require_verified_recipient=False)
        if user.credential_status == SystemUser.CredentialStatus.REVOKED and not user.has_usable_password():
            raise CredentialOperationError("認証情報は既に失効しています。")
        before = _snapshot(user)
        issuance_id = user.issuance_id
        user.set_unusable_password()
        user.credential_status = SystemUser.CredentialStatus.REVOKED
        user.temporary_expires_at = None
        user.save(update_fields=("password", "credential_status", "temporary_expires_at", "updated_at"))
        try:
            _ensure_management_operators_remain(before_operators)
        except ManagementOperationError as exc:
            raise CredentialOperationError(str(exc)) from exc
        _write_history(user, before, _snapshot(user), actor=actor, action="staff_emergency_revoke", evidence=evidence_data, issuance_id=issuance_id)
        _write_log(level=SystemLog.LogLevel.INFO, event="Staff credential revoked.", issuance_id=issuance_id, action="staff_emergency_revoke", user_id=user.pk)
    return {"issuance_id": issuance_id, "credential_status": user.credential_status}


def _family_authorized_actor(request):
    if not has_staff_permission(request, "FAMILY_ACCOUNT", "manage"):
        raise CredentialOperationError("家族・本人アカウントの管理権限がありません。")
    try:
        return SystemUser.objects.get(pk=request.user.pk)
    except Exception as exc:
        raise CredentialOperationError("操作者の権限を確認できません。") from exc


def _family_target(user, *, lock_role=False):
    from core.services.family_roles import get_valid_family_role

    if user.account_type not in {SystemUser.AccountType.FAMILY, SystemUser.AccountType.PERSON} or not user.facility_user_id:
        raise CredentialOperationError("対象の家族・本人アカウントを確認できません。")
    role = get_valid_family_role(lock=lock_role)
    if role is None or role.pk != user.permission_role_id:
        raise CredentialOperationError("No.2固定ロールまたはNo.3固定権限が不足・不整合です。認証情報操作を保留しました。")
    return role


def _family_mail_body(user, password, expires_at):
    login_url, support_contact = _email_configuration()
    parts = urlsplit(login_url)
    if parts.scheme not in {"https", "http"} or not parts.netloc:
        raise CredentialOperationError("家族・本人向けログインURLの形式を確認できません。")
    family_login_url = urlunsplit((parts.scheme, parts.netloc, "/family/login/", "", ""))
    return (
        "Project A 家族・本人向けログイン情報をお知らせします。\n\n"
        f"ログインURL: {family_login_url}\n"
        f"ログイン識別子: {user.login_identifier}\n"
        f"一時パスワード: {password}\n"
        f"有効期限: {timezone.localtime(expires_at).isoformat(timespec='minutes')}\n\n"
        "初回ログイン後、画面の案内に従ってパスワードを変更してください。\n"
        f"問い合わせ先: {support_contact}\n"
    )


def _prepare_family_credentials(request, target_user_id, evidence, *, reissue):
    evidence_data = _clean_evidence(evidence)
    _email_configuration()
    actor = _family_authorized_actor(request)
    action = "family_reissue" if reissue else "family_initial_issue"
    temporary_password = _new_temporary_password()
    issuance_id = uuid4()
    expires_at = timezone.now() + timedelta(hours=168)
    try:
        with transaction.atomic():
            user = SystemUser.objects.select_for_update().get(pk=target_user_id)
            actor = _family_authorized_actor(request)
            _family_target(user, lock_role=True)
            if evidence_data["recipient_category"] != user.account_type:
                raise CredentialOperationError("受取人区分とアカウント種別が一致しません。")
            facility_user = FacilityUser.objects.select_for_update().get(pk=user.facility_user_id)
            recipient = facility_user.contact_email.strip()
            if user.account_status != SystemUser.AccountStatus.ENABLED:
                raise CredentialOperationError("無効なアカウントには認証情報を発行できません。")
            if not recipient:
                raise CredentialOperationError("No.4窓口メールアドレスが未登録のため発行を保留しました。No.1メールは代用しません。")
            try:
                validate_email(recipient)
            except ValidationError as exc:
                raise CredentialOperationError("No.4窓口メールアドレスの形式を確認できないため発行を保留しました。") from exc
            if user.credential_status == SystemUser.CredentialStatus.PREPARING:
                raise CredentialOperationError("発行準備中です。再送せず、管理者が状態確認・失効を行ってください。")
            allowed = {SystemUser.CredentialStatus.NOT_ISSUED}
            if reissue:
                allowed |= {
                    SystemUser.CredentialStatus.TEMPORARY,
                    SystemUser.CredentialStatus.REGULAR,
                    SystemUser.CredentialStatus.REVOKED,
                }
            if user.credential_status not in allowed:
                raise CredentialOperationError("現在の認証状態ではこの発行操作を実行できません。")
            if user.credential_status == SystemUser.CredentialStatus.NOT_ISSUED and user.has_usable_password():
                raise CredentialOperationError("未発行状態に使用可能なパスワードが残っているため発行を拒否しました。")
            before = _snapshot(user)
            user.set_password(temporary_password)
            user.issuance_id = issuance_id
            user.temporary_expires_at = expires_at
            user.credential_status = SystemUser.CredentialStatus.PREPARING
            user.save(update_fields=("password", ISSUANCE_ID_KEY, "temporary_expires_at", "credential_status", "updated_at"))
            _write_history(
                user, before, _snapshot(user), actor=actor, action=action + "_prepare",
                evidence=evidence_data, issuance_id=issuance_id,
            )
            _write_log(
                level=SystemLog.LogLevel.INFO,
                event="Family/person credential issuance prepared; authentication remains unavailable.",
                issuance_id=issuance_id, action=action, user_id=user.pk,
            )
    except CredentialOperationError:
        raise
    except Exception as exc:
        raise CredentialOperationError("発行準備を確定できませんでした。メールは送信していません。") from exc
    return temporary_password, issuance_id, expires_at, recipient, evidence_data


def _mark_family_issue_failed(user_id, issuance_id, *, action, reason):
    try:
        with transaction.atomic():
            user = SystemUser.objects.select_for_update().get(pk=user_id)
            if user.issuance_id != issuance_id or user.credential_status != SystemUser.CredentialStatus.PREPARING:
                return False
            before = _snapshot(user)
            user.set_unusable_password()
            user.credential_status = SystemUser.CredentialStatus.REVOKED
            user.temporary_expires_at = None
            user.save(update_fields=("password", "credential_status", "temporary_expires_at", "updated_at"))
            _write_history(
                user, before, _snapshot(user), actor=None, action=action + "_failed_revoke",
                evidence={"reason": reason}, issuance_id=issuance_id,
            )
            _write_log(
                level=SystemLog.LogLevel.ERROR,
                event="Family/person credential email failed or became uncertain; credentials were revoked where state could be confirmed.",
                issuance_id=issuance_id, action=action, user_id=user.pk, error_type=reason,
            )
        return True
    except Exception:
        return False


def _activate_family_after_send(user_id, issuance_id, expected_email, evidence, *, action):
    with transaction.atomic():
        user = SystemUser.objects.select_for_update().get(pk=user_id)
        _family_target(user, lock_role=True)
        facility_user = FacilityUser.objects.select_for_update().get(pk=user.facility_user_id)
        if (
            user.account_status != SystemUser.AccountStatus.ENABLED
            or user.issuance_id != issuance_id
            or user.credential_status != SystemUser.CredentialStatus.PREPARING
            or user.temporary_expires_at is None
            or user.temporary_expires_at <= timezone.now()
            or facility_user.contact_email.strip() != expected_email
            or not user.has_usable_password()
        ):
            raise CredentialOperationError("送信後の対象状態・送信先が一致しないため認証を有効化しません。")
        before = _snapshot(user)
        user.credential_status = SystemUser.CredentialStatus.TEMPORARY
        user.save(update_fields=("credential_status", "updated_at"))
        _write_history(
            user, before, _snapshot(user), actor=None, action=action + "_smtp_accepted",
            evidence={**evidence, "result": "SMTP受付"}, issuance_id=issuance_id,
        )
        _write_log(
            level=SystemLog.LogLevel.INFO,
            event="SMTP accepted the family/person credential email and temporary authentication was enabled.",
            issuance_id=issuance_id, action=action, user_id=user.pk,
        )


def _send_family_and_activate(user_id, prepared, *, action):
    password, issuance_id, expires_at, recipient, evidence = prepared
    user = SystemUser.objects.get(pk=user_id)
    try:
        sent = send_mail(
            subject="Project A 家族・本人向けログイン情報",
            message=_family_mail_body(user, password, expires_at),
            from_email=settings.DEFAULT_FROM_EMAIL,
            recipient_list=[recipient],
            fail_silently=False,
        )
        if sent != 1:
            raise RuntimeError("SMTP did not accept exactly one message")
    except Exception as exc:
        _mark_family_issue_failed(user_id, issuance_id, action=action, reason=type(exc).__name__)
        raise CredentialOperationError("メール送信に失敗または結果不明のため、認証を有効化しませんでした。自動再送は行いません。") from None
    try:
        _activate_family_after_send(user_id, issuance_id, recipient, evidence, action=action)
    except Exception as exc:
        try:
            current = SystemUser.objects.get(pk=user_id)
            if current.issuance_id == issuance_id and current.credential_status == SystemUser.CredentialStatus.TEMPORARY:
                return {"issuance_id": issuance_id, "credential_status": current.credential_status}
        except Exception:
            pass
        _mark_family_issue_failed(user_id, issuance_id, action=action, reason=type(exc).__name__)
        raise CredentialOperationError("送信後のDB確定結果を確認できません。再送せず状態確認・手動失効へ移行してください。") from None
    del password
    return {"issuance_id": issuance_id, "credential_status": SystemUser.CredentialStatus.TEMPORARY}


def issue_family_credentials(request, target_user_id, evidence, *, reissue=False):
    """Issue family/person credentials only to the linked No.4 contact email."""
    action = "family_reissue" if reissue else "family_initial_issue"
    prepared = _prepare_family_credentials(request, target_user_id, evidence, reissue=reissue)
    return _send_family_and_activate(target_user_id, prepared, action=action)


def revoke_family_credentials(request, target_user_id, evidence):
    _family_authorized_actor(request)
    evidence_data = _clean_evidence(evidence)
    with transaction.atomic():
        user = SystemUser.objects.select_for_update().get(pk=target_user_id)
        actor = _family_authorized_actor(request)
        _family_target(user, lock_role=True)
        if evidence_data["recipient_category"] != user.account_type:
            raise CredentialOperationError("受取人区分とアカウント種別が一致しません。")
        if user.credential_status == SystemUser.CredentialStatus.REVOKED and not user.has_usable_password():
            raise CredentialOperationError("認証情報は既に失効しています。")
        before = _snapshot(user)
        issuance_id = user.issuance_id
        user.set_unusable_password()
        user.credential_status = SystemUser.CredentialStatus.REVOKED
        user.temporary_expires_at = None
        user.save(update_fields=("password", "credential_status", "temporary_expires_at", "updated_at"))
        _write_history(
            user, before, _snapshot(user), actor=actor, action="family_emergency_revoke",
            evidence=evidence_data, issuance_id=issuance_id,
        )
        _write_log(
            level=SystemLog.LogLevel.INFO,
            event="Family/person credential revoked.", issuance_id=issuance_id,
            action="family_emergency_revoke", user_id=user.pk,
        )
    return {"issuance_id": issuance_id, "credential_status": user.credential_status}


def find_initial_admin():
    """Find A only through the successful setup ID and its No.29 target record."""
    success_logs = list(SystemLog.objects.filter(
        source="core.initialize_facility",
        log_level=SystemLog.LogLevel.INFO,
        related_info__result="success",
    ))
    if len(success_logs) != 1:
        raise CredentialOperationError("初回セットアップ成功記録が一意に確認できません。")
    setup_id = success_logs[0].related_info.get(INITIAL_SETUP_ID_KEY)
    if not setup_id or success_logs[0].related_info.get("operation_history_count") != 97:
        raise CredentialOperationError("初回セットアップ完了記録が不整合です。")
    rows = list(OperationHistory.objects.filter(change_details__initial_setup_id=setup_id))
    admin_rows = [row for row in rows if row.target_entity == "No.1" and row.operation_type == OperationHistory.OperationType.CREATE]
    if len(rows) != 97 or len(admin_rows) != 1 or admin_rows[0].actor_type != OperationHistory.ActorType.SYSTEM or admin_rows[0].actor_id is not None:
        raise CredentialOperationError("初回管理者の対象履歴を確認できません。")
    try:
        user = SystemUser.objects.get(pk=int(admin_rows[0].target_record_id))
    except (SystemUser.DoesNotExist, TypeError, ValueError):
        raise CredentialOperationError("初回管理者の対象レコードがありません。") from None
    _validate_initial_setup(user, setup_id, rows)
    return user


def _validate_initial_setup(admin, setup_id, histories):
    from core.management.commands.initialize_facility import (
        EXPECTED_PERMISSION_COUNTS,
        OPERATION_FIELDS,
        ROLE_GENERAL,
        ROLE_MANAGER,
        ROLE_NAMES,
        ROLE_REVIEWER,
        Command as SetupCommand,
    )

    roles = list(PermissionRole.objects.filter(target_account_group=PermissionRole.AccountGroup.STAFF))
    role_map = {role.role_name: role for role in roles}
    if len(roles) != 3 or set(role_map) != set(ROLE_NAMES):
        raise CredentialOperationError("初回セットアップのロール構成が不正です。")
    if any(role.target_account_group != PermissionRole.AccountGroup.STAFF for role in roles):
        raise CredentialOperationError("初回セットアップの対象区分が不正です。")
    if role_map[ROLE_GENERAL].status != PermissionRole.Status.DISABLED or role_map[ROLE_REVIEWER].status != PermissionRole.Status.DISABLED or role_map[ROLE_MANAGER].status != PermissionRole.Status.ENABLED:
        raise CredentialOperationError("初回セットアップのロール状態が不正です。")
    permissions = list(FunctionPermission.objects.filter(
        permission_role__target_account_group=PermissionRole.AccountGroup.STAFF,
    ).select_related("permission_role"))
    if len(permissions) != 93:
        raise CredentialOperationError("初回セットアップの権限設定件数が不正です。")
    setup_command = SetupCommand()
    for role in roles:
        rows = [item for item in permissions if item.permission_role_id == role.pk]
        if len(rows) != 31:
            raise CredentialOperationError("初回セットアップの機能別権限設定が不足しています。")
        counts = {"ALLOW": 0, "DENY": 0, "NOT_APPLICABLE": 0}
        for item in rows:
            expected = setup_command._permission_values(role.role_name, item.business_function)
            for field in OPERATION_FIELDS:
                value = getattr(item, field)
                if value != expected[field]:
                    raise CredentialOperationError("初回セットアップの651権限値が不整合です。")
                counts[value] = counts.get(value, 0) + 1
        expected_counts = EXPECTED_PERMISSION_COUNTS[role.role_name]
        if any(counts.get(key, 0) != value for key, value in expected_counts.items()):
            raise CredentialOperationError("初回セットアップの権限集計が不整合です。")
    if SystemUser.objects.count() != 1 or admin.permission_role_id != role_map[ROLE_MANAGER].pk or not _eligible_staff(admin):
        raise CredentialOperationError("初回管理者が唯一の有効な施設管理者ではありません。")
    manager_permissions = {row.business_function: row for row in permissions if row.permission_role_id == role_map[ROLE_MANAGER].pk}
    for feature in ("STAFF_ACCOUNT", "ROLE_MANAGE"):
        if getattr(manager_permissions[feature], "manage_permission") != FunctionPermission.PermissionValue.ALLOW:
            raise CredentialOperationError("初回管理者の管理権限が不足しています。")
    if any(row.actor_type != OperationHistory.ActorType.SYSTEM or row.actor_id is not None for row in histories):
        raise CredentialOperationError("初回セットアップの監査履歴が不整合です。")
    if Counter(row.target_entity for row in histories) != Counter({"No.1": 1, "No.2": 3, "No.3": 93}):
        raise CredentialOperationError("初回セットアップ履歴の対象件数が不整合です。")
    expected_targets = {
        ("No.1", str(admin.pk)),
        *(('No.2', str(role.pk)) for role in roles),
        *(('No.3', str(permission.pk)) for permission in permissions),
    }
    if {(row.target_entity, row.target_record_id) for row in histories} != expected_targets:
        raise CredentialOperationError("初回セットアップ履歴と登録対象の対応が不整合です。")
    successful_setup_logs = SystemLog.objects.filter(
        source="core.initialize_facility",
        log_level=SystemLog.LogLevel.INFO,
        related_info__initial_setup_id=setup_id,
        related_info__result="success",
        related_info__operation_history_count=97,
    )
    if successful_setup_logs.count() != 1:
        raise CredentialOperationError("初回セットアップのNo.30完了ログが不整合です。")


def _has_regular_credential_history(user):
    rows = list(
        OperationHistory.objects.filter(target_entity="No.1", target_record_id=str(user.pk)).order_by("operated_at", "pk")
    )
    setup_rows = [row for row in rows if isinstance(row.change_details, dict) and row.change_details.get(INITIAL_SETUP_ID_KEY)]
    if len(setup_rows) != 1 or setup_rows[0].operation_type != OperationHistory.OperationType.CREATE:
        raise CredentialOperationError("初回管理者の認証状態履歴が不足または不整合です。")
    setup_after = setup_rows[0].change_details.get("after")
    if not isinstance(setup_after, dict) or setup_after.get("credential_status") != SystemUser.CredentialStatus.NOT_ISSUED:
        raise CredentialOperationError("初期状態の監査履歴が不整合です。")
    last_status = SystemUser.CredentialStatus.NOT_ISSUED
    ever_regular = False
    for row in rows:
        if row.pk == setup_rows[0].pk:
            continue
        details = row.change_details
        before = details.get("before") if isinstance(details, dict) else None
        after = details.get("after") if isinstance(details, dict) else None
        if (
            not isinstance(before, dict)
            or not isinstance(after, dict)
            or before.get("credential_status") != last_status
            or after.get("credential_status") not in SystemUser.CredentialStatus.values
        ):
            raise CredentialOperationError("初回管理者の認証状態履歴を連続して確認できません。")
        last_status = after["credential_status"]
        if last_status == SystemUser.CredentialStatus.REGULAR:
            ever_regular = True
    if last_status != user.credential_status:
        raise CredentialOperationError("現在状態と初回管理者の監査履歴が一致しません。")
    return ever_regular or user.credential_status == SystemUser.CredentialStatus.REGULAR


def _assert_initial_recovery(user):
    # The setup-created No.1 record is the only A candidate, and the full setup
    # audit is rechecked before every privileged recovery action.
    find_initial_admin()
    if _has_regular_credential_history(user):
        raise CredentialOperationError("通常認証可能への到達履歴があるため初期復旧例外を適用できません。")


def revoke_initial_admin_credentials(evidence):
    evidence_data = _clean_evidence(evidence)
    user = find_initial_admin()
    _assert_initial_recovery(user)
    with transaction.atomic():
        user = SystemUser.objects.select_for_update().get(pk=user.pk)
        if _has_regular_credential_history(user):
            raise CredentialOperationError("通常認証可能への到達履歴があるため初期復旧例外を適用できません。")
        if user.credential_status == SystemUser.CredentialStatus.REVOKED and not user.has_usable_password():
            raise CredentialOperationError("認証情報は既に失効しています。")
        if user.credential_status not in {SystemUser.CredentialStatus.PREPARING, SystemUser.CredentialStatus.TEMPORARY, SystemUser.CredentialStatus.REVOKED}:
            raise CredentialOperationError("初期復旧として失効できる認証状態ではありません。")
        before = _snapshot(user)
        issuance_id = user.issuance_id
        user.set_unusable_password()
        user.credential_status = SystemUser.CredentialStatus.REVOKED
        user.temporary_expires_at = None
        user.save(update_fields=("password", "credential_status", "temporary_expires_at", "updated_at"))
        _write_history(user, before, _snapshot(user), actor=None, action="initial_admin_manual_revoke", evidence=evidence_data, issuance_id=issuance_id, initial=True)
        _write_log(level=SystemLog.LogLevel.INFO, event="Initial admin credential manually revoked by maintenance operation.", issuance_id=issuance_id, action="initial_admin_manual_revoke", user_id=user.pk)
    return {"issuance_id": issuance_id, "credential_status": user.credential_status}


def issue_initial_admin_credentials(evidence, *, reissue=False):
    _clean_evidence(evidence)
    user = find_initial_admin()
    _assert_initial_recovery(user)
    if reissue and user.credential_status != SystemUser.CredentialStatus.REVOKED:
        raise CredentialOperationError("初回管理者の再発行前に残存認証情報を手動失効してください。")
    if not reissue and user.credential_status != SystemUser.CredentialStatus.NOT_ISSUED:
        raise CredentialOperationError("初回発行には未発行状態が必要です。")
    prepared = _prepare(
        user.pk,
        actor=None,
        evidence=evidence,
        action="initial_admin_reissue" if reissue else "initial_admin_issue",
        initial=True,
        allow_reissue=reissue,
    )
    return _send_and_activate(
        user.pk,
        prepared,
        action="initial_admin_reissue" if reissue else "initial_admin_issue",
        initial=True,
    )


def initial_admin_status():
    user = find_initial_admin()
    _assert_initial_recovery(user)
    return {"system_user_id": user.pk, "credential_status": user.credential_status, "temporary_expires_at": user.temporary_expires_at, "issuance_id": user.issuance_id}
