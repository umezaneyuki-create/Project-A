"""Session-staged No.7/No.8 CSV import and atomic confirmation."""

import base64
import csv
import hashlib
import io
import re
from datetime import date
from pathlib import Path
from uuid import uuid4

from django.core import signing
from django.core.exceptions import ValidationError
from django.db import DatabaseError, IntegrityError, connection, transaction

from core.models import MealMenu, MealMenuSource, OperationHistory, SystemUser
from core.services.notebooks import lock_notebook_publication_day
from core.services.meal_menus import MealMenuOperationError, _has_registered_references, _snapshot as _menu_snapshot, _write_history as _write_menu_history
from core.services.meal_menu_sources import ENTITY as SOURCE_ENTITY, _write_history as _write_source_history
from core.services.staff_permissions import has_staff_permission
from core.meal_menu_source_storage import private_meal_menu_source_storage


MAX_CSV_BYTES = 5 * 1024 * 1024
MAX_DATA_ROWS = 1000
CSV_HEADERS = ("対象日", "料理名・内容", "備考")
CSV_TOKEN_SALT = "project-a.meal-menu-csv-import"
CSV_TOKEN_MAX_AGE_SECONDS = 1800
IMPORT_SESSION_KEY = "meal_menu_csv_import"
ENCODINGS = {
    "utf-8": "utf-8-sig",
    "utf-8-sig": "utf-8-sig",
    "cp932": "cp932",
}
ALLOWED_ENCODINGS = ("auto", *ENCODINGS)


class MealMenuCSVImportError(Exception):
    """A staged CSV import cannot safely proceed."""


class CSVEncodingAmbiguous(MealMenuCSVImportError):
    """The bytes decode differently under multiple supported encodings."""


def issue_import_token(*, actor_id):
    return signing.dumps({"actor_id": int(actor_id), "nonce": uuid4().hex}, salt=CSV_TOKEN_SALT)


def _decode_import_token(request, token):
    try:
        payload = signing.loads(token, salt=CSV_TOKEN_SALT, max_age=CSV_TOKEN_MAX_AGE_SECONDS)
        if payload.get("actor_id") != int(request.user.pk):
            raise signing.BadSignature("CSV import actor mismatch")
        int(payload["nonce"], 16)
        return payload
    except (signing.BadSignature, signing.SignatureExpired, KeyError, TypeError, ValueError) as exc:
        raise MealMenuCSVImportError("画面が古いか送信内容を確認できません。CSVを再指定してください。") from exc


def _require_permission(request, operation):
    if not has_staff_permission(request, "MEAL_MENU", operation):
        raise MealMenuCSVImportError("食事メニューの権限がありません。")
    if operation == "create":
        try:
            return SystemUser.objects.get(pk=request.user.pk)
        except Exception as exc:
            raise MealMenuCSVImportError("操作職員を確認できません。") from exc
    return None


def _decode_content(raw_content, encoding):
    if encoding not in ALLOWED_ENCODINGS:
        raise MealMenuCSVImportError("文字コードの選択を確認してください。")
    if encoding != "auto":
        try:
            return raw_content.decode(ENCODINGS[encoding], errors="strict"), encoding
        except UnicodeDecodeError as exc:
            raise MealMenuCSVImportError("選択した文字コードで読めません。文字コードを選び直してください。") from exc

    candidates = {}
    for name, python_encoding in ENCODINGS.items():
        try:
            candidates[name] = raw_content.decode(python_encoding, errors="strict")
        except UnicodeDecodeError:
            continue
    if not candidates:
        raise MealMenuCSVImportError("UTF-8またはCP932として読めません。文字コードを明示選択してください。")
    if raw_content.startswith(b"\xef\xbb\xbf"):
        return candidates.get("utf-8", next(iter(candidates.values()))), "utf-8"
    distinct = {}
    for name, text in candidates.items():
        distinct.setdefault(text, name)
    if len(distinct) > 1:
        raise CSVEncodingAmbiguous("文字コードを確定できません。UTF-8またはCP932を明示選択して再読込してください。")
    text = next(iter(distinct))
    return text, distinct[text]


