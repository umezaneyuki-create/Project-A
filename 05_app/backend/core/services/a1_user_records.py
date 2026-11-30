"""Read-only, permission-filtered records for the A-1 user view."""

from datetime import date, datetime, time, timedelta

from django.core.exceptions import PermissionDenied
from django.db.models import Q
from django.shortcuts import get_object_or_404
from django.utils import timezone

from core.models import (
    ActivityObservationRecord,
    ActivityRecord,
    BathRecord,
    FacilityUser,
    HealthRecord,
    OtherRecord,
    WaterRecord,
)
from core.services.health_records import (
    health_measurements_for_day,
    health_record_adoption_state,
    measurement_adoption_label,
)
from core.services.insight_records import allowed_categories, visible_insights
from core.services.meal_records import list_meal_record_rows
from core.services.staff_permissions import APPLICABLE_OPERATIONS, has_staff_permission


A1_BUSINESS_FUNCTIONS = (
    "HEALTH_RECORD", "BATH_RECORD", "MEAL_RECORD", "WATER_RECORD",
    "ACTIVITY_RECORD", "ACTIVITY_OBSERVATION", "OTHER_RECORD", "PHOTO_MANAGE",
)

RECORD_TYPE_LABELS = {
    "health": "健康記録・測定履歴",
    "bath": "入浴記録",
    "meal": "食事記録",
    "water": "水分記録",
    "activity": "活動記録",
    "observation": "活動観察",
    "insight_health": "気づき（健康）",
    "insight_meal": "気づき（食事）",
    "insight_other": "気づき（その他）",
}

RECORD_SECTION_DEFINITIONS = (
    ("health", "健康", ("health",)),
    ("bath", "入浴", ("bath",)),
    ("meal", "食事", ("meal",)),
    ("water", "水分", ("water",)),
    ("activity", "活動記録", ("activity", "observation")),
    ("insight", "気づき", ("insight_health", "insight_meal", "insight_other")),
)

RECORD_SECTION_BY_TYPE = {
    record_type: section_key
    for section_key, _label, record_types in RECORD_SECTION_DEFINITIONS
    for record_type in record_types
}


def has_a1_access(request):
    """Use the established A-1 entrance rule: any applicable A-1 operation."""
    return any(
        has_staff_permission(request, business_function, operation)
        for business_function in A1_BUSINESS_FUNCTIONS
        for operation in APPLICABLE_OPERATIONS.get(business_function, ())
    )


def a1_record_permissions(request):
    """Return only read permissions usable by the A-1 user view."""
    categories = allowed_categories(request, "view")
    return {
        "health": has_staff_permission(request, "HEALTH_RECORD", "view"),
        "bath": has_staff_permission(request, "BATH_RECORD", "view"),
        "meal": has_staff_permission(request, "MEAL_RECORD", "view"),
        "water": has_staff_permission(request, "WATER_RECORD", "view"),
        "activity": has_staff_permission(request, "ACTIVITY_RECORD", "view"),
        "observation": has_staff_permission(request, "ACTIVITY_OBSERVATION", "view"),
        "insight_categories": categories,
    }


def available_record_types(permissions):
    """Expose only record-type filters the current staff member may view."""
    available = [key for key in ("health", "bath", "meal", "water", "activity", "observation")
                 if permissions.get(key)]
    category_to_key = {
        OtherRecord.RecordCategory.HEALTH: "insight_health",
        OtherRecord.RecordCategory.MEAL: "insight_meal",
        OtherRecord.RecordCategory.OTHER: "insight_other",
    }
    available.extend(category_to_key[category] for category in permissions.get("insight_categories", ()))
    return [(key, RECORD_TYPE_LABELS[key]) for key in available]


def _entry(record_type, title, record, *, timestamp=None, timestamp_label="", detail_url="", details=None,
           sort_time=None, display_title=None, display_kind=""):
    timestamp_text = ""
    if isinstance(timestamp, datetime):
        timestamp_text = timezone.localtime(timestamp).strftime("%Y-%m-%d %H:%M")
    elif isinstance(timestamp, time):
        timestamp_text = timestamp.strftime("%H:%M")
    return {
        "record_type": record_type,
        "record_type_label": RECORD_TYPE_LABELS[record_type],
        "title": title,
        "display_title": display_title if display_title is not None else title,
        "display_kind": display_kind,
        "section_key": RECORD_SECTION_BY_TYPE[record_type],
        "record": record,
        "timestamp": timestamp,
        "timestamp_label": timestamp_label,
        "timestamp_text": timestamp_text,
        "detail_url": detail_url,
        "details": details or (),
        "sort_time": sort_time,
    }


