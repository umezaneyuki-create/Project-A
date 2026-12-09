"""Safe A-4 registration and lifecycle operations for family/person accounts."""

import re
import secrets
from datetime import timedelta

from django.db import IntegrityError, transaction
from django.utils import timezone

from core.models import FacilityUser, OperationHistory, PermissionRole, SystemUser
from core.services.facility_user_management import derive_facility_user_status
from core.services.family_roles import FAMILY_ROLE_NAME, get_valid_family_role
from core.services.staff_permissions import has_staff_permission


LOGIN_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"
REGISTRABLE_FACILITY_STATES = {"利用開始前", "利用中", "休止"}
FAMILY_ACCOUNT_TYPES = {SystemUser.AccountType.FAMILY, SystemUser.AccountType.PERSON}


class FamilyAccountError(Exception):
    """A family-account operation was refused or could not be confirmed."""


def _authorized_actor(request, operation):
    if not has_staff_permission(request, "FAMILY_ACCOUNT", operation):
        raise FamilyAccountError("家族・本人アカウントの操作権限がありません。")
    try:
        return SystemUser.objects.get(pk=request.user.pk)
    except Exception as exc:
        raise FamilyAccountError("操作者を確認できません。") from exc


def _valid_role(*, lock=False):
    role = get_valid_family_role(lock=lock)
    if role is None:
        raise FamilyAccountError(
            f"No.2固定ロール「{FAMILY_ROLE_NAME}」またはNo.3固定権限が不足・無効・不整合です。管理者へ連絡してください。"
        )
    return role


def _record_history(*, actor, user, operation, before, after):
    OperationHistory.objects.create(
        target_entity="No.1",
        target_record_id=str(user.pk),
        operation_type=operation,
        actor_type=OperationHistory.ActorType.SYSTEM_USER,
        actor=actor,
        operated_at=timezone.now(),
        change_details={"before": before, "after": after},
    )


def _identifier():
    return "PA-" + "".join(secrets.choice(LOGIN_ALPHABET) for _ in range(12))


def register_family_account(request, facility_user_id, values):
    """Create No.1 once for a registrable No.4; never copy No.4 contact data."""
    account_type = values.get("account_type")
    if account_type not in FAMILY_ACCOUNT_TYPES:
        raise FamilyAccountError("家族または本人を選択してください。")
    full_name = values.get("full_name", "").strip()
    if not full_name:
        raise FamilyAccountError("氏名を入力してください。")
    user_relationship = "本人" if account_type == SystemUser.AccountType.PERSON else values.get("user_relationship", "").strip()
    phone = values.get("phone", "").strip()
    if len(phone) > 13 or not re.fullmatch(r"[0-9-]*", phone):
        raise FamilyAccountError("電話番号は半角数字とハイフン13文字以内で入力してください。")

    for _attempt in range(5):
        login_identifier = _identifier()
        try:
            with transaction.atomic():
                actor = _authorized_actor(request, "create")
                try:
                    facility_user = FacilityUser.objects.select_for_update().get(pk=facility_user_id)
                except FacilityUser.DoesNotExist as exc:
                    raise FamilyAccountError("対象の施設利用者を確認できません。") from exc
                if derive_facility_user_status(facility_user) not in REGISTRABLE_FACILITY_STATES:
                    raise FamilyAccountError("利用終了の施設利用者にはアカウントを登録できません。")
                if SystemUser.objects.select_for_update().filter(facility_user=facility_user).exists():
                    raise FamilyAccountError("この施設利用者には既にアカウントが登録されています。無効状態でも重複登録できません。")
                role = _valid_role(lock=True)
                user = SystemUser.objects.create_user(
                    login_identifier=login_identifier,
                    permission_role=role,
                    facility_user=facility_user,
                    full_name=full_name,
                    name_kana=values.get("name_kana", "").strip(),
                    account_type=account_type,
                    position="",
                    email=values.get("email", "").strip(),
                    phone=phone,
                    user_relationship=user_relationship,
                    account_status=SystemUser.AccountStatus.ENABLED,
                    auto_disable_setting=SystemUser.AutoDisableSetting.UNDETERMINED,
                    auto_disable_grace_days=None,
                    auto_disable_exempt=False,
                    credential_status=SystemUser.CredentialStatus.NOT_ISSUED,
                    temporary_expires_at=None,
                    issuance_id=None,
                )
                _record_history(
                    actor=actor,
                    user=user,
                    operation=OperationHistory.OperationType.CREATE,
                    before=None,
                    after={
                        "account_type": user.account_type,
                        "full_name": user.full_name,
                        "name_kana": user.name_kana,
                        "user_relationship": user.user_relationship,
                        "login_identifier": user.login_identifier,
                        "email": user.email,
                        "phone": user.phone,
                        "account_status": user.account_status,
                        "credential_status": user.credential_status,
                        "permission_role": role.role_name,
                        "auto_disable_setting": user.auto_disable_setting,
                        "auto_disable_grace_days": None,
                        "auto_disable_exempt": False,
                    },
                )
                return user
        except IntegrityError as exc:
            if SystemUser.objects.filter(login_identifier=login_identifier).exists():
                continue
            if SystemUser.objects.filter(facility_user_id=facility_user_id).exists():
                raise FamilyAccountError("この施設利用者には既にアカウントが登録されています。") from exc
            raise FamilyAccountError("アカウントと登録履歴を一体確定できませんでした。変更は保存されていません。") from exc
        except FamilyAccountError:
            raise
        except Exception as exc:
            raise FamilyAccountError("アカウントと登録履歴を一体確定できませんでした。変更は保存されていません。") from exc
    raise FamilyAccountError("一意なログイン識別子を生成できませんでした。再操作してください。")