def _parse_bytes(raw_content, encoding):
    if not isinstance(raw_content, bytes) or not raw_content:
        raise MealMenuCSVImportError("空のCSVファイルは読み込めません。")
    if len(raw_content) > MAX_CSV_BYTES:
        raise MealMenuCSVImportError("CSVファイルは5MB以下にしてください。")
    text, selected_encoding = _decode_content(raw_content, encoding)
    if "\x00" in text or any(ord(char) < 32 and char not in "\r\n\t\f" for char in text):
        raise MealMenuCSVImportError("CSVに不正な制御文字があります。文字コードを選び直してください。")
    try:
        csv.field_size_limit(MAX_CSV_BYTES)
        reader = csv.reader(io.StringIO(text, newline=""), strict=True)
        header = next(reader, None)
        if tuple(header or ()) != CSV_HEADERS:
            raise MealMenuCSVImportError("CSVのヘッダー名・列順を確認してください（対象日,料理名・内容,備考）。")
        rows = []
        for csv_row in reader:
            if not csv_row:
                continue
            if len(rows) >= MAX_DATA_ROWS:
                raise MealMenuCSVImportError("CSVのデータ行は1,000行以下にしてください。")
            hard_error = len(csv_row) > 3
            values = (csv_row + [""] * 3)[:3]
            rows.append({
                "target_date": values[0],
                "menu_content": values[1],
                "notes": values[2],
                "disposition": "" if hard_error else "include",
                "duplicate_action": "",
                "hard_error": hard_error,
                "structural_errors": ["列数が3列を超えています。この行は取込対象外にしてください。"] if hard_error else [],
                "errors": ["列数が3列を超えています。この行は取込対象外にしてください。"] if hard_error else [],
                "classification": "要確認" if hard_error else "判定中",
                "existing_menu_id": None,
                "existing_updated_at": None,
                "existing_menu_content": None,
                "existing_notes": None,
                "protected_reason": "",
                "csv_duplicate_group": "",
            })
    except csv.Error as exc:
        raise MealMenuCSVImportError("CSVの引用符・列構造を解析できません。ファイルを確認してください。") from exc
    if not rows:
        raise MealMenuCSVImportError("CSVにデータ行がありません。")
    return rows, selected_encoding


def _request_lock(key):
    digest = hashlib.sha256(key.encode("utf-8")).digest()[:8]
    lock_key = int.from_bytes(digest, "big", signed=True)
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_xact_lock(%s)", [lock_key])


def _key_lock(target_date, meal_type):
    _request_lock(f"meal-menu-key:{target_date.isoformat()}:{meal_type}")


