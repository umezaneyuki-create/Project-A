"""No.32 schedule configuration and command-only No.26 automation."""

import json
import uuid
from datetime import date, time, timedelta
from hashlib import sha256
from zoneinfo import ZoneInfo

from django.db import DatabaseError, connection, transaction
from django.utils import timezone

from core.models import (
    FacilityUser, Notebook, OperationHistory, SystemLog, SystemSetting, SystemUser,
)
from core.services.notebooks import _publish_notebook_for_system_automation
from core.services.staff_permissions import has_staff_permission
from core.services.visit_schedule import derive_daily_visit


SETTING_CODE = "NOTEBOOK_AUTOMATION_TIMES"
JST = ZoneInfo("Asia/Tokyo")
SETTING_LOCK_ID = int.from_bytes(sha256(b"project-a:notebook-automation-setting").digest()[:8], "big", signed=True)


class NotebookAutomationError(Exception):
    """Automation schedule or processing could not be completed safely."""


class NotebookAutomationConflict(NotebookAutomationError):
    """The schedule changed after the user reviewed the confirmation preview."""


def _lock(lock_id):
    if connection.vendor != "postgresql":
        raise NotebookAutomationError("自動処理の排他制御にPostgreSQLが必要です。")
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_xact_lock(%s)", [lock_id])


def _run_lock_id(target_date, kind):
    key = f"project-a:notebook-automation:{target_date.isoformat()}:{kind}"
    return int.from_bytes(sha256(key.encode()).digest()[:8], "big", signed=True)


def _valid_times(generate, publish):
    for value in (generate, publish):
        if not isinstance(value, str) or len(value) != 5 or value[2] != ":":
            raise NotebookAutomationError("時刻はHH:mmで入力してください。")
        try:
            time.fromisoformat(value)
        except ValueError as exc:
            raise NotebookAutomationError("時刻はHH:mmで入力してください。") from exc
    if generate >= publish:
        raise NotebookAutomationError("下書き生成時刻は自動公開時刻より前にしてください。")


def _decode(raw):
    try:
        value = json.loads(raw)
    except (TypeError, ValueError) as exc:
        raise NotebookAutomationError("自動処理時刻の設定JSONを確認できません。") from exc
    if (not isinstance(value, dict) or value.get("version") != 1
            or set(value) != {"version", "current", "pending"}):
        raise NotebookAutomationError("自動処理時刻の設定形式を確認できません。")
    for name in ("current", "pending"):
        item = value[name]
        if item is None and name == "current":
            continue
        if not isinstance(item, dict):
            raise NotebookAutomationError("自動処理時刻の設定形式を確認できません。")
        expected = {"generate", "publish"} if name == "current" else {"effective_date", "generate", "publish"}
        if set(item) != expected:
            raise NotebookAutomationError("自動処理時刻の設定形式を確認できません。")
        _valid_times(item["generate"], item["publish"])
        if name == "pending":
            try:
                date.fromisoformat(item["effective_date"])
            except (TypeError, ValueError) as exc:
                raise NotebookAutomationError("翌日適用日を確認できません。") from exc
    return value


def schedule_for_day(target_date):
    setting = SystemSetting.objects.filter(setting_code=SETTING_CODE, is_active=True).first()
    if setting is None:
        return None
    value = _decode(setting.setting_value)
    pending = value["pending"]
    if pending and target_date >= date.fromisoformat(pending["effective_date"]):
        return {"generate": pending["generate"], "publish": pending["publish"]}
    return value["current"]


def schedule_display(today=None):
    today = today or timezone.now().astimezone(JST).date()
    setting = SystemSetting.objects.filter(setting_code=SETTING_CODE, is_active=True).first()
    return _schedule_state(setting, today)


