"""No.26 authoring/publication, No.27 tag synchronization, and deletion impact rules."""

from datetime import date, datetime
from hashlib import sha256

from django.db import DatabaseError, IntegrityError, connection, transaction
from django.db.models import Q
from django.utils.dateparse import parse_datetime
from django.utils import timezone

from core.models import (
    ActivityObservationRecord,
    ActivityRecord,
    BathPlan,
    BathRecord,
    FacilityUser,
    FunctionPermission,
    HealthRecord,
    MealMenu,
    MealRecord,
    Notebook,
    NotebookPhotoRelation,
    OtherRecord,
    OperationHistory,
    Photo,
    PhotoFacilityUserRelation,
    SystemUser,
    WaterRecord,
)
from core.services.staff_permissions import has_staff_permission


class NotebookOperationError(Exception):
    """A notebook-related operation cannot safely be completed."""


def _updated_at_matches(notebook, expected_updated_at):
    """Compare an ISO timestamp token by instant, independent of UTC offset spelling."""
    if not isinstance(expected_updated_at, str):
        return False
    try:
        expected = parse_datetime(expected_updated_at)
    except ValueError:
        return False
    current = notebook.updated_at
    if expected is None or not timezone.is_aware(expected) or not timezone.is_aware(current):
        return False
    return current == expected


def search_notebook_history(*, facility_user_id, start_date=None, end_date=None):
    """Return a bounded, date-descending slice of existing notebooks for one user."""
    if start_date and end_date and start_date > end_date:
        raise NotebookOperationError("開始日は終了日以前の日付を指定してください。")
    rows = Notebook.objects.filter(facility_user_id=facility_user_id)
    if start_date:
        rows = rows.filter(target_date__gte=start_date)
    if end_date:
        rows = rows.filter(target_date__lte=end_date)
    return rows.order_by("-target_date", "-pk")


def family_notebook_context(request):
    """Reload the linked family/person account and its fixed No.3 view grant."""
    request_user = getattr(request, "user", None)
    if (not getattr(request_user, "is_authenticated", False)
            or request_user.account_type not in {SystemUser.AccountType.FAMILY, SystemUser.AccountType.PERSON}
            or request_user.pk is None):
        return None
    try:
        account = SystemUser.objects.get(pk=request_user.pk)
        facility_user = FacilityUser.objects.get(pk=account.facility_user_id)
        from core.services.family_accounts import family_login_state_valid
        from core.services.family_roles import get_valid_family_role

        role = get_valid_family_role()
        if (role is None or account.permission_role_id != role.pk
                or not family_login_state_valid(account, facility_user)):
            return None
        allowed = FunctionPermission.objects.filter(
            permission_role_id=role.pk,
            business_function="NOTEBOOK_MANAGE",
            view_permission=FunctionPermission.PermissionValue.ALLOW,
        ).exists()
        return (account, facility_user) if allowed else None
    except Exception:
        return None


def list_family_published_notebooks(*, facility_user_id, target_date=None, page=0, page_size=10):
    """Return at most one page plus a look-ahead row for one linked No.4."""
    rows = Notebook.objects.filter(
        facility_user_id=facility_user_id,
        notebook_status=Notebook.Status.PUBLISHED,
    )
    if target_date is not None:
        rows = rows.filter(target_date=target_date)
        page = 0
    start = page * page_size
    return list(rows.order_by("-target_date", "-pk")[start:start + page_size + 1])


