"""Owner-scoped draft and single-recipient message operations for No.28/33/34."""

from collections import OrderedDict
from types import SimpleNamespace

from django.db import DatabaseError, IntegrityError, connection, transaction
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from core.models import (
    ContactMessage,
    ContactMessageDraft,
    ContactMessageDraftRecipient,
    FacilityUser,
    FunctionPermission,
    Notebook,
    OperationHistory,
    PermissionRole,
    SystemUser,
)
from core.services.family_accounts import family_login_state_valid
from core.services.family_roles import FAMILY_ROLE_NAME, get_valid_family_role
from core.services.notebooks import NotebookOperationError, get_published_display
from core.services.staff_permissions import has_staff_permission


class ContactMessageError(Exception):
    """An invalid, unauthorized, or failed contact-message operation."""


def _require_postgres():
    if connection.vendor != "postgresql":
        raise ContactMessageError("メッセージ処理にはPostgreSQLの排他制御が必要です。")


def _current_actor(request, operation):
    request_user = getattr(request, "user", None)
    if not getattr(request_user, "is_authenticated", False) or request_user.pk is None:
        raise ContactMessageError("認証状態を確認できません。")
    try:
        actors = SystemUser.objects.select_related("facility_user", "permission_role")
        if operation != "view":
            actors = actors.select_for_update(of=("self",))
        actor = actors.get(pk=request_user.pk)
    except SystemUser.DoesNotExist as exc:
        raise ContactMessageError("操作アカウントを確認できません。") from exc

    if actor.account_type == SystemUser.AccountType.STAFF:
        if not has_staff_permission(request, "MESSAGE_MANAGE", operation):
            raise ContactMessageError("連絡メッセージの操作権限がありません。")
        if (actor.account_status != SystemUser.AccountStatus.ENABLED
                or actor.credential_status != SystemUser.CredentialStatus.REGULAR
                or actor.permission_role.target_account_group != PermissionRole.AccountGroup.STAFF
                or actor.permission_role.status != PermissionRole.Status.ENABLED):
            raise ContactMessageError("操作アカウントが有効ではありません。")
        return actor

    if actor.account_type not in {SystemUser.AccountType.FAMILY, SystemUser.AccountType.PERSON}:
        raise ContactMessageError("アカウント種別を確認できません。")
    role = get_valid_family_role()
    allowed = FunctionPermission.objects.filter(
        permission_role_id=actor.permission_role_id,
        business_function="MESSAGE_MANAGE",
        **{f"{operation}_permission": FunctionPermission.PermissionValue.ALLOW},
    ).exists()
    if (role is None or actor.permission_role_id != role.pk or not allowed
            or actor.facility_user_id is None
            or actor.credential_status != SystemUser.CredentialStatus.REGULAR
            or not family_login_state_valid(actor, actor.facility_user)):
        raise ContactMessageError("家族・本人の操作条件を確認できません。")
    return actor


def _family_recipient(facility_user):
    try:
        account = SystemUser.objects.select_for_update(of=("self",)).select_related(
            "permission_role", "facility_user"
        ).get(facility_user_id=facility_user.pk,
              account_type__in=(SystemUser.AccountType.FAMILY, SystemUser.AccountType.PERSON))
    except SystemUser.DoesNotExist as exc:
        raise ContactMessageError("宛先の家族・本人アカウントがありません。") from exc
    role = get_valid_family_role(lock=True)
    if (role is None or account.permission_role_id != role.pk
            or account.credential_status != SystemUser.CredentialStatus.REGULAR
            or not family_login_state_valid(account, facility_user)):
        raise ContactMessageError("宛先アカウントが送信可能な状態ではありません。")
    return account


def _target_for_actor(actor, facility_user_id):
    if actor.account_type in {SystemUser.AccountType.FAMILY, SystemUser.AccountType.PERSON}:
        if facility_user_id not in (None, actor.facility_user_id):
            raise ContactMessageError("自身に紐づく施設利用者以外は宛先にできません。")
        return actor.facility_user
    if facility_user_id is None:
        raise ContactMessageError("宛先の施設利用者を指定してください。")
    try:
        return FacilityUser.objects.select_for_update().get(pk=facility_user_id)
    except FacilityUser.DoesNotExist as exc:
        raise ContactMessageError("宛先の施設利用者を確認できません。") from exc


