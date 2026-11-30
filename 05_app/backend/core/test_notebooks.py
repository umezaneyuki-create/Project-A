from datetime import date, datetime, time, timedelta
from io import BytesIO
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeout
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import shutil
import subprocess
import threading
import unittest
from unittest.mock import patch
from types import SimpleNamespace
from urllib.parse import parse_qs, urlparse

from django.db import DatabaseError, IntegrityError, close_old_connections, connection, transaction
from django.core.exceptions import PermissionDenied
from django.test import RequestFactory, TestCase, TransactionTestCase
from django.utils import timezone

from core.models import (
    ActivityMaster,
    ActivityObservationRecord,
    ActivityPlan,
    ActivityRecord,
    BathPlan,
    BathSlot,
    FacilityUser,
    FunctionPermission,
    HealthRecord,
    MealMenu,
    MealRecord,
    Notebook,
    NotebookPhotoRelation,
    OtherRecord,
    OperationHistory,
    PermissionRole,
    Photo,
    PhotoFacilityUserRelation,
    SystemUser,
    WaterRecord,
)
from core.services.notebooks import (
    NotebookOperationError,
    add_notebook_relation_for_tag,
    create_notebook,
    confirm_notebook,
    current_vitals,
    get_published_display,
    edit_notebook,
    reconfirm_notebook_vitals,
    publish_notebook,
    save_and_confirm_notebook,
    start_notebook_edit,
    remove_notebook_relation_for_tag,
    require_notebook_delete_allowed,
)
from core.services.photos import PhotoOperationError, set_notebook_photo_publication