def _local_day_bounds(target_date):
    tz = timezone.get_current_timezone()
    start = timezone.make_aware(datetime.combine(target_date, time.min), tz)
    end = timezone.make_aware(datetime.combine(target_date + timedelta(days=1), time.min), tz)
    return start, end


def _health_entries(user, target_date):
    rows = []
    health = HealthRecord.objects.filter(facility_user=user, target_date=target_date).first()
    adoption_state = health_record_adoption_state(health)
    if health:
        details = [
            ("確定体温", health.confirmed_temperature),
            ("確定血圧", f"{health.confirmed_systolic_blood_pressure}/{health.confirmed_diastolic_blood_pressure}"
             if health.confirmed_systolic_blood_pressure is not None else None),
            ("確定脈拍", health.confirmed_pulse),
            ("確定SpO₂", health.confirmed_oxygen_saturation),
            ("確認状態", adoption_state["confirmation_status"]),
            ("健康特記事項", health.special_note or None),
            ("確認コメント", health.confirmation_comment or None),
        ]
        rows.append(_entry(
            "health", "健康記録（No.16 確定値）", health,
            timestamp_label="対象日", details=details,
            detail_url=f"/staff/facility-users/{user.pk}/health/?date={target_date.isoformat()}",
            display_title="健康記録（確定値）", display_kind="health_confirmed",
        ))

    health_record = health
    for measurement in health_measurements_for_day(user, target_date):
        details = [
            ("体温", measurement.temperature),
            ("血圧", f"{measurement.systolic_blood_pressure}/{measurement.diastolic_blood_pressure}"
             if measurement.systolic_blood_pressure is not None else None),
            ("脈拍", measurement.pulse),
            ("SpO₂", measurement.oxygen_saturation),
            ("体重", measurement.weight),
            ("身長", measurement.height),
            ("採用状態", measurement_adoption_label(health_record, measurement)),
            ("測定職員", measurement.measured_by.full_name),
        ]
        rows.append(_entry(
            "health", "健康測定履歴（No.17）", measurement,
            timestamp=measurement.measured_at, timestamp_label="測定日時",
            sort_time=measurement.measured_at,
            details=details,
            detail_url=f"/staff/facility-users/{user.pk}/health/?date={target_date.isoformat()}",
            display_title="健康測定履歴", display_kind="health_measurement",
        ))
    return rows


