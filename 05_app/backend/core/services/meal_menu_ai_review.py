"""Offline staff review and atomic confirmation for AI meal-menu candidates."""

from dataclasses import dataclass, replace
from datetime import date
from typing import Literal

from django.core.exceptions import ValidationError
from django.db import DatabaseError, IntegrityError, transaction

from core.models import MealMenu, MealMenuSource, OperationHistory, SystemUser
from core.services import meal_menu_csv_import, meal_menu_sources
from core.services.meal_menus import MealMenuOperationError
from core.services.meal_menu_ai_interface import (
    MealMenuCandidate,
    MealMenuCandidateCheck,
    MealMenuReviewInfo,
    validate_meal_menu_candidates,
)
from core.services.notebooks import lock_notebook_publication_day
from core.services.staff_permissions import has_staff_permission


CandidateDisposition = Literal["include", "exclude"]
DuplicateAction = Literal["keep", "overwrite"]


class MealMenuAIReviewError(Exception):
    """A candidate review or confirmation could not safely proceed."""


@dataclass(frozen=True)
class MealMenuAIReviewRow:
    check: MealMenuCandidateCheck
    disposition: CandidateDisposition = "include"
    duplicate_action: DuplicateAction | None = None
    existing_menu_id: int | None = None
    existing_updated_at: str | None = None
    existing_menu_content: str | None = None


@dataclass(frozen=True)
class MealMenuAIReview:
    actor_id: int
    target_month: str
    rows: tuple[MealMenuAIReviewRow, ...]
    confirmed: bool = False


@dataclass(frozen=True)
class MealMenuAICommitResult:
    created: int
    updated: int
    kept: int
    excluded: int
    source_id: int | None
    no_change: bool


def _valid_key(candidate):
    if (isinstance(candidate.target_date, date)
            and candidate.meal_type in MealMenu.MealType.values):
        return candidate.target_date, candidate.meal_type
    return None


def _build_rows(candidates, target_month):
    candidate_tuple = tuple(candidates)
    validate_meal_menu_candidates((), target_month=target_month)
    existing = {}
    for candidate in candidate_tuple:
        key = _valid_key(candidate)
        if key is not None and key not in existing:
            existing[key] = MealMenu.objects.filter(
                target_date=key[0], meal_type=key[1]
            ).first()
    checks = validate_meal_menu_candidates(
        candidate_tuple,
        target_month=target_month,
        existing_keys=tuple(key for key, menu in existing.items() if menu is not None),
    )
    rows = []
    for check in checks:
        menu = existing.get(_valid_key(check.candidate))
        rows.append(MealMenuAIReviewRow(
            check=check,
            existing_menu_id=menu.pk if menu is not None else None,
            existing_updated_at=menu.updated_at.isoformat() if menu is not None else None,
            existing_menu_content=menu.menu_content if menu is not None else None,
        ))
    return tuple(rows)


def prepare_candidate_review(request, candidates, *, target_month):
    if not has_staff_permission(request, "MEAL_MENU", "view"):
        raise MealMenuAIReviewError("食事メニューの閲覧権限がありません。")
    return MealMenuAIReview(
        actor_id=int(request.user.pk),
        target_month=target_month,
        rows=_build_rows(candidates, target_month),
    )


def revise_candidate(review, index, *, target_date, meal_type, menu_content, notes,
                     acknowledge_review=False):
    if not isinstance(index, int) or index < 0 or index >= len(review.rows):
        raise MealMenuAIReviewError("修正対象の候補を確認できません。")
    old_rows = review.rows
    old_candidate = old_rows[index].check.candidate
    review_info = (
        MealMenuReviewInfo(required=False)
        if acknowledge_review else old_candidate.review
    )
    updated_candidate = replace(
        old_candidate,
        target_date=target_date,
        meal_type=meal_type,
        menu_content=menu_content,
        notes=notes,
        review=review_info,
    )
    candidates = [row.check.candidate for row in old_rows]
    candidates[index] = updated_candidate
    rows = list(_build_rows(candidates, review.target_month))
    for row_index, old_row in enumerate(old_rows):
        if row_index != index:
            rows[row_index] = replace(
                rows[row_index],
                disposition=old_row.disposition,
                duplicate_action=old_row.duplicate_action,
            )
    return replace(review, rows=tuple(rows), confirmed=False)