def _source_for_draft(actor, *, notebook_id, reply_to_message_id, recipient_id):
    if notebook_id is not None and reply_to_message_id is not None:
        raise ContactMessageError("返信元の連絡帳とメッセージは同時に指定できません。")
    if notebook_id is not None:
        if actor.account_type not in {SystemUser.AccountType.FAMILY, SystemUser.AccountType.PERSON}:
            raise ContactMessageError("連絡帳への直接返信は家族・本人からのみ作成できます。")
        try:
            notebook = Notebook.objects.select_for_update().get(pk=notebook_id)
        except Notebook.DoesNotExist as exc:
            raise ContactMessageError("返信元の連絡帳を確認できません。") from exc
        if (notebook.facility_user_id != actor.facility_user_id
                or notebook.notebook_status != Notebook.Status.PUBLISHED):
            raise ContactMessageError("自身の公開済み連絡帳だけに返信できます。")
        try:
            get_published_display(notebook)
        except NotebookOperationError as exc:
            raise ContactMessageError("公開済み連絡帳の表示内容を確認できません。") from exc
        return notebook, None, notebook.facility_user_id
    if reply_to_message_id is not None:
        try:
            source = ContactMessage.objects.select_for_update().select_related("sender").get(
                pk=reply_to_message_id
            )
        except ContactMessage.DoesNotExist as exc:
            raise ContactMessageError("返信元メッセージを確認できません。") from exc
        if recipient_id not in (None, source.facility_user_id):
            raise ContactMessageError("返信元メッセージと宛先が一致しません。")
        if actor.account_type == SystemUser.AccountType.STAFF:
            if source.sender.account_type not in {SystemUser.AccountType.FAMILY, SystemUser.AccountType.PERSON}:
                raise ContactMessageError("家族・本人からのメッセージだけに返信できます。")
        else:
            if source.sender.account_type != SystemUser.AccountType.STAFF:
                raise ContactMessageError("職員からのメッセージだけに返信できます。")
            if source.hidden_by_family:
                raise ContactMessageError("本人側で非表示になったメッセージには返信できません。")
        return None, source, source.facility_user_id
    return None, None, recipient_id


def _write_history(*, entity, record_id, actor, operation, before, after):
    OperationHistory.objects.create(
        target_entity=entity,
        target_record_id=str(record_id),
        operation_type=operation,
        actor_type=OperationHistory.ActorType.SYSTEM_USER,
        actor=actor,
        operated_at=timezone.now(),
        change_details={"before": before, "after": after},
    )


def _draft_snapshot(draft, recipient_ids):
    # No.29 tracks state and links without duplicating private message text.
    return {
        "author_id": draft.author_id,
        "notebook_id": draft.notebook_id,
        "reply_to_message_id": draft.reply_to_message_id,
        "content_length": len(draft.content or ""),
        "recipient_facility_user_ids": sorted(recipient_ids),
    }


def create_message_draft(
    request,
    *,
    content="",
    facility_user_id=None,
    facility_user_ids=None,
    notebook_id=None,
    reply_to_message_id=None,
):
    """Create an explicitly saved draft with one or more staff recipients."""
    _require_postgres()
    if not isinstance(content, str):
        raise ContactMessageError("下書き内容を確認してください。")
    try:
        with transaction.atomic():
            actor = _current_actor(request, "create")
            notebook, source, recipient_id = _source_for_draft(
                actor, notebook_id=notebook_id,
                reply_to_message_id=reply_to_message_id,
                recipient_id=facility_user_id,
            )
            if actor.account_type == SystemUser.AccountType.STAFF and facility_user_ids is not None:
                recipient_ids = list(facility_user_ids)
            else:
                recipient_ids = [recipient_id] if recipient_id is not None else []
            if actor.account_type != SystemUser.AccountType.STAFF:
                if recipient_ids != [actor.facility_user_id]:
                    raise ContactMessageError("家族・本人の宛先は自身の施設利用者1名に限られます。")
            if not recipient_ids or any(not isinstance(value, int) or value < 1 for value in recipient_ids):
                raise ContactMessageError("宛先を指定してください。")
            if len(recipient_ids) != len(set(recipient_ids)):
                raise ContactMessageError("宛先が重複しています。")
            if (len(recipient_ids) > 1
                    and (not actor.account_type == SystemUser.AccountType.STAFF
                         or notebook is not None or source is not None)):
                raise ContactMessageError("複数宛先は職員の新規連絡だけに指定できます。")
            recipients = [_target_for_actor(actor, value) for value in recipient_ids]
            if len(recipients) > 1:
                for recipient in recipients:
                    _sendable_recipient(actor, recipient)
            draft = ContactMessageDraft.objects.create(
                author=actor, notebook=notebook, reply_to_message=source,
                content=content, created_at=timezone.now(), last_updated_at=timezone.now(),
            )
            links = [ContactMessageDraftRecipient.objects.create(draft=draft, facility_user=recipient)
                     for recipient in recipients]
            _write_history(
                entity="No.33", record_id=draft.pk, actor=actor,
                operation=OperationHistory.OperationType.CREATE,
                before=None, after=_draft_snapshot(draft, recipient_ids),
            )
            for link in links:
                _write_history(
                    entity="No.34", record_id=link.pk, actor=actor,
                    operation=OperationHistory.OperationType.RELATION_ADD,
                    before=None, after={"draft_id": draft.pk,
                                        "facility_user_id": link.facility_user_id},
                )
            return draft
    except ContactMessageError:
        raise
    except (IntegrityError, DatabaseError) as exc:
        raise ContactMessageError("下書きを一体保存できませんでした。変更は保存されていません。") from exc


def get_message_draft(request, draft_id):
    _require_postgres()
    actor = _current_actor(request, "view")
    try:
        return ContactMessageDraft.objects.prefetch_related("recipients").get(
            pk=draft_id, author_id=actor.pk
        )
    except ContactMessageDraft.DoesNotExist as exc:
        raise ContactMessageError("下書きを確認できません。") from exc