def _schedule_state(setting, today):
    """Return the user-visible effective and pending state for one setting row."""
    if setting is None:
        return {"today": None, "pending": None, "configured": False, "exists": False, "active": False}
    try:
        value = _decode(setting.setting_value)
    except NotebookAutomationError as exc:
        return {
            "today": None, "pending": None, "configured": False,
            "exists": True, "active": setting.is_active, "error": str(exc),
        }
    pending = value["pending"]
    if pending and date.fromisoformat(pending["effective_date"]) <= today:
        active = {"generate": pending["generate"], "publish": pending["publish"]}
        pending = None
    else:
        active = value["current"]
    return {
        "today": active,
        "pending": pending,
        "configured": bool(active or pending),
        "exists": True,
        "active": setting.is_active,
    }


def save_schedule(request, *, generate, publish, expected_state=None, expected_effective_date=None):
    if not has_staff_permission(request, "NOTEBOOK_SYSTEM_SETTING", "manage"):
        raise NotebookAutomationError("連絡帳自動処理設定の管理権限がありません。")
    _valid_times(generate, publish)
    try:
        actor = SystemUser.objects.get(pk=request.user.pk, account_type=SystemUser.AccountType.STAFF)
    except (AttributeError, SystemUser.DoesNotExist) as exc:
        raise NotebookAutomationError("設定変更者を確認できません。") from exc
    try:
        with transaction.atomic():
            _lock(SETTING_LOCK_ID)
            today = timezone.now().astimezone(JST).date()
            tomorrow = today + timedelta(days=1)
            if (expected_effective_date is not None
                    and expected_effective_date != tomorrow.isoformat()):
                raise NotebookAutomationConflict(
                    "確認後に適用日が変わりました。最新の適用日を確認して、もう一度確認してください。"
                )
            setting = SystemSetting.objects.select_for_update().filter(setting_code=SETTING_CODE).first()
            if expected_state is not None and _schedule_state(setting, today) != expected_state:
                raise NotebookAutomationConflict(
                    "確認後に自動処理時刻の設定が変更されています。最新の設定を確認して、もう一度確認してください。"
                )
            if setting and not setting.is_active:
                raise NotebookAutomationError("自動処理時刻の設定が無効です。")
            old_value = _decode(setting.setting_value) if setting else {"version": 1, "current": None, "pending": None}
            current = old_value["current"]
            pending = old_value["pending"]
            if pending and date.fromisoformat(pending["effective_date"]) <= today:
                current = {"generate": pending["generate"], "publish": pending["publish"]}
            new_value = {
                "version": 1,
                "current": current,
                "pending": {"effective_date": tomorrow.isoformat(), "generate": generate, "publish": publish},
            }
            serialized = json.dumps(new_value, ensure_ascii=False, separators=(",", ":"))
            before = None if setting is None else {
                "setting_code": setting.setting_code, "setting_value": setting.setting_value,
                "is_active": setting.is_active,
            }
            if setting is None:
                setting = SystemSetting.objects.create(
                    setting_code=SETTING_CODE, setting_name="連絡帳自動処理時刻",
                    setting_category="連絡帳自動処理", setting_value=serialized,
                    value_type="JSON", unit="", is_active=True,
                    description="生成・公開の現在時刻および翌日適用予定",
                )
                operation = OperationHistory.OperationType.CREATE
            else:
                setting.setting_value = serialized
                setting.save(update_fields=("setting_value",))
                operation = OperationHistory.OperationType.UPDATE
            OperationHistory.objects.create(
                target_entity="No.32", target_record_id=str(setting.pk), operation_type=operation,
                actor_type=OperationHistory.ActorType.SYSTEM_USER, actor=actor,
                operated_at=timezone.now(), change_details={
                    "before": before,
                    "after": {"setting_code": SETTING_CODE, "setting_value": serialized, "is_active": True},
                    "effective_date": tomorrow.isoformat(),
                },
            )
            return setting, new_value
    except NotebookAutomationError:
        raise
    except DatabaseError as exc:
        raise NotebookAutomationError("設定とNo.29履歴を一体保存できませんでした。") from exc