def deadline_access_stopped(account, facility_user, *, as_of=None):
    as_of = as_of or timezone.localdate()
    if (
        account.account_type not in FAMILY_ACCOUNT_TYPES
        or account.account_status != SystemUser.AccountStatus.ENABLED
        or account.auto_disable_exempt
        or account.auto_disable_setting != SystemUser.AutoDisableSetting.ON
        or account.auto_disable_grace_days is None
        or facility_user.start_date is None
        or facility_user.end_date is None
    ):
        return False
    expiry_date = facility_user.end_date + timedelta(days=account.auto_disable_grace_days)
    return as_of > expiry_date


def family_login_state_valid(account, facility_user, *, as_of=None):
    """Fail-closed No.1/No.2/No.3/No.4 and DEC-064 access check for login/session use.

    Facility utilization labels (pre-start, suspended, ended) do not themselves
    deny access. Only a disabled No.1 or a valid DEC-064 deadline can do so.
    """
    as_of = as_of or timezone.localdate()
    if (
        account.account_type not in FAMILY_ACCOUNT_TYPES
        or account.account_status != SystemUser.AccountStatus.ENABLED
        or account.facility_user_id is None
        or facility_user is None
        or facility_user.pk != account.facility_user_id
    ):
        return False
    role = get_valid_family_role()
    if role is None or role.pk != account.permission_role_id:
        return False

    start_date = facility_user.start_date
    end_date = facility_user.end_date
    if end_date is not None and (start_date is None or end_date < start_date):
        return False

    if account.auto_disable_exempt:
        return True
    if end_date is None:
        # Before a contract end is fixed, the individual setting must remain
        # undetermined; a saved ON/OFF choice without an end date is inconsistent.
        return account.auto_disable_setting == SystemUser.AutoDisableSetting.UNDETERMINED
    if account.auto_disable_setting == SystemUser.AutoDisableSetting.OFF:
        return True
    if account.auto_disable_setting != SystemUser.AutoDisableSetting.ON:
        return False
    if account.auto_disable_grace_days is None or not 1 <= account.auto_disable_grace_days <= 365:
        return False
    return not deadline_access_stopped(account, facility_user, as_of=as_of)