class NotebookFoundationTests(TestCase):
    def setUp(self):
        self.role = PermissionRole.objects.create(
            role_name="連絡帳基盤テスト職員",
            target_account_group=PermissionRole.AccountGroup.STAFF,
            status=PermissionRole.Status.ENABLED,
        )
        self.staff = SystemUser.objects.create_user(
            login_identifier="PA-NOTEBOOK0001",
            full_name="連絡帳テスト職員",
            account_type=SystemUser.AccountType.STAFF,
            account_status=SystemUser.AccountStatus.ENABLED,
            credential_status=SystemUser.CredentialStatus.REGULAR,
            permission_role=self.role,
        )
        FunctionPermission.objects.create(
            permission_role=self.role,
            business_function="NOTEBOOK_MANAGE",
            view_permission="ALLOW",
            create_permission="ALLOW",
            edit_permission="ALLOW",
            delete_permission="ALLOW",
            confirm_permission="ALLOW",
            publish_permission="ALLOW",
            manage_permission="NOT_APPLICABLE",
        )
        FunctionPermission.objects.create(
            permission_role=self.role,
            business_function="PHOTO_MANAGE",
            view_permission="ALLOW",
            create_permission="ALLOW",
            edit_permission="ALLOW",
            delete_permission="ALLOW",
            confirm_permission="NOT_APPLICABLE",
            publish_permission="NOT_APPLICABLE",
            manage_permission="NOT_APPLICABLE",
        )
        self.request = RequestFactory().post("/internal/notebooks/create/")
        self.request.user = self.staff
        self.user_a = FacilityUser.objects.create(
            full_name="連絡帳対象A", name_kana="レンラクチョウタイショウエー",
            care_level=FacilityUser.CareLevel.CARE_1, start_date=date(2020, 1, 1),
        )
        self.user_b = FacilityUser.objects.create(
            full_name="連絡帳対象B", name_kana="レンラクチョウタイショウビー",
            care_level=FacilityUser.CareLevel.CARE_1, start_date=date(2020, 1, 1),
        )
        self.target_date = timezone.localdate()
        from core.models import FacilityOperationVersion, WeeklyPlanVersion
        FacilityOperationVersion.objects.create(
            effective_date=date(2000, 1, 1),
            **{name: FacilityOperationVersion.DayValue.OPEN for name in
               ("sunday", "monday", "tuesday", "wednesday", "thursday", "friday", "saturday")},
            holiday_policy=FacilityOperationVersion.HolidayPolicy.GENERALLY_OPEN,
        )
        for user in (self.user_a, self.user_b):
            WeeklyPlanVersion.objects.create(
                facility_user=user, effective_date=date(2020, 1, 1),
                **{f"attendance_{day}": WeeklyPlanVersion.DayValue.YES for day in
                   ("sun", "mon", "tue", "wed", "thu", "fri", "sat")},
                **{f"bathing_{day}": WeeklyPlanVersion.DayValue.NO for day in
                   ("sun", "mon", "tue", "wed", "thu", "fri", "sat")},
            )

    def _photo(self, user, *, captured_at=None):
        if captured_at is not None and timezone.is_naive(captured_at):
            captured_at = timezone.make_aware(captured_at)
        photo = Photo.objects.create(
            recorder=self.staff,
            photo_category=Photo.Category.GENERAL,
            file_reference="photos/test/private.jpg",
            captured_at=captured_at,
        )
        return PhotoFacilityUserRelation.objects.create(photo=photo, facility_user=user), photo

    def _notebook(self, *, user=None, target_date=None, state=Notebook.Status.DRAFT):
        kwargs = {}
        if state != Notebook.Status.DRAFT:
            kwargs.update(confirmer=self.staff, confirmed_at=timezone.now())
        return Notebook.objects.create(
            facility_user=user or self.user_a,
            target_date=target_date or self.target_date,
            body="本日の様子をお知らせします。",
            notebook_status=state,
            **kwargs,
        )

    def _grant_view(self, business_function, *, allow=True):
        values = {f"{operation}_permission": "NOT_APPLICABLE" for operation in
                  ("view", "create", "edit", "delete", "confirm", "publish", "manage")}
        values["view_permission"] = "ALLOW" if allow else "DENY"
        FunctionPermission.objects.update_or_create(
            permission_role=self.role, business_function=business_function, defaults=values,
        )

    def _detail_response(self, user=None, *, target_date=None, query=""):
        from core.views import notebook_detail
        user = user or self.user_a
        target_date = target_date or self.target_date
        request = RequestFactory().get(f"/staff/notebooks/{user.pk}/?date={target_date.isoformat()}{query}")
        request.user = self.staff
        return notebook_detail(request, user.pk)

    def test_t01_models_have_the_approved_fourteen_and_four_attributes(self):
        self.assertEqual(len([f for f in Notebook._meta.local_fields if not f.many_to_many]), 14)
        self.assertEqual(len([f for f in NotebookPhotoRelation._meta.local_fields if not f.many_to_many]), 4)
        self.assertEqual(Notebook._meta.verbose_name, "連絡帳")
        self.assertEqual(NotebookPhotoRelation._meta.verbose_name, "連絡帳－写真関連")
        self.assertEqual(NotebookPhotoRelation._meta.get_field("publish_status").default,
                         NotebookPhotoRelation.PublishStatus.PRIVATE)

    def test_t02_body_is_required_and_whitespace_only_is_rejected(self):
        for body in ("", " \t\n "):
            with self.subTest(body=repr(body)), self.assertRaises(IntegrityError), transaction.atomic():
                Notebook.objects.create(facility_user=self.user_a, target_date=self.target_date, body=body)

    def test_t03_user_and_date_are_unique_without_overwriting_existing_notebook(self):
        self._notebook()
        with self.assertRaises(IntegrityError), transaction.atomic():
            Notebook.objects.create(facility_user=self.user_a, target_date=self.target_date, body="二件目")
        self.assertEqual(Notebook.objects.get().body, "本日の様子をお知らせします。")

    def test_t04_confirmation_fields_and_optional_vitals_are_consistent(self):
        with self.assertRaises(IntegrityError), transaction.atomic():
            Notebook.objects.create(
                facility_user=self.user_a, target_date=self.target_date, body="本文",
                notebook_status=Notebook.Status.CONFIRMED,
            )
        confirmed = self._notebook(state=Notebook.Status.CONFIRMED)
        self.assertIsNone(confirmed.confirmed_temperature)
        with self.assertRaises(IntegrityError), transaction.atomic():
            Notebook.objects.create(
                facility_user=self.user_b, target_date=self.target_date, body="本文",
                confirmed_systolic_blood_pressure=120,
            )

    def test_t05_explicit_body_create_generates_only_matching_private_photo_relations(self):
        tag_a, photo_a = self._photo(self.user_a)
        _, photo_other_user = self._photo(self.user_b)
        _, photo_other_day = self._photo(
            self.user_a, captured_at=datetime.combine(self.target_date - timedelta(days=1), datetime.min.time())
        )
        self.assertFalse(Notebook.objects.exists())
        notebook = create_notebook(
            self.request, facility_user_id=self.user_a.pk,
            target_date=self.target_date, body="職員が確定した本文",
        )
        links = list(NotebookPhotoRelation.objects.filter(notebook=notebook))
        self.assertEqual([row.photo_id for row in links], [photo_a.pk])
        self.assertEqual(links[0].publish_status, NotebookPhotoRelation.PublishStatus.PRIVATE)
        self.assertNotEqual(photo_other_user.pk, links[0].photo_id)
        self.assertNotEqual(photo_other_day.pk, links[0].photo_id)
        self.assertTrue(OperationHistory.objects.filter(target_entity="No.26", target_record_id=str(notebook.pk)).exists())
        self.assertTrue(OperationHistory.objects.filter(target_entity="No.27", target_record_id=str(links[0].pk)).exists())
        self.assertEqual(tag_a.facility_user_id, self.user_a.pk)

    def test_t06_duplicate_create_is_rejected_and_does_not_overwrite_body(self):
        first = create_notebook(self.request, facility_user_id=self.user_a.pk,
                                target_date=self.target_date, body="元の本文")
        with self.assertRaises(NotebookOperationError):
            create_notebook(self.request, facility_user_id=self.user_a.pk,
                            target_date=self.target_date, body="上書きしてはいけない")
        first.refresh_from_db()
        self.assertEqual(first.body, "元の本文")

    def test_t07_create_permission_is_required_and_failure_writes_nothing(self):
        FunctionPermission.objects.filter(permission_role=self.role, business_function="NOTEBOOK_MANAGE").update(
            create_permission="DENY"
        )
        with self.assertRaises(NotebookOperationError):
            create_notebook(self.request, facility_user_id=self.user_a.pk,
                            target_date=self.target_date, body="本文")
        self.assertFalse(Notebook.objects.exists())
        self.assertFalse(OperationHistory.objects.exists())

    def test_t08_tag_added_after_notebook_generates_private_link_and_audit(self):
        notebook = self._notebook()
        tag, photo = self._photo(self.user_a)
        relation = add_notebook_relation_for_tag(tag, actor=self.staff)
        self.assertEqual(relation.notebook_id, notebook.pk)
        self.assertEqual(relation.photo_id, photo.pk)
        self.assertEqual(relation.publish_status, NotebookPhotoRelation.PublishStatus.PRIVATE)
        self.assertTrue(OperationHistory.objects.filter(target_entity="No.27", target_record_id=str(relation.pk)).exists())

    def test_t09_tag_removal_removes_only_its_matching_private_link(self):
        notebook_a = self._notebook()
        notebook_b = self._notebook(user=self.user_b)
        tag_a, photo = self._photo(self.user_a)
        tag_b = PhotoFacilityUserRelation.objects.create(photo=photo, facility_user=self.user_b)
        link_a = NotebookPhotoRelation.objects.create(notebook=notebook_a, photo=photo)
        link_b = NotebookPhotoRelation.objects.create(notebook=notebook_b, photo=photo)
        remove_notebook_relation_for_tag(tag_a, actor=self.staff)
        self.assertFalse(NotebookPhotoRelation.objects.filter(pk=link_a.pk).exists())
        self.assertTrue(NotebookPhotoRelation.objects.filter(pk=link_b.pk).exists())
        self.assertTrue(PhotoFacilityUserRelation.objects.filter(pk=tag_b.pk).exists())

    def test_t10_published_photo_relation_cannot_be_removed(self):
        notebook = self._notebook()
        tag, photo = self._photo(self.user_a)
        relation = NotebookPhotoRelation.objects.create(
            notebook=notebook, photo=photo, publish_status=NotebookPhotoRelation.PublishStatus.PUBLISHED,
        )
        with self.assertRaises(NotebookOperationError):
            remove_notebook_relation_for_tag(tag, actor=self.staff)
        self.assertTrue(NotebookPhotoRelation.objects.filter(pk=relation.pk).exists())
        self.assertTrue(PhotoFacilityUserRelation.objects.filter(pk=tag.pk).exists())

    def test_t11_source_delete_state_allows_missing_or_draft_but_blocks_reviewed_states(self):
        self.assertEqual(require_notebook_delete_allowed(
            facility_user_id=self.user_a.pk, target_date=self.target_date, error_type=NotebookOperationError,
        ), "未作成")
        self._notebook()
        self.assertEqual(require_notebook_delete_allowed(
            facility_user_id=self.user_a.pk, target_date=self.target_date, error_type=NotebookOperationError,
        ), Notebook.Status.DRAFT)
        Notebook.objects.all().delete()
        for state in (Notebook.Status.CONFIRMED, Notebook.Status.PUBLISHED):
            self._notebook(state=state)
            with self.subTest(state=state), self.assertRaises(NotebookOperationError):
                require_notebook_delete_allowed(
                    facility_user_id=self.user_a.pk, target_date=self.target_date,
                    error_type=NotebookOperationError,
                )
            Notebook.objects.all().delete()

    def test_t12_audit_failure_rolls_back_notebook_creation(self):
        with patch("core.services.notebooks._history", side_effect=IntegrityError("audit failure")):
            with self.assertRaises(NotebookOperationError):
                create_notebook(self.request, facility_user_id=self.user_a.pk,
                                target_date=self.target_date, body="本文")
        self.assertFalse(Notebook.objects.exists())
        self.assertFalse(NotebookPhotoRelation.objects.exists())

    def test_t13_photo_service_tag_add_and_remove_are_atomic_with_no27(self):
        from core.services.photos import add_photo_tag, issue_photo_token, remove_photo_tag

        notebook = self._notebook()
        _, photo = self._photo(self.user_a)
        PhotoFacilityUserRelation.objects.filter(photo=photo).delete()
        add_photo_tag(
            self.request, photo_id=photo.pk,
            token=issue_photo_token(actor_id=self.staff.pk, photo=photo, operation="tag_add"),
            facility_user_id=self.user_a.pk,
        )
        tag = PhotoFacilityUserRelation.objects.get(photo=photo, facility_user=self.user_a)
        relation = NotebookPhotoRelation.objects.get(notebook=notebook, photo=photo)
        self.assertEqual(relation.publish_status, NotebookPhotoRelation.PublishStatus.PRIVATE)
        remove_photo_tag(
            self.request, photo_id=photo.pk, tag_id=tag.pk,
            token=issue_photo_token(actor_id=self.staff.pk, photo=photo, operation="tag_remove", tag_id=tag.pk),
        )
        self.assertFalse(NotebookPhotoRelation.objects.filter(pk=relation.pk).exists())
        self.assertFalse(PhotoFacilityUserRelation.objects.filter(pk=tag.pk).exists())

    def test_t14_photo_service_tag_remove_refuses_published_no27(self):
        from core.services.photos import PhotoOperationError, issue_photo_token, remove_photo_tag

        notebook = self._notebook()
        tag, photo = self._photo(self.user_a)
        relation = NotebookPhotoRelation.objects.create(
            notebook=notebook, photo=photo, publish_status=NotebookPhotoRelation.PublishStatus.PUBLISHED,
        )
        with self.assertRaises(PhotoOperationError):
            remove_photo_tag(
                self.request, photo_id=photo.pk, tag_id=tag.pk,
                token=issue_photo_token(actor_id=self.staff.pk, photo=photo, operation="tag_remove", tag_id=tag.pk),
            )
        self.assertTrue(NotebookPhotoRelation.objects.filter(pk=relation.pk).exists())
        self.assertTrue(PhotoFacilityUserRelation.objects.filter(pk=tag.pk).exists())

    def test_t17_invalid_notebook_status_is_rejected_by_database(self):
        notebook = self._notebook()
        old_status = notebook.notebook_status
        old_confirmer_id = notebook.confirmer_id
        old_confirmed_at = notebook.confirmed_at
        with self.assertRaises(IntegrityError), transaction.atomic():
            Notebook.objects.filter(pk=notebook.pk).update(notebook_status="不正状態")
        notebook.refresh_from_db()
        self.assertEqual(notebook.notebook_status, old_status)
        self.assertEqual(notebook.confirmer_id, old_confirmer_id)
        self.assertEqual(notebook.confirmed_at, old_confirmed_at)

    def test_t18_no27_audit_failure_after_relation_insert_rolls_back_no26_no27_and_history(self):
        self._photo(self.user_a)
        original_history = __import__("core.services.notebooks", fromlist=["_history"])._history

        def fail_after_no27_insert(*, entity, **kwargs):
            if entity == "No.27":
                raise IntegrityError("injected No.27 audit failure")
            return original_history(entity=entity, **kwargs)

        with patch("core.services.notebooks._history", side_effect=fail_after_no27_insert):
            with self.assertRaises(NotebookOperationError):
                create_notebook(
                    self.request, facility_user_id=self.user_a.pk,
                    target_date=self.target_date, body="監査ロールバック確認",
                )
        self.assertFalse(Notebook.objects.exists())
        self.assertFalse(NotebookPhotoRelation.objects.exists())
        self.assertFalse(OperationHistory.objects.filter(target_entity__in=("No.26", "No.27")).exists())

    def test_t19_photo_tag_audit_failure_rolls_back_new_tag_and_no27_but_preserves_existing_data(self):
        from core.services.photos import PhotoOperationError, add_photo_tag, issue_photo_token

        notebook = create_notebook(
            self.request, facility_user_id=self.user_a.pk,
            target_date=self.target_date, body="既存連絡帳",
        )
        tag_other, photo = self._photo(self.user_b)
        existing_history_ids = set(OperationHistory.objects.values_list("pk", flat=True))
        original_history = __import__("core.services.notebooks", fromlist=["_history"])._history

        def fail_after_no27_insert(*, entity, **kwargs):
            if entity == "No.27":
                raise IntegrityError("injected No.27 audit failure")
            return original_history(entity=entity, **kwargs)

        with patch("core.services.notebooks._history", side_effect=fail_after_no27_insert):
            with self.assertRaises(PhotoOperationError):
                add_photo_tag(
                    self.request, photo_id=photo.pk,
                    token=issue_photo_token(actor_id=self.staff.pk, photo=photo, operation="tag_add"),
                    facility_user_id=self.user_a.pk,
                )
        self.assertTrue(Notebook.objects.filter(pk=notebook.pk).exists())
        self.assertTrue(Photo.objects.filter(pk=photo.pk).exists())
        self.assertTrue(PhotoFacilityUserRelation.objects.filter(pk=tag_other.pk).exists())
        self.assertFalse(PhotoFacilityUserRelation.objects.filter(photo=photo, facility_user=self.user_a).exists())
        self.assertFalse(NotebookPhotoRelation.objects.filter(notebook=notebook, photo=photo).exists())
        self.assertEqual(set(OperationHistory.objects.values_list("pk", flat=True)), existing_history_ids)

    def test_t20_draft_edit_and_confirmed_edit_clear_confirmation_and_vitals(self):
        notebook = create_notebook(self.request, facility_user_id=self.user_a.pk,
                                   target_date=self.target_date, body="初稿")
        notebook = edit_notebook(self.request, notebook_id=notebook.pk, body="修正本文",
                                 expected_updated_at=notebook.updated_at.isoformat())
        self.assertEqual(notebook.body, "修正本文")
        self.assertEqual(notebook.notebook_status, Notebook.Status.DRAFT)
        notebook.notebook_status = Notebook.Status.CONFIRMED
        notebook.confirmer = self.staff
        notebook.confirmed_at = timezone.now()
        notebook.confirmed_temperature = "36.5"
        notebook.save()
        notebook = edit_notebook(self.request, notebook_id=notebook.pk, body="再修正",
                                 expected_updated_at=notebook.updated_at.isoformat())
        self.assertEqual(notebook.notebook_status, Notebook.Status.DRAFT)
        self.assertIsNone(notebook.confirmer_id)
        self.assertIsNone(notebook.confirmed_at)
        self.assertIsNone(notebook.confirmed_temperature)

    def test_t21_confirm_snapshots_only_present_values_and_audits_confirmation(self):
        HealthRecord.objects.create(
            facility_user=self.user_a, target_date=self.target_date,
            confirmed_temperature="36.7", confirmed_systolic_blood_pressure=121,
            confirmed_diastolic_blood_pressure=78, confirmed_pulse=72,
            confirmed_oxygen_saturation=None,
            confirmation_status=HealthRecord.ConfirmationStatus.CONFIRMED,
            confirmed_by=self.staff, confirmed_at=timezone.now(),
        )
        notebook = create_notebook(self.request, facility_user_id=self.user_a.pk,
                                   target_date=self.target_date, body="確認本文")
        notebook = confirm_notebook(self.request, notebook_id=notebook.pk,
                                    expected_updated_at=notebook.updated_at.isoformat())
        self.assertEqual(notebook.notebook_status, Notebook.Status.CONFIRMED)
        self.assertEqual(str(notebook.confirmed_temperature), "36.7")
        self.assertEqual(notebook.confirmed_systolic_blood_pressure, 121)
        self.assertIsNone(notebook.confirmed_oxygen_saturation)
        self.assertTrue(OperationHistory.objects.filter(target_entity="No.26", target_record_id=str(notebook.pk),
                                                        operation_type=OperationHistory.OperationType.CONFIRM).exists())

    def test_t22_unresolved_health_review_blocks_notebook_confirmation(self):
        HealthRecord.objects.create(facility_user=self.user_a, target_date=self.target_date,
                                    confirmation_status=HealthRecord.ConfirmationStatus.UNCONFIRMED)
        notebook = create_notebook(self.request, facility_user_id=self.user_a.pk,
                                   target_date=self.target_date, body="確認本文")
        with self.assertRaises(NotebookOperationError):
            confirm_notebook(self.request, notebook_id=notebook.pk,
                             expected_updated_at=notebook.updated_at.isoformat())
        notebook.refresh_from_db()
        self.assertEqual(notebook.notebook_status, Notebook.Status.DRAFT)
        self.assertIsNone(notebook.confirmer_id)

    def test_t23_stale_edit_and_audit_failure_preserve_latest_notebook(self):
        notebook = create_notebook(self.request, facility_user_id=self.user_a.pk,
                                   target_date=self.target_date, body="初稿")
        stale = notebook.updated_at.isoformat()
        saved = edit_notebook(self.request, notebook_id=notebook.pk, body="最新本文",
                              expected_updated_at=stale)
        with self.assertRaises(NotebookOperationError):
            edit_notebook(self.request, notebook_id=notebook.pk, body="古い本文",
                          expected_updated_at=stale)
        saved.refresh_from_db()
        with patch("core.services.notebooks._history", side_effect=IntegrityError("audit fail")):
            with self.assertRaises(NotebookOperationError):
                edit_notebook(self.request, notebook_id=saved.pk, body="監査失敗本文",
                              expected_updated_at=saved.updated_at.isoformat())
        saved.refresh_from_db()
        self.assertEqual(saved.body, "最新本文")

    def test_t24_explicit_reconfirmation_refreshes_vitals_and_keeps_confirmed_state(self):
        notebook = self._notebook(state=Notebook.Status.CONFIRMED)
        HealthRecord.objects.create(
            facility_user=self.user_a, target_date=self.target_date,
            confirmed_temperature="37.1", confirmation_status=HealthRecord.ConfirmationStatus.CONFIRMED,
            confirmed_by=self.staff, confirmed_at=timezone.now(),
        )
        before = notebook.updated_at.isoformat()
        notebook = reconfirm_notebook_vitals(self.request, notebook_id=notebook.pk,
                                             expected_updated_at=before)
        self.assertEqual(notebook.notebook_status, Notebook.Status.CONFIRMED)
        self.assertEqual(str(notebook.confirmed_temperature), "37.1")

    def test_t25_starting_confirmed_edit_invalidates_confirmation_before_body_save(self):
        notebook = self._notebook(state=Notebook.Status.CONFIRMED)
        notebook.confirmed_temperature = "36.8"
        notebook.save()
        notebook = start_notebook_edit(self.request, notebook_id=notebook.pk,
                                       expected_updated_at=notebook.updated_at.isoformat())
        self.assertEqual(notebook.notebook_status, Notebook.Status.DRAFT)
        self.assertIsNone(notebook.confirmer_id)
        self.assertIsNone(notebook.confirmed_at)
        self.assertIsNone(notebook.confirmed_temperature)

    def test_t26_notebook_screens_render_without_creating_data(self):
        from core.views import notebook_detail, notebook_list
        factory = RequestFactory()
        detail_request = factory.get(f"/staff/notebooks/{self.user_a.pk}/")
        detail_request.user = self.staff
        response = notebook_detail(detail_request, self.user_a.pk)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "連絡帳本文を作成")
        self.assertFalse(Notebook.objects.exists())
        list_request = factory.get("/staff/notebooks/")
        list_request.user = self.staff
        response = notebook_list(list_request)
        self.assertEqual(response.status_code, 200)
        self.assertFalse(Notebook.objects.exists())

    def test_t27_body_edit_and_confirmation_commit_together(self):
        notebook = create_notebook(self.request, facility_user_id=self.user_a.pk,
                                   target_date=self.target_date, body="初稿")
        confirmed = save_and_confirm_notebook(
            self.request, notebook_id=notebook.pk, body="最終確認本文",
            expected_updated_at=notebook.updated_at.isoformat(),
        )
        self.assertEqual(confirmed.body, "最終確認本文")
        self.assertEqual(confirmed.notebook_status, Notebook.Status.CONFIRMED)
        history = OperationHistory.objects.filter(target_entity="No.26", target_record_id=str(notebook.pk),
                                                  operation_type=OperationHistory.OperationType.CONFIRM).latest("id")
        self.assertEqual(history.change_details["after"]["body"], "最終確認本文")

    def test_t28_confirmation_audit_failure_rolls_back_body_state_and_vitals(self):
        notebook = create_notebook(self.request, facility_user_id=self.user_a.pk,
                                   target_date=self.target_date, body="保存済み本文")
        with patch("core.services.notebooks._history", side_effect=DatabaseError("audit unavailable")):
            with self.assertRaises(NotebookOperationError):
                save_and_confirm_notebook(
                    self.request, notebook_id=notebook.pk, body="監査失敗本文",
                    expected_updated_at=notebook.updated_at.isoformat(),
                )
        notebook.refresh_from_db()
        self.assertEqual(notebook.body, "保存済み本文")
        self.assertEqual(notebook.notebook_status, Notebook.Status.DRAFT)
        self.assertIsNone(notebook.confirmer_id)
        self.assertEqual(OperationHistory.objects.filter(target_entity="No.26", target_record_id=str(notebook.pk)).count(), 1)

    def test_t29_edit_permission_is_rechecked_at_save_time(self):
        notebook = create_notebook(self.request, facility_user_id=self.user_a.pk,
                                   target_date=self.target_date, body="既存本文")
        FunctionPermission.objects.filter(permission_role=self.role, business_function="NOTEBOOK_MANAGE").update(
            edit_permission="DENY"
        )
        with self.assertRaises(NotebookOperationError):
            edit_notebook(self.request, notebook_id=notebook.pk, body="権限剥奪後の変更",
                          expected_updated_at=notebook.updated_at.isoformat())
        notebook.refresh_from_db()
        self.assertEqual(notebook.body, "既存本文")

    def test_v1_list_state_counts_sorting_visit_scope_and_pending_entry(self):
        from core.views import notebook_list

        users = [self.user_a, self.user_b]
        users[0].full_name, users[0].name_kana = "未作成利用者", "オ"
        users[0].save(update_fields=("full_name", "name_kana"))
        users[1].full_name, users[1].name_kana = "下書き利用者B", "イ"
        users[1].save(update_fields=("full_name", "name_kana"))
        draft_without_pending = FacilityUser.objects.create(
            full_name="下書き利用者A", name_kana="ア", care_level=FacilityUser.CareLevel.CARE_1,
            start_date=date(2020, 1, 1),
        )
        confirmed = FacilityUser.objects.create(
            full_name="確認済み利用者", name_kana="ウ", care_level=FacilityUser.CareLevel.CARE_1,
            start_date=date(2020, 1, 1),
        )
        published = FacilityUser.objects.create(
            full_name="公開済み利用者", name_kana="エ", care_level=FacilityUser.CareLevel.CARE_1,
            start_date=date(2020, 1, 1),
        )
        nonvisitor = FacilityUser.objects.create(
            full_name="本日対象外", name_kana="ガイ", care_level=FacilityUser.CareLevel.CARE_1,
            start_date=date(2020, 1, 1),
        )
        self._notebook(user=self.user_b, state=Notebook.Status.DRAFT)
        self._notebook(user=draft_without_pending, state=Notebook.Status.DRAFT)
        self._notebook(user=confirmed, state=Notebook.Status.CONFIRMED)
        self._notebook(user=published, state=Notebook.Status.PUBLISHED)
        self._grant_view("HEALTH_RECORD")
        HealthRecord.objects.create(
            facility_user=self.user_b, target_date=self.target_date,
            confirmation_status=HealthRecord.ConfirmationStatus.UNCONFIRMED,
        )
        active_ids = {u.pk for u in users + [draft_without_pending, confirmed, published]}
        request = RequestFactory().get("/staff/notebooks/")
        request.user = self.staff
        with patch("core.views.derive_facility_user_status", return_value="利用中"), \
             patch("core.services.visit_schedule.derive_daily_visit", side_effect=lambda u, _d: SimpleNamespace(
                 status="基本利用" if u.pk in active_ids else "休み")):
            response = notebook_list(request)

        html = response.content.decode()
        order = [html.index(name) for name in (
            "未作成利用者", "下書き利用者B", "下書き利用者A", "確認済み利用者", "公開済み利用者",
        )]
        self.assertEqual(order, sorted(order))
        self.assertNotIn("本日対象外", html)
        for count in ("<span>未作成</span><strong><span>1</span><small>件</small></strong>", "<span>下書き</span><strong><span>2</span><small>件</small></strong>", "<span>確認済み</span><strong><span>1</span><small>件</small></strong>", "<span>公開済み</span><strong><span>1</span><small>件</small></strong>"):
            self.assertIn(count, html)
        self.assertIn("data-pending-count", html)
        self.assertEqual(html.count("data-pending-count"), 1)
        self.assertIn("review_from=list", html)
        self.assertIn("下書き利用者A", html[html.index("data-pending-count"):])
        self.assertIn(f"/staff/notebooks/{self.user_a.pk}/?date={self.target_date.isoformat()}", html)
        self.assertIn('<td data-label="元記録の要確認"></td>', html)
        self.assertNotIn("連絡帳本文を作成", html)

    def test_list_schedule_uses_today_and_preserves_list_on_failure(self):
        from core.views import notebook_list
        request = RequestFactory().get("/staff/notebooks/")
        request.user = self.staff
        with patch("core.views.derive_facility_user_status", return_value="利用中"), \
             patch("core.services.visit_schedule.derive_daily_visit", return_value=SimpleNamespace(status="基本利用")), \
             patch("core.services.notebook_automation.schedule_display") as display:
            display.return_value = {"today": {"generate": "09:15", "publish": "17:30"},
                                    "pending": {"generate": "10:45", "publish": "18:30"}}
            response = notebook_list(request)
            self.assertContains(response, "09:15")
            self.assertContains(response, "17:30")
            self.assertNotContains(response, "10:45")
            self.assertNotContains(response, "18:30")
            display.assert_called_once_with(today=self.target_date)
            display.side_effect = DatabaseError("unavailable")
            response = notebook_list(request)
            self.assertContains(response, "取得できません", count=2)
            self.assertContains(response, self.user_a.full_name)

    def test_v2_detail_isolates_daily_records_and_respects_no23_classification_rights(self):
        from core.views import notebook_detail

        for function in ("HEALTH_RECORD", "BATH_RECORD", "MEAL_RECORD", "WATER_RECORD",
                         "ACTIVITY_RECORD", "ACTIVITY_OBSERVATION", "OTHER_RECORD"):
            self._grant_view(function)
        yesterday = self.target_date - timedelta(days=1)
        HealthRecord.objects.create(facility_user=self.user_a, target_date=self.target_date,
                                    confirmed_temperature="36.6")
        HealthRecord.objects.create(facility_user=self.user_b, target_date=self.target_date,
                                    confirmed_temperature="38.8")
        HealthRecord.objects.create(facility_user=self.user_a, target_date=yesterday,
                                    confirmed_temperature="39.9")
        slot = BathSlot.objects.create(slot_number=1, start_time=time(9), end_time=time(9, 30),
                                       slot_type=BathSlot.SlotType.AM)
        BathPlan.objects.create(target_date=self.target_date, bath_slot=slot, facility_user=self.user_a)
        menu = MealMenu.objects.create(target_date=self.target_date, meal_type=MealMenu.MealType.LUNCH,
                                       menu_content="当日昼食メニュー")
        MealRecord.objects.create(facility_user=self.user_a, meal_menu=menu, recorder=self.staff,
                                  main_portion=MealRecord.Portion.FULL, side_portion=MealRecord.Portion.EIGHT_TENTHS,
                                  note_publish_status=MealRecord.PublishStatus.PRIVATE)
        WaterRecord.objects.create(facility_user=self.user_a, recorded_by=self.staff,
                                   cup_count=2, cup_ml=150, drink_type="当日水分", created_at=timezone.now())
        WaterRecord.objects.create(facility_user=self.user_a, recorded_by=self.staff,
                                   cup_count=1, cup_ml=100, drink_type="前日水分",
                                   created_at=timezone.now() - timedelta(days=1))
        master = ActivityMaster.objects.create(activity_name="当日体操", activity_category=ActivityMaster.Category.EXERCISE)
        plan_today = ActivityPlan.objects.create(activity_master=master, target_date=self.target_date)
        plan_yesterday = ActivityPlan.objects.create(activity_master=master, target_date=yesterday)
        activity_today = ActivityRecord.objects.create(
            facility_user=self.user_a, activity_plan=plan_today, recorder=self.staff,
            attendance=ActivityRecord.Attendance.PARTICIPATED, supplement="当日活動補足",
        )
        ActivityRecord.objects.create(
            facility_user=self.user_b, activity_plan=plan_today, recorder=self.staff,
            attendance=ActivityRecord.Attendance.PARTICIPATED, supplement="他利用者活動",
        )
        ActivityRecord.objects.create(
            facility_user=self.user_a, activity_plan=plan_yesterday, recorder=self.staff,
            attendance=ActivityRecord.Attendance.PARTICIPATED, supplement="前日活動",
        )
        ActivityObservationRecord.objects.create(
            activity_record=activity_today, recorder=self.staff,
            record_category=ActivityObservationRecord.RecordCategory.REACTION,
            content="当日活動観察", publish_status=ActivityObservationRecord.PublishStatus.PRIVATE,
        )
        other_user_photo, photo_today = self._photo(
            self.user_a, captured_at=timezone.now(),
        )
        _other_user_photo, photo_other = self._photo(self.user_b, captured_at=timezone.now())
        _past_photo_tag, photo_past = self._photo(self.user_a, captured_at=timezone.now() - timedelta(days=1))

        response = self._detail_response()
        html = response.content.decode()
        for marker in ("昼食", "完食", "当日水分", "当日活動補足", "当日活動観察", "36.6"):
            self.assertIn(marker, html)
        for marker in ("38.8", "39.9", "前日水分", "他利用者活動", "前日活動"):
            self.assertNotIn(marker, html)
        self.assertLess(html.index("確定値"), html.index("入浴"))
        self.assertLess(html.index("入浴"), html.index("食事"))
        self.assertLess(html.index("食事"), html.index("水分"))
        for photo in (photo_today,):
            self.assertIn(f"/staff/photos/{photo.pk}/image/", html)
        for photo in (photo_other, photo_past):
            self.assertNotIn(f"/staff/photos/{photo.pk}/image/", html)
        self.assertFalse(Notebook.objects.exists())
        self.assertFalse(NotebookPhotoRelation.objects.exists())

        notebook = self._notebook()
        photo_relation = NotebookPhotoRelation.objects.create(
            notebook=notebook, photo=photo_today,
            publish_status=NotebookPhotoRelation.PublishStatus.PRIVATE,
        )
        photo_html = self._detail_response().content.decode()
        self.assertIn("公開状態：非公開", photo_html)
        photo_section = photo_html.split("<h2>写真候補</h2>", 1)[1].split("<h2>連絡帳本文</h2>", 1)[0]
        self.assertNotIn("<form", photo_section)
        photo_relation.refresh_from_db()
        self.assertEqual(photo_relation.publish_status, NotebookPhotoRelation.PublishStatus.PRIVATE)

        self._grant_view("HEALTH_RECORD")
        self._grant_view("OTHER_RECORD")
        self._grant_view("MEAL_RECORD", allow=False)
        for category, content in (
            (OtherRecord.RecordCategory.HEALTH, "健康分類は表示"),
            (OtherRecord.RecordCategory.MEAL, "食事分類は非表示"),
            (OtherRecord.RecordCategory.OTHER, "その他分類は表示"),
        ):
            OtherRecord.objects.create(record_category=category,
                                       meal_menu=menu if category == OtherRecord.RecordCategory.MEAL else None,
                                       facility_user=self.user_a, recorder=self.staff, content=content,
                                       publish_status=OtherRecord.PublishStatus.PRIVATE)
        OtherRecord.objects.create(record_category=OtherRecord.RecordCategory.OTHER,
                                   facility_user=self.user_b, recorder=self.staff, content="別利用者の気づき",
                                   publish_status=OtherRecord.PublishStatus.PRIVATE)
        insights = self._detail_response().content.decode()
        self.assertIn("健康分類は表示", insights)
        self.assertIn("その他分類は表示", insights)
        self.assertNotIn("食事分類は非表示", insights)
        self.assertNotIn("別利用者の気づき", insights)

    def test_v3_a2_1_and_a2_2_review_origins_refresh_residuals_without_writes(self):
        from core.views import notebook_detail, notebook_list

        self._grant_view("HEALTH_RECORD")
        self._grant_view("OTHER_RECORD")
        source = HealthRecord.objects.create(
            facility_user=self.user_a, target_date=self.target_date,
            confirmation_status=HealthRecord.ConfirmationStatus.UNCONFIRMED,
        )
        insight = OtherRecord.objects.create(
            record_category=OtherRecord.RecordCategory.OTHER, facility_user=self.user_a,
            recorder=self.staff, content="残件確認用気づき",
            publish_status=OtherRecord.PublishStatus.PRIVATE,
        )
        active_ids = {self.user_a.pk}
        list_request = RequestFactory().get("/staff/notebooks/")
        list_request.user = self.staff
        with patch("core.views.derive_facility_user_status", return_value="利用中"), \
             patch("core.services.visit_schedule.derive_daily_visit", side_effect=lambda u, _d: SimpleNamespace(
                 status="基本利用" if u.pk in active_ids else "休み")):
            list_response = notebook_list(list_request)
        self.assertContains(list_response, "data-pending-count")
        self.assertContains(list_response, f"{self.user_a.pk}/?date={self.target_date.isoformat()}&amp;review_from=list")

        before_histories = OperationHistory.objects.count()
        origin_request = RequestFactory().get(
            f"/staff/notebooks/{self.user_a.pk}/?date={self.target_date.isoformat()}&review_from=list"
        )
        origin_request.user = self.staff
        with patch("core.views.derive_facility_user_status", return_value="利用中"):
            origin_response = notebook_detail(origin_request, self.user_a.pk)
        self.assertContains(origin_response, 'data-review-origin="list"')
        self.assertContains(origin_response, "A2-1からの元記録確認中です")

        partial_request = RequestFactory().get(
            f"/staff/notebooks/{self.user_a.pk}/?date={self.target_date.isoformat()}&review_from=list&partial=pending"
        )
        partial_request.user = self.staff
        with patch("core.views.derive_facility_user_status", return_value="利用中"):
            pending_response = notebook_detail(partial_request, self.user_a.pk)
        pending_data = json.loads(pending_response.content)
        self.assertEqual(pending_data["pending_count"], 2)
        self.assertEqual(pending_data["return_url"], "/staff/notebooks/")
        self.assertIn(str(source.pk), str(pending_data["pending"]))
        self.assertIn(str(insight.pk), str(pending_data["pending"]))

        HealthRecord.objects.filter(pk=source.pk).update(
            confirmation_status=HealthRecord.ConfirmationStatus.CONFIRMED,
            confirmed_by=self.staff, confirmed_at=timezone.now(),
        )
        with patch("core.views.derive_facility_user_status", return_value="利用中"):
            residual_response = notebook_detail(partial_request, self.user_a.pk)
        residual_data = json.loads(residual_response.content)
        self.assertEqual(residual_data["pending_count"], 1)
        self.assertEqual(residual_data["pending"][0]["id"], insight.pk)
        OtherRecord.objects.filter(pk=insight.pk).update(
            confirmation_status=OtherRecord.ConfirmationStatus.CONFIRMED,
            confirmer=self.staff, confirmed_at=timezone.now(),
        )
        with patch("core.views.derive_facility_user_status", return_value="利用中"):
            clear_response = notebook_detail(partial_request, self.user_a.pk)
        clear_data = json.loads(clear_response.content)
        self.assertEqual(clear_data["pending_count"], 0)
        self.assertEqual(clear_data["return_url"], "/staff/notebooks/")
        detail_partial = RequestFactory().get(
            f"/staff/notebooks/{self.user_a.pk}/?date={self.target_date.isoformat()}&partial=pending"
        )
        detail_partial.user = self.staff
        with patch("core.views.derive_facility_user_status", return_value="利用中"):
            detail_clear_response = notebook_detail(detail_partial, self.user_a.pk)
        self.assertEqual(json.loads(detail_clear_response.content)["return_url"],
                         f"/staff/notebooks/{self.user_a.pk}/?date={self.target_date.isoformat()}")
        self.assertEqual(Notebook.objects.count(), 0)
        self.assertEqual(OperationHistory.objects.count(), before_histories)

    def test_v3_browser_keeps_new_and_draft_body_during_pending_refresh_and_failure(self):
        node = Path.home() / ".cache/codex-runtimes/codex-primary-runtime/dependencies/node/bin/node.exe"
        node = node if node.exists() else Path(shutil.which("node") or "")
        node_modules = Path.home() / ".cache/codex-runtimes/codex-primary-runtime/dependencies/node/node_modules"
        chrome = Path(os.environ.get(
            "PROJECT_A_TEST_CHROME", r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        ))
        if not node.exists() or not node_modules.exists() or not chrome.exists():
            self.skipTest("V3実画面入力保持検証に必要なNode.js・Playwright・Chromeがありません")

        self._grant_view("HEALTH_RECORD")
        HealthRecord.objects.create(
            facility_user=self.user_a, target_date=self.target_date,
            confirmation_status=HealthRecord.ConfirmationStatus.UNCONFIRMED,
        )
        new_html = self._detail_response().content.decode()
        draft = self._notebook(state=Notebook.Status.DRAFT)
        draft_html = self._detail_response().content.decode()
        list_origin_html = self._detail_response(query="&review_from=list").content.decode()
        from core.views import notebook_list
        list_request = RequestFactory().get("/staff/notebooks/")
        list_request.user = self.staff
        with patch("core.views.derive_facility_user_status", return_value="利用中"), \
             patch("core.services.visit_schedule.derive_daily_visit", return_value=SimpleNamespace(status="基本利用")):
            list_html = notebook_list(list_request).content.decode()
        initial_history_count = OperationHistory.objects.count()
        user_id = self.user_a.pk
        target_iso = self.target_date.isoformat()

        class ScreenHandler(BaseHTTPRequestHandler):
            def do_GET(self):
                parsed = urlparse(self.path)
                query = parse_qs(parsed.query)
                if query.get("partial") == ["pending"]:
                    if query.get("fail") == ["1"]:
                        self.send_response(503)
                        self.end_headers()
                        return
                    zero = query.get("zero") == ["1"]
                    review_from = query.get("review_from") == ["list"]
                    body = json.dumps({
                        "pending_count": 0 if zero else 2,
                        "pending": [] if zero else [
                            {"kind": "健康記録", "id": 111, "url": "/records/111/"},
                            {"kind": "気づき記録", "id": 222, "url": "/records/222/"},
                        ],
                        "return_url": ("/staff/notebooks/" if review_from else
                                       f"/staff/notebooks/{user_id}/?date={target_iso}"),
                    }).encode()
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json; charset=utf-8")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                if parsed.path == "/draft":
                    html = draft_html
                elif parsed.path == "/list-origin":
                    html = list_origin_html
                elif parsed.path == "/staff/notebooks/":
                    html = list_html
                else:
                    html = new_html
                body = html.encode()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self):
                self.server.post_count += 1
                self.send_response(204)
                self.end_headers()

            def log_message(self, *_args):
                return

        server = ThreadingHTTPServer(("127.0.0.1", 0), ScreenHandler)
        server.post_count = 0
        server_thread = threading.Thread(target=server.serve_forever, daemon=True)
        server_thread.start()
        try:
            script = r'''const {chromium}=require("playwright");
(async()=>{
 const browser=await chromium.launch({headless:true,executablePath:process.env.PROJECT_A_TEST_CHROME,args:["--no-sandbox"]});
 const context=await browser.newContext();const page=await context.newPage();let posts=0;page.on("request",r=>{if(r.method()==="POST")posts++});
 const base=process.env.PROJECT_A_TEST_BASE;
 async function reviewAndReturn(){const opened=context.waitForEvent("page");await page.locator("#review-list a").first().click();const child=await opened;await child.waitForLoadState("domcontentloaded");await child.close();await page.bringToFront();await page.evaluate(()=>window.dispatchEvent(new Event("focus")));}
 await page.goto(base+"/new");await page.locator("textarea[name=body]").fill("未作成の入力途中本文");
 await reviewAndReturn();
 await page.waitForFunction(()=>document.getElementById("review-status").textContent.includes("2件"),null,{timeout:8000});
 const newValue=await page.locator("textarea[name=body]").inputValue();
 await page.goto(base+"/draft");await page.locator("textarea[name=body]").fill("保存済み下書きへの未保存変更");
 await reviewAndReturn();
 await page.waitForFunction(()=>document.getElementById("review-status").textContent.includes("2件"),null,{timeout:8000});
 const draftValue=await page.locator("textarea[name=body]").inputValue();
 const panel=page.locator("#review-panel");await panel.evaluate(e=>e.dataset.pendingUrl+="&fail=1");
 await reviewAndReturn();
 await page.waitForFunction(()=>!document.getElementById("review-error").hidden,null,{timeout:8000});
 const errorValue=await page.locator("textarea[name=body]").inputValue();
 const confirmDisabled=await page.locator("[data-confirm-action]").first().isDisabled();
 await panel.evaluate(e=>{const u=new URL(e.dataset.pendingUrl,location.href);u.searchParams.delete("fail");u.searchParams.set("zero","1");e.dataset.pendingUrl=u.pathname+u.search;});
 await reviewAndReturn();
 await page.waitForFunction(()=>document.getElementById("review-list").children.length===0&&document.getElementById("review-status").textContent.includes("未解消の要確認はありません"),null,{timeout:8000});
 const zeroValue=await page.locator("textarea[name=body]").inputValue();
 await page.goto(base+"/list-origin");
 await page.locator("#review-panel").evaluate(e=>{const u=new URL(e.dataset.pendingUrl,location.href);u.searchParams.set("zero","1");e.dataset.pendingUrl=u.pathname+u.search;});
 await reviewAndReturn();
 await page.waitForURL(url=>url.pathname==="/staff/notebooks/",{timeout:8000});
 const returnedToList=await page.locator("h1").textContent();
 if(newValue!=="未作成の入力途中本文"||draftValue!=="保存済み下書きへの未保存変更"||errorValue!==draftValue||zeroValue!==draftValue||!confirmDisabled||posts!==0||!returnedToList.includes("連絡帳一覧"))throw new Error(JSON.stringify({newValue,draftValue,errorValue,zeroValue,confirmDisabled,posts,returnedToList}));
 await browser.close();console.log("new/draft/error/zero input values preserved; list origin returned; no POST");
})().catch(e=>{console.error(e);process.exit(1)});'''
            env = os.environ.copy()
            env["NODE_PATH"] = str(node_modules)
            env["PROJECT_A_TEST_CHROME"] = str(chrome)
            env["PROJECT_A_TEST_BASE"] = f"http://127.0.0.1:{server.server_port}"
            result = subprocess.run([str(node), "-e", script], env=env, capture_output=True,
                                    text=True, encoding="utf-8", errors="replace", timeout=90)
            self.assertEqual(result.returncode, 0, (result.stdout or "") + (result.stderr or ""))
            self.assertIn("input values preserved", result.stdout)
            self.assertEqual(server.post_count, 0)
        finally:
            server.shutdown()
            server.server_close()
            server_thread.join(timeout=5)
        self.assertFalse(OperationHistory.objects.filter(target_entity="No.26").exists())
        self.assertEqual(Notebook.objects.count(), 1)
        draft.refresh_from_db()
        self.assertEqual(draft.body, "本日の様子をお知らせします。")
        self.assertEqual(OperationHistory.objects.count(), initial_history_count)

    def test_v4_vital_difference_warns_without_mutating_confirmed_notebook(self):
        from core.views import notebook_detail

        self._grant_view("HEALTH_RECORD")
        HealthRecord.objects.create(
            facility_user=self.user_a, target_date=self.target_date, confirmed_temperature="37.4",
            confirmation_status=HealthRecord.ConfirmationStatus.CONFIRMED,
            confirmed_by=self.staff, confirmed_at=timezone.now(),
        )
        notebook = self._notebook(state=Notebook.Status.CONFIRMED)
        notebook.confirmed_temperature = "36.5"
        notebook.save(update_fields=("confirmed_temperature",))
        response = self._detail_response()
        self.assertContains(response, "確認時のバイタルとNo.16の現在値に差異があります")
        self.assertContains(response, "未解消の要確認はありません。")
        self.assertContains(response, 'id="review-panel" class="st-alert" hidden')
        self.assertNotContains(response, "<ul id=\"review-list\"><li>")
        notebook.refresh_from_db()
        self.assertEqual(str(notebook.confirmed_temperature), "36.5")
        self.assertEqual(notebook.notebook_status, Notebook.Status.CONFIRMED)

    def test_v5_past_unpublished_delayed_edit_is_allowed_but_published_and_unauthorized_are_not(self):
        past = self.target_date - timedelta(days=1)
        late_create_user = FacilityUser.objects.create(
            full_name="遅延未作成利用者", name_kana="チエンミサクセイ",
            care_level=FacilityUser.CareLevel.CARE_1, start_date=date(2020, 1, 1),
        )
        late_created = create_notebook(self.request, facility_user_id=late_create_user.pk,
                                       target_date=past, body="過去日の遅延新規作成")
        self.assertEqual(late_created.target_date, past)
        self.assertEqual(late_created.body, "過去日の遅延新規作成")
        self.assertEqual(timezone.localdate(late_created.created_at), timezone.localdate())
        draft = create_notebook(self.request, facility_user_id=self.user_a.pk,
                                target_date=past, body="過去日の下書き")
        draft = edit_notebook(self.request, notebook_id=draft.pk, body="権限付き遅延編集",
                              expected_updated_at=draft.updated_at.isoformat())
        self.assertEqual(draft.target_date, past)
        self.assertEqual(draft.body, "権限付き遅延編集")
        self.assertEqual(draft.notebook_status, Notebook.Status.DRAFT)
        self.assertEqual(timezone.localdate(draft.updated_at), timezone.localdate())
        from core.views import notebook_detail
        delayed_save = RequestFactory().post(
            f"/staff/notebooks/{self.user_a.pk}/?date={past.isoformat()}",
            {"action": "save", "target_date": past.isoformat(),
             "updated_at": draft.updated_at.isoformat(), "body": "画面からの過去日遅延編集"},
        )
        delayed_save.user = self.staff
        with patch("core.views.derive_facility_user_status", return_value="利用中"):
            delayed_response = notebook_detail(delayed_save, self.user_a.pk)
        self.assertEqual(delayed_response.status_code, 302)
        draft.refresh_from_db()
        self.assertEqual(draft.target_date, past)
        self.assertEqual(draft.body, "画面からの過去日遅延編集")

        confirmed = self._notebook(user=self.user_b, target_date=past, state=Notebook.Status.CONFIRMED)
        confirmed = start_notebook_edit(self.request, notebook_id=confirmed.pk,
                                        expected_updated_at=confirmed.updated_at.isoformat())
        self.assertEqual(confirmed.notebook_status, Notebook.Status.DRAFT)
        confirmed = edit_notebook(self.request, notebook_id=confirmed.pk, body="確認済み未公開の遅延編集",
                                  expected_updated_at=confirmed.updated_at.isoformat())
        self.assertEqual(confirmed.target_date, past)
        self.assertEqual(confirmed.body, "確認済み未公開の遅延編集")

        user_c = FacilityUser.objects.create(
            full_name="遅延公開済み利用者", name_kana="チエンコウカイ",
            care_level=FacilityUser.CareLevel.CARE_1, start_date=date(2020, 1, 1),
        )
        published = self._notebook(user=user_c, target_date=past, state=Notebook.Status.PUBLISHED)
        with self.assertRaises(NotebookOperationError):
            edit_notebook(self.request, notebook_id=published.pk, body="公開済み変更",
                          expected_updated_at=published.updated_at.isoformat())
        with self.assertRaises(NotebookOperationError):
            edit_notebook(self.request, notebook_id=draft.pk, body="   ",
                          expected_updated_at=draft.updated_at.isoformat())
        FunctionPermission.objects.filter(permission_role=self.role, business_function="NOTEBOOK_MANAGE").update(
            edit_permission="DENY"
        )
        with self.assertRaises(NotebookOperationError):
            edit_notebook(self.request, notebook_id=draft.pk, body="権限なし",
                          expected_updated_at=draft.updated_at.isoformat())
        draft.refresh_from_db()
        self.assertEqual(draft.body, "画面からの過去日遅延編集")