def _record_entries(request, user, target_date, permissions, record_type):
    entries = []
    want = lambda key: record_type in ("all", key)

    if permissions["health"] and want("health"):
        entries.extend(_health_entries(user, target_date))

    if permissions["bath"] and want("bath"):
        records = BathRecord.objects.filter(
            bath_plan__facility_user=user, bath_plan__target_date=target_date,
        ).select_related("bath_plan__bath_slot", "recorded_by", "confirmed_by").order_by("started_at", "recorded_at", "pk")
        for record in records:
            event_time = record.started_at
            sort_time = (timezone.make_aware(datetime.combine(target_date, event_time),
                                             timezone.get_current_timezone()) if event_time else None)
            details = [
                ("実施状態", record.implementation_status),
                ("終了時刻", record.ended_at),
                ("皮膚状態", record.skin_status),
                ("特記事項", record.special_note or None),
                ("確認状態", record.confirmation_status),
                ("記録職員", record.recorded_by.full_name),
            ]
            entries.append(_entry(
                "bath", "入浴記録（No.18）", record, timestamp=event_time,
                timestamp_label="実施開始時刻" if event_time else "", sort_time=sort_time,
                details=details, detail_url=f"/staff/bath-records/{record.pk}/",
                display_title="入浴記録",
            ))

    if permissions["meal"] and want("meal"):
        meal_rows = list_meal_record_rows(target_date, include_records=True)
        records = [row["record"] for row in meal_rows
                   if row["user"].pk == user.pk and row["record"] is not None]
        for record in records:
            entries.append(_entry(
                "meal", f"食事記録（{record.meal_menu.get_meal_type_display()}）", record,
                timestamp=record.recorded_at, timestamp_label="記録日時", sort_time=record.recorded_at,
                details=[
                    ("食事内容", record.meal_menu.menu_content),
                    ("主食摂取量", record.main_portion),
                    ("副食摂取量", record.side_portion),
                    ("特記事項", record.special_note or None),
                    ("確認状態", record.confirmation_status),
                    ("確認コメント", record.confirmation_comment or None),
                    ("記録職員", record.recorder.full_name),
                ],
                display_title=record.meal_menu.get_meal_type_display(),
            ))

    if permissions["water"] and want("water"):
        records = WaterRecord.objects.filter(
            facility_user=user, created_at__date=target_date,
        ).select_related("recorded_by", "note_confirmed_by").order_by("created_at", "pk")
        for record in records:
            entries.append(_entry(
                "water", "水分記録（No.20）", record,
                timestamp=record.created_at, timestamp_label="記録日時", sort_time=record.created_at,
                details=[
                    ("提供杯数", record.cup_count),
                    ("1杯換算量", record.cup_ml),
                    ("飲料種別", record.drink_type or None),
                    ("特記事項", record.special_note or None),
                    ("特記事項確認状態", record.note_confirmation_status),
                    ("記録職員", record.recorded_by.full_name),
                ],
                display_title="水分記録",
            ))

    if permissions["activity"] and want("activity"):
        start, end = _local_day_bounds(target_date)
        records = ActivityRecord.objects.filter(facility_user=user).filter(
            Q(activity_plan__target_date=target_date)
            | Q(activity_plan__isnull=True, created_at__gte=start, created_at__lt=end)
        ).select_related(
            "activity_plan__activity_master", "activity_master", "recorder",
        ).order_by("created_at", "pk")
        for record in records:
            activity_name = (record.activity_plan.activity_master.activity_name
                             if record.activity_plan_id else record.activity_master.activity_name)
            entries.append(_entry(
                "activity", f"活動記録（{activity_name}）", record,
                timestamp=record.created_at, timestamp_label="登録日時", sort_time=record.created_at,
                details=[("活動名", activity_name), ("参加状態", record.attendance),
                         ("活動内容補足", record.supplement if record.supplement and record.supplement.strip() else None),
                         ("登録職員", record.recorder.full_name)],
                detail_url=f"/staff/activity-records/?date={target_date.isoformat()}&record_id={record.pk}",
                display_title="活動記録",
            ))

    if permissions["observation"] and want("observation"):
        start, end = _local_day_bounds(target_date)
        records = ActivityObservationRecord.objects.filter(
            activity_record__facility_user=user,
        ).filter(
            Q(activity_record__activity_plan__target_date=target_date)
            | Q(activity_record__activity_plan__isnull=True,
                activity_record__created_at__gte=start, activity_record__created_at__lt=end)
        ).select_related("recorder").order_by("created_at", "pk")
        for record in records:
            entries.append(_entry(
                "observation", "活動観察（No.22）", record,
                timestamp=record.created_at, timestamp_label="記録日時", sort_time=record.created_at,
                details=[("記録区分", record.record_category), ("記録内容", record.content),
                         ("記録職員", record.recorder.full_name)],
                detail_url=f"/staff/activity-observations/?date={target_date.isoformat()}&record_id={record.pk}",
                display_title="活動観察",
            ))

    categories = permissions["insight_categories"]
    if categories and (record_type == "all" or record_type.startswith("insight_")):
        insight_category_keys = {
            OtherRecord.RecordCategory.HEALTH: "insight_health",
            OtherRecord.RecordCategory.MEAL: "insight_meal",
            OtherRecord.RecordCategory.OTHER: "insight_other",
        }
        selected_categories = [category for category in categories
                               if record_type == "all" or insight_category_keys[category] == record_type]
        for record in visible_insights(request, target_date):
            if record.facility_user_id != user.pk or record.record_category not in selected_categories:
                continue
            key = insight_category_keys[record.record_category]
            entries.append(_entry(
                key, f"気づき記録（{record.record_category}）", record,
                timestamp=record.created_at, timestamp_label="記録日時", sort_time=record.created_at,
                details=[("記録内容", record.content), ("確認状態", record.confirmation_status),
                         ("記録職員", record.recorder.full_name)],
                detail_url=f"/staff/insights/?date={target_date.isoformat()}&facility_user_id={user.pk}",
                display_title=f"気づき（{record.record_category}）",
            ))

    # Entries with a known time are newest first. Untimed records stay grouped
    # after timed records and retain deterministic ordering without fake times.
    entries.sort(key=lambda item: (item["sort_time"] is not None,
                                   item["sort_time"] or datetime.min.replace(tzinfo=timezone.get_current_timezone()),
                                   item["record_type"], item["record"].pk), reverse=True)
    return entries