def family_published_notebook_detail(notebook, *, facility_user_id):
    """Return a validated DEC-159 payload and only its currently published photos."""
    if (notebook.facility_user_id != facility_user_id
            or notebook.notebook_status != Notebook.Status.PUBLISHED):
        raise NotebookOperationError("公開済み連絡帳を確認できません。")
    from core.services.notebook_corrections import (
        NotebookCorrectionError, correction_status, get_corrected_display,
    )

    try:
        payload = get_corrected_display(notebook)
        status = correction_status(notebook)
    except NotebookCorrectionError as exc:
        raise NotebookOperationError("公開内容を安全に確認できません。") from exc
    if (not isinstance(payload, dict)
            or payload.get("format") != "project-a-notebook-public-display"
            or payload.get("version") != 1
            or payload.get("target_date") != notebook.target_date.isoformat()
            or not isinstance(payload.get("photos"), list)):
        raise NotebookOperationError("公開内容を安全に確認できません。")

    def valid_notes(rows):
        return (isinstance(rows, list) and all(
            isinstance(row, dict) and isinstance(row.get("label"), str)
            and isinstance(row.get("text"), str) for row in rows
        ))

    bath = payload.get("bath")
    meals = payload.get("meals")
    water = payload.get("water")
    observations = payload.get("observations")
    insights = payload.get("insights")
    if (not isinstance(bath, dict) or bath.get("state") not in {"planned", "no_plan"}
            or not isinstance(bath.get("items"), list)
            or not isinstance(meals, dict) or meals.get("state") not in {"menus", "no_menu"}
            or not isinstance(meals.get("items"), list)
            or not isinstance(water, dict) or water.get("state") not in {"recorded", "no_record"}
            or isinstance(water.get("estimated_ml"), bool)
            or not isinstance(water.get("estimated_ml"), int) or water["estimated_ml"] < 0
            or water.get("unit") != "mL" or not valid_notes(water.get("notes"))
            or not valid_notes(payload.get("health_notes"))
            or not isinstance(observations, list) or not isinstance(insights, list)):
        raise NotebookOperationError("公開内容の構造を安全に確認できません。")
    if any(not isinstance(row, dict) or not isinstance(row.get("category"), str)
           or not isinstance(row.get("content"), str) for row in (*observations, *insights)):
        raise NotebookOperationError("公開内容の構造を安全に確認できません。")
    for item in bath["items"]:
        if (not isinstance(item, dict) or item.get("state") not in {"recorded", "no_record"}
                or (item["state"] == "recorded" and (
                    not isinstance(item.get("implementation_status"), str)
                    or not isinstance(item.get("not_performed_reason"), str)
                    or not isinstance(item.get("skin_status"), str)
                    or not valid_notes(item.get("notes"))
                ))):
            raise NotebookOperationError("公開内容の構造を安全に確認できません。")
    for item in meals["items"]:
        if (not isinstance(item, dict) or item.get("state") not in {"recorded", "no_record"}
                or not isinstance(item.get("meal_type"), str)
                or not isinstance(item.get("menu_content"), str)
                or (item["state"] == "recorded" and (
                    not isinstance(item.get("main_portion"), str)
                    or not isinstance(item.get("side_portion"), str)
                    or not valid_notes(item.get("notes"))
                ))):
            raise NotebookOperationError("公開内容の構造を安全に確認できません。")

    displayed = {}
    for item in payload["photos"]:
        if (not isinstance(item, dict)
                or isinstance(item.get("relation_id"), bool)
                or not isinstance(item.get("relation_id"), int)
                or isinstance(item.get("photo_id"), bool)
                or not isinstance(item.get("photo_id"), int)
                or not isinstance(item.get("captured_at"), str)
                or item["relation_id"] in displayed):
            raise NotebookOperationError("公開写真情報を安全に確認できません。")
        displayed[item["relation_id"]] = item

    relations = list(NotebookPhotoRelation.objects.filter(
        notebook_id=notebook.pk,
        publish_status=NotebookPhotoRelation.PublishStatus.PUBLISHED,
    ).select_related("photo").order_by("pk"))
    if {row.pk for row in relations} != set(displayed):
        raise NotebookOperationError("公開写真の関連情報を安全に確認できません。")
    for relation in relations:
        photo = relation.photo
        item = displayed[relation.pk]
        timestamp = photo.captured_at or photo.created_at
        if (item["photo_id"] != photo.pk
                or item["captured_at"] != timestamp.isoformat()
                or _photo_date(photo) != notebook.target_date
                or not PhotoFacilityUserRelation.objects.filter(
                    photo_id=photo.pk, facility_user_id=facility_user_id,
                ).exists()
                or not photo.file_reference
                or not photo.file_reference.storage.exists(photo.file_reference.name)):
            raise NotebookOperationError("公開写真の対象・保存状態を安全に確認できません。")
    return {"payload": payload, "photos": relations, "correction_status": status}


def family_published_photo(*, relation_id, facility_user_id, notebook_id=None):
    """Resolve a family image ID through ownership, publication, and DEC-159 history."""
    try:
        relation = NotebookPhotoRelation.objects.select_related("notebook", "photo").get(
            pk=relation_id,
            notebook__facility_user_id=facility_user_id,
            notebook__notebook_status=Notebook.Status.PUBLISHED,
            publish_status=NotebookPhotoRelation.PublishStatus.PUBLISHED,
        )
        if notebook_id is not None and relation.notebook_id != notebook_id:
            raise NotebookOperationError("公開写真を確認できません。")
        detail = family_published_notebook_detail(
            relation.notebook, facility_user_id=facility_user_id,
        )
        if relation.pk not in {row.pk for row in detail["photos"]}:
            raise NotebookOperationError("公開写真を確認できません。")
        return relation.photo
    except NotebookPhotoRelation.DoesNotExist as exc:
        raise NotebookOperationError("公開写真を確認できません。") from exc


def _require_postgres():
    if connection.vendor != "postgresql":
        raise NotebookOperationError("連絡帳の競合保護を利用できないため、処理を保留しました。")


def _lock(value):
    lock_id = int.from_bytes(sha256(value.encode("utf-8")).digest()[:8], "big", signed=True)
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_xact_lock(%s)", [lock_id])


def _notebook_key(facility_user_id, target_date):
    return f"notebook-impact:{int(facility_user_id)}:{target_date.isoformat()}"


def lock_notebook_publication_day(target_date):
    """Serialize publication with every write that can change that day's public payload."""
    _require_postgres()
    _lock(f"notebook-publication-day:{target_date.isoformat()}")


def _history(*, entity, record_id, actor, operation, before, after, extra=None,
             actor_type=OperationHistory.ActorType.SYSTEM_USER):
    details = {"before": before, "after": after}
    if extra:
        details.update(extra)
    OperationHistory.objects.create(
        target_entity=entity,
        target_record_id=str(record_id),
        operation_type=operation,
        actor_type=actor_type,
        actor=actor,
        operated_at=timezone.now(),
        change_details=details,
    )


def _notebook_snapshot(notebook):
    return {
        "facility_user_id": notebook.facility_user_id,
        "target_date": notebook.target_date.isoformat(),
        "body": notebook.body,
        "notebook_status": notebook.notebook_status,
        "confirmer_id": notebook.confirmer_id,
        "confirmed_at": notebook.confirmed_at.isoformat() if notebook.confirmed_at else None,
        "confirmed_temperature": str(notebook.confirmed_temperature) if notebook.confirmed_temperature is not None else None,
        "confirmed_systolic_blood_pressure": notebook.confirmed_systolic_blood_pressure,
        "confirmed_diastolic_blood_pressure": notebook.confirmed_diastolic_blood_pressure,
        "confirmed_pulse": notebook.confirmed_pulse,
        "confirmed_oxygen_saturation": notebook.confirmed_oxygen_saturation,
    }