@unittest.skipUnless(connection.vendor == "postgresql", "PostgreSQL advisory locks are required")
class NotebookConcurrencyTests(TransactionTestCase):
    reset_sequences = True

    def setUp(self):
        NotebookFoundationTests.setUp(self)

    def _run_two_independent_workers(self, worker):
        start_barrier = threading.Barrier(2)
        attempted = [threading.Event(), threading.Event()]
        attempted_lock = threading.Lock()
        attempt_count = 0
        both_attempted = threading.Event()
        backend_pids = []
        pid_lock = threading.Lock()

        def run(index):
            nonlocal attempt_count
            close_old_connections()
            try:
                with connection.cursor() as cursor:
                    cursor.execute("SET lock_timeout TO '8s'")
                    cursor.execute("SET statement_timeout TO '12s'")
                    cursor.execute("SELECT pg_backend_pid()")
                    backend_pid = cursor.fetchone()[0]
                with pid_lock:
                    backend_pids.append(backend_pid)
                start_barrier.wait(timeout=8)
                attempted[index].set()
                with attempted_lock:
                    attempt_count += 1
                    if attempt_count == 2:
                        both_attempted.set()
                return worker(index)
            finally:
                close_old_connections()

        pool = ThreadPoolExecutor(max_workers=2)
        futures = [pool.submit(run, index) for index in range(2)]
        try:
            results = [future.result(timeout=15) for future in futures]
        except FutureTimeout as exc:
            for event in attempted:
                event.set()
            start_barrier.abort()
            raise AssertionError("並行操作が制限時間内に終了しませんでした。") from exc
        finally:
            pool.shutdown(wait=True, cancel_futures=True)
        self.assertEqual(len(set(backend_pids)), 2, "独立したPostgreSQL接続で実行されていません。")
        self.assertTrue(all(event.is_set() for event in attempted))
        return results, both_attempted

    def _staff_request(self, staff_id):
        staff = SystemUser.objects.get(pk=staff_id)
        request = RequestFactory().post("/internal/notebooks/create/")
        request.user = staff
        return request

    def _notebook(self, **kwargs):
        return NotebookFoundationTests._notebook(self, **kwargs)

    def _photo(self, user, **kwargs):
        return NotebookFoundationTests._photo(self, user, **kwargs)

    def _grant_view(self, business_function, *, allow=True):
        return NotebookFoundationTests._grant_view(self, business_function, allow=allow)

    def _detail_response(self, user=None, *, target_date=None, query=""):
        return NotebookFoundationTests._detail_response(
            self, user=user, target_date=target_date, query=query
        )

    def test_t15_two_independent_connections_race_to_create_one_notebook(self):
        from core.services import notebooks as notebook_services

        tag, _photo = NotebookFoundationTests._photo(self, self.user_a)

        def worker(index):
            try:
                row = create_notebook(
                    self._staff_request(self.staff.pk),
                    facility_user_id=self.user_a.pk,
                    target_date=self.target_date,
                    body=f"同時作成{index}",
                )
                return ("created", row.pk)
            except NotebookOperationError:
                return ("rejected", None)

        lock_key = notebook_services._notebook_key(self.user_a.pk, self.target_date)
        lock_entry_barrier = threading.Barrier(2)
        lock_entry_count = 0
        count_lock = threading.Lock()
        original_lock = notebook_services._lock

        def synchronized_lock(value):
            nonlocal lock_entry_count
            if value == lock_key:
                with count_lock:
                    lock_entry_count += 1
                lock_entry_barrier.wait(timeout=8)
            return original_lock(value)

        with patch("core.services.notebooks._lock", side_effect=synchronized_lock):
            results, _ = self._run_two_independent_workers(worker)
        self.assertEqual(lock_entry_count, 2, "両方の接続が同じNo.26排他キーへ到達していません。")
        self.assertCountEqual([item[0] for item in results], ["created", "rejected"])
        self.assertEqual(Notebook.objects.filter(facility_user=self.user_a, target_date=self.target_date).count(), 1)
        self.assertEqual(NotebookPhotoRelation.objects.count(), 1)
        self.assertEqual(OperationHistory.objects.filter(target_entity="No.26").count(), 1)
        self.assertEqual(OperationHistory.objects.filter(target_entity="No.27").count(), 1)
        self.assertEqual(PhotoFacilityUserRelation.objects.filter(pk=tag.pk).count(), 1)

    def test_t16_two_independent_connections_add_one_private_no27(self):
        from core.services import notebooks as notebook_services

        notebook = NotebookFoundationTests._notebook(self)
        tag, photo = NotebookFoundationTests._photo(self, self.user_a)
        operation_start = threading.Barrier(2)

        def worker(_index):
            close_old_connections()
            try:
                with transaction.atomic():
                    db_tag = PhotoFacilityUserRelation.objects.select_related("photo").get(pk=tag.pk)
                    actor = SystemUser.objects.get(pk=self.staff.pk)
                    operation_start.wait(timeout=8)
                    relation = notebook_services.add_notebook_relation_for_tag(db_tag, actor=actor)
                    return relation.pk
            finally:
                close_old_connections()

        lock_key = notebook_services._notebook_key(self.user_a.pk, self.target_date)
        lock_entry_barrier = threading.Barrier(2)
        lock_entry_count = 0
        count_lock = threading.Lock()
        original_lock = notebook_services._lock

        def synchronized_lock(value):
            nonlocal lock_entry_count
            if value == lock_key:
                with count_lock:
                    lock_entry_count += 1
                lock_entry_barrier.wait(timeout=8)
            return original_lock(value)

        with patch("core.services.notebooks._lock", side_effect=synchronized_lock):
            results, _ = self._run_two_independent_workers(worker)
        self.assertEqual(lock_entry_count, 2, "両方の接続が同じNo.27生成用排他キーへ到達していません。")
        self.assertEqual(results[0], results[1])
        self.assertEqual(NotebookPhotoRelation.objects.filter(notebook=notebook, photo=photo).count(), 1)
        self.assertEqual(NotebookPhotoRelation.objects.get(notebook=notebook, photo=photo).publish_status,
                         NotebookPhotoRelation.PublishStatus.PRIVATE)
        self.assertEqual(OperationHistory.objects.filter(target_entity="No.27").count(), 1)

    def test_t17_concurrent_body_edit_and_confirmation_only_allow_one_latest_write(self):
        notebook = create_notebook(self._staff_request(self.staff.pk),
                                   facility_user_id=self.user_a.pk, target_date=self.target_date,
                                   body="保存前本文")
        expected = notebook.updated_at.isoformat()

        def worker(index):
            request = self._staff_request(self.staff.pk)
            try:
                if index == 0:
                    row = edit_notebook(request, notebook_id=notebook.pk,
                                        body="同時編集本文", expected_updated_at=expected)
                else:
                    row = confirm_notebook(request, notebook_id=notebook.pk,
                                           expected_updated_at=expected)
                return ("saved", row.notebook_status, row.body)
            except NotebookOperationError:
                return ("rejected", None, None)

        results, _ = self._run_two_independent_workers(worker)
        self.assertCountEqual([item[0] for item in results], ["saved", "rejected"])
        notebook.refresh_from_db()
        if notebook.notebook_status == Notebook.Status.CONFIRMED:
            self.assertEqual(notebook.body, "保存前本文")
        else:
            self.assertEqual(notebook.body, "同時編集本文")

    def _grant_publish(self, business_function, *, allow=True):
        defaults = {f"{operation}_permission": "NOT_APPLICABLE" for operation in
                    ("view", "create", "edit", "delete", "confirm", "publish", "manage")}
        defaults["publish_permission"] = "ALLOW" if allow else "DENY"
        FunctionPermission.objects.update_or_create(
            permission_role=self.role, business_function=business_function, defaults=defaults,
        )

    def _published_photo_setup(self, *, state=Notebook.Status.CONFIRMED, user=None, captured_at=None):
        user = user or self.user_a
        notebook = self._notebook(user=user, state=state)
        tag, photo = self._photo(user, captured_at=captured_at)
        relation = NotebookPhotoRelation.objects.create(notebook=notebook, photo=photo)
        self._grant_publish("PHOTO_PUBLISH")
        return notebook, tag, photo, relation

    def test_22_3_t01_photo_publication_requires_existing_notebook_relation(self):
        self._grant_publish("PHOTO_PUBLISH")
        with self.assertRaises(PhotoOperationError):
            set_notebook_photo_publication(
                self.request, relation_id=99999, facility_user_id=self.user_a.pk,
                target_date=self.target_date, publish_status="公開", expected_status="非公開",
            )
        self.assertFalse(OperationHistory.objects.filter(target_entity="No.27").exists())

    def test_22_3_t02_private_relation_can_be_published_with_photo_publish_only(self):
        notebook, _, _, relation = self._published_photo_setup()
        self._grant_view("NOTEBOOK_MANAGE", allow=False)
        self._grant_view("PHOTO_MANAGE", allow=False)
        updated = set_notebook_photo_publication(
            self.request, relation_id=relation.pk, facility_user_id=self.user_a.pk,
            target_date=self.target_date, publish_status="公開", expected_status="非公開",
        )
        relation.refresh_from_db()
        self.assertEqual(updated.pk, relation.pk)
        self.assertEqual(relation.publish_status, "公開")
        self.assertEqual(Notebook.objects.get(pk=notebook.pk).notebook_status, Notebook.Status.CONFIRMED)

    def test_22_3_t03_public_relation_can_be_made_private_again(self):
        _, _, _, relation = self._published_photo_setup()
        relation.publish_status = "公開"
        relation.save(update_fields=("publish_status",))
        set_notebook_photo_publication(
            self.request, relation_id=relation.pk, facility_user_id=self.user_a.pk,
            target_date=self.target_date, publish_status="非公開", expected_status="公開",
        )
        relation.refresh_from_db()
        self.assertEqual(relation.publish_status, "非公開")
        self.assertEqual(OperationHistory.objects.filter(target_entity="No.27").count(), 1)

    def test_22_3_t04_same_photo_relations_are_changed_independently(self):
        notebook, _, photo, relation_a = self._published_photo_setup()
        notebook_b = self._notebook(user=self.user_b)
        PhotoFacilityUserRelation.objects.create(photo=photo, facility_user=self.user_b)
        relation_b = NotebookPhotoRelation.objects.create(notebook=notebook_b, photo=photo)
        set_notebook_photo_publication(
            self.request, relation_id=relation_a.pk, facility_user_id=self.user_a.pk,
            target_date=self.target_date, publish_status="公開", expected_status="非公開",
        )
        relation_b.refresh_from_db()
        self.assertEqual(relation_b.publish_status, "非公開")
        self.assertEqual(NotebookPhotoRelation.objects.filter(photo=photo, publish_status="公開").count(), 1)

    def test_22_3_t05_photo_publish_only_detail_exposes_only_related_photo(self):
        _, _, photo, relation = self._published_photo_setup()
        self._grant_view("NOTEBOOK_MANAGE", allow=False)
        self._grant_view("PHOTO_MANAGE", allow=False)
        response = NotebookFoundationTests._detail_response(self)
        self.assertEqual(response.status_code, 200)
        html = response.content.decode()
        self.assertIn(f"/staff/notebook-photos/{relation.pk}/image/", html)
        self.assertNotIn("本日の様子をお知らせします。", html)
        self.assertNotIn("日中記録", html)
        from core.views import notebook_photo_image, photo_image
        image_request = RequestFactory().get(f"/staff/notebook-photos/{relation.pk}/image/")
        image_request.user = self.staff
        with patch("django.db.models.fields.files.FieldFile.open", return_value=BytesIO(b"photo")):
            image_response = notebook_photo_image(image_request, relation.pk)
        self.assertEqual(image_response["Cache-Control"], "private, no-store, max-age=0")
        with self.assertRaises(PermissionDenied):
            photo_image(image_request, photo.pk)

    def test_22_3_t06_photo_publish_without_permission_or_matching_tag_is_denied(self):
        _, _, _, relation = self._published_photo_setup()
        self._grant_publish("PHOTO_PUBLISH", allow=False)
        with self.assertRaises(PhotoOperationError):
            set_notebook_photo_publication(
                self.request, relation_id=relation.pk, facility_user_id=self.user_a.pk,
                target_date=self.target_date, publish_status="公開", expected_status="非公開",
            )
        self._grant_publish("PHOTO_PUBLISH")
        PhotoFacilityUserRelation.objects.filter(photo=relation.photo, facility_user=self.user_a).delete()
        with self.assertRaises(PhotoOperationError):
            set_notebook_photo_publication(
                self.request, relation_id=relation.pk, facility_user_id=self.user_a.pk,
                target_date=self.target_date, publish_status="公開", expected_status="非公開",
            )
        relation.refresh_from_db()
        self.assertEqual(relation.publish_status, "非公開")

    def test_22_3_t07_photo_publication_does_not_change_notebook_confirmation(self):
        notebook, _, _, relation = self._published_photo_setup()
        before = (notebook.notebook_status, notebook.confirmer_id, notebook.confirmed_at,
                  notebook.confirmed_temperature, notebook.confirmed_systolic_blood_pressure)
        set_notebook_photo_publication(
            self.request, relation_id=relation.pk, facility_user_id=self.user_a.pk,
            target_date=self.target_date, publish_status="公開", expected_status="非公開",
        )
        notebook.refresh_from_db()
        self.assertEqual((notebook.notebook_status, notebook.confirmer_id, notebook.confirmed_at,
                          notebook.confirmed_temperature, notebook.confirmed_systolic_blood_pressure), before)

    def test_22_3_t08_publication_preview_filters_private_notes_and_is_read_only(self):
        notebook = self._notebook(state=Notebook.Status.CONFIRMED)
        _, published_photo = self._photo(self.user_a)
        published_relation = NotebookPhotoRelation.objects.create(
            notebook=notebook, photo=published_photo, publish_status="公開",
        )
        _, private_photo = self._photo(self.user_a)
        private_relation = NotebookPhotoRelation.objects.create(
            notebook=notebook, photo=private_photo, publish_status="非公開",
        )
        health = HealthRecord.objects.create(
            facility_user=self.user_a, target_date=self.target_date,
            confirmation_status=HealthRecord.ConfirmationStatus.CONFIRMED,
            confirmed_temperature="36.5", special_note="職員だけの健康メモ",
            special_note_publish_status="非公開", confirmation_comment="内部確認",
            confirmation_comment_publish_status="非公開",
        )
        notebook.confirmed_temperature = "36.5"
        notebook.save(update_fields=("confirmed_temperature",))
        before = (notebook.notebook_status, notebook.updated_at,
                  OperationHistory.objects.count())
        response = NotebookFoundationTests._detail_response(self)
        self.assertEqual(response.status_code, 200)
        html = response.content.decode()
        preview = html.split('id="publication-preview"', 1)[1].split("</section>", 1)[0]
        self.assertIn("36.5", preview)
        self.assertIn(f"/staff/photos/{published_photo.pk}/image/", preview)
        self.assertNotIn(f"/staff/photos/{private_photo.pk}/image/", preview)
        self.assertNotIn("職員だけの健康メモ", preview)
        self.assertNotIn("内部確認", preview)
        notebook.refresh_from_db()
        self.assertEqual((notebook.notebook_status, notebook.updated_at,
                          OperationHistory.objects.count()), before)
        self.assertTrue(HealthRecord.objects.filter(pk=health.pk).exists())

    def test_22_3_t09_common_publish_requires_confirmed_notebook_and_latest_version(self):
        draft = self._notebook()
        with self.assertRaises(NotebookOperationError):
            publish_notebook(self.request, notebook_id=draft.pk,
                             expected_updated_at=draft.updated_at.isoformat())
        confirmed = self._notebook(user=self.user_b, state=Notebook.Status.CONFIRMED)
        with self.assertRaises(NotebookOperationError):
            publish_notebook(self.request, notebook_id=confirmed.pk, expected_updated_at="stale")
        confirmed.refresh_from_db()
        self.assertEqual(confirmed.notebook_status, Notebook.Status.CONFIRMED)
        self._grant_publish("NOTEBOOK_MANAGE", allow=False)
        with self.assertRaises(NotebookOperationError):
            publish_notebook(self.request, notebook_id=confirmed.pk,
                             expected_updated_at=confirmed.updated_at.isoformat())
        confirmed.refresh_from_db()
        self.assertEqual(confirmed.notebook_status, Notebook.Status.CONFIRMED)

    def test_22_3_t10_common_publish_rejects_vital_difference_and_pending_review(self):
        notebook = self._notebook(state=Notebook.Status.CONFIRMED)
        notebook.confirmed_temperature = "36.0"
        notebook.save(update_fields=("confirmed_temperature",))
        HealthRecord.objects.create(
            facility_user=self.user_a, target_date=self.target_date,
            confirmed_temperature="37.0", confirmation_status=HealthRecord.ConfirmationStatus.CONFIRMED,
        )
        with self.assertRaises(NotebookOperationError):
            publish_notebook(self.request, notebook_id=notebook.pk,
                             expected_updated_at=notebook.updated_at.isoformat())
        notebook.refresh_from_db()
        self.assertEqual(notebook.notebook_status, Notebook.Status.CONFIRMED)
        notebook.confirmed_temperature = "37.0"
        notebook.save(update_fields=("confirmed_temperature",))
        expected = notebook.updated_at.isoformat()
        OtherRecord.objects.create(
            facility_user=self.user_a, recorder=self.staff,
            record_category=OtherRecord.RecordCategory.OTHER, content="未確認記録",
            publish_status=OtherRecord.PublishStatus.PRIVATE,
            confirmation_status=OtherRecord.ConfirmationStatus.UNCONFIRMED,
        )
        with self.assertRaises(NotebookOperationError):
            publish_notebook(self.request, notebook_id=notebook.pk, expected_updated_at=expected)

    def test_22_3_t11_common_publish_and_no29_history_are_atomic(self):
        notebook = self._notebook(state=Notebook.Status.CONFIRMED)
        notebook.confirmed_temperature = "36.5"
        notebook.save(update_fields=("confirmed_temperature",))
        source = HealthRecord.objects.create(
            facility_user=self.user_a, target_date=self.target_date,
            confirmed_temperature="36.5",
            confirmation_status=HealthRecord.ConfirmationStatus.CONFIRMED,
        )
        published = publish_notebook(self.request, notebook_id=notebook.pk,
                                     expected_updated_at=notebook.updated_at.isoformat())
        self.assertEqual(published.notebook_status, Notebook.Status.PUBLISHED)
        history = OperationHistory.objects.get(target_entity="No.26", target_record_id=str(notebook.pk))
        self.assertEqual(history.operation_type, OperationHistory.OperationType.STATUS_CHANGE)
        self.assertEqual(history.change_details["before"]["notebook_status"], Notebook.Status.CONFIRMED)
        self.assertEqual(history.change_details["after"]["notebook_status"], Notebook.Status.PUBLISHED)
        source.confirmed_temperature = "37.0"
        source.save(update_fields=("confirmed_temperature",))
        published.refresh_from_db()
        self.assertEqual(published.notebook_status, Notebook.Status.PUBLISHED)
        self.assertEqual(str(published.confirmed_temperature), "36.5")
        self.assertEqual(published.body, "本日の様子をお知らせします。")

    def test_22_3_c01_publication_display_is_fixed_and_replayed_without_live_fallback(self):
        notebook = self._notebook(state=Notebook.Status.CONFIRMED)
        notebook.confirmed_temperature = "36.5"
        notebook.save(update_fields=("confirmed_temperature",))
        health = HealthRecord.objects.create(
            facility_user=self.user_a, target_date=self.target_date,
            confirmed_temperature="36.5", confirmation_status=HealthRecord.ConfirmationStatus.CONFIRMED,
            confirmed_by=self.staff, confirmed_at=timezone.now(), special_note="公開時健康メモ",
            special_note_publish_status=HealthRecord.PublishStatus.PUBLISHED,
            confirmation_comment="非公開健康コメント",
            confirmation_comment_publish_status=HealthRecord.PublishStatus.PRIVATE,
        )
        menu = MealMenu.objects.create(
            target_date=self.target_date, meal_type=MealMenu.MealType.LUNCH,
            menu_content="公開時献立",
        )
        meal = MealRecord.objects.create(
            facility_user=self.user_a, meal_menu=menu, recorder=self.staff,
            main_portion=MealRecord.Portion.FULL, side_portion=MealRecord.Portion.EIGHT_TENTHS,
            note_publish_status=MealRecord.PublishStatus.PRIVATE,
            confirmation_status=MealRecord.ConfirmationStatus.CONFIRMED,
            confirmer=self.staff, confirmed_at=timezone.now(),
        )
        breakfast = MealMenu.objects.create(
            target_date=self.target_date, meal_type=MealMenu.MealType.BREAKFAST,
            menu_content="公開時朝食・提供なし",
        )
        breakfast_record = MealRecord.objects.create(
            facility_user=self.user_a, meal_menu=breakfast, recorder=self.staff,
            main_portion=MealRecord.Portion.NOT_SERVED, side_portion=MealRecord.Portion.NONE,
            note_publish_status=MealRecord.PublishStatus.PRIVATE,
            confirmation_status=MealRecord.ConfirmationStatus.CONFIRMED,
            confirmer=self.staff, confirmed_at=timezone.now(),
        )
        water = WaterRecord.objects.create(
            facility_user=self.user_a, recorded_by=self.staff, cup_count=2, cup_ml=150,
        )
        public_water_note = WaterRecord.objects.create(
            facility_user=self.user_a, recorded_by=self.staff, special_note="公開水分メモ",
            note_publish_status=WaterRecord.NotePublishStatus.PUBLISHED,
            note_confirmation_status=WaterRecord.NoteConfirmationStatus.CONFIRMED,
            note_confirmed_by=self.staff, note_confirmed_at=timezone.now(),
        )
        private_water_note = WaterRecord.objects.create(
            facility_user=self.user_a, recorded_by=self.staff, special_note="非公開水分メモ",
            note_publish_status=WaterRecord.NotePublishStatus.PRIVATE,
            note_confirmation_status=WaterRecord.NoteConfirmationStatus.CONFIRMED,
            note_confirmed_by=self.staff, note_confirmed_at=timezone.now(),
        )
        activity_master = ActivityMaster.objects.create(
            activity_name="公開時の体操", activity_category=ActivityMaster.Category.EXERCISE,
        )
        activity_plan = ActivityPlan.objects.create(
            activity_master=activity_master, target_date=self.target_date,
        )
        activity_record = ActivityRecord.objects.create(
            facility_user=self.user_a, activity_plan=activity_plan, recorder=self.staff,
            attendance=ActivityRecord.Attendance.PARTICIPATED,
        )
        public_observation = ActivityObservationRecord.objects.create(
            activity_record=activity_record, recorder=self.staff,
            record_category=ActivityObservationRecord.RecordCategory.REACTION,
            content="公開時の観察", publish_status=ActivityObservationRecord.PublishStatus.PUBLISHED,
        )
        ActivityObservationRecord.objects.create(
            activity_record=activity_record, recorder=self.staff,
            record_category=ActivityObservationRecord.RecordCategory.SPECIAL,
            content="非公開の観察", publish_status=ActivityObservationRecord.PublishStatus.PRIVATE,
        )
        public_insight = OtherRecord.objects.create(
            facility_user=self.user_a, recorder=self.staff, record_category=OtherRecord.RecordCategory.OTHER,
            content="公開時の気づき", publish_status=OtherRecord.PublishStatus.PUBLISHED,
            confirmation_status=OtherRecord.ConfirmationStatus.CONFIRMED,
            confirmer=self.staff, confirmed_at=timezone.now(),
        )
        OtherRecord.objects.create(
            facility_user=self.user_a, recorder=self.staff, record_category=OtherRecord.RecordCategory.OTHER,
            content="非公開の気づき", publish_status=OtherRecord.PublishStatus.PRIVATE,
            confirmation_status=OtherRecord.ConfirmationStatus.CONFIRMED,
            confirmer=self.staff, confirmed_at=timezone.now(),
        )
        published = publish_notebook(
            self.request, notebook_id=notebook.pk, expected_updated_at=notebook.updated_at.isoformat(),
        )
        saved = get_published_display(published)
        saved_meals = {item["meal_type"]: item for item in saved["meals"]["items"]}
        self.assertEqual(saved_meals[MealMenu.MealType.LUNCH]["menu_content"], "公開時献立")
        self.assertEqual(saved_meals[MealMenu.MealType.LUNCH]["main_portion"], MealRecord.Portion.FULL)
        self.assertEqual(saved_meals[MealMenu.MealType.BREAKFAST]["main_portion"], MealRecord.Portion.NOT_SERVED)
        self.assertEqual(saved["water"], {
            "state": "recorded", "estimated_ml": 300, "unit": "mL",
            "notes": [{"label": "特記事項", "text": "公開水分メモ", "drink_type": ""}],
        })
        self.assertEqual(saved["health_notes"], [{"label": "特記事項", "text": "公開時健康メモ"}])
        self.assertEqual(saved["observations"], [{"category": "様子・反応", "content": "公開時の観察"}])
        self.assertEqual(saved["insights"], [{"category": "その他", "content": "公開時の気づき"}])
        self.assertNotIn("before", saved)
        menu.menu_content = "変更後献立"
        menu.save(update_fields=("menu_content", "updated_at"))
        meal.main_portion = MealRecord.Portion.NONE
        meal.save(update_fields=("main_portion", "updated_at"))
        water.delete()
        public_water_note.special_note = "変更後公開水分メモ"
        public_water_note.save(update_fields=("special_note",))
        private_water_note.delete()
        breakfast_record.main_portion = MealRecord.Portion.FULL
        breakfast_record.save(update_fields=("main_portion", "updated_at"))
        health.special_note = "変更後健康メモ"
        health.save(update_fields=("special_note", "updated_at"))
        public_observation.content = "変更後の観察"
        public_observation.save(update_fields=("content",))
        public_insight.content = "変更後の気づき"
        public_insight.save(update_fields=("content",))
        self.assertEqual(get_published_display(published), saved)
        self._grant_view("HEALTH_RECORD")
        self._grant_view("MEAL_RECORD")
        self._grant_view("WATER_RECORD")
        self._grant_view("ACTIVITY_OBSERVATION")
        self._grant_view("OTHER_RECORD")
        response = self._detail_response()
        preview = response.content.decode().split('id="publication-preview"', 1)[1].split("</section>", 1)[0]
        self.assertIn("公開時献立", preview)
        self.assertIn("公開時健康メモ", preview)
        self.assertNotIn("変更後献立", preview)
        self.assertNotIn("変更後健康メモ", preview)
        self.assertNotIn("非公開健康コメント", preview)
        self.assertNotIn("非公開水分メモ", preview)
        self.assertNotIn("変更後公開水分メモ", preview)
        self.assertNotIn("非公開の観察", preview)
        self.assertNotIn("非公開の気づき", preview)
        self.assertNotIn("変更後の観察", preview)
        self.assertNotIn("変更後の気づき", preview)
        self.assertIn("公開時の観察", preview)
        self.assertIn("公開時の気づき", preview)
        self.assertIn("300mL", preview)

    def test_22_3_c01_published_notebook_without_publication_display_fails_closed(self):
        from core.services.notebooks import get_published_display
        notebook = self._notebook(state=Notebook.Status.PUBLISHED)
        with self.assertRaises(NotebookOperationError):
            get_published_display(notebook)
        unpublished_sources = self._notebook(user=self.user_b, state=Notebook.Status.CONFIRMED)
        WaterRecord.objects.create(
            facility_user=self.user_b, recorded_by=self.staff, special_note="水分記録のみ",
            note_publish_status=WaterRecord.NotePublishStatus.PUBLISHED,
        )
        published = publish_notebook(
            self.request, notebook_id=unpublished_sources.pk,
            expected_updated_at=unpublished_sources.updated_at.isoformat(),
        )
        saved = get_published_display(published)
        self.assertEqual(saved["bath"], {"state": "no_plan", "items": []})
        self.assertEqual(saved["meals"], {"state": "no_menu", "items": []})
        self.assertEqual(saved["water"], {
            "state": "recorded", "estimated_ml": 0, "unit": "mL",
            "notes": [{"label": "特記事項", "text": "水分記録のみ", "drink_type": ""}],
        })

    def test_22_3_c01_publication_audit_failure_rolls_back_status_and_display(self):
        from core.services import notebooks as notebook_services
        notebook = self._notebook(state=Notebook.Status.CONFIRMED)
        with patch.object(notebook_services, "_history", side_effect=DatabaseError("audit unavailable")):
            with self.assertRaises(NotebookOperationError):
                publish_notebook(
                    self.request, notebook_id=notebook.pk,
                    expected_updated_at=notebook.updated_at.isoformat(),
                )
        notebook.refresh_from_db()
        self.assertEqual(notebook.notebook_status, Notebook.Status.CONFIRMED)
        self.assertFalse(OperationHistory.objects.filter(
            target_entity="No.26", target_record_id=str(notebook.pk),
            operation_type=OperationHistory.OperationType.STATUS_CHANGE,
        ).exists())

    def test_22_3_c01_publication_serializes_with_water_cancellation(self):
        from core.services import notebooks as notebook_services, water_records as water_services
        from core.services.water_records import cancel_water_record

        FunctionPermission.objects.update_or_create(
            permission_role=self.role, business_function="WATER_RECORD",
            defaults={
                "view_permission": "ALLOW", "create_permission": "NOT_APPLICABLE",
                "edit_permission": "NOT_APPLICABLE", "delete_permission": "ALLOW",
                "confirm_permission": "NOT_APPLICABLE", "publish_permission": "NOT_APPLICABLE",
                "manage_permission": "NOT_APPLICABLE",
            },
        )
        notebook = self._notebook(state=Notebook.Status.CONFIRMED)
        water = WaterRecord.objects.create(
            facility_user=self.user_a, recorded_by=self.staff, cup_count=2, cup_ml=150,
        )
        entered_collection = threading.Event()
        allow_collection = threading.Event()
        cancellation_attempted_day_lock = threading.Event()
        results = []
        errors = []
        original_collect = notebook_services._collect_public_display
        original_day_lock = water_services.lock_notebook_publication_day

        def hold_collection(row):
            entered_collection.set()
            if not allow_collection.wait(8):
                raise AssertionError("publication test gate timed out")
            return original_collect(row)

        def signal_day_lock(target_date):
            cancellation_attempted_day_lock.set()
            return original_day_lock(target_date)

        def publish_worker():
            close_old_connections()
            try:
                request = self._staff_request(self.staff.pk)
                with patch.object(notebook_services, "_collect_public_display", side_effect=hold_collection):
                    result = publish_notebook(
                        request, notebook_id=notebook.pk,
                        expected_updated_at=notebook.updated_at.isoformat(),
                    )
                results.append(("published", result.pk))
            except Exception as exc:
                errors.append(("publish", exc))
            finally:
                close_old_connections()

        def cancel_worker():
            close_old_connections()
            try:
                request = self._staff_request(self.staff.pk)
                with patch.object(water_services, "lock_notebook_publication_day", side_effect=signal_day_lock):
                    result = cancel_water_record(request, self.user_a.pk, water.pk)
                results.append(("cancelled", result))
            except Exception as exc:
                errors.append(("cancel", exc))
            finally:
                close_old_connections()

        publication = threading.Thread(target=publish_worker)
        cancellation = threading.Thread(target=cancel_worker)
        publication.start()
        self.assertTrue(entered_collection.wait(8), "publication did not reach its locked collection phase")
        cancellation.start()
        try:
            self.assertTrue(
                cancellation_attempted_day_lock.wait(8),
                "water cancellation did not attempt the shared publication-day lock",
            )
        finally:
            allow_collection.set()
        publication.join(timeout=12)
        cancellation.join(timeout=12)
        self.assertFalse(publication.is_alive(), "publication worker did not finish")
        self.assertFalse(cancellation.is_alive(), "water cancellation worker did not finish")
        self.assertEqual(errors, [])
        self.assertCountEqual([kind for kind, _ in results], ["published", "cancelled"])
        published = Notebook.objects.get(pk=notebook.pk)
        self.assertFalse(WaterRecord.objects.filter(pk=water.pk).exists())
        self.assertEqual(get_published_display(published)["water"]["estimated_ml"], 300)

    def test_22_3_t12_noop_stale_permission_and_audit_failure_preserve_state(self):
        _, _, _, relation = self._published_photo_setup()
        history_count = OperationHistory.objects.count()
        set_notebook_photo_publication(
            self.request, relation_id=relation.pk, facility_user_id=self.user_a.pk,
            target_date=self.target_date, publish_status="非公開", expected_status="非公開",
        )
        self.assertEqual(OperationHistory.objects.count(), history_count)
        with self.assertRaises(PhotoOperationError):
            set_notebook_photo_publication(
                self.request, relation_id=relation.pk, facility_user_id=self.user_a.pk,
                target_date=self.target_date, publish_status="公開", expected_status="公開",
            )
        from core.services import photos as photo_services
        with patch.object(photo_services, "_history", side_effect=DatabaseError("audit unavailable")):
            with self.assertRaises(PhotoOperationError):
                set_notebook_photo_publication(
                    self.request, relation_id=relation.pk, facility_user_id=self.user_a.pk,
                    target_date=self.target_date, publish_status="公開", expected_status="非公開",
                )
        relation.refresh_from_db()
        self.assertEqual(relation.publish_status, "非公開")

        notebook = self._notebook(user=self.user_b, state=Notebook.Status.CONFIRMED)
        before_status = notebook.notebook_status
        from core.services import notebooks as notebook_services
        with patch.object(notebook_services, "_history", side_effect=DatabaseError("audit unavailable")):
            with self.assertRaises(NotebookOperationError):
                publish_notebook(self.request, notebook_id=notebook.pk,
                                 expected_updated_at=notebook.updated_at.isoformat())
        notebook.refresh_from_db()
        self.assertEqual(notebook.notebook_status, before_status)

        user_c = FacilityUser.objects.create(
            full_name="並行写真対象C", name_kana="ヘイコウシャシンタイショウシー",
            care_level=FacilityUser.CareLevel.CARE_1, start_date=date(2020, 1, 1),
        )
        concurrent_notebook, _, _, concurrent_relation = self._published_photo_setup(user=user_c)
        expected_state = concurrent_relation.publish_status

        def publish_photo_worker(_index):
            try:
                set_notebook_photo_publication(
                    self._staff_request(self.staff.pk), relation_id=concurrent_relation.pk,
                    facility_user_id=user_c.pk, target_date=self.target_date,
                    publish_status="公開", expected_status=expected_state,
                )
                return "saved"
            except PhotoOperationError:
                return "rejected"

        photo_results, _ = self._run_two_independent_workers(publish_photo_worker)
        self.assertCountEqual(photo_results, ["saved", "rejected"], msg=str(photo_results))
        self.assertEqual(OperationHistory.objects.filter(
            target_entity="No.27", target_record_id=str(concurrent_relation.pk)
        ).count(), 1)

        user_d = FacilityUser.objects.create(
            full_name="並行公開対象D", name_kana="ヘイコウコウカイタイショウディー",
            care_level=FacilityUser.CareLevel.CARE_1, start_date=date(2020, 1, 1),
        )
        target_notebook = self._notebook(user=user_d, state=Notebook.Status.CONFIRMED)
        expected_updated_at = target_notebook.updated_at.isoformat()

        def publish_notebook_worker(_index):
            try:
                publish_notebook(self._staff_request(self.staff.pk), notebook_id=target_notebook.pk,
                                 expected_updated_at=expected_updated_at)
                return "saved"
            except NotebookOperationError:
                return "rejected"

        notebook_results, _ = self._run_two_independent_workers(publish_notebook_worker)
        self.assertCountEqual(notebook_results, ["saved", "rejected"])
        self.assertEqual(OperationHistory.objects.filter(
            target_entity="No.26", target_record_id=str(target_notebook.pk)
        ).count(), 1)

    def test_22_3_t13_existing_notebook_detail_keeps_review_and_body_flows(self):
        notebook = create_notebook(self.request, facility_user_id=self.user_a.pk,
                                   target_date=self.target_date, body="未保存本文確認")
        response = NotebookFoundationTests._detail_response(self)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "未保存本文確認")
        self.assertContains(response, "publication-preview")
        self.assertContains(response, "data-review-origin")
        self.assertContains(response, 'class="st-columns"')
        self.assertContains(response, 'class="st-column st-column-records"')
        self.assertContains(response, 'class="st-column st-column-content"')
        self.assertContains(response, 'form="body-action-save" name="action" value="save"')
        self.assertContains(response, 'form="body-action-confirm" name="action" value="confirm"')
        self.assertContains(response, 'class="st-actions"')
        self.assertNotContains(response, "状態に応じた最終操作")
        self.assertEqual(Notebook.objects.get(pk=notebook.pk).notebook_status, Notebook.Status.DRAFT)

    def test_22_3_t15_published_notebook_has_no_empty_final_actions_region(self):
        confirmed = self._notebook(state=Notebook.Status.CONFIRMED)
        published = publish_notebook(
            self.request, notebook_id=confirmed.pk, expected_updated_at=confirmed.updated_at.isoformat(),
        )

        response = self._detail_response()

        self.assertEqual(response.status_code, 200)
        self.assertEqual(Notebook.objects.get(pk=published.pk).notebook_status, Notebook.Status.PUBLISHED)
        self.assertNotContains(response, 'class="st-actions"')
        self.assertNotContains(response, "状態に応じた最終操作")

    def test_22_3_t14_published_notebook_photo_change_requires_exception_flow(self):
        notebook, _, _, relation = self._published_photo_setup(state=Notebook.Status.PUBLISHED)
        before_history = OperationHistory.objects.count()
        with self.assertRaises(PhotoOperationError):
            set_notebook_photo_publication(
                self.request, relation_id=relation.pk, facility_user_id=self.user_a.pk,
                target_date=self.target_date, publish_status="公開", expected_status="非公開",
            )
        relation.refresh_from_db()
        notebook.refresh_from_db()
        self.assertEqual(relation.publish_status, "非公開")
        self.assertEqual(notebook.notebook_status, Notebook.Status.PUBLISHED)
        self.assertEqual(OperationHistory.objects.count(), before_history)
        response = self._detail_response()
        self.assertContains(response, "現在の元記録値を公開済み内容として表示しません")
        self.assertNotContains(response, "家族・本人向け公開対象の確認")
