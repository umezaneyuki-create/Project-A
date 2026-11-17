"""Read-only, fail-closed No.29 history query authorization and filtering."""

from django.db.models import CharField, Q, Subquery
from django.db.models.functions import Cast
from django.db.models.fields.json import KeyTextTransform

from core.models import (
    ActivityMaster, ActivityObservationRecord, ActivityPlan, ActivityRecord,
    BathPlan, BathRecord, BathSlot, ContactMessage, ContactMessageDraft,
    ContactMessageDraftRecipient, FacilityCalendar, FacilityOperationVersion,
    FacilityUser, FunctionPermission, HealthMeasurementRecord, HealthRecord,
    HolidayDetail, HolidayYear, MealMenu, MealMenuSource, MealRecord,
    Notebook, NotebookPhotoRelation, OperationHistory, OtherRecord, Photo,
    PhotoFacilityUserRelation, PermissionRole, SystemSetting, SystemUser,
    VisitPlanChange, WaterRecord, WeeklyPlanVersion,
)
from core.services.staff_permissions import has_staff_permission


# Entity/model and permission mapping is deliberately explicit. Unknown entities
# never enter the queryset. This mapping is kept independent of No.29 writers.
ENTITY_PERMISSION = {
    "No.2": ("ROLE_MANAGE",), "No.3": ("ROLE_MANAGE",),
    "No.4": ("CLIENT_MANAGE",), "No.5": ("ACTIVITY_MASTER",),
    "No.6": ("ACTIVITY_PLAN",), "No.7": ("MEAL_MENU",),
    "No.8": ("MEAL_MENU",), "No.16": ("HEALTH_RECORD",),
    "No.17": ("HEALTH_RECORD",), "No.18": ("BATH_RECORD",),
    "No.19": ("MEAL_RECORD",), "No.20": ("WATER_RECORD",),
    "No.21": ("ACTIVITY_RECORD",), "No.22": ("ACTIVITY_OBSERVATION",),
    "No.23": ("OTHER_RECORD",), "No.24": ("PHOTO_MANAGE",),
    "No.25": ("PHOTO_MANAGE",), "No.26": ("NOTEBOOK_MANAGE",),
    "No.27": ("NOTEBOOK_MANAGE", "PHOTO_MANAGE"),
    "No.28": ("MESSAGE_MANAGE",), "No.31": ("CALENDAR_EXCEPTION",),
    "No.35": ("BATH_SLOT_SETTING",), "No.37": ("BASIC_WEEKLY_PLAN",),
    "No.38": ("FACILITY_OPERATION_SETTING",), "No.39": ("FACILITY_OPERATION_SETTING",),
    "No.40": ("FACILITY_OPERATION_SETTING",),
}

ENTITY_MODEL = {
    "No.2": PermissionRole, "No.3": FunctionPermission, "No.4": FacilityUser,
    "No.5": ActivityMaster, "No.6": ActivityPlan, "No.7": MealMenuSource,
    "No.8": MealMenu, "No.9": VisitPlanChange, "No.10": BathPlan,
    "No.16": HealthRecord, "No.17": HealthMeasurementRecord, "No.18": BathRecord,
    "No.19": MealRecord, "No.20": WaterRecord, "No.21": ActivityRecord,
    "No.22": ActivityObservationRecord, "No.23": OtherRecord, "No.24": Photo,
    "No.25": PhotoFacilityUserRelation, "No.26": Notebook,
    "No.27": NotebookPhotoRelation, "No.28": ContactMessage,
    "No.31": FacilityCalendar, "No.32": SystemSetting, "No.33": ContactMessageDraft,
    "No.34": ContactMessageDraftRecipient, "No.35": BathSlot,
    "No.37": WeeklyPlanVersion, "No.38": FacilityOperationVersion,
    "No.39": HolidayYear, "No.40": HolidayDetail,
}