def set_candidate_choice(review, index, *, disposition=None, duplicate_action=None):
    if not isinstance(index, int) or index < 0 or index >= len(review.rows):
        raise MealMenuAIReviewError("選択対象の候補を確認できません。")
    if disposition is not None and disposition not in ("include", "exclude"):
        raise MealMenuAIReviewError("候補の取込・除外選択を確認してください。")
    if duplicate_action is not None and duplicate_action not in ("keep", "overwrite"):
        raise MealMenuAIReviewError("既存メニューの保持・上書き選択を確認してください。")
    if duplicate_action is not None and review.rows[index].existing_menu_id is None:
        raise MealMenuAIReviewError("既存メニューの重複がない候補には保持・上書きを指定できません。")
    rows = list(review.rows)
    rows[index] = replace(
        rows[index],
        disposition=disposition or rows[index].disposition,
        duplicate_action=duplicate_action,
    )
    return replace(review, rows=tuple(rows), confirmed=False)


def confirm_candidate_review(review):
    included = [row for row in review.rows if row.disposition == "include"]
    for row in included:
        if row.check.status == "要確認":
            raise MealMenuAIReviewError("要確認候補を修正するか、取込対象外にしてください。")
        if row.existing_menu_id is not None and row.duplicate_action not in ("keep", "overwrite"):
            raise MealMenuAIReviewError("重複候補は既存メニューを保持するか、上書きするか選択してください。")

    included_keys = [_valid_key(row.check.candidate) for row in included]
    key_counts = {}
    for key in included_keys:
        if key is not None:
            key_counts[key] = key_counts.get(key, 0) + 1
    if any(count > 1 for count in key_counts.values()):
        raise MealMenuAIReviewError("同一取込内の重複候補を1件に整理してください。")
    return replace(review, confirmed=True)


def _validate_review_owner(request, review):
    if int(getattr(request.user, "pk", 0) or 0) != review.actor_id:
        raise MealMenuAIReviewError("候補確認を開始した職員と一致しません。")
    if not review.confirmed:
        raise MealMenuAIReviewError("候補の確認完了が必要です。")


def _target_month_matches(target_date, target_month):
    return target_date.strftime("%Y-%m") == target_month