def update_message_draft(
    request, draft_id, *, content, facility_user_id=None, facility_user_ids=None,
    expected_last_updated_at=None,
):
    _require_postgres()
    if not isinstance(content, str):
        raise ContactMessageError("下書き内容を確認してください。")
    try:
        with transaction.atomic():
            actor = _current_actor(request, "edit")
            try:
                draft = ContactMessageDraft.objects.select_for_update(of=("self",)).select_related(
                    "notebook", "reply_to_message"
                ).get(pk=draft_id, author_id=actor.pk)
            except ContactMessageDraft.DoesNotExist as exc:
                raise ContactMessageError("下書きを確認できません。") from exc
            if expected_last_updated_at is not None:
                expected = (parse_datetime(expected_last_updated_at)
                            if isinstance(expected_last_updated_at, str)
                            else expected_last_updated_at)
                if expected is None or timezone.is_naive(expected):
                    raise ContactMessageError("下書きの更新情報を確認できません。画面を再読み込みしてください。")
                if expected != draft.last_updated_at:
                    raise ContactMessageError("別の画面で下書きが更新されています。最新内容を確認してください。")
            links = list(ContactMessageDraftRecipient.objects.select_for_update()
                         .filter(draft=draft).order_by("facility_user_id"))
            old_recipient_ids = [link.facility_user_id for link in links]
            if not old_recipient_ids:
                raise ContactMessageError("下書きの宛先を確認できません。")
            if facility_user_ids is not None:
                next_recipient_ids = list(facility_user_ids)
            elif facility_user_id is not None:
                next_recipient_ids = [facility_user_id]
            else:
                next_recipient_ids = old_recipient_ids
            if (not next_recipient_ids
                    or any(not isinstance(value, int) or value < 1 for value in next_recipient_ids)
                    or len(next_recipient_ids) != len(set(next_recipient_ids))):
                raise ContactMessageError("1名以上の宛先を指定してください。")
            if (len(next_recipient_ids) > 1
                    and (draft.notebook_id is not None or draft.reply_to_message_id is not None)):
                raise ContactMessageError("返信下書きの宛先は1名に限られます。")
            if draft.notebook_id or draft.reply_to_message_id:
                if next_recipient_ids != old_recipient_ids:
                    raise ContactMessageError("返信下書きの宛先は変更できません。")
            prior_group_success = ContactMessage.objects.filter(
                sender_id=actor.pk, broadcast_group_id=str(draft.pk),
            ).exists()
            next_recipient_ids = sorted(next_recipient_ids)
            old_recipient_ids = sorted(old_recipient_ids)
            if prior_group_success and (
                content != (draft.content or "") or next_recipient_ids != old_recipient_ids
            ):
                raise ContactMessageError("一部送信済みの下書きは本文・宛先を変更できません。")
            recipients = [_target_for_actor(actor, value) for value in next_recipient_ids]
            if len(next_recipient_ids) > 1:
                for recipient in recipients:
                    if recipient.pk not in old_recipient_ids:
                        _sendable_recipient(actor, recipient)
            if (expected_last_updated_at is not None
                    and content == (draft.content or "")
                    and old_recipient_ids == next_recipient_ids):
                return draft
            before = _draft_snapshot(draft, old_recipient_ids)
            draft.content = content
            draft.last_updated_at = timezone.now()
            draft.save(update_fields=("content", "last_updated_at"))
            remove_links = [link for link in links
                            if link.facility_user_id not in next_recipient_ids]
            add_recipients = [recipient for recipient in recipients
                              if recipient.pk not in old_recipient_ids]
            for old_link in remove_links:
                _write_history(
                    entity="No.34", record_id=old_link.pk, actor=actor,
                    operation=OperationHistory.OperationType.RELATION_DELETE,
                    before={"draft_id": draft.pk,
                            "facility_user_id": old_link.facility_user_id}, after=None,
                )
                old_link.delete()
            for recipient in add_recipients:
                new_link = ContactMessageDraftRecipient.objects.create(
                    draft=draft, facility_user=recipient,
                )
                _write_history(
                    entity="No.34", record_id=new_link.pk, actor=actor,
                    operation=OperationHistory.OperationType.RELATION_ADD,
                    before=None, after={"draft_id": draft.pk, "facility_user_id": recipient.pk},
                )
            _write_history(
                entity="No.33", record_id=draft.pk, actor=actor,
                operation=OperationHistory.OperationType.UPDATE,
                before=before, after=_draft_snapshot(draft, next_recipient_ids),
            )
            return draft
    except ContactMessageError:
        raise
    except (IntegrityError, DatabaseError) as exc:
        raise ContactMessageError("下書きを一体更新できませんでした。変更は保存されていません。") from exc