# No.32 codes are registered only when the existing read/write service identifies
# one owning permission unambiguously. No family-expiry code exists in current code.
SETTING_CODE_PERMISSION = {
    "NOTEBOOK_AUTOMATION_TIMES": "NOTEBOOK_SYSTEM_SETTING",
    "HEALTH_RECORD_SPECIAL_NOTE_PUBLISH_STATUS": "NOTEBOOK_SYSTEM_SETTING",
    "HEALTH_RECORD_CONFIRMATION_COMMENT_PUBLISH_STATUS": "NOTEBOOK_SYSTEM_SETTING",
    "BATH_RECORD_SPECIAL_NOTE_PUBLISH_STATUS": "NOTEBOOK_SYSTEM_SETTING",
    "MEAL_RECORD_SPECIAL_NOTE_PUBLISH_STATUS": "NOTEBOOK_SYSTEM_SETTING",
    "WATER_RECORD_SPECIAL_NOTE_PUBLISH_STATUS": "NOTEBOOK_SYSTEM_SETTING",
    "ACTIVITY_OBSERVATION_PUBLISH_STATUS": "NOTEBOOK_SYSTEM_SETTING",
    "OTHER_RECORD_PUBLISH_STATUS": "NOTEBOOK_SYSTEM_SETTING",
    "WATER_CUP_STANDARD_ML": "BATH_RECORD_SETTING",
    "健康_体温_下限": "BATH_RECORD_SETTING",
    "健康_体温_上限": "BATH_RECORD_SETTING",
    "健康_収縮期血圧_下限": "BATH_RECORD_SETTING",
    "健康_収縮期血圧_上限": "BATH_RECORD_SETTING",
    "健康_拡張期血圧_下限": "BATH_RECORD_SETTING",
    "健康_拡張期血圧_上限": "BATH_RECORD_SETTING",
    "健康_脈拍_下限": "BATH_RECORD_SETTING",
    "健康_脈拍_上限": "BATH_RECORD_SETTING",
    "健康_SpO2_下限": "BATH_RECORD_SETTING",
    "BATH_SLOT_OVERALL_START": "BATH_SLOT_SETTING",
    "BATH_SLOT_OVERALL_END": "BATH_SLOT_SETTING",
    "BATH_SLOT_BREAK_ENABLED": "BATH_SLOT_SETTING",
    "BATH_SLOT_BREAK_START": "BATH_SLOT_SETTING",
    "BATH_SLOT_BREAK_END": "BATH_SLOT_SETTING",
    "BATH_SLOT_STANDARD_MINUTES": "BATH_SLOT_SETTING",
}

ENTITY_CHOICES = tuple((f"No.{number}", f"No.{number}") for number in range(1, 41))


def _pk_text_subquery(model, **filters):
    return model.objects.filter(**filters).annotate(
        _history_target_id=Cast("pk", output_field=CharField()),
    ).values("_history_target_id")