def _published_note(text, status, label):
    if status == "公開" and (text or "").strip():
        return {"label": label, "text": text}
    return None


def _collect_public_display(notebook):
    """Capture only fields that the family-facing published view is allowed to show."""
    target_date = notebook.target_date
    user_id = notebook.facility_user_id

    health = HealthRecord.objects.select_for_update().filter(
        facility_user_id=user_id, target_date=target_date,
    ).first()
    health_notes = []
    if health:
        for note in (
            _published_note(health.special_note, health.special_note_publish_status, "特記事項"),
            _published_note(health.confirmation_comment, health.confirmation_comment_publish_status, "確認コメント"),
        ):
            if note:
                health_notes.append(note)

    plans = list(BathPlan.objects.select_for_update().filter(
        facility_user_id=user_id, target_date=target_date,
    ).select_related("bath_slot").order_by("bath_slot__slot_number", "pk"))
    bath_records = {
        record.bath_plan_id: record for record in BathRecord.objects.select_for_update().filter(
            bath_plan_id__in=[plan.pk for plan in plans],
        ).order_by("pk")
    }
    baths = []
    for plan in plans:
        record = bath_records.get(plan.pk)
        if record is None:
            baths.append({"state": "no_record"})
            continue
        notes = [item for item in (
            _published_note(record.special_note, record.special_note_publish_status, "特記事項"),
            _published_note(record.confirmation_comment, record.confirmation_comment_publish_status, "確認コメント"),
        ) if item]
        baths.append({
            "state": "recorded",
            "implementation_status": record.implementation_status,
            "not_performed_reason": record.not_performed_reason if record.implementation_status == "未実施" else "",
            "skin_status": record.skin_status,
            "notes": notes,
        })

    menus = list(MealMenu.objects.select_for_update().filter(
        target_date=target_date,
    ).order_by("meal_type", "pk"))
    meal_records = {
        record.meal_menu_id: record for record in MealRecord.objects.select_for_update().filter(
            facility_user_id=user_id, meal_menu_id__in=[menu.pk for menu in menus],
        ).order_by("pk")
    }
    meals = []
    for menu in menus:
        record = meal_records.get(menu.pk)
        if record is None:
            meals.append({
                "state": "no_record", "meal_type": menu.meal_type,
                "menu_content": menu.menu_content,
            })
            continue
        notes = [item for item in (
            _published_note(record.special_note, record.note_publish_status, "特記事項"),
            _published_note(record.confirmation_comment, record.comment_publish_status, "確認コメント"),
        ) if item]
        meals.append({
            "state": "recorded", "meal_type": menu.meal_type,
            "menu_content": menu.menu_content,
            "main_portion": record.main_portion,
            "side_portion": record.side_portion,
            "notes": notes,
        })

    all_water_rows = list(WaterRecord.objects.select_for_update().filter(
        facility_user_id=user_id, created_at__date=target_date,
    ).order_by("created_at", "pk"))
    water_rows = [row for row in all_water_rows if row.cup_count is not None and row.cup_ml is not None]
    water_notes = []
    for record in all_water_rows:
        note = _published_note(record.special_note, record.note_publish_status, "特記事項")
        if note:
            water_notes.append({**note, "drink_type": record.drink_type})

    observations = list(ActivityObservationRecord.objects.select_for_update().filter(
        activity_record__facility_user_id=user_id,
        publish_status=ActivityObservationRecord.PublishStatus.PUBLISHED,
    ).filter(
        Q(activity_record__activity_plan__target_date=target_date)
        | Q(activity_record__activity_plan__isnull=True, activity_record__created_at__date=target_date)
    ).select_related("activity_record__activity_plan", "activity_record__activity_master").select_for_update(
        of=("self",)
    ).order_by("pk"))
    insights = list(OtherRecord.objects.select_for_update().filter(
        facility_user_id=user_id, created_at__date=target_date,
        publish_status=OtherRecord.PublishStatus.PUBLISHED,
    ).order_by("pk"))

    photos = list(NotebookPhotoRelation.objects.select_for_update().filter(
        notebook=notebook,
        publish_status=NotebookPhotoRelation.PublishStatus.PUBLISHED,
    ).select_related("photo").order_by("pk"))
    if any(
        _photo_date(item.photo) != target_date
        or not PhotoFacilityUserRelation.objects.filter(
            photo_id=item.photo_id, facility_user_id=user_id,
        ).exists()
        for item in photos
    ):
        raise NotebookOperationError("公開対象写真の利用者タグまたは対象日が一致しません。")

    return {
        "format": "project-a-notebook-public-display",
        "version": 1,
        "target_date": target_date.isoformat(),
        "bath": {"state": "planned" if plans else "no_plan", "items": baths},
        "meals": {"state": "menus" if menus else "no_menu", "items": meals},
        "water": {
            "state": "recorded" if all_water_rows else "no_record",
            "estimated_ml": sum(row.cup_count * row.cup_ml for row in water_rows),
            "unit": "mL",
            "notes": water_notes,
        },
        "health_notes": health_notes,
        "observations": [
            {"category": row.record_category, "content": row.content} for row in observations
        ],
        "insights": [
            {"category": row.record_category, "content": row.content} for row in insights
        ],
        "photos": [
            {"relation_id": row.pk, "photo_id": row.photo_id,
             "captured_at": (row.photo.captured_at or row.photo.created_at).isoformat()}
            for row in photos
        ],
    }