def delete_message_draft(request, draft_id):
    _require_postgres()
    try:
        with transaction.atomic():
            actor = _current_actor(request, "delete")
            try:
                draft = ContactMessageDraft.objects.select_for_update().get(pk=draft_id, author_id=actor.pk)
            except ContactMessageDraft.DoesNotExist as exc:
                raise ContactMessageError("下書きを確認できません。") from exc
            if ContactMessage.objects.filter(
                sender_id=actor.pk, broadcast_group_id=str(draft.pk),
            ).exists():
                raise ContactMessageError("一部送信済みの下書きは削除できません。未送信宛先を再送してください。")
            links = list(ContactMessageDraftRecipient.objects.select_for_update().filter(draft=draft))
            before = _draft_snapshot(draft, [link.facility_user_id for link in links])
            for link in links:
                _write_history(
                    entity="No.34", record_id=link.pk, actor=actor,
                    operation=OperationHistory.OperationType.RELATION_DELETE,
                    before={"draft_id": draft.pk, "facility_user_id": link.facility_user_id}, after=None,
                )
                link.delete()
            _write_history(
                entity="No.33", record_id=draft.pk, actor=actor,
                operation=OperationHistory.OperationType.DELETE, before=before, after=None,
            )
            draft.delete()
    except ContactMessageError:
        raise
    except (IntegrityError, DatabaseError) as exc:
        raise ContactMessageError("下書きを削除できませんでした。変更は取り消されました。") from exc


def _sendable_recipient(actor, facility_user):
    if actor.account_type == SystemUser.AccountType.STAFF:
        return _family_recipient(facility_user)
    if facility_user.pk != actor.facility_user_id:
        raise ContactMessageError("自身に紐づく施設利用者以外へ送信できません。")
    if actor.account_status != SystemUser.AccountStatus.ENABLED:
        raise ContactMessageError("アカウントが有効ではありません。")
    return actor


def send_message_draft(request, draft_id):
    """Atomically create one No.28 message, audit it, and consume the draft."""
    _require_postgres()
    try:
        with transaction.atomic():
            actor = _current_actor(request, "create")
            try:
                draft = ContactMessageDraft.objects.select_for_update(of=("self",)).select_related(
                    "notebook", "reply_to_message__sender"
                ).get(pk=draft_id, author_id=actor.pk)
            except ContactMessageDraft.DoesNotExist as exc:
                raise ContactMessageError("送信可能な下書きがありません。") from exc
            links = list(ContactMessageDraftRecipient.objects.select_for_update()
                         .select_related("facility_user").filter(draft=draft))
            if ContactMessage.objects.filter(
                sender_id=actor.pk, broadcast_group_id=str(draft.pk),
            ).exists():
                raise ContactMessageError("一部送信済みの下書きは個別送信できません。未送信宛先を一斉送信として再送してください。")
            if len(links) != 1:
                raise ContactMessageError("25-1では宛先が1名の下書きだけ送信できます。")
            if not isinstance(draft.content, str) or not draft.content.strip():
                raise ContactMessageError("送信する本文を入力してください。")
            recipient = links[0].facility_user
            _sendable_recipient(actor, recipient)
            notebook, source, source_recipient_id = _source_for_draft(
                actor, notebook_id=draft.notebook_id,
                reply_to_message_id=draft.reply_to_message_id,
                recipient_id=recipient.pk,
            )
            if source_recipient_id != recipient.pk:
                raise ContactMessageError("返信元と下書き宛先が一致しません。")
            now = timezone.now()
            family_sender = actor.account_type in {SystemUser.AccountType.FAMILY, SystemUser.AccountType.PERSON}
            direct_notebook_reply = notebook is not None
            message = ContactMessage.objects.create(
                facility_user=recipient,
                sender=actor,
                notebook=notebook,
                reply_to_message=source,
                message_type=(ContactMessage.MessageType.NOTEBOOK_REPLY
                             if direct_notebook_reply else ContactMessage.MessageType.GENERAL),
                content=draft.content.strip(),
                response_status=(ContactMessage.ResponseStatus.UNHANDLED if family_sender else None),
                confirmation_status=(None if family_sender else ContactMessage.ConfirmationStatus.UNCONFIRMED),
                confirmed_at=None,
                hidden_by_family=False,
                sent_at=now,
                broadcast_group_id=None,
            )
            _write_history(
                entity="No.28", record_id=message.pk, actor=actor,
                operation=OperationHistory.OperationType.CREATE,
                before=None,
                after={
                    "facility_user_id": message.facility_user_id,
                    "sender_id": message.sender_id,
                    "notebook_id": message.notebook_id,
                    "reply_to_message_id": message.reply_to_message_id,
                    "message_type": message.message_type,
                    "content_length": len(message.content),
                    "response_status": message.response_status,
                    "confirmation_status": message.confirmation_status,
                    "sent_at": message.sent_at.isoformat(),
                },
            )
            before = _draft_snapshot(draft, [recipient.pk])
            link = links[0]
            _write_history(
                entity="No.34", record_id=link.pk, actor=actor,
                operation=OperationHistory.OperationType.RELATION_DELETE,
                before={"draft_id": draft.pk, "facility_user_id": recipient.pk}, after=None,
            )
            link.delete()
            _write_history(
                entity="No.33", record_id=draft.pk, actor=actor,
                operation=OperationHistory.OperationType.DELETE, before=before,
                after={"sent_as_message_id": message.pk},
            )
            draft.delete()
            return message
    except ContactMessageError:
        raise
    except (IntegrityError, DatabaseError) as exc:
        raise ContactMessageError("送信を完了できませんでした。下書きは保持されています。") from exc