def authorized_operation_histories(request):
    """Return only rows whose current feature and target-level access is known."""
    if not has_staff_permission(request, "OPERATION_HISTORY_VIEW", "view"):
        return OperationHistory.objects.none()
    role_id = SystemUser.objects.only("permission_role_id").get(pk=request.user.pk).permission_role_id
    allowed_functions = set(FunctionPermission.objects.filter(
        permission_role_id=role_id,
        view_permission=FunctionPermission.PermissionValue.ALLOW,
    ).values_list("business_function", flat=True))

    authorization = Q(pk__in=[])
    for entity, functions in ENTITY_PERMISSION.items():
        if all(function in allowed_functions for function in functions):
            model = ENTITY_MODEL[entity]
            # A DELETE operation is not proof of current target visibility.
            target_access = Q(target_record_id__in=Subquery(_pk_text_subquery(model)))
            if entity == "No.3":
                target_access = Q(target_record_id__in=Subquery(_pk_text_subquery(
                    FunctionPermission,
                    permission_role__target_account_group=PermissionRole.AccountGroup.STAFF,
                )))
            authorization |= Q(target_entity=entity) & target_access

    # No.1 is split by the current account type. Any type in a stored snapshot
    # that contradicts the current type fails closed. Actor names are not rebuilt.
    if allowed_functions.intersection({"STAFF_ACCOUNT", "FAMILY_ACCOUNT"}):
        for account_type, function in (
            (SystemUser.AccountType.STAFF, "STAFF_ACCOUNT"),
            (SystemUser.AccountType.FAMILY, "FAMILY_ACCOUNT"),
            (SystemUser.AccountType.PERSON, "FAMILY_ACCOUNT"),
        ):
            if function not in allowed_functions:
                continue
            compatible = (
                (Q(change_details__before__account_type__isnull=True)
                 | Q(change_details__before__account_type=account_type))
                & (Q(change_details__after__account_type__isnull=True)
                   | Q(change_details__after__account_type=account_type))
            )
            rows = OperationHistory.objects.filter(
                target_entity="No.1",
                target_record_id__in=Subquery(_pk_text_subquery(
                    SystemUser, account_type=account_type,
                )),
            ).filter(compatible)
            authorization |= Q(pk__in=Subquery(rows.values("pk")))

    # No.9/10 use their ordinary business view grants regardless of whether a
    # target date has since become past. Existing history snapshots do not
    # persist a distinct exception-correction marker, so date alone cannot
    # justify PAST_SCHEDULE_CORRECTION. The target must still exist.
    for entity, normal_function in (("No.9", "VISIT_CHANGE"), ("No.10", "BATH_PLAN")):
        if normal_function in allowed_functions:
            model = ENTITY_MODEL[entity]
            authorization |= (
                Q(target_entity=entity)
                & Q(target_record_id__in=Subquery(_pk_text_subquery(model)))
            )

    # No.32 is authorized by the setting code, not its category/name. Codes are
    # resolved from snapshots or the current No.32 row with an ID cast in SQL.
    for code, function in SETTING_CODE_PERMISSION.items():
        if function not in allowed_functions:
            continue
        before_code = Q(change_details__before__setting_code=code)
        after_code = Q(change_details__after__setting_code=code)
        before_missing = Q(change_details__before__setting_code__isnull=True)
        after_missing = Q(change_details__after__setting_code__isnull=True)
        explicit_code_matches = (before_code | before_missing) & (after_code | after_missing) & (before_code | after_code)
        code_not_saved_in_snapshot = before_missing & after_missing
        current_setting_matches = Q(target_record_id__in=Subquery(
            _pk_text_subquery(SystemSetting, setting_code=code),
        ))
        authorization |= Q(target_entity="No.32") & (
            explicit_code_matches | (code_not_saved_in_snapshot & current_setting_matches)
        )

    # Draft history is owner-only. Prove ownership from the saved No.33/34
    # snapshots and, for No.34, the still-current owning draft. Actor identity
    # alone never establishes draft ownership.
    history_aliases = {}
    if {"NOTEBOOK_MANAGE", "PHOTO_MANAGE"}.issubset(allowed_functions):
        history_aliases.update({
            "_history_before_notebook_id": KeyTextTransform.from_lookup("change_details__before__notebook_id"),
            "_history_before_photo_id": KeyTextTransform.from_lookup("change_details__before__photo_id"),
        })
        notebook_ids = _pk_text_subquery(Notebook)
        photo_ids = _pk_text_subquery(Photo)
        relation_snapshot_has_live_parents = (
            Q(_history_before_notebook_id__in=Subquery(notebook_ids))
            & Q(_history_before_photo_id__in=Subquery(photo_ids))
        )
        authorization |= (
            Q(target_entity="No.27")
            & Q(operation_type=OperationHistory.OperationType.RELATION_DELETE)
            & relation_snapshot_has_live_parents
        )

    if "MESSAGE_MANAGE" in allowed_functions:
        history_aliases.update({
            "_history_before_author_id": KeyTextTransform.from_lookup("change_details__before__author_id"),
            "_history_after_author_id": KeyTextTransform.from_lookup("change_details__after__author_id"),
            "_history_before_draft_id": KeyTextTransform.from_lookup("change_details__before__draft_id"),
            "_history_after_draft_id": KeyTextTransform.from_lookup("change_details__after__draft_id"),
        })
        user_id = request.user.pk
        own_draft_ids = _pk_text_subquery(ContactMessageDraft, author_id=user_id)
        all_draft_ids = _pk_text_subquery(ContactMessageDraft)
        own_relation_ids = _pk_text_subquery(ContactMessageDraftRecipient, draft__author_id=user_id)
        all_relation_ids = _pk_text_subquery(ContactMessageDraftRecipient)
        before_owner = Q(_history_before_author_id=str(user_id))
        after_owner = Q(_history_after_author_id=str(user_id))
        before_owner_consistent = Q(_history_after_author_id__isnull=True) | after_owner
        after_owner_consistent = Q(_history_before_author_id__isnull=True) | before_owner
        snapshot_owner_proof = (before_owner & before_owner_consistent) | (after_owner & after_owner_consistent)
        target_is_owned_draft_or_missing = (
            Q(target_record_id__in=Subquery(own_draft_ids))
            | ~Q(target_record_id__in=Subquery(all_draft_ids))
        )
        authorization |= Q(target_entity="No.33") & snapshot_owner_proof & target_is_owned_draft_or_missing

        owned_draft_snapshot = (
            Q(_history_before_draft_id__in=Subquery(own_draft_ids))
            | Q(_history_after_draft_id__in=Subquery(own_draft_ids))
        )
        relation_is_owned_or_missing = (
            Q(target_record_id__in=Subquery(own_relation_ids))
            | ~Q(target_record_id__in=Subquery(all_relation_ids))
        )
        authorization |= Q(target_entity="No.34") & owned_draft_snapshot & relation_is_owned_or_missing

    history_queryset = OperationHistory.objects
    history_queryset = history_queryset.annotate(**history_aliases)
    return history_queryset.filter(authorization).distinct().select_related("actor")