def get_published_display(notebook):
    """Return only the versioned public payload. Never reconstruct from live source rows."""
    if notebook.notebook_status != Notebook.Status.PUBLISHED:
        return None
    rows = OperationHistory.objects.filter(
        target_entity="No.26", target_record_id=str(notebook.pk),
        operation_type=OperationHistory.OperationType.STATUS_CHANGE,
        change_details__source="共通連絡帳公開処理",
    ).order_by("-pk")[:2]
    matches = list(rows)
    if len(matches) != 1:
        raise NotebookOperationError("公開時点の表示情報を一意に確認できません。元記録から代用しません。")
    details = matches[0].change_details or {}
    payload = details.get("public_display")
    if (not isinstance(payload, dict)
            or payload.get("format") != "project-a-notebook-public-display"
            or payload.get("version") != 1
            or payload.get("target_date") != notebook.target_date.isoformat()):
        raise NotebookOperationError("公開時点の表示情報が未保存または破損しています。元記録から代用しません。")
    return payload


def _relation_snapshot(relation):
    return {
        "notebook_id": relation.notebook_id,
        "photo_id": relation.photo_id,
        "publish_status": relation.publish_status,
    }


def _photo_date(photo):
    timestamp = photo.captured_at or photo.created_at
    return timezone.localdate(timestamp)


def _create_relation(*, notebook, photo, actor, extra=None,
                     actor_type=OperationHistory.ActorType.SYSTEM_USER):
    relation, created = NotebookPhotoRelation.objects.get_or_create(
        notebook=notebook,
        photo=photo,
        defaults={"publish_status": NotebookPhotoRelation.PublishStatus.PRIVATE},
    )
    if created:
        _history(
            entity="No.27",
            record_id=relation.pk,
            actor=actor,
            operation=OperationHistory.OperationType.RELATION_ADD,
            before=None,
            after=_relation_snapshot(relation),
            extra=extra,
            actor_type=actor_type,
        )
    return relation, created


def _matching_photo_tags(*, facility_user_id, target_date):
    tags = (PhotoFacilityUserRelation.objects.filter(facility_user_id=facility_user_id)
            .select_related("photo").order_by("photo_id", "pk"))
    return [tag.photo for tag in tags if _photo_date(tag.photo) == target_date]


def create_notebook(request, *, facility_user_id, target_date, body):
    """Create a draft only when the explicit body-create action is submitted."""
    _require_postgres()
    if not isinstance(target_date, date) or isinstance(target_date, datetime):
        raise NotebookOperationError("連絡帳の対象日を確認してください。")
    if not isinstance(body, str) or not body.strip():
        raise NotebookOperationError("連絡帳本文を入力してください。")
    if not has_staff_permission(request, "NOTEBOOK_MANAGE", "create"):
        raise NotebookOperationError("連絡帳の作成権限がありません。")
    try:
        actor = SystemUser.objects.get(pk=request.user.pk, account_type=SystemUser.AccountType.STAFF)
    except (AttributeError, SystemUser.DoesNotExist) as exc:
        raise NotebookOperationError("作成職員を確認できません。") from exc

    return _create_notebook_common(
        facility_user_id=facility_user_id, target_date=target_date, body=body,
        actor=actor, actor_type=OperationHistory.ActorType.SYSTEM_USER,
    )


def _create_notebook_for_system_automation(*, facility_user_id, target_date, body):
    """Private entry used by the scheduled management-command service only."""
    _require_postgres()
    if not isinstance(target_date, date) or isinstance(target_date, datetime):
        raise NotebookOperationError("連絡帳の対象日を確認してください。")
    if not isinstance(body, str) or not body.strip():
        raise NotebookOperationError("連絡帳本文を入力してください。")
    return _create_notebook_common(
        facility_user_id=facility_user_id, target_date=target_date, body=body,
        actor=None, actor_type=OperationHistory.ActorType.SYSTEM,
    )


def _create_notebook_common(*, facility_user_id, target_date, body, actor, actor_type):
    try:
        with transaction.atomic():
            _lock(_notebook_key(facility_user_id, target_date))
            if Notebook.objects.select_for_update().filter(
                    facility_user_id=facility_user_id, target_date=target_date).exists():
                raise NotebookOperationError("同じ利用者・対象日の連絡帳がすでにあります。")
            photos = _matching_photo_tags(facility_user_id=facility_user_id, target_date=target_date)
            notebook = Notebook.objects.create(
                facility_user_id=facility_user_id,
                target_date=target_date,
                body=body,
                notebook_status=Notebook.Status.DRAFT,
            )
            _history(entity="No.26", record_id=notebook.pk, actor=actor,
                     operation=OperationHistory.OperationType.CREATE,
                     before=None, after=_notebook_snapshot(notebook), actor_type=actor_type)
            for photo in photos:
                _lock(_notebook_key(facility_user_id, target_date) + f":photo:{photo.pk}")
                _create_relation(notebook=notebook, photo=photo, actor=actor,
                                 extra={"source": "No.25タグから自動生成"}, actor_type=actor_type)
            return notebook
    except NotebookOperationError:
        raise
    except (IntegrityError, DatabaseError) as exc:
        raise NotebookOperationError("連絡帳と写真関連を一体保存できませんでした。変更は取り消されました。") from exc