def send_message_draft_batch(request, draft_id, *, submitted_content):
    """Send a staff broadcast one recipient/savepoint at a time; retain only failures."""
    _require_postgres()
    succeeded, failed = [], []
    try:
        with transaction.atomic():
            actor = _current_actor(request, "create")
            if actor.account_type != SystemUser.AccountType.STAFF:
                raise ContactMessageError("一斉送信は職員だけが実行できます。")
            try:
                draft = ContactMessageDraft.objects.select_for_update(of=("self",)).get(
                    pk=draft_id, author_id=actor.pk, notebook__isnull=True,
                    reply_to_message__isnull=True,
                )
            except ContactMessageDraft.DoesNotExist as exc:
                raise ContactMessageError("送信可能な新規連絡の下書きがありません。") from exc
            if not isinstance(submitted_content, str) or submitted_content != (draft.content or ""):
                raise ContactMessageError("下書きの本文が画面表示と一致しません。保存内容を再確認してください。")
            body = (draft.content or "").strip()
            if not body:
                raise ContactMessageError("送信する本文を入力してください。")
            links = list(ContactMessageDraftRecipient.objects.select_for_update()
                         .select_related("facility_user").filter(draft=draft)
                         .order_by("facility_user_id"))
            if len(links) < 2 and not ContactMessage.objects.filter(
                sender_id=actor.pk, broadcast_group_id=str(draft.pk),
            ).exists():
                raise ContactMessageError("単一宛先は既存の送信処理を使用してください。")
            if not links:
                raise ContactMessageError("未送信の宛先がありません。")
            group_id = str(draft.pk)
            pending_ids = [item.facility_user_id for item in links]
            for link in links:
                facility_user = link.facility_user
                try:
                    with transaction.atomic():
                        recipient = FacilityUser.objects.select_for_update().get(pk=facility_user.pk)
                        _sendable_recipient(actor, recipient)
                        now = timezone.now()
                        message = ContactMessage.objects.create(
                            facility_user=recipient, sender=actor, notebook=None,
                            reply_to_message=None, message_type=ContactMessage.MessageType.GENERAL,
                            content=body, response_status=None,
                            confirmation_status=ContactMessage.ConfirmationStatus.UNCONFIRMED,
                            confirmed_at=None, hidden_by_family=False, sent_at=now,
                            broadcast_group_id=group_id,
                        )
                        _write_history(
                            entity="No.28", record_id=message.pk, actor=actor,
                            operation=OperationHistory.OperationType.CREATE, before=None,
                            after={"facility_user_id": recipient.pk, "sender_id": actor.pk,
                                   "message_type": message.message_type,
                                   "content_length": len(body), "confirmation_status": message.confirmation_status,
                                   "sent_at": now.isoformat(), "broadcast_group_id": group_id},
                        )
                        before = _draft_snapshot(draft, pending_ids)
                        _write_history(
                            entity="No.34", record_id=link.pk, actor=actor,
                            operation=OperationHistory.OperationType.RELATION_DELETE,
                            before={"draft_id": draft.pk, "facility_user_id": recipient.pk}, after=None,
                        )
                        link.delete()
                        remaining_ids = [item for item in pending_ids if item != recipient.pk]
                        if remaining_ids:
                            draft.last_updated_at = now
                            draft.save(update_fields=("last_updated_at",))
                            _write_history(
                                entity="No.33", record_id=draft.pk, actor=actor,
                                operation=OperationHistory.OperationType.UPDATE, before=before,
                                after=_draft_snapshot(draft, remaining_ids),
                            )
                        else:
                            _write_history(
                                entity="No.33", record_id=draft.pk, actor=actor,
                                operation=OperationHistory.OperationType.DELETE, before=before,
                                after={"sent_as_message_id": message.pk, "broadcast_group_id": group_id},
                            )
                            draft.delete()
                        pending_ids = remaining_ids
                        succeeded.append({"facility_user_id": recipient.pk,
                                          "facility_user_name": recipient.full_name,
                                          "message_id": message.pk})
                except ContactMessageError as exc:
                    failed.append({"facility_user_id": facility_user.pk,
                                   "facility_user_name": facility_user.full_name, "reason": str(exc)})
                except (IntegrityError, DatabaseError):
                    failed.append({"facility_user_id": facility_user.pk,
                                   "facility_user_name": facility_user.full_name,
                                   "reason": "送信データまたは監査記録を保存できませんでした。"})
            return {"succeeded": succeeded, "failed": failed,
                    "draft_consumed": not ContactMessageDraft.objects.filter(pk=draft_id).exists(),
                    "broadcast_group_id": group_id}
    except ContactMessageError:
        raise
    except (IntegrityError, DatabaseError) as exc:
        raise ContactMessageError("一斉送信を確定できませんでした。下書きは保持されています。") from exc