def _claim_run(target_date, kind, now):
    run_id = uuid.uuid4().hex
    key = f"{target_date.isoformat()}:{kind}"
    with transaction.atomic():
        _lock(_run_lock_id(target_date, kind))
        if SystemLog.objects.filter(
            source="連絡帳定時自動処理", related_info__automation_key=key,
            related_info__event="start",
        ).exists():
            return None
        SystemLog.objects.create(
            occurred_at=now, log_level=SystemLog.LogLevel.INFO, source="連絡帳定時自動処理",
            event_details="自動処理を開始しました。障害後の自動再試行は行いません。",
            related_info={"automation_key": key, "run_id": run_id, "target_date": target_date.isoformat(),
                          "kind": kind, "event": "start"},
        )
    return run_id


def _attending_users(target_date):
    users = FacilityUser.objects.filter(start_date__lte=target_date).order_by("pk")
    for user in users:
        try:
            visit = derive_daily_visit(user, target_date)
            if visit.status in {"基本利用", "追加利用"} and not visit.review_required and not visit.holiday_unconfirmed:
                yield user
        except Exception:
            continue


def _finish_run(*, run_id, target_date, kind, now, log_level, summary, counts, errors=0):
    SystemLog.objects.create(
        occurred_at=now, log_level=log_level, source="連絡帳定時自動処理",
        event_details=summary,
        related_info={"automation_key": f"{target_date.isoformat()}:{kind}", "run_id": run_id,
                      "target_date": target_date.isoformat(), "kind": kind, "event": "result",
                      "counts": counts},
        error_info={"count": errors} if errors else None,
    )


def execute_scheduled_kind(kind, *, now=None):
    now = (now or timezone.now()).astimezone(JST)
    today = now.date()
    schedule = schedule_for_day(today)
    if not schedule or now.strftime("%H:%M") != schedule[kind]:
        return {"started": False, "reason": "not_due"}
    run_id = _claim_run(today, kind, now)
    if run_id is None:
        return {"started": False, "reason": "already_started"}
    counts = {"success": 0, "excluded": 0, "failed": 0}
    if kind == "generate":
        from core.services.notebook_ai import _generate_notebook_draft_for_system_automation
        for user in _attending_users(today):
            if Notebook.objects.filter(facility_user=user, target_date=today).exists():
                counts["excluded"] += 1
                continue
            try:
                _generate_notebook_draft_for_system_automation(facility_user_id=user.pk, target_date=today)
                counts["success"] += 1
            except Exception:
                counts["failed"] += 1
    elif kind == "publish":
        candidates = Notebook.objects.filter(target_date=today, notebook_status=Notebook.Status.CONFIRMED).order_by("pk")
        attendance = {user.pk for user in _attending_users(today)}
        for notebook in candidates:
            if notebook.facility_user_id not in attendance:
                counts["excluded"] += 1
                continue
            try:
                _publish_notebook_for_system_automation(
                    notebook_id=notebook.pk, expected_updated_at=notebook.updated_at.isoformat(),
                )
                counts["success"] += 1
            except Exception:
                counts["excluded"] += 1
    else:
        _finish_run(run_id=run_id, target_date=today, kind=kind, now=now,
                    log_level=SystemLog.LogLevel.ERROR, summary="不明な自動処理種別です。",
                    counts={"success": 0, "excluded": 0, "failed": 1}, errors=1)
        return {"started": True, "counts": {"success": 0, "excluded": 0, "failed": 1}}
    level = SystemLog.LogLevel.ERROR if counts["failed"] else SystemLog.LogLevel.INFO
    _finish_run(run_id=run_id, target_date=today, kind=kind, now=now, log_level=level,
                summary=f"自動処理終了：成功{counts['success']}件、除外{counts['excluded']}件、失敗{counts['failed']}件。",
                counts=counts, errors=counts["failed"])
    return {"started": True, "counts": counts}


def run_due_automation(*, now=None):
    now = (now or timezone.now()).astimezone(JST)
    return {
        "generate": execute_scheduled_kind("generate", now=now),
        "publish": execute_scheduled_kind("publish", now=now),
    }


def latest_automation_results(limit=2):
    logs = SystemLog.objects.filter(source="連絡帳定時自動処理", related_info__event="result").order_by("-occurred_at", "-pk")[:limit]
    return list(logs)