def list_family_account_rows(filters=None):
    """Return one row per facility user, optionally filtered by validated inputs."""
    accounts = {
        account.facility_user_id: account
        for account in SystemUser.objects.filter(
            account_type__in=FAMILY_ACCOUNT_TYPES,
            facility_user__isnull=False,
        ).select_related("facility_user", "permission_role")
    }
    rows = []
    for facility_user in FacilityUser.objects.order_by("name_kana", "pk"):
        account = accounts.get(facility_user.pk)
        status = derive_facility_user_status(facility_user)
        stopped = bool(account and deadline_access_stopped(account, facility_user))
        if filters is not None:
            if status not in filters["statuses"]:
                continue
            if any(needle and needle.casefold() not in (value or "").casefold() for needle, value in (
                (filters["facility_name"], facility_user.full_name),
                (filters["facility_kana"], facility_user.name_kana),
                (filters["account_name"], account.full_name if account else ""),
            )):
                continue
            registration = filters["registration"]
            if (registration == "registered" and not account) or (registration == "unregistered" and account):
                continue
            if filters["account_types"] and (not account or account.account_type not in filters["account_types"]):
                continue
            if filters["account_states"] and (not account or account.account_status not in filters["account_states"]):
                continue
            if filters["deadline_only"] and not stopped:
                continue
        rows.append({
            "facility_user": facility_user,
            "facility_status": status,
            "account": account,
            "deadline_stopped": stopped,
        })
    if filters and filters["kana_order"] == "desc":
        rows.sort(key=lambda row: (row["facility_user"].name_kana, row["facility_user"].pk), reverse=True)
    return rows


def change_family_account_status(request, account_id, *, action, reason=""):
    if action not in {"stop", "reactivate"}:
        raise FamilyAccountError("操作内容を確認してください。")
    reason = reason.strip()
    if action == "reactivate" and not reason:
        raise FamilyAccountError("再有効化の理由を入力してください。")
    with transaction.atomic():
        actor = _authorized_actor(request, "manage")
        try:
            user = SystemUser.objects.select_for_update().get(pk=account_id)
        except SystemUser.DoesNotExist as exc:
            raise FamilyAccountError("対象アカウントを確認できません。") from exc
        if user.account_type not in FAMILY_ACCOUNT_TYPES or user.facility_user_id is None:
            raise FamilyAccountError("家族・本人アカウントではありません。")
        role = _valid_role(lock=True)
        if user.permission_role_id != role.pk:
            raise FamilyAccountError("対象アカウントの固定ロールが不整合のため変更を保留しました。")
        facility_user = FacilityUser.objects.select_for_update().get(pk=user.facility_user_id)
        if derive_facility_user_status(facility_user) != "利用終了":
            raise FamilyAccountError("施設利用者が利用終了状態ではないため変更できません。")
        if facility_user.start_date is None:
            raise FamilyAccountError("初回利用前の取りやめは手動再有効化の対象外です。")

        before = {
            "account_status": user.account_status,
            "auto_disable_exempt": user.auto_disable_exempt,
        }
        if action == "stop":
            if user.account_status != SystemUser.AccountStatus.ENABLED:
                raise FamilyAccountError("有効なアカウントだけ手動停止できます。")
            user.account_status = SystemUser.AccountStatus.DISABLED
            details = {
                "action": "manual_stop_after_facility_end",
                "reason": "利用終了に伴う手動停止",
                "before": before,
                "after": {"account_status": user.account_status, "auto_disable_exempt": user.auto_disable_exempt},
            }
        else:
            eligible = (
                user.account_status == SystemUser.AccountStatus.DISABLED
                or (user.account_status == SystemUser.AccountStatus.ENABLED and deadline_access_stopped(user, facility_user))
            )
            if not eligible:
                raise FamilyAccountError("無効または利用期限でアクセス停止中のアカウントではありません。")
            user.account_status = SystemUser.AccountStatus.ENABLED
            user.auto_disable_exempt = True
            details = {
                "action": "manual_reactivate_after_facility_end",
                "reason": reason,
                "before": before,
                "after": {"account_status": user.account_status, "auto_disable_exempt": user.auto_disable_exempt},
            }
        user.save(update_fields=("account_status", "auto_disable_exempt", "updated_at"))
        OperationHistory.objects.create(
            target_entity="No.1",
            target_record_id=str(user.pk),
            operation_type=OperationHistory.OperationType.STATUS_CHANGE,
            actor_type=OperationHistory.ActorType.SYSTEM_USER,
            actor=actor,
            operated_at=timezone.now(),
            change_details=details,
        )
        return user