def list_staff_message_queue(request, *, tab="inbox", status=None, facility_user_name=None,
                             start_date=None, end_date=None, ordering="newest"):
    """List the authorized single-recipient staff queue without mutating No.28."""
    actor = _current_actor(request, "view")
    if actor.account_type != SystemUser.AccountType.STAFF:
        raise ContactMessageError("職員の操作ではありません。")
    if tab == "drafts":
        rows = ContactMessageDraft.objects.filter(author_id=actor.pk).prefetch_related(
            "recipients__facility_user", "notebook", "reply_to_message"
        ).order_by("last_updated_at" if ordering == "oldest" else "-last_updated_at", "-pk")
        return actor, rows
    if tab not in {"inbox", "sent"}:
        raise ContactMessageError("表示タブを確認してください。")
    if tab == "inbox":
        rows = ContactMessage.objects.filter(
            sender__account_type__in=(SystemUser.AccountType.FAMILY, SystemUser.AccountType.PERSON),
            response_status__isnull=False,
        ).select_related("facility_user", "sender", "notebook").order_by("-sent_at", "-pk")
        if status:
            rows = rows.filter(response_status=status)
    else:
        rows = ContactMessage.objects.filter(
            sender__account_type=SystemUser.AccountType.STAFF,
        ).select_related("facility_user", "sender", "notebook").order_by("sent_at", "pk")
        grouped = OrderedDict()
        for message in rows:
            key = ("broadcast", message.broadcast_group_id) if message.broadcast_group_id else ("single", message.pk)
            grouped.setdefault(key, []).append(message)
        sent_items = []
        for (kind, group_id), messages in grouped.items():
            confirmed = [message for message in messages
                         if message.confirmation_status == ContactMessage.ConfirmationStatus.CONFIRMED]
            unconfirmed = [message for message in messages
                           if message.confirmation_status != ContactMessage.ConfirmationStatus.CONFIRMED]
            by_kana = lambda item: (item.facility_user.name_kana or "", item.facility_user.full_name, item.pk)
            confirmed.sort(key=lambda item: (item.confirmed_at or item.sent_at, item.pk), reverse=True)
            unconfirmed.sort(key=by_kana)
            messages.sort(key=by_kana)
            first = messages[0]
            names = [item.facility_user.full_name for item in messages]
            entry = SimpleNamespace(
                is_broadcast=kind == "broadcast", broadcast_group_id=group_id if kind == "broadcast" else None,
                messages=messages, facility_user=first.facility_user,
                facility_user_id=first.facility_user_id, sender=first.sender,
                sent_at=min(item.sent_at for item in messages), content=first.content,
                recipient_count=len(messages), confirmed_count=len(confirmed),
                unconfirmed_count=len(unconfirmed), confirmation_status=(
                    ContactMessage.ConfirmationStatus.CONFIRMED if not unconfirmed
                    else ContactMessage.ConfirmationStatus.UNCONFIRMED
                ), display_name=(f"{names[0]} ほか{len(names) - 1}名" if len(names) > 1 else names[0]),
                confirmed_messages=confirmed, unconfirmed_messages=unconfirmed,
                has_unconfirmed=bool(unconfirmed),
            )
            if status == "未確認" and not entry.has_unconfirmed:
                continue
            if status == "確認済み" and entry.has_unconfirmed:
                continue
            if facility_user_name and not any(
                    facility_user_name.casefold() in message.facility_user.full_name.casefold()
                    for message in messages):
                continue
            local_sent_at = timezone.localtime(entry.sent_at)
            if start_date is not None and local_sent_at.date() < start_date:
                continue
            if end_date is not None and local_sent_at.date() > end_date:
                continue
            sent_items.append(entry)
        sent_items.sort(key=lambda item: (item.sent_at, item.messages[0].pk), reverse=ordering != "oldest")
        return actor, sent_items
    if facility_user_name:
        rows = rows.filter(facility_user__full_name__icontains=facility_user_name)
    if start_date is not None:
        rows = rows.filter(sent_at__date__gte=start_date)
    if end_date is not None:
        rows = rows.filter(sent_at__date__lte=end_date)
    if ordering == "oldest":
        rows = rows.order_by("sent_at", "pk")
    return actor, rows


def list_staff_facility_messages(request, facility_user_id, *, sender=None,
                                 start_date=None, end_date=None, ordering="newest", response_status=None):
    """Return a single No.4's complete facility-side history, including hidden rows."""
    actor = _current_actor(request, "view")
    if actor.account_type != SystemUser.AccountType.STAFF:
        raise ContactMessageError("職員の操作ではありません。")
    try:
        facility_user = FacilityUser.objects.get(pk=facility_user_id)
    except FacilityUser.DoesNotExist as exc:
        raise ContactMessageError("施設利用者を確認できません。") from exc
    rows = ContactMessage.objects.filter(facility_user_id=facility_user.pk).select_related(
        "sender", "notebook", "reply_to_message"
    )
    if response_status is not None:
        if response_status not in {
            ContactMessage.ResponseStatus.UNHANDLED,
            ContactMessage.ResponseStatus.IN_PROGRESS,
            ContactMessage.ResponseStatus.COMPLETED,
        }:
            raise ContactMessageError("対応状況の検索条件を確認してください。")
        rows = rows.filter(
            sender__account_type__in=(SystemUser.AccountType.FAMILY, SystemUser.AccountType.PERSON),
            response_status=response_status,
        )
    if sender:
        rows = rows.filter(sender__full_name__icontains=sender)
    if start_date is not None:
        rows = rows.filter(sent_at__date__gte=start_date)
    if end_date is not None:
        rows = rows.filter(sent_at__date__lte=end_date)
    rows = rows.order_by("sent_at", "pk") if ordering == "oldest" else rows.order_by("-sent_at", "-pk")
    return actor, facility_user, rows