def finalize_candidate_review(request, review, *, uploaded=None, document_name="",
                              provider_name="", source_notes="", source_document=None):
    _validate_review_owner(request, review)
    if not has_staff_permission(request, "MEAL_MENU", "create"):
        raise MealMenuAIReviewError("献立表原本・食事メニューの登録権限がありません。")

    included = [row for row in review.rows if row.disposition == "include"]
    if any(row.check.status == "要確認" for row in included):
        raise MealMenuAIReviewError("要確認候補が残っています。修正後に再確認してください。")
    changing = [row for row in included if not (
        row.existing_menu_id is not None and row.duplicate_action == "keep"
    )]
    if any(row.existing_menu_id is not None and row.duplicate_action == "overwrite" for row in changing):
        if not has_staff_permission(request, "MEAL_MENU", "edit"):
            raise MealMenuAIReviewError("既存メニューの編集権限がありません。")
    if not changing:
        return MealMenuAICommitResult(
            created=0, updated=0,
            kept=sum(row.existing_menu_id is not None for row in included),
            excluded=sum(row.disposition == "exclude" for row in review.rows),
            source_id=None, no_change=True,
        )

    saved_reference = None
    source = None
    created = updated = 0
    can_edit = has_staff_permission(request, "MEAL_MENU", "edit")
    source_token = meal_menu_sources.issue_source_create_token(actor_id=review.actor_id)
    source_payload = meal_menu_sources._decode_token(request, source_token)
    uploaded_name = getattr(uploaded, "name", "")
    if source_document is None and (not isinstance(uploaded_name, str) or not uploaded_name):
        raise MealMenuAIReviewError("献立表原本ファイルを確認できません。")
    if source_document is not None:
        if uploaded is not None:
            raise MealMenuAIReviewError("既存原本を利用する場合、新しいファイルは指定できません。")
        if (source_document.target_month != review.target_month
                or source_document.registration_method == MealMenuSource.RegistrationMethod.CSV
                or not source_document.original_file_reference):
            raise MealMenuAIReviewError("候補確認に使用した献立表原本を確認できません。")
        try:
            source_exists = meal_menu_sources.private_meal_menu_source_storage.exists(
                source_document.original_file_reference
            )
        except (OSError, ValueError) as exc:
            raise MealMenuAIReviewError("候補確認に使用した原本ファイルを確認できません。") from exc
        if not source_exists:
            raise MealMenuAIReviewError("候補確認に使用した原本ファイルがありません。")
    try:
        with transaction.atomic():
            candidate_keys = {}
            for row in changing:
                candidate = row.check.candidate
                if not isinstance(candidate.target_date, date):
                    raise MealMenuAIReviewError("正式登録に必要な対象日を確認できません。")
                if candidate.meal_type not in MealMenu.MealType.values:
                    raise MealMenuAIReviewError("正式登録に必要な食事区分を選択してください。")
                key = (candidate.target_date, candidate.meal_type)
                if not _target_month_matches(key[0], review.target_month):
                    raise MealMenuAIReviewError("確定直前に対象年月を確認できませんでした。")
                if not isinstance(candidate.menu_content, str) or not candidate.menu_content.strip():
                    raise MealMenuAIReviewError("料理名・内容を確認してください。")
                if not isinstance(candidate.notes, (str, type(None))):
                    raise MealMenuAIReviewError("備考を確認してください。")
                if key in candidate_keys:
                    raise MealMenuAIReviewError("同一取込内の重複候補を整理してください。")
                candidate_keys[key] = row

            current_menus = {}
            for key, row in candidate_keys.items():
                meal_menu_csv_import._key_lock(*key)
                current = MealMenu.objects.select_for_update().filter(
                    target_date=key[0], meal_type=key[1]
                ).first()
                if row.existing_menu_id is None:
                    if current is not None:
                        raise MealMenuAIReviewError("確認後に同じ対象日のメニューが登録されました。再確認してください。")
                elif (current is None or current.pk != row.existing_menu_id
                      or current.updated_at.isoformat() != row.existing_updated_at):
                    raise MealMenuAIReviewError("確認後に既存メニューが変更されています。再確認してください。")
                current_menus[key] = current

            for key in candidate_keys:
                lock_notebook_publication_day(key[0])

            rows_by_type = {}
            for key, row in candidate_keys.items():
                candidate = row.check.candidate
                current = current_menus[key]
                rows_by_type.setdefault(candidate.meal_type, []).append({
                    "target_date": key[0].isoformat(),
                    "menu_content": candidate.menu_content,
                    "notes": candidate.notes or "",
                    "classification": "重複確認" if current is not None else "新規登録",
                    "duplicate_action": row.duplicate_action or "",
                    "existing_menu_id": current.pk if current is not None else None,
                    "existing_updated_at": current.updated_at.isoformat() if current is not None else None,
                    "existing_menu_content": current.menu_content if current is not None else None,
                    "existing_notes": current.notes if current is not None else None,
                    "protected_reason": "",
                })

            locked_by_key = {}
            for meal_type, rows in rows_by_type.items():
                locked_by_key.update(meal_menu_csv_import._check_and_lock_targets(
                    rows, meal_type, can_edit
                ))

            if source_document is not None:
                source = MealMenuSource.objects.select_for_update().filter(
                    pk=source_document.pk
                ).first()
                if (source is None or source.target_month != review.target_month
                        or source.original_file_reference != source_document.original_file_reference
                        or source.registration_method == MealMenuSource.RegistrationMethod.CSV
                        or not meal_menu_sources.private_meal_menu_source_storage.exists(
                            source.original_file_reference)):
                    raise MealMenuAIReviewError("確定直前に献立表原本を確認できませんでした。")
            else:
                source_result = meal_menu_sources.create_meal_menu_source(
                    request,
                    token=source_token,
                    target_month=review.target_month,
                    document_name=document_name,
                    registration_method=(MealMenuSource.RegistrationMethod.PDF
                        if uploaded_name.lower().endswith(".pdf")
                        else MealMenuSource.RegistrationMethod.IMAGE),
                    uploaded=uploaded,
                    provider_name=provider_name,
                    notes=source_notes,
                )
                source = source_result.source
                saved_reference = source.original_file_reference
            actor = SystemUser.objects.get(pk=review.actor_id)
            for key, row in candidate_keys.items():
                if row.existing_menu_id is not None and row.duplicate_action == "keep":
                    continue
                candidate = row.check.candidate
                existing_menu = locked_by_key.get(key)
                if existing_menu is None:
                    menu = MealMenu(
                        source_document=source,
                        target_date=key[0],
                        meal_type=key[1],
                        menu_content=candidate.menu_content.strip(),
                        notes=(candidate.notes or "").strip(),
                    )
                    menu.full_clean()
                    menu.save()
                    meal_menu_csv_import._write_menu_history(
                        meal_menu_id=menu.pk,
                        actor=actor,
                        operation=OperationHistory.OperationType.CREATE,
                        before=None,
                        after=meal_menu_csv_import._menu_snapshot(menu),
                        nonce=source_payload["nonce"],
                    )
                    created += 1
                else:
                    before = meal_menu_csv_import._menu_snapshot(existing_menu)
                    existing_menu.menu_content = candidate.menu_content.strip()
                    existing_menu.notes = (candidate.notes or "").strip()
                    existing_menu.source_document = source
                    existing_menu.full_clean()
                    existing_menu.save()
                    meal_menu_csv_import._write_menu_history(
                        meal_menu_id=existing_menu.pk,
                        actor=actor,
                        operation=OperationHistory.OperationType.UPDATE,
                        before=before,
                        after=meal_menu_csv_import._menu_snapshot(existing_menu),
                        nonce=source_payload["nonce"],
                    )
                    updated += 1
    except Exception as exc:
        if saved_reference:
            try:
                meal_menu_sources.private_meal_menu_source_storage.delete(saved_reference)
                if meal_menu_sources.private_meal_menu_source_storage.exists(saved_reference):
                    raise OSError("原本ファイルのロールバックを確認できません。")
            except Exception as cleanup_error:
                raise MealMenuAIReviewError(
                    "DB変更は取り消されましたが、原本ファイルの削除を確認できません。管理者確認が必要です。"
                ) from cleanup_error
        if isinstance(exc, MealMenuAIReviewError):
            raise
        if isinstance(exc, (meal_menu_sources.MealMenuSourceError,
                            meal_menu_csv_import.MealMenuCSVImportError,
                            MealMenuOperationError,
                            DatabaseError, IntegrityError, OSError, ValueError, ValidationError)):
            raise MealMenuAIReviewError("原本・メニュー・監査履歴を一体で確定できませんでした。変更は取り消されました。") from exc
        raise

    return MealMenuAICommitResult(
        created=created,
        updated=updated,
        kept=sum(row.existing_menu_id is not None and row.duplicate_action == "keep" for row in included),
        excluded=sum(row.disposition == "exclude" for row in review.rows),
        source_id=source.pk if source is not None else None,
        no_change=False,
    )