def _classify_rows(request, state, *, can_view, can_edit):
    month = state["target_month"]
    meal_type = state["meal_type"]
    valid = []
    by_key = {}
    for index, row in enumerate(state["rows"]):
        errors = list(row.get("structural_errors", []))
        row["existing_menu_id"] = None
        row["existing_updated_at"] = None
        row["existing_menu_content"] = None
        row["existing_notes"] = None
        row["protected_reason"] = ""
        row["csv_duplicate_group"] = ""
        target_date = None
        if not row.get("hard_error"):
            raw_date = row.get("target_date", "")
            if not isinstance(raw_date, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", raw_date):
                errors.append("対象日はYYYY-MM-DD形式で入力してください。")
            else:
                try:
                    target_date = date.fromisoformat(raw_date)
                except ValueError:
                    errors.append("対象日が実在する日付ではありません。")
            if target_date and target_date.strftime("%Y-%m") != month:
                errors.append("対象日が選択した対象年月と一致しません。")
            if not isinstance(row.get("menu_content"), str) or not row["menu_content"].strip():
                errors.append("料理名・内容を入力してください。")
            if not isinstance(row.get("notes"), str):
                errors.append("備考を確認してください。")
        row["errors"] = list(dict.fromkeys(errors))
        if not row["errors"] and target_date:
            key = (target_date, meal_type)
            by_key.setdefault(key, []).append(index)
            valid.append((index, key))
        else:
            row["classification"] = "要確認"

    for key, indexes in by_key.items():
        included = [index for index in indexes if state["rows"][index].get("disposition") == "include"]
        if len(indexes) > 1 and len(included) != 1:
            for index in indexes:
                row = state["rows"][index]
                row["classification"] = "CSV内重複"
                row["csv_duplicate_group"] = f"{key[0].isoformat()}:{meal_type}"
                row["errors"].append("CSV内に同一の対象日×食事区分が複数あります。確定候補を1件選び、残りを取込対象外にしてください。")
            continue
        if len(indexes) > 1 and len(included) == 0:
            for index in indexes:
                state["rows"][index]["classification"] = "取込対象外"
            continue
        selected = included[0] if len(indexes) > 1 else indexes[0]
        for index in indexes:
            if index != selected:
                state["rows"][index]["classification"] = "取込対象外"
        row = state["rows"][selected]
        row["errors"] = [e for e in row["errors"] if "CSV内に同一" not in e]
        row["csv_duplicate_group"] = f"{key[0].isoformat()}:{meal_type}" if len(indexes) > 1 else ""
        existing = MealMenu.objects.select_related("source_document").filter(target_date=key[0], meal_type=meal_type).first()
        if existing is None:
            row["classification"] = "新規登録"
            row["duplicate_action"] = ""
            continue
        row["classification"] = "重複確認"
        row["existing_menu_id"] = existing.pk
        row["existing_updated_at"] = existing.updated_at.isoformat()
        if can_view:
            row["existing_menu_content"] = existing.menu_content
            row["existing_notes"] = existing.notes
        if not can_edit:
            row["duplicate_action"] = "keep"
            row["protected_reason"] = "既存メニューの編集権限がありません。既存内容を保持します。"
        else:
            try:
                if _has_registered_references(existing):
                    row["duplicate_action"] = "keep"
                    row["protected_reason"] = "食事記録または気づき記録等から参照中のため上書きできません。既存メニューを保持します。"
            except MealMenuOperationError:
                row["duplicate_action"] = "keep"
                row["protected_reason"] = "参照状態を確認できないため上書きできません。既存メニューを保持します。"

    for row in state["rows"]:
        if row.get("disposition") == "exclude" and row["classification"] not in ("CSV内重複",):
            row["classification"] = "取込対象外"
            row["errors"] = []
    return state


def start_import(request, *, token, uploaded, target_month, meal_type, provider_name,
                 document_name, notes, encoding="auto", can_view=False, can_edit=False):
    if connection.vendor != "postgresql":
        raise MealMenuCSVImportError("CSV取込に必要なDB機能を利用できません。")
    actor = _require_permission(request, "create")
    token_payload = _decode_import_token(request, token)
    if not hasattr(uploaded, "size") or uploaded.size <= 0 or uploaded.size > MAX_CSV_BYTES:
        raise MealMenuCSVImportError("CSVファイルは空でなく5MB以下にしてください。")
    if Path(uploaded.name).suffix.lower() != ".csv":
        raise MealMenuCSVImportError("拡張子が.csvのCSVファイルを選択してください。")
    if not re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", target_month or ""):
        raise MealMenuCSVImportError("対象年月を確認してください。")
    if meal_type not in MealMenu.MealType.values:
        raise MealMenuCSVImportError("食事区分を選択してください。")
    uploaded.seek(0)
    raw_content = uploaded.read(MAX_CSV_BYTES + 1)
    if len(raw_content) > MAX_CSV_BYTES:
        raise MealMenuCSVImportError("CSVファイルは5MB以下にしてください。")
    rows, selected_encoding = _parse_bytes(raw_content, encoding)
    import_id = uuid4().hex
    state = {
        "actor_id": int(actor.pk),
        "import_id": import_id,
        "nonce": token_payload["nonce"],
        "revision": 0,
        "target_month": target_month,
        "meal_type": meal_type,
        "provider_name": (provider_name or "").strip(),
        "document_name": (document_name or "").strip() or uploaded.name.rsplit("/", 1)[-1].rsplit("\\", 1)[-1],
        "notes": (notes or "").strip(),
        "file_name": uploaded.name.rsplit("/", 1)[-1].rsplit("\\", 1)[-1],
        "raw_content": base64.b64encode(raw_content).decode("ascii"),
        "encoding": selected_encoding,
        "rows": rows,
        "confirmed": False,
    }
    _classify_rows(request, state, can_view=can_view, can_edit=can_edit)
    request.session[IMPORT_SESSION_KEY] = state
    request.session.modified = True
    return state


def get_import_state(request):
    state = request.session.get(IMPORT_SESSION_KEY)
    if not isinstance(state, dict) or state.get("actor_id") != getattr(request.user, "pk", None):
        raise MealMenuCSVImportError("CSV取込状態がありません。CSVを読み込んでください。")
    return state


def issue_review_token(*, actor_id, state, action):
    return signing.dumps({
        "actor_id": int(actor_id), "import_id": state["import_id"],
        "revision": state["revision"], "action": action,
    }, salt=CSV_TOKEN_SALT)


def _verify_state_token(request, state, token, action):
    try:
        payload = signing.loads(token, salt=CSV_TOKEN_SALT, max_age=TOKEN_AGE)
    except Exception as exc:
        raise MealMenuCSVImportError("画面が古くなっています。再読込してください。") from exc
    if (payload.get("actor_id") != int(request.user.pk)
            or payload.get("import_id") != state.get("import_id")
            or payload.get("revision") != state.get("revision")
            or payload.get("action") != action):
        raise MealMenuCSVImportError("画面表示後に取込内容が変わっています。再読込してください。")
    return payload


TOKEN_AGE = 1800


def update_review(request, *, action, token, can_view, can_edit):
    state = get_import_state(request)
    _verify_state_token(request, state, token, action)
    if action not in ("review", "confirm", "back"):
        raise MealMenuCSVImportError("操作を確認できません。")
    if action != "back":
        for index, row in enumerate(state["rows"]):
            for field in ("target_date", "menu_content", "notes"):
                row[field] = request.POST.get(f"row_{index}_{field}", "")
            disposition = request.POST.get(f"row_{index}_disposition", "")
            if disposition not in ("include", "exclude", ""):
                raise MealMenuCSVImportError("候補の取込・除外選択を確認してください。")
            row["disposition"] = disposition
            duplicate_action = request.POST.get(f"row_{index}_duplicate_action", "")
            if duplicate_action not in ("keep", "overwrite", ""):
                raise MealMenuCSVImportError("重複候補の操作を確認してください。")
            row["duplicate_action"] = duplicate_action
        _classify_rows(request, state, can_view=can_view, can_edit=can_edit)
    state["revision"] += 1
    state["confirmed"] = action == "confirm" and not _state_errors(state)
    request.session[IMPORT_SESSION_KEY] = state
    request.session.modified = True
    if action == "confirm" and not state["confirmed"]:
        raise MealMenuCSVImportError("要確認・重複確認・CSV内重複が残っています。候補を確認してください。")
    return state


def _state_errors(state):
    errors = []
    for row in state["rows"]:
        disposition = row.get("disposition")
        if disposition not in ("include", "exclude"):
            errors.append("未処理行があります。候補を取り込むか対象外にしてください。")
            continue
        if disposition == "exclude":
            continue
        if row.get("hard_error") or row.get("errors"):
            errors.extend(row["errors"] or ["要確認の行があります。"])
            continue
        if row.get("classification") == "CSV内重複":
            errors.append("CSV内重複を1件に整理してください。")
        if row.get("classification") == "重複確認" and row.get("duplicate_action") not in ("keep", "overwrite"):
            errors.append("既存メニューを保持するか、上書きするか選択してください。")
        if row.get("duplicate_action") == "overwrite" and row.get("protected_reason"):
            errors.append("参照中または編集権限がない既存メニューは上書きできません。")
        if row.get("classification") == "要確認":
            errors.append("要確認行を修正するか取込対象外にしてください。")
    return errors


def final_counts(state):
    counts = {key: 0 for key in ("new", "overwrite", "keep", "excluded")}
    for row in state["rows"]:
        if row.get("disposition") != "include":
            counts["excluded"] += 1
        elif row["classification"] == "新規登録":
            counts["new"] += 1
        elif row["classification"] == "重複確認":
            counts["overwrite" if row.get("duplicate_action") == "overwrite" else "keep"] += 1
        else:
            counts["excluded"] += 1
    return counts


def issue_commit_token(*, actor_id, state):
    return signing.dumps({
        "actor_id": int(actor_id), "import_id": state["import_id"],
        "revision": state["revision"], "operation": "commit", "nonce": state["nonce"],
    }, salt=CSV_TOKEN_SALT)


def _verify_commit_token(request, state, token):
    try:
        payload = signing.loads(token, salt=CSV_TOKEN_SALT, max_age=TOKEN_AGE)
    except Exception as exc:
        raise MealMenuCSVImportError("確定画面が古いか無効です。候補を再確認してください。") from exc
    if (payload.get("actor_id") != int(request.user.pk)
            or payload.get("import_id") != state["import_id"]
            or payload.get("revision") != state["revision"]
            or payload.get("operation") != "commit"
            or payload.get("nonce") != state["nonce"]):
        raise MealMenuCSVImportError("確定画面表示後に内容が変わっています。候補を再確認してください。")


def _check_and_lock_targets(rows, meal_type, can_edit):
    targets = []
    for row in rows:
        target_date = date.fromisoformat(row["target_date"])
        targets.append((target_date, meal_type, row))
    for target_date, category, _row in sorted(targets, key=lambda part: (part[0], part[1])):
        _key_lock(target_date, category)
    locked = {}
    for target_date, category, row in targets:
        menu = MealMenu.objects.select_for_update().filter(target_date=target_date, meal_type=category).first()
        expected_id = row.get("existing_menu_id")
        expected_updated = row.get("existing_updated_at")
        if expected_id is None and menu is not None:
            raise MealMenuCSVImportError("確認後に同じ対象日のメニューが登録されました。候補を再読込してください。")
        if expected_id is not None and (menu is None or menu.pk != expected_id or menu.updated_at.isoformat() != expected_updated):
            raise MealMenuCSVImportError("確認後に既存メニューが変更されています。候補を再読込してください。")
        if row.get("classification") == "新規登録" and menu is not None:
            raise MealMenuCSVImportError("対象日×食事区分のメニューが重複しています。候補を再読込してください。")
        if row.get("classification") == "重複確認":
            if menu is None:
                raise MealMenuCSVImportError("既存メニューが削除または変更されています。候補を再読込してください。")
            action = row.get("duplicate_action")
            if action == "overwrite":
                if not can_edit:
                    raise MealMenuCSVImportError("既存メニューの編集権限がないため上書きできません。")
                try:
                    if _has_registered_references(menu):
                        raise MealMenuCSVImportError("食事記録または気づき記録等から参照中のメニューは上書きできません。")
                except MealMenuOperationError as exc:
                    raise MealMenuCSVImportError("参照状態を確認できないため上書きできません。") from exc
            locked[(target_date, category)] = menu
    return locked


def commit_import(request, *, token, can_edit):
    state = get_import_state(request)
    _verify_commit_token(request, state, token)
    if not state.get("confirmed") or _state_errors(state):
        raise MealMenuCSVImportError("確定前の候補確認が完了していません。")
    actor = _require_permission(request, "create")
    rows = [row for row in state["rows"] if row.get("disposition") == "include"]
    counts = final_counts(state)
    changing = [row for row in rows if row["classification"] == "新規登録"
                or (row["classification"] == "重複確認" and row.get("duplicate_action") == "overwrite")]
    if not changing:
        request.session.pop(IMPORT_SESSION_KEY, None)
        return {"created": 0, "updated": 0, "kept": counts["keep"], "excluded": counts["excluded"], "no_change": True}
    wants_overwrite = any(row["classification"] == "重複確認" and row.get("duplicate_action") == "overwrite" for row in changing)
    if wants_overwrite and not has_staff_permission(request, "MEAL_MENU", "edit"):
        raise MealMenuCSVImportError("既存メニューの編集権限がありません。確定を中止しました。")
    if connection.vendor != "postgresql":
        raise MealMenuCSVImportError("CSV確定に必要なDB機能を利用できません。")

    staged_name = f"meal-menu-sources/{state['target_month'][:4]}/{state['target_month'][5:]}/{uuid4().hex}.csv"
    saved_name = None
    try:
        raw_content = base64.b64decode(state["raw_content"], validate=True)
        if len(raw_content) > MAX_CSV_BYTES:
            raise MealMenuCSVImportError("取込中のCSV原本が上限を超えています。再読込してください。")
        with transaction.atomic():
            target_dates = sorted({date.fromisoformat(row["target_date"]) for row in changing})
            for target_date in target_dates:
                lock_notebook_publication_day(target_date)
            _request_lock("meal-menu-csv-request:" + state["nonce"])
            prior = OperationHistory.objects.filter(
                target_entity=SOURCE_ENTITY,
                change_details__request_nonce=state["nonce"],
            ).first()
            if prior:
                request.session.pop(IMPORT_SESSION_KEY, None)
                return {"created": 0, "updated": 0, "kept": counts["keep"], "excluded": counts["excluded"],
                        "no_change": False, "replay": True}
            locked = _check_and_lock_targets(changing, state["meal_type"], can_edit)
            for row in changing:
                target_date = date.fromisoformat(row["target_date"])
                if (not row["menu_content"].strip()
                        or target_date.strftime("%Y-%m") != state["target_month"]):
                    raise MealMenuCSVImportError("確定直前の必須項目・対象年月検査に失敗しました。")
            try:
                saved_name = private_meal_menu_source_storage.save(staged_name, io.BytesIO(raw_content))
            except OSError as exc:
                raise MealMenuCSVImportError("CSV原本を非公開領域へ保存できませんでした。") from exc
            source = MealMenuSource(
                target_month=state["target_month"],
                document_name=state["document_name"],
                provider_name=state["provider_name"],
                original_file_reference=saved_name,
                registration_method=MealMenuSource.RegistrationMethod.CSV,
                notes=state["notes"],
            )
            source.full_clean()
            source.save()
            _write_source_history(source=source, actor=actor, nonce=state["nonce"])
            created = updated = 0
            for row in changing:
                target_date = date.fromisoformat(row["target_date"])
                menu = locked.get((target_date, state["meal_type"]))
                if menu is None:
                    menu = MealMenu(
                        target_date=target_date, meal_type=state["meal_type"],
                        menu_content=row["menu_content"].strip(), notes=row["notes"].strip(), source_document=source,
                    )
                    menu.full_clean()
                    menu.save()
                    _write_menu_history(meal_menu_id=menu.pk, actor=actor,
                        operation=OperationHistory.OperationType.CREATE, before=None,
                        after=_menu_snapshot(menu), nonce=state["nonce"])
                    created += 1
                else:
                    before = _menu_snapshot(menu)
                    menu.menu_content = row["menu_content"].strip()
                    menu.notes = row["notes"].strip()
                    menu.source_document = source
                    menu.full_clean()
                    menu.save()
                    _write_menu_history(meal_menu_id=menu.pk, actor=actor,
                        operation=OperationHistory.OperationType.UPDATE, before=before,
                        after=_menu_snapshot(menu), nonce=state["nonce"])
                    updated += 1
        request.session.pop(IMPORT_SESSION_KEY, None)
        return {"created": created, "updated": updated, "kept": counts["keep"],
                "excluded": counts["excluded"], "no_change": False, "source_id": source.pk}
    except MealMenuCSVImportError:
        try:
            private_meal_menu_source_storage.delete(saved_name or staged_name)
        except OSError:
            pass
        raise
    except (DatabaseError, IntegrityError, OSError, ValueError, ValidationError) as exc:
        name_to_delete = saved_name or staged_name
        try:
            private_meal_menu_source_storage.delete(name_to_delete)
        except OSError:
            pass
        raise MealMenuCSVImportError("CSV原本・No.7・No.8・No.29を一体で保存できませんでした。変更は取り消されました。") from exc