def record_sections_for_display(entries, type_choices, record_type):
    """Group already-authorized entries for display without querying records again."""
    available_types = {key for key, _label in type_choices}
    selected_types = available_types if record_type == "all" else {record_type}
    sections = []
    for section_key, label, section_types in RECORD_SECTION_DEFINITIONS:
        visible_types = set(section_types) & selected_types & available_types
        if section_key == "activity":
            activity_visible = "activity" in visible_types
            observation_visible = "observation" in selected_types & available_types
            if not activity_visible and not observation_visible:
                continue
            activity_rows = [entry for entry in entries
                             if entry["record_type"] == "activity" and activity_visible]
            observation_rows = [entry for entry in entries
                                if entry["record_type"] == "observation" and observation_visible]
            # The existing queryset order is newest-first. Match only by the
            # persisted foreign key, never by names, dates, or display text.
            activity_by_id = {}
            grouped_rows = []
            for entry in activity_rows:
                row = dict(entry)
                row["observations"] = []
                activity_by_id[entry["record"].pk] = row
                grouped_rows.append(row)
            standalone_observations = []
            for entry in observation_rows:
                parent_id = entry["record"].activity_record_id
                parent = activity_by_id.get(parent_id) if activity_visible else None
                observation = dict(entry)
                observation["display_category"] = entry["record"].get_record_category_display()
                observation["display_details"] = [
                    (field, value) for field, value in entry["details"] if field != "記録区分"
                ]
                if parent is not None:
                    parent["observations"].append(observation)
                else:
                    observation["display_title"] = observation["display_category"]
                    observation["display_kind"] = "standalone_observation"
                    observation["observations"] = []
                    standalone_observations.append(observation)
            # An observation may be visible while its parent is outside the
            # selected result set. Keep the observation visible without leaking
            # any parent fields or identifiers.
            rows = grouped_rows + standalone_observations
            section_label = label if activity_visible else "活動観察"
            sections.append({
                "key": section_key,
                "label": section_label,
                "entries": rows,
                "has_records": bool(rows),
            })
            continue
        if not visible_types:
            continue
        rows = [entry for entry in entries if entry["record_type"] in visible_types]
        if section_key == "health":
            # The confirmed No.16 snapshot precedes the already newest-first No.17 history.
            rows.sort(key=lambda entry: entry.get("display_kind") != "health_confirmed")
        sections.append({
            "key": section_key,
            "label": label,
            "entries": rows,
            "has_records": bool(rows),
        })
    return sections


def a1_user_records_context(request, *, facility_user_id=None, target_date=None, record_type="all"):
    """Build the read-only A-1 page context, failing closed on unauthorized filters."""
    if not has_a1_access(request):
        raise PermissionDenied("A-1の日中業務を表示する権限がありません。")

    target_date = target_date or timezone.localdate()
    if not isinstance(target_date, date):
        raise PermissionDenied("対象日を確認できません。")

    permissions = a1_record_permissions(request)
    type_choices = available_record_types(permissions)
    visible_type_keys = {key for key, _label in type_choices}
    if record_type != "all" and record_type not in visible_type_keys:
        raise PermissionDenied("この記録種別を閲覧する権限がありません。")

    users = FacilityUser.objects.only("pk", "full_name", "name_kana").order_by("name_kana", "full_name", "pk")
    selected_user = get_object_or_404(users, pk=facility_user_id) if facility_user_id else None
    entries = _record_entries(request, selected_user, target_date, permissions, record_type) if selected_user else []
    record_sections = (record_sections_for_display(entries, type_choices, record_type)
                       if selected_user else [])
    return {
        "users": users,
        "selected_user": selected_user,
        "target_date": target_date,
        "record_type": record_type,
        "type_choices": type_choices,
        "entries": entries,
        "record_sections": record_sections,
        "timed_entries": [entry for entry in entries if entry["timestamp"] is not None],
        "untimed_entries": [entry for entry in entries if entry["timestamp"] is None],
        "has_search": bool(selected_user),
        "no_visible_types": not type_choices,
    }