def add_notebook_relation_for_tag(tag, *, actor):
    """Generate a private No.27 after a matching No.25 tag is created."""
    _require_postgres()
    target_date = _photo_date(tag.photo)
    try:
        _lock(_notebook_key(tag.facility_user_id, target_date))
        notebook = (Notebook.objects.select_for_update().filter(
            facility_user_id=tag.facility_user_id, target_date=target_date
        ).first())
        if notebook is None:
            return None
        _lock(_notebook_key(tag.facility_user_id, target_date) + f":photo:{tag.photo_id}")
        relation, _ = _create_relation(
            notebook=notebook, photo=tag.photo, actor=actor,
            extra={"source": "No.25タグ追加"},
        )
        return relation
    except DatabaseError as exc:
        raise NotebookOperationError("写真タグと連絡帳写真関連を一体保存できませんでした。") from exc


def remove_notebook_relation_for_tag(tag, *, actor):
    """Remove only the No.27 belonging to the removed user's matching tag."""
    _require_postgres()
    target_date = _photo_date(tag.photo)
    _lock(_notebook_key(tag.facility_user_id, target_date))
    notebook = Notebook.objects.select_for_update().filter(
        facility_user_id=tag.facility_user_id, target_date=target_date
    ).first()
    if notebook is None:
        return
    _lock(_notebook_key(tag.facility_user_id, target_date) + f":photo:{tag.photo_id}")
    relation = NotebookPhotoRelation.objects.select_for_update().filter(
        notebook=notebook, photo_id=tag.photo_id
    ).first()
    if relation is None:
        return
    if relation.publish_status == NotebookPhotoRelation.PublishStatus.PUBLISHED:
        raise NotebookOperationError("公開中の連絡帳写真は先に既存権限で非公開にしてください。")
    before = _relation_snapshot(relation)
    _history(entity="No.27", record_id=relation.pk, actor=actor,
             operation=OperationHistory.OperationType.RELATION_DELETE,
             before=before, after=None, extra={"source": "No.25タグ解除"})
    relation.delete()


def remove_private_relations_for_photo(photo, *, actor):
    """Delete private No.27 rows in the same transaction as No.24 deletion."""
    _require_postgres()
    relations = list(NotebookPhotoRelation.objects.select_for_update().filter(photo=photo).order_by("pk"))
    if any(item.publish_status == NotebookPhotoRelation.PublishStatus.PUBLISHED for item in relations):
        raise NotebookOperationError("公開中の連絡帳写真は先に既存権限で非公開にしてください。")
    for relation in relations:
        before = _relation_snapshot(relation)
        _history(entity="No.27", record_id=relation.pk, actor=actor,
                 operation=OperationHistory.OperationType.RELATION_DELETE,
                 before=before, after=None, extra={"source": "No.24写真削除"})
        relation.delete()


def notebook_delete_state(*, facility_user_id, target_date, lock=False):
    """Return the matching state; unknown states fail closed at the caller."""
    if not isinstance(target_date, date) or isinstance(target_date, datetime):
        raise NotebookOperationError("連絡帳への影響日を確認できません。")
    if facility_user_id is None:
        return "未作成"
    _lock(_notebook_key(facility_user_id, target_date))
    queryset = Notebook.objects.filter(facility_user_id=facility_user_id, target_date=target_date)
    if lock and connection.in_atomic_block:
        queryset = queryset.select_for_update()
    notebook = queryset.first()
    if notebook is None:
        return "未作成"
    if notebook.notebook_status not in Notebook.Status.values:
        raise NotebookOperationError("連絡帳の状態を確認できないため削除を保留しました。")
    return notebook.notebook_status


def require_notebook_delete_allowed(*, facility_user_id, target_date, error_type, lock=True):
    """Block source-record deletion for confirmed/published notebooks."""
    try:
        state = notebook_delete_state(
            facility_user_id=facility_user_id, target_date=target_date, lock=lock
        )
    except NotebookOperationError as exc:
        raise error_type(str(exc)) from exc
    if state in {Notebook.Status.CONFIRMED, Notebook.Status.PUBLISHED}:
        raise error_type("確認済み・公開済み連絡帳への影響を解消するまで削除を保留してください。")
    if state not in {"未作成", Notebook.Status.DRAFT}:
        raise error_type("連絡帳の状態を確認できないため削除を保留しました。")
    return state


def edit_notebook(request, *, notebook_id, body, expected_updated_at):
    """Save a draft body with a fresh permission and optimistic concurrency check."""
    _require_postgres()
    if not isinstance(body, str) or not body.strip():
        raise NotebookOperationError("連絡帳本文を入力してください。")
    if not has_staff_permission(request, "NOTEBOOK_MANAGE", "edit"):
        raise NotebookOperationError("連絡帳の編集権限がありません。")
    try:
        actor = SystemUser.objects.get(pk=request.user.pk, account_type=SystemUser.AccountType.STAFF)
    except (AttributeError, SystemUser.DoesNotExist) as exc:
        raise NotebookOperationError("編集職員を確認できません。") from exc
    try:
        with transaction.atomic():
            notebook = Notebook.objects.select_for_update().get(pk=notebook_id)
            _lock(_notebook_key(notebook.facility_user_id, notebook.target_date))
            notebook.refresh_from_db()
            if notebook.notebook_status == Notebook.Status.PUBLISHED:
                raise NotebookOperationError("公開済み連絡帳は通常編集できません。")
            if not _updated_at_matches(notebook, expected_updated_at):
                raise NotebookOperationError("連絡帳が別の操作で更新されています。再読み込みしてください。")
            before = _notebook_snapshot(notebook)
            if notebook.notebook_status == Notebook.Status.CONFIRMED:
                notebook.notebook_status = Notebook.Status.DRAFT
                notebook.confirmer = None
                notebook.confirmed_at = None
                notebook.confirmed_temperature = None
                notebook.confirmed_systolic_blood_pressure = None
                notebook.confirmed_diastolic_blood_pressure = None
                notebook.confirmed_pulse = None
                notebook.confirmed_oxygen_saturation = None
            notebook.body = body
            notebook.save()
            _history(entity="No.26", record_id=notebook.pk, actor=actor,
                     operation=OperationHistory.OperationType.UPDATE, before=before,
                     after=_notebook_snapshot(notebook))
            return notebook
    except Notebook.DoesNotExist as exc:
        raise NotebookOperationError("連絡帳が見つかりません。") from exc
    except NotebookOperationError:
        raise
    except DatabaseError as exc:
        raise NotebookOperationError("連絡帳を保存できませんでした。変更は取り消されました。") from exc