def change_message_response_status(request, message_id, *, response_status):
    """Change only an incoming No.28 response status and audit it atomically."""
    _require_postgres()
    if response_status not in {
        ContactMessage.ResponseStatus.UNHANDLED,
        ContactMessage.ResponseStatus.IN_PROGRESS,
        ContactMessage.ResponseStatus.COMPLETED,
    }:
        raise ContactMessageError("対応状況を選択してください。")
    try:
        with transaction.atomic():
            actor = _current_actor(request, "edit")
            if actor.account_type != SystemUser.AccountType.STAFF:
                raise ContactMessageError("職員の操作ではありません。")
            try:
                message = ContactMessage.objects.select_for_update(of=("self",)).select_related(
                    "sender"
                ).get(pk=message_id)
            except ContactMessage.DoesNotExist as exc:
                raise ContactMessageError("メッセージを確認できません。") from exc
            if (message.sender.account_type not in {SystemUser.AccountType.FAMILY,
                                                    SystemUser.AccountType.PERSON}
                    or message.response_status is None):
                raise ContactMessageError("受信メッセージ以外の対応状況は変更できません。")
            if message.response_status == response_status:
                return message
            before = {"response_status": message.response_status}
            message.response_status = response_status
            message.save(update_fields=("response_status",))
            _write_history(
                entity="No.28", record_id=message.pk, actor=actor,
                operation=OperationHistory.OperationType.STATUS_CHANGE,
                before=before, after={"response_status": message.response_status},
            )
            return message
    except ContactMessageError:
        raise
    except (IntegrityError, DatabaseError) as exc:
        raise ContactMessageError("対応状況を保存できませんでした。変更は取り消されました。") from exc


def send_staff_reply_draft(
    request, draft_id, *, response_status, expected_response_status,
):
    """Send a staff reply and update its source message as one atomic operation."""
    _require_postgres()
    if response_status not in {
        ContactMessage.ResponseStatus.IN_PROGRESS,
        ContactMessage.ResponseStatus.COMPLETED,
    }:
        raise ContactMessageError("対応中または対応済みを選択してください。")
    try:
        with transaction.atomic():
            actor = _current_actor(request, "create")
            if actor.account_type != SystemUser.AccountType.STAFF:
                raise ContactMessageError("職員の操作ではありません。")
            try:
                draft = ContactMessageDraft.objects.select_for_update(of=("self",)).get(
                    pk=draft_id, author_id=actor.pk,
                )
            except ContactMessageDraft.DoesNotExist as exc:
                raise ContactMessageError("返信下書きを確認できません。") from exc
            if draft.reply_to_message_id is None:
                raise ContactMessageError("返信元メッセージを確認できません。")
            try:
                source = ContactMessage.objects.select_for_update(of=("self",)).get(
                    pk=draft.reply_to_message_id,
                )
            except ContactMessage.DoesNotExist as exc:
                raise ContactMessageError("返信元メッセージを確認できません。") from exc
            if (source.sender.account_type not in {SystemUser.AccountType.FAMILY,
                                                   SystemUser.AccountType.PERSON}
                    or source.response_status is None):
                raise ContactMessageError("返信元は家族・本人からの受信メッセージではありません。")
            if source.response_status != expected_response_status:
                raise ContactMessageError("返信元の対応状況が更新されています。最新内容を確認してください。")
            links = list(ContactMessageDraftRecipient.objects.select_for_update().filter(draft=draft))
            if (len(links) != 1 or links[0].facility_user_id != source.facility_user_id
                    or draft.notebook_id is not None):
                raise ContactMessageError("返信元と対象利用者が一致しません。")
            before_status = source.response_status
            reply = send_message_draft(request, draft.pk)
            source.response_status = response_status
            source.save(update_fields=("response_status",))
            _write_history(
                entity="No.28", record_id=source.pk, actor=actor,
                operation=OperationHistory.OperationType.STATUS_CHANGE,
                before={"response_status": before_status,
                        "reply_message_id": reply.pk},
                after={"response_status": source.response_status,
                       "reply_message_id": reply.pk},
            )
            return reply
    except ContactMessageError:
        raise
    except (IntegrityError, DatabaseError) as exc:
        raise ContactMessageError("返信と対応状況を一体保存できませんでした。下書きは保持されています。") from exc


def list_family_messages(request, *, start_date=None, end_date=None):
    """Return only visible No.28 rows for the authenticated family/person No.4."""
    actor = _current_actor(request, "view")
    if actor.account_type not in {SystemUser.AccountType.FAMILY, SystemUser.AccountType.PERSON}:
        raise ContactMessageError("家族・本人の操作ではありません。")
    rows = ContactMessage.objects.filter(
        facility_user_id=actor.facility_user_id,
        hidden_by_family=False,
    ).select_related("sender").order_by("-sent_at", "-pk")
    if start_date is not None:
        rows = rows.filter(sent_at__date__gte=start_date)
    if end_date is not None:
        rows = rows.filter(sent_at__date__lte=end_date)
    return actor, rows


