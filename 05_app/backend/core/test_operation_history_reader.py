from datetime import date, timedelta
from unittest.mock import patch

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from .models import (
    BathPlan, BathSlot, ContactMessageDraft, ContactMessageDraftRecipient,
    FacilityUser, FunctionPermission, Notebook, NotebookPhotoRelation,
    OperationHistory, PermissionRole, Photo, SystemSetting, SystemUser,
    VisitPlanChange,
)


class OperationHistoryReaderTests(TestCase):
    password = "Operation-History-Reader-Test-Password-1"

    @classmethod
    def setUpTestData(cls):
        cls.role = PermissionRole.objects.create(
            role_name="履歴参照テストロール",
            target_account_group=PermissionRole.AccountGroup.STAFF,
            status=PermissionRole.Status.ENABLED,
        )
        cls.staff = SystemUser.objects.create_user(
            login_identifier="PA-HIST00000001", password=cls.password,
            permission_role=cls.role, full_name="履歴参照職員",
            account_type=SystemUser.AccountType.STAFF,
            account_status=SystemUser.AccountStatus.ENABLED,
            credential_status=SystemUser.CredentialStatus.REGULAR,
        )

    def grant(self, *codes):
        for code in codes:
            FunctionPermission.objects.update_or_create(
                permission_role=self.role, business_function=code,
                defaults={
                    "view_permission": FunctionPermission.PermissionValue.ALLOW,
                    "create_permission": FunctionPermission.PermissionValue.NOT_APPLICABLE,
                    "edit_permission": FunctionPermission.PermissionValue.NOT_APPLICABLE,
                    "delete_permission": FunctionPermission.PermissionValue.NOT_APPLICABLE,
                    "confirm_permission": FunctionPermission.PermissionValue.NOT_APPLICABLE,
                    "publish_permission": FunctionPermission.PermissionValue.NOT_APPLICABLE,
                    "manage_permission": FunctionPermission.PermissionValue.NOT_APPLICABLE,
                },
            )

    def sign_in(self):
        self.client.force_login(self.staff)

    def history(self, *, entity, record_id="1", operation="変更", details=None, actor=None, when=None):
        return OperationHistory.objects.create(
            target_entity=entity, target_record_id=str(record_id),
            operation_type=operation,
            actor_type=(OperationHistory.ActorType.SYSTEM_USER if actor else OperationHistory.ActorType.SYSTEM),
            actor=actor,
            change_details=details,
            operated_at=when or timezone.now(),
        )

    def setting(self, code):
        return SystemSetting.objects.create(
            setting_code=code, setting_name=code, setting_category="test",
            setting_value="value", value_type="文字列", is_active=True,
        )

    def facility_user(self, name="履歴対象利用者"):
        return FacilityUser.objects.create(
            full_name=name, name_kana="リレキタイショウ", care_level=FacilityUser.CareLevel.CARE_1,
            start_date=timezone.localdate() - timedelta(days=60),
        )

    def visit_change(self, target_date):
        user = self.facility_user()
        change = VisitPlanChange.objects.create(
            facility_user=user, target_date=target_date,
            change_category=VisitPlanChange.ChangeCategory.ADDITIONAL_USE,
            bathing_preference=VisitPlanChange.BathingPreference.YES,
            applicant_type=VisitPlanChange.ApplicantType.FAMILY,
            applicant_name="申請者", reason="申請理由", supplement="", is_active=True,
        )
        snapshot = {
            "facility_user_id": user.pk, "target_date": target_date.isoformat(),
            "change_category": change.change_category,
            "bathing_preference": change.bathing_preference,
            "applicant_type": change.applicant_type,
            "applicant_name": change.applicant_name, "reason": change.reason,
            "supplement": change.supplement, "is_active": change.is_active,
        }
        return change, snapshot

    def test_view_requires_operation_history_permission(self):
        self.sign_in()
        response = self.client.get(reverse("operation-history-list"))
        self.assertEqual(response.status_code, 403)

    def test_no32_is_filtered_by_actual_setting_code_permission(self):
        self.grant("OPERATION_HISTORY_VIEW", "NOTEBOOK_SYSTEM_SETTING")
        known = self.setting("NOTEBOOK_AUTOMATION_TIMES")
        other = self.setting("UNKNOWN_PRIVATE_SETTING_CODE")
        known_history = self.history(entity="No.32", record_id=known.pk,
                                     details={"after": {"setting_code": known.setting_code}})
        self.history(entity="No.32", record_id=other.pk, details={"after": {"setting_code": other.setting_code}})
        self.sign_in()

        response = self.client.get(reverse("operation-history-list"), {
            "target_entity": "No.32", "detail": str(known_history.pk),
        })

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["page_obj"].paginator.count, 1)
        self.assertContains(response, "NOTEBOOK_AUTOMATION_TIMES")
        self.assertNotContains(response, "UNKNOWN_PRIVATE_SETTING_CODE")

    def test_no32_setting_code_is_not_granted_by_category_or_name(self):
        self.grant("OPERATION_HISTORY_VIEW", "BATH_RECORD_SETTING")
        row = self.setting("NOTEBOOK_AUTOMATION_TIMES")
        self.history(entity="No.32", record_id=row.pk, details={"after": {"setting_code": row.setting_code}})
        self.sign_in()

        response = self.client.get(reverse("operation-history-list"), {"target_entity": "No.32"})

        self.assertEqual(response.context["page_obj"].paginator.count, 0)

    def test_no27_requires_both_notebook_and_photo_permissions(self):
        self.grant("OPERATION_HISTORY_VIEW", "NOTEBOOK_MANAGE")
        self.history(entity="No.27", record_id="missing-relation", operation="関連削除",
                     details={"before": {"publish_status": "公開"}})
        self.sign_in()
        response = self.client.get(reverse("operation-history-list"), {"target_entity": "No.27"})
        self.assertEqual(response.context["page_obj"].paginator.count, 0)

        self.grant("PHOTO_MANAGE")
        response = self.client.get(reverse("operation-history-list"), {"target_entity": "No.27"})
        self.assertEqual(response.context["page_obj"].paginator.count, 0)

        facility_user = self.facility_user()
        notebook = Notebook.objects.create(
            facility_user=facility_user, target_date=timezone.localdate(), body="保存済み連絡帳",
        )
        photo = Photo.objects.create(
            recorder=self.staff, photo_category=Photo.Category.GENERAL,
            file_reference="photos/test-history.jpg",
        )
        relation = NotebookPhotoRelation.objects.create(
            notebook=notebook, photo=photo, publish_status=NotebookPhotoRelation.PublishStatus.PRIVATE,
        )
        relation_id = relation.pk
        relation.delete()
        self.history(entity="No.27", record_id=relation_id, operation="関連削除", details={
            "before": {"notebook_id": notebook.pk, "photo_id": photo.pk, "publish_status": "非公開"},
            "after": None,
        })
        response = self.client.get(reverse("operation-history-list"), {"target_entity": "No.27"})
        self.assertEqual(response.context["page_obj"].paginator.count, 1)

    def test_past_no9_normal_history_keeps_visit_permission_and_requires_live_target(self):
        self.grant("OPERATION_HISTORY_VIEW", "VISIT_CHANGE")
        past = (timezone.localdate() - timedelta(days=2)).isoformat()
        change, snapshot = self.visit_change(date.fromisoformat(past))
        row = self.history(entity="No.9", record_id=change.pk, details={
            "before": None, "after": snapshot,
        })
        self.sign_in()
        response = self.client.get(reverse("operation-history-list"), {
            "target_entity": "No.9", "start_date": "", "end_date": "",
        })
        self.assertEqual(response.context["page_obj"].paginator.count, 1)
        self.assertContains(response, str(row.pk))

        change.delete()
        hidden = self.client.get(reverse("operation-history-list"), {
            "target_entity": "No.9", "start_date": "", "end_date": "",
        })
        self.assertEqual(hidden.context["page_obj"].paginator.count, 0)

    def test_past_dates_alone_do_not_grant_past_schedule_correction_permission(self):
        self.grant("OPERATION_HISTORY_VIEW", "PAST_SCHEDULE_CORRECTION")
        past_date = timezone.localdate() - timedelta(days=3)
        change, visit_snapshot = self.visit_change(past_date)
        self.history(entity="No.9", record_id=change.pk,
                     details={"before": None, "after": visit_snapshot})
        slot = BathSlot.objects.create(
            slot_number=999, start_time="09:00", end_time="09:30",
            slot_type=BathSlot.SlotType.AM, is_active=True,
        )
        plan = BathPlan.objects.create(
            target_date=past_date, bath_slot=slot, assigned_staff=self.staff,
        )
        bath_snapshot = {
            "target_date": past_date.isoformat(), "bath_slot_id": slot.pk,
            "setting_version_id": str(slot.setting_version_id),
            "facility_user_id": None, "assigned_staff_id": self.staff.pk,
        }
        self.history(entity="No.10", record_id=plan.pk,
                     details={"before": None, "after": bath_snapshot})
        self.sign_in()

        response = self.client.get(reverse("operation-history-list"), {
            "start_date": "", "end_date": "",
        })

        self.assertEqual(response.context["page_obj"].paginator.count, 0)

    def test_past_no10_normal_history_keeps_bath_plan_permission(self):
        self.grant("OPERATION_HISTORY_VIEW", "BATH_PLAN")
        past_date = timezone.localdate() - timedelta(days=2)
        slot = BathSlot.objects.create(
            slot_number=1000, start_time="10:00", end_time="10:30",
            slot_type=BathSlot.SlotType.AM, is_active=True,
        )
        plan = BathPlan.objects.create(
            target_date=past_date, bath_slot=slot, assigned_staff=self.staff,
        )
        snapshot = {
            "target_date": past_date.isoformat(), "bath_slot_id": slot.pk,
            "setting_version_id": str(slot.setting_version_id),
            "facility_user_id": None, "assigned_staff_id": self.staff.pk,
        }
        self.history(entity="No.10", record_id=plan.pk,
                     details={"before": None, "after": snapshot})
        self.sign_in()

        response = self.client.get(reverse("operation-history-list"), {
            "target_entity": "No.10", "start_date": "", "end_date": "",
        })

        self.assertEqual(response.context["page_obj"].paginator.count, 1)

    def test_no33_history_is_limited_to_current_draft_owner(self):
        self.grant("OPERATION_HISTORY_VIEW", "MESSAGE_MANAGE")
        another = SystemUser.objects.create_user(
            login_identifier="PA-HIST00000002", password=self.password,
            permission_role=self.role, full_name="別の下書き作成者",
            account_type=SystemUser.AccountType.STAFF,
            account_status=SystemUser.AccountStatus.ENABLED,
            credential_status=SystemUser.CredentialStatus.REGULAR,
        )
        own = ContactMessageDraft.objects.create(author=self.staff, content="")
        theirs = ContactMessageDraft.objects.create(author=another, content="")
        self.history(entity="No.33", record_id=own.pk, actor=self.staff,
                     details={"after": {"author_id": self.staff.pk, "content_length": 0}})
        self.history(entity="No.33", record_id=theirs.pk, actor=another,
                     details={"after": {"author_id": another.pk, "content_length": 0}})
        self.history(entity="No.33", record_id="deleted-owner-unknown", actor=self.staff,
                     operation="削除", details={"before": {"content_length": 0}})
        self.history(entity="No.33", record_id="deleted-owner-proven", actor=another,
                     operation="削除", details={"before": {"author_id": self.staff.pk, "content_length": 0}})
        self.sign_in()

        response = self.client.get(reverse("operation-history-list"), {
            "target_entity": "No.33", "start_date": "", "end_date": "",
        })

        self.assertEqual(response.context["page_obj"].paginator.count, 2)
        visible_ids = {item.target_record_id for item in response.context["page_obj"]}
        self.assertEqual(visible_ids, {str(own.pk), "deleted-owner-proven"})

    def test_no34_deleted_relation_requires_current_owned_draft_snapshot(self):
        self.grant("OPERATION_HISTORY_VIEW", "MESSAGE_MANAGE")
        draft = ContactMessageDraft.objects.create(author=self.staff, content="")
        recipient = self.facility_user("下書き宛先利用者")
        link = ContactMessageDraftRecipient.objects.create(draft=draft, facility_user=recipient)
        link_id = link.pk
        link.delete()
        self.history(entity="No.34", record_id=link_id, actor=self.staff, operation="関連削除",
                     details={"before": {"draft_id": draft.pk, "facility_user_id": recipient.pk}, "after": None})
        self.history(entity="No.34", record_id="deleted-owner-unknown", actor=self.staff,
                     operation="関連削除", details={"before": {"facility_user_id": recipient.pk}})
        self.sign_in()

        response = self.client.get(reverse("operation-history-list"), {
            "target_entity": "No.34", "start_date": "", "end_date": "",
        })

        self.assertEqual(response.context["page_obj"].paginator.count, 1)
        self.assertEqual(response.context["page_obj"][0].target_record_id, str(link_id))

    def test_actor_name_resolves_to_id_and_inactive_user_remains_searchable(self):
        self.grant("OPERATION_HISTORY_VIEW", "BATH_RECORD_SETTING")
        row = self.setting("WATER_CUP_STANDARD_ML")
        retired_actor = SystemUser.objects.create_user(
            login_identifier="PA-HIST00000002", password=self.password,
            permission_role=self.role, full_name="退職済み操作者",
            account_type=SystemUser.AccountType.STAFF,
            account_status=SystemUser.AccountStatus.DISABLED,
            credential_status=SystemUser.CredentialStatus.REVOKED,
        )
        self.history(entity="No.32", record_id=row.pk, actor=retired_actor,
                     details={"after": {"setting_code": row.setting_code}})
        self.sign_in()

        candidates = self.client.get(reverse("operation-history-list"), {
            "target_entity": "No.32", "start_date": "", "end_date": "", "actor_name": "退職済み操作者",
        })
        self.assertFalse(candidates.context["form"].is_valid())
        self.assertContains(candidates, f"ID: {retired_actor.pk}")
        selected = self.client.get(reverse("operation-history-list"), {
            "target_entity": "No.32", "start_date": "", "end_date": "",
            "actor_name": "退職済み操作者", "actor_id": str(retired_actor.pk),
        })
        self.assertEqual(selected.context["page_obj"].paginator.count, 1)

    def test_invalid_date_does_not_query_operation_history(self):
        from django.test.utils import CaptureQueriesContext
        from django.db import connection

        self.grant("OPERATION_HISTORY_VIEW")
        self.sign_in()
        with CaptureQueriesContext(connection) as captured:
            response = self.client.get(reverse("operation-history-list"), {"start_date": "not-a-date"})
        self.assertEqual(response.status_code, 200)
        self.assertFalse(any("core_operationhistory" in query["sql"].lower() for query in captured))
        self.assertTrue(response.context["form"].errors["start_date"])

    def test_query_failure_is_distinct_from_zero_results(self):
        self.grant("OPERATION_HISTORY_VIEW")
        self.sign_in()
        with patch("core.views.authorized_operation_histories", side_effect=RuntimeError("database unavailable")):
            response = self.client.get(reverse("operation-history-list"))
        self.assertContains(response, "履歴を取得できませんでした")
        self.assertTrue(response.context["fetch_error"])

    def test_page_size_and_same_timestamp_id_order(self):
        self.grant("OPERATION_HISTORY_VIEW", "BATH_RECORD_SETTING")
        setting = self.setting("WATER_CUP_STANDARD_ML")
        same_time = timezone.now()
        created = [self.history(
            entity="No.32", record_id=setting.pk,
            details={"after": {"setting_code": setting.setting_code, "sequence": index}},
            when=same_time,
        ) for index in range(51)]
        self.sign_in()
        base = {"target_entity": "No.32", "start_date": "", "end_date": ""}

        first = self.client.get(reverse("operation-history-list"), base)
        second = self.client.get(reverse("operation-history-list"), {**base, "page": "2"})

        self.assertEqual(first.context["page_obj"].paginator.count, 51)
        self.assertEqual(len(first.context["page_obj"].object_list), 50)
        self.assertEqual(len(second.context["page_obj"].object_list), 1)
        self.assertEqual(first.context["previous_page_url"], "")
        self.assertIn("target_entity=No.32", first.context["next_page_url"])
        self.assertIn("page=2", first.context["next_page_url"])
        self.assertIn("page=1", second.context["previous_page_url"])
        self.assertContains(first, 'type="checkbox"')
        ordered_ids = [item.pk for item in first.context["page_obj"].object_list]
        self.assertEqual(ordered_ids, sorted(ordered_ids))

    def test_initial_period_is_last_30_days_and_operation_types_are_or_filters(self):
        self.grant("OPERATION_HISTORY_VIEW", "BATH_RECORD_SETTING")
        setting = self.setting("WATER_CUP_STANDARD_ML")
        now = timezone.now()
        self.history(entity="No.32", record_id=setting.pk, operation="変更",
                     details={"after": {"setting_code": setting.setting_code}}, when=now)
        self.history(entity="No.32", record_id=setting.pk, operation="削除",
                     details={"before": {"setting_code": setting.setting_code}}, when=now)
        self.history(entity="No.32", record_id=setting.pk, operation="登録",
                     details={"after": {"setting_code": setting.setting_code}}, when=now - timedelta(days=31))
        self.sign_in()

        response = self.client.get(reverse("operation-history-list"), {
            "target_entity": "No.32", "operation_types": ["変更", "削除"],
        })

        self.assertEqual(response.context["page_obj"].paginator.count, 2)
        self.assertEqual(response.context["form"].fields["operation_types"].choices.__len__(), 7)
        self.assertEqual(response.context["form"].initial["start_date"], timezone.localdate() - timedelta(days=29))

    def test_no1_current_account_type_and_snapshot_must_agree(self):
        self.grant("OPERATION_HISTORY_VIEW", "STAFF_ACCOUNT")
        family_role = PermissionRole.objects.create(
            role_name="家族・本人", target_account_group=PermissionRole.AccountGroup.FAMILY_AND_PERSON,
            status=PermissionRole.Status.ENABLED,
        )
        family = SystemUser.objects.create_user(
            login_identifier="PA-FAMILY000001", password=self.password,
            permission_role=family_role, full_name="閲覧対象家族",
            account_type=SystemUser.AccountType.FAMILY,
            account_status=SystemUser.AccountStatus.ENABLED,
            credential_status=SystemUser.CredentialStatus.REGULAR,
        )
        self.history(entity="No.1", record_id=family.pk, actor=self.staff, details={
            "before": {"account_type": "家族"}, "after": {"account_type": "家族"},
        })
        self.history(entity="No.1", record_id=family.pk, actor=self.staff, details={
            "before": {"account_type": "家族"}, "after": {"account_type": "職員"},
        })
        self.sign_in()

        without_family_permission = self.client.get(reverse("operation-history-list"), {
            "target_entity": "No.1", "start_date": "", "end_date": "",
        })
        self.assertEqual(without_family_permission.context["page_obj"].paginator.count, 0)
        self.grant("FAMILY_ACCOUNT")
        with_family_permission = self.client.get(reverse("operation-history-list"), {
            "target_entity": "No.1", "start_date": "", "end_date": "",
        })
        self.assertEqual(with_family_permission.context["page_obj"].paginator.count, 1)

    def test_no2_and_no3_require_role_management_view_and_resolve_current_rows(self):
        self.grant("OPERATION_HISTORY_VIEW", "ROLE_MANAGE")
        permission = FunctionPermission.objects.get(
            permission_role=self.role, business_function="OPERATION_HISTORY_VIEW",
        )
        self.history(entity="No.2", record_id=self.role.pk, details={"after": {"role_name": self.role.role_name}})
        self.history(entity="No.3", record_id=permission.pk,
                     details={"after": {"business_function": permission.business_function}})
        self.sign_in()

        response = self.client.get(reverse("operation-history-list"), {
            "start_date": "", "end_date": "",
        })

        self.assertEqual(response.context["page_obj"].paginator.count, 2)
        self.assertEqual({row.target_entity for row in response.context["page_obj"]}, {"No.2", "No.3"})
        role_page = self.client.get(reverse("staff-role-detail", args=(self.role.pk,)))
        self.assertContains(role_page, f"target_record_id={permission.pk}")

    def test_p04_r02_incomplete_role_history_links_are_limited_to_existing_rows(self):
        self.grant("OPERATION_HISTORY_VIEW", "ROLE_MANAGE")
        other = PermissionRole.objects.create(role_name="別の履歴ロール", target_account_group=PermissionRole.AccountGroup.STAFF, status=PermissionRole.Status.DISABLED)
        other_row = FunctionPermission.objects.create(permission_role=other, business_function="HEALTH_RECORD", **{field: "NOT_APPLICABLE" for field in ("view_permission", "create_permission", "edit_permission", "delete_permission", "confirm_permission", "publish_permission", "manage_permission")})
        self.sign_in()
        response = self.client.get(reverse("staff-role-detail", args=(self.role.pk,)))
        self.assertContains(response, "権限定義が不足または不整合")
        self.assertNotContains(response, 'class="sr-matrix-scroll"')
        self.assertNotContains(response, 'data-permission-form')
        self.assertContains(response, f"target_entity=No.2&amp;target_record_id={self.role.pk}")
        for row in FunctionPermission.objects.filter(permission_role=self.role):
            self.assertContains(response, f"target_entity=No.3&amp;target_record_id={row.pk}", count=1)
        self.assertNotContains(response, f"target_entity=No.3&amp;target_record_id={other_row.pk}")

    def test_p04_r02_complete_role_has_one_history_link_per_definition(self):
        from core.management.commands.initialize_facility import APPLICABLE_OPERATIONS, OPERATION_FIELDS
        self.grant("OPERATION_HISTORY_VIEW", "ROLE_MANAGE")
        role = PermissionRole.objects.create(role_name="完全定義履歴ロール", target_account_group=PermissionRole.AccountGroup.STAFF, status=PermissionRole.Status.DISABLED)
        for code, applicable in APPLICABLE_OPERATIONS.items():
            FunctionPermission.objects.create(permission_role=role, business_function=code, **{field: "DENY" if field in applicable else "NOT_APPLICABLE" for field in OPERATION_FIELDS})
        self.sign_in()
        response = self.client.get(reverse("staff-role-detail", args=(role.pk,)))
        self.assertContains(response, 'class="sr-matrix-scroll"')
        self.assertContains(response, f"target_entity=No.2&amp;target_record_id={role.pk}")
        self.assertEqual(response.content.count(b'target_entity=No.3&amp;target_record_id='), 31)
        for row in FunctionPermission.objects.filter(permission_role=role):
            self.assertContains(response, f"target_entity=No.3&amp;target_record_id={row.pk}", count=1)

    def test_p04_r02_history_permissions_and_empty_or_fixed_role(self):
        self.grant("ROLE_MANAGE")
        empty = PermissionRole.objects.create(role_name="空定義履歴ロール", target_account_group=PermissionRole.AccountGroup.STAFF, status=PermissionRole.Status.DISABLED)
        fixed = PermissionRole.objects.create(role_name="家族・本人", target_account_group=PermissionRole.AccountGroup.FAMILY_AND_PERSON, status=PermissionRole.Status.ENABLED)
        FunctionPermission.objects.create(permission_role=fixed, business_function="HEALTH_RECORD", **{field: "NOT_APPLICABLE" for field in ("view_permission", "create_permission", "edit_permission", "delete_permission", "confirm_permission", "publish_permission", "manage_permission")})
        self.sign_in()
        response = self.client.get(reverse("staff-role-detail", args=(self.role.pk,)))
        self.assertNotContains(response, "target_entity=No.2")
        self.assertNotContains(response, "target_entity=No.3")
        self.assertEqual(self.client.get(reverse("operation-history-list")).status_code, 403)
        self.grant("OPERATION_HISTORY_VIEW")
        response = self.client.get(reverse("staff-role-detail", args=(empty.pk,)))
        self.assertContains(response, f"target_entity=No.2&amp;target_record_id={empty.pk}")
        self.assertNotContains(response, "target_entity=No.3")
        response = self.client.get(reverse("staff-role-detail", args=(fixed.pk,)))
        self.assertContains(response, "固定権限定義を確認できない")
        self.assertNotContains(response, 'class="sr-matrix-scroll"')
        self.assertNotContains(response, "target_entity=No.3")
        self.assertNotContains(response, 'data-permission-form')
        FunctionPermission.objects.filter(permission_role=self.role, business_function="ROLE_MANAGE").update(view_permission="DENY")
        self.assertEqual(self.client.get(reverse("staff-role-detail", args=(empty.pk,))).status_code, 403)
        response = self.client.get(reverse("operation-history-list"), {"target_entity": "No.3", "start_date": "", "end_date": ""})
        self.assertEqual(response.context["page_obj"].paginator.count, 0)

    def test_p04_r02_incomplete_role_server_rejects_permission_update(self):
        from django.test import RequestFactory
        from core.management.commands.initialize_facility import APPLICABLE_OPERATIONS, OPERATION_FIELDS
        from core.services.staff_account_management import ManagementOperationError, update_role_permissions
        self.grant("ROLE_MANAGE")
        FunctionPermission.objects.filter(permission_role=self.role, business_function="ROLE_MANAGE").update(manage_permission="ALLOW")
        role = PermissionRole.objects.create(role_name="不足定義更新拒否", target_account_group=PermissionRole.AccountGroup.STAFF, status=PermissionRole.Status.DISABLED)
        values = {code: {field: "DENY" if field in applicable else "NOT_APPLICABLE" for field in OPERATION_FIELDS} for code, applicable in APPLICABLE_OPERATIONS.items()}
        request = RequestFactory().post("/")
        request.user = self.staff
        with self.assertRaisesMessage(ManagementOperationError, "31業務機能の権限定義に不足または重複があります"):
            update_role_permissions(request, role.pk, values, reason="検証")
        self.assertFalse(FunctionPermission.objects.filter(permission_role=role).exists())

    def test_staff_home_link_is_permission_gated_and_revocation_blocks_detail(self):
        self.grant("OPERATION_HISTORY_VIEW", "BATH_RECORD_SETTING")
        setting = self.setting("WATER_CUP_STANDARD_ML")
        row = self.history(entity="No.32", record_id=setting.pk,
                           details={"after": {"setting_code": setting.setting_code}})
        self.sign_in()
        home = self.client.get(reverse("staff-home"))
        self.assertContains(home, "変更・操作履歴")
        listing = self.client.get(reverse("operation-history-list"), {
            "target_entity": "No.32", "start_date": "", "end_date": "",
        })
        self.assertContains(listing, f"detail={row.pk}")
        FunctionPermission.objects.filter(
            permission_role=self.role, business_function="OPERATION_HISTORY_VIEW",
        ).update(view_permission=FunctionPermission.PermissionValue.DENY)
        denied = self.client.get(reverse("operation-history-list"), {
            "target_entity": "No.32", "start_date": "", "end_date": "", "detail": str(row.pk),
        })
        self.assertEqual(denied.status_code, 403)

    def test_detail_uses_same_authorization_and_escapes_saved_json(self):
        self.grant("OPERATION_HISTORY_VIEW", "BATH_RECORD_SETTING")
        setting = self.setting("WATER_CUP_STANDARD_ML")
        allowed = self.history(entity="No.32", record_id=setting.pk, details={
            "after": {"setting_code": setting.setting_code}, "reason": "<script>alert(1)</script>",
        })
        self.history(entity="No.32", record_id=setting.pk, details={"after": {"setting_code": "UNKNOWN"}})
        self.sign_in()

        response = self.client.get(reverse("operation-history-list"), {
            "target_entity": "No.32", "start_date": "", "end_date": "", "detail": str(allowed.pk),
        })
        denied = self.client.get(reverse("operation-history-list"), {
            "target_entity": "No.32", "start_date": "", "end_date": "", "detail": str(allowed.pk + 1),
        })

        self.assertEqual(response.context["detail"].pk, allowed.pk)
        self.assertContains(response, "&lt;script&gt;alert(1)&lt;/script&gt;")
        self.assertNotContains(response, "<script>alert(1)</script>")
        self.assertIsNone(denied.context["detail"])
        self.assertTrue(denied.context["detail_error"])

    def test_unknown_entity_is_not_returned_and_get_does_not_write(self):
        self.grant("OPERATION_HISTORY_VIEW")
        self.history(entity="No.30", record_id="1", details={"event": "should be hidden"})
        before = OperationHistory.objects.count()
        self.sign_in()

        response = self.client.get(reverse("operation-history-list"), {"target_entity": "No.30"})

        self.assertEqual(response.context["page_obj"].paginator.count, 0)
        self.assertEqual(OperationHistory.objects.count(), before)