def start_notebook_edit(request, *, notebook_id, expected_updated_at):
    """Explicitly begin editing a confirmed, unpublished notebook as a draft."""
    _require_postgres()
    if not has_staff_permission(request, "NOTEBOOK_MANAGE", "edit"):
        raise NotebookOperationError("連絡帳の編集権限がありません。")
    try:
        actor = SystemUser.objects.get(pk=request.user.pk, account_type=SystemUser.AccountType.STAFF)
        with transaction.atomic():
            notebook = Notebook.objects.select_for_update().get(pk=notebook_id)
            if not _updated_at_matches(notebook, expected_updated_at):
                raise NotebookOperationError("連絡帳が別の操作で更新されています。再読み込みしてください。")
            if notebook.notebook_status != Notebook.Status.CONFIRMED:
                raise NotebookOperationError("編集開始できるのは確認済み・未公開の連絡帳です。")
            before = _notebook_snapshot(notebook)
            notebook.notebook_status = Notebook.Status.DRAFT
            notebook.confirmer = None
            notebook.confirmed_at = None
            notebook.confirmed_temperature = None
            notebook.confirmed_systolic_blood_pressure = None
            notebook.confirmed_diastolic_blood_pressure = None
            notebook.confirmed_pulse = None
            notebook.confirmed_oxygen_saturation = None
            notebook.save()
            _history(entity="No.26", record_id=notebook.pk, actor=actor,
                     operation=OperationHistory.OperationType.UPDATE, before=before,
                     after=_notebook_snapshot(notebook), extra={"source": "通常編集開始"})
            return notebook
    except Notebook.DoesNotExist as exc:
        raise NotebookOperationError("連絡帳が見つかりません。") from exc
    except NotebookOperationError:
        raise
    except DatabaseError as exc:
        raise NotebookOperationError("編集を開始できませんでした。変更は取り消されました。") from exc


def save_and_confirm_notebook(request, *, notebook_id, body, expected_updated_at):
    """Persist the edited body and confirm it in one audited transaction."""
    _require_postgres()
    if not isinstance(body, str) or not body.strip():
        raise NotebookOperationError("連絡帳本文を入力してください。")
    if not has_staff_permission(request, "NOTEBOOK_MANAGE", "edit") or not has_staff_permission(
        request, "NOTEBOOK_MANAGE", "confirm"
    ):
        raise NotebookOperationError("本文編集と連絡帳確認の権限が必要です。")
    try:
        actor = SystemUser.objects.get(pk=request.user.pk, account_type=SystemUser.AccountType.STAFF)
        with transaction.atomic():
            notebook = Notebook.objects.select_for_update().get(pk=notebook_id)
            _lock(_notebook_key(notebook.facility_user_id, notebook.target_date))
            notebook.refresh_from_db()
            if not _updated_at_matches(notebook, expected_updated_at):
                raise NotebookOperationError("連絡帳が別の操作で更新されています。再読み込みしてください。")
            if notebook.notebook_status != Notebook.Status.DRAFT:
                raise NotebookOperationError("最新の下書きを再読み込みしてください。")
            if _unresolved_reviews(request, notebook.facility_user_id, notebook.target_date,
                                   enforce_view_permissions=False, lock=True):
                raise NotebookOperationError("元記録に未解消の要確認があります。対象記録を確認してください。")
            before = _notebook_snapshot(notebook)
            for field, value in current_vitals(notebook.facility_user_id, notebook.target_date, lock=True).items():
                setattr(notebook, field, value)
            notebook.body = body
            notebook.notebook_status = Notebook.Status.CONFIRMED
            notebook.confirmer = actor
            notebook.confirmed_at = timezone.now()
            notebook.save()
            _history(entity="No.26", record_id=notebook.pk, actor=actor,
                     operation=OperationHistory.OperationType.CONFIRM, before=before,
                     after=_notebook_snapshot(notebook), extra={"source": "本文保存と同時確認"})
            return notebook
    except Notebook.DoesNotExist as exc:
        raise NotebookOperationError("連絡帳が見つかりません。") from exc
    except NotebookOperationError:
        raise
    except DatabaseError as exc:
        raise NotebookOperationError("本文保存・確認に失敗しました。変更は取り消されました。") from exc