def get_family_message_detail(request, message_id):
    """Read an owned message and confirm an incoming staff message on first detail view."""
    _require_postgres()
    try:
        with transaction.atomic():
            actor = _current_actor(request, "view")
            if actor.account_type not in {SystemUser.AccountType.FAMILY, SystemUser.AccountType.PERSON}:
                raise ContactMessageError("家族・本人の操作ではありません。")
            try:
                message = ContactMessage.objects.select_for_update(of=("self",)).select_related(
                    "sender", "notebook", "reply_to_message"
                ).get(
                    pk=message_id,
                    facility_user_id=actor.facility_user_id,
                    hidden_by_family=False,
                )
            except ContactMessage.DoesNotExist as exc:
                raise ContactMessageError("メッセージを確認できません。") from exc
            if (message.sender.account_type == SystemUser.AccountType.STAFF
                    and message.confirmation_status == ContactMessage.ConfirmationStatus.UNCONFIRMED):
                now = timezone.now()
                before = {
                    "confirmation_status": message.confirmation_status,
                    "confirmed_at": None,
                }
                message.confirmation_status = ContactMessage.ConfirmationStatus.CONFIRMED
                message.confirmed_at = now
                message.save(update_fields=("confirmation_status", "confirmed_at"))
                _write_history(
                    entity="No.28", record_id=message.pk, actor=actor,
                    operation=OperationHistory.OperationType.CONFIRM,
                    before=before,
                    after={"confirmation_status": message.confirmation_status,
                           "confirmed_at": now.isoformat()},
                )
            return message
    except ContactMessageError:
        raise
    except (IntegrityError, DatabaseError) as exc:
        raise ContactMessageError("メッセージを表示できませんでした。") from exc


def hide_family_message(request, message_id):
    """Hide an owned message from family views without changing its confirmation state."""
    _require_postgres()
    try:
        with transaction.atomic():
            actor = _current_actor(request, "edit")
            if actor.account_type not in {SystemUser.AccountType.FAMILY, SystemUser.AccountType.PERSON}:
                raise ContactMessageError("家族・本人の操作ではありません。")
            try:
                message = ContactMessage.objects.select_for_update(of=("self",)).get(
                    pk=message_id,
                    facility_user_id=actor.facility_user_id,
                    hidden_by_family=False,
                )
            except ContactMessage.DoesNotExist as exc:
                raise ContactMessageError("メッセージを確認できません。") from exc
            before = {"hidden_by_family": message.hidden_by_family}
            message.hidden_by_family = True
            message.save(update_fields=("hidden_by_family",))
            _write_history(
                entity="No.28", record_id=message.pk, actor=actor,
                operation=OperationHistory.OperationType.STATUS_CHANGE,
                before=before, after={"hidden_by_family": True},
            )
            return message
    except ContactMessageError:
        raise
    except (IntegrityError, DatabaseError) as exc:
        raise ContactMessageError("メッセージを非表示にできませんでした。変更は保存されていません。") from exc


def list_family_message_drafts(request):
    """Return only the current actor's own drafts with their one recipient."""
    actor = _current_actor(request, "view")
    if actor.account_type not in {SystemUser.AccountType.FAMILY, SystemUser.AccountType.PERSON}:
        raise ContactMessageError("家族・本人の操作ではありません。")
    drafts = ContactMessageDraft.objects.filter(author_id=actor.pk).prefetch_related(
        "recipients__facility_user", "notebook", "reply_to_message"
    ).order_by("-last_updated_at", "-pk")
    return actor, drafts


def validate_family_message_source(request, *, notebook_id=None, reply_to_message_id=None):
    """Validate composer source without creating or changing a draft."""
    actor = _current_actor(request, "view")
    if actor.account_type not in {SystemUser.AccountType.FAMILY, SystemUser.AccountType.PERSON}:
        raise ContactMessageError("家族・本人の操作ではありません。")
    if notebook_id is not None and reply_to_message_id is not None:
        raise ContactMessageError("返信元を確認できません。")
    if notebook_id is not None:
        notebook = Notebook.objects.filter(
            pk=notebook_id, facility_user_id=actor.facility_user_id,
            notebook_status=Notebook.Status.PUBLISHED,
        ).first()
        if notebook is None:
            raise ContactMessageError("自身の公開済み連絡帳を確認できません。")
        try:
            get_published_display(notebook)
        except NotebookOperationError as exc:
            raise ContactMessageError("連絡帳の公開内容を確認できません。") from exc
        return actor, notebook, None
    if reply_to_message_id is not None:
        message = ContactMessage.objects.select_related("sender").filter(
            pk=reply_to_message_id, facility_user_id=actor.facility_user_id,
            hidden_by_family=False,
        ).first()
        if message is None or message.sender.account_type != SystemUser.AccountType.STAFF:
            raise ContactMessageError("返信元メッセージを確認できません。")
        return actor, None, message
    return actor, None, None