def current_vitals(facility_user_id, target_date, *, lock=False):
    records = HealthRecord.objects.filter(
        facility_user_id=facility_user_id, target_date=target_date,
        confirmation_status=HealthRecord.ConfirmationStatus.CONFIRMED,
    )
    if lock and connection.in_atomic_block:
        records = records.select_for_update()
    record = records.first()
    return {
        "confirmed_temperature": record.confirmed_temperature if record else None,
        "confirmed_systolic_blood_pressure": record.confirmed_systolic_blood_pressure if record else None,
        "confirmed_diastolic_blood_pressure": record.confirmed_diastolic_blood_pressure if record else None,
        "confirmed_pulse": record.confirmed_pulse if record else None,
        "confirmed_oxygen_saturation": record.confirmed_oxygen_saturation if record else None,
    }


def _unresolved_reviews(request, facility_user_id, target_date, *, enforce_view_permissions=True, lock=False):
    pending = []
    can = lambda fn: (not enforce_view_permissions) or has_staff_permission(request, fn, "view")
    def locked(queryset):
        return queryset.select_for_update() if lock and connection.in_atomic_block else queryset
    if can("HEALTH_RECORD"):
        rows = locked(HealthRecord.objects.filter(facility_user_id=facility_user_id, target_date=target_date,
                 confirmation_status=HealthRecord.ConfirmationStatus.UNCONFIRMED))
        pending.extend(("健康記録", row.pk, "health-measurements", facility_user_id, target_date) for row in rows)
    if can("BATH_RECORD"):
        rows = locked(BathRecord.objects.filter(bath_plan__facility_user_id=facility_user_id,
                 bath_plan__target_date=target_date).filter(
                     Q(confirmation_status=BathRecord.ConfirmationStatus.UNCONFIRMED,
                       skin_status=BathRecord.SkinStatus.ABNORMAL) |
                     Q(confirmation_status=BathRecord.ConfirmationStatus.UNCONFIRMED) & ~Q(special_note="")
                 ))
        pending.extend(("入浴記録", row.pk, "bath-record-detail", row.pk, None) for row in rows)
    if can("MEAL_RECORD"):
        rows = locked(MealRecord.objects.filter(facility_user_id=facility_user_id,
                 meal_menu__target_date=target_date, confirmation_status=MealRecord.ConfirmationStatus.UNCONFIRMED).filter(~Q(special_note=""))
                 )
        pending.extend(("食事記録", row.pk, "meal-record-list", facility_user_id, target_date) for row in rows)
    if can("WATER_RECORD"):
        rows = locked(WaterRecord.objects.filter(facility_user_id=facility_user_id,
                 created_at__date=target_date, note_confirmation_status=WaterRecord.NoteConfirmationStatus.UNCONFIRMED).exclude(special_note=""))
        pending.extend(("水分記録", row.pk, "water-record-list", facility_user_id, target_date) for row in rows)
    if can("OTHER_RECORD"):
        categories = OtherRecord.RecordCategory.values if not enforce_view_permissions else None
        if enforce_view_permissions:
            from core.services.insight_records import allowed_categories
            categories = allowed_categories(request, "view")
        rows = locked(OtherRecord.objects.filter(facility_user_id=facility_user_id, created_at__date=target_date,
                 record_category__in=categories,
                 confirmation_status=OtherRecord.ConfirmationStatus.UNCONFIRMED))
        pending.extend(("気づき・その他記録", row.pk, "insight-record-list", facility_user_id, target_date) for row in rows)
    return pending


def confirm_notebook(request, *, notebook_id, expected_updated_at):
    """Confirm one draft and atomically snapshot the five currently confirmed vitals."""
    _require_postgres()
    if not has_staff_permission(request, "NOTEBOOK_MANAGE", "confirm"):
        raise NotebookOperationError("連絡帳の確認・確定権限がありません。")
    try:
        actor = SystemUser.objects.get(pk=request.user.pk, account_type=SystemUser.AccountType.STAFF)
    except (AttributeError, SystemUser.DoesNotExist) as exc:
        raise NotebookOperationError("確認職員を確認できません。") from exc
    try:
        with transaction.atomic():
            notebook = Notebook.objects.select_for_update().get(pk=notebook_id)
            _lock(_notebook_key(notebook.facility_user_id, notebook.target_date))
            notebook.refresh_from_db()
            if not _updated_at_matches(notebook, expected_updated_at):
                raise NotebookOperationError("連絡帳が別の操作で更新されています。再読み込みしてください。")
            if notebook.notebook_status != Notebook.Status.DRAFT or not notebook.body.strip():
                raise NotebookOperationError("下書きの本文を確認してください。")
            if _unresolved_reviews(request, notebook.facility_user_id, notebook.target_date,
                                   enforce_view_permissions=False, lock=True):
                raise NotebookOperationError("元記録に未解消の要確認があります。対象記録を確認してください。")
            before = _notebook_snapshot(notebook)
            for field, value in current_vitals(notebook.facility_user_id, notebook.target_date, lock=True).items():
                setattr(notebook, field, value)
            notebook.notebook_status = Notebook.Status.CONFIRMED
            notebook.confirmer = actor
            notebook.confirmed_at = timezone.now()
            notebook.save()
            _history(entity="No.26", record_id=notebook.pk, actor=actor,
                     operation=OperationHistory.OperationType.CONFIRM, before=before,
                     after=_notebook_snapshot(notebook))
            return notebook
    except Notebook.DoesNotExist as exc:
        raise NotebookOperationError("連絡帳が見つかりません。") from exc
    except NotebookOperationError:
        raise
    except DatabaseError as exc:
        raise NotebookOperationError("連絡帳を確認できませんでした。変更は取り消されました。") from exc


def reconfirm_notebook_vitals(request, *, notebook_id, expected_updated_at):
    """Explicitly refresh the vital snapshot while retaining confirmed status."""
    _require_postgres()
    if not has_staff_permission(request, "NOTEBOOK_MANAGE", "confirm"):
        raise NotebookOperationError("連絡帳の再確認権限がありません。")
    try:
        actor = SystemUser.objects.get(pk=request.user.pk, account_type=SystemUser.AccountType.STAFF)
        with transaction.atomic():
            notebook = Notebook.objects.select_for_update().get(pk=notebook_id)
            if notebook.notebook_status != Notebook.Status.CONFIRMED:
                raise NotebookOperationError("確認済みの連絡帳だけ再確認できます。")
            if _unresolved_reviews(request, notebook.facility_user_id, notebook.target_date,
                                   enforce_view_permissions=False, lock=True):
                raise NotebookOperationError("元記録に未解消の要確認があります。対象記録を確認してください。")
            if not _updated_at_matches(notebook, expected_updated_at):
                raise NotebookOperationError("連絡帳が別の操作で更新されています。再読み込みしてください。")
            before = _notebook_snapshot(notebook)
            for field, value in current_vitals(notebook.facility_user_id, notebook.target_date, lock=True).items():
                setattr(notebook, field, value)
            notebook.confirmer = actor
            notebook.confirmed_at = timezone.now()
            notebook.save()
            _history(entity="No.26", record_id=notebook.pk, actor=actor,
                     operation=OperationHistory.OperationType.CONFIRM, before=before,
                     after=_notebook_snapshot(notebook), extra={"source": "明示的バイタル再確認"})
            return notebook
    except Notebook.DoesNotExist as exc:
        raise NotebookOperationError("連絡帳が見つかりません。") from exc
    except NotebookOperationError:
        raise
    except DatabaseError as exc:
        raise NotebookOperationError("連絡帳を再確認できませんでした。変更は取り消されました。") from exc


def publish_notebook(request, *, notebook_id, expected_updated_at):
    """Perform the shared manual publication transition for a reviewed notebook."""
    _require_postgres()
    if not has_staff_permission(request, "NOTEBOOK_MANAGE", "publish"):
        raise NotebookOperationError("連絡帳の公開権限がありません。")
    try:
        actor = SystemUser.objects.get(pk=request.user.pk, account_type=SystemUser.AccountType.STAFF)
    except (AttributeError, SystemUser.DoesNotExist) as exc:
        raise NotebookOperationError("公開操作職員を確認できません。") from exc
    return _publish_notebook_common(
        request=request, notebook_id=notebook_id, expected_updated_at=expected_updated_at,
        actor=actor, actor_type=OperationHistory.ActorType.SYSTEM_USER, staff_permission=True,
    )


def _publish_notebook_for_system_automation(*, notebook_id, expected_updated_at):
    """Private entry used by scheduled management-command processing only."""
    _require_postgres()
    return _publish_notebook_common(
        request=None, notebook_id=notebook_id, expected_updated_at=expected_updated_at,
        actor=None, actor_type=OperationHistory.ActorType.SYSTEM, staff_permission=False,
    )


def _publish_notebook_common(*, request, notebook_id, expected_updated_at, actor, actor_type,
                             staff_permission):
    try:
        with transaction.atomic():
            notebook_hint = Notebook.objects.filter(pk=notebook_id).values(
                "facility_user_id", "target_date"
            ).first()
            if notebook_hint is None:
                raise NotebookOperationError("連絡帳が見つかりません。")
            lock_notebook_publication_day(notebook_hint["target_date"])
            _lock(_notebook_key(notebook_hint["facility_user_id"], notebook_hint["target_date"]))
            notebook = Notebook.objects.select_for_update().get(pk=notebook_id)
            notebook.refresh_from_db()
            if staff_permission and not has_staff_permission(request, "NOTEBOOK_MANAGE", "publish"):
                raise NotebookOperationError("連絡帳の公開権限がありません。")
            if not _updated_at_matches(notebook, expected_updated_at):
                raise NotebookOperationError("連絡帳が別の操作で更新されています。再読み込みしてください。")
            if notebook.notebook_status != Notebook.Status.CONFIRMED:
                raise NotebookOperationError("公開できるのは確認済みの連絡帳だけです。")
            current = current_vitals(notebook.facility_user_id, notebook.target_date, lock=True)
            if any(getattr(notebook, field) != value for field, value in current.items()):
                raise NotebookOperationError("確認時バイタルと現在値に差異があるため公開できません。明示的に再確認してください。")
            if _unresolved_reviews(request, notebook.facility_user_id, notebook.target_date,
                                   enforce_view_permissions=False, lock=True):
                raise NotebookOperationError("元記録に未解消の要確認があるため公開できません。対象記録を確認してください。")
            public_display = _collect_public_display(notebook)
            before = _notebook_snapshot(notebook)
            notebook.notebook_status = Notebook.Status.PUBLISHED
            notebook.save(update_fields=("notebook_status", "updated_at"))
            _history(entity="No.26", record_id=notebook.pk, actor=actor,
                     operation=OperationHistory.OperationType.STATUS_CHANGE,
                     before=before, after=_notebook_snapshot(notebook),
                     extra={"source": "共通連絡帳公開処理", "public_display": public_display},
                     actor_type=actor_type)
            return notebook
    except Notebook.DoesNotExist as exc:
        raise NotebookOperationError("連絡帳が見つかりません。") from exc
    except NotebookOperationError:
        raise
    except DatabaseError as exc:
        raise NotebookOperationError("連絡帳の公開と監査履歴を一体確定できませんでした。変更は取り消されました。") from exc
