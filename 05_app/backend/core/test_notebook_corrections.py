"""23-3 published No.26 correction regression tests (PostgreSQL isolation)."""

from datetime import date
from decimal import Decimal
from io import BytesIO
from unittest.mock import patch

from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import DatabaseError
from django.test import Client, RequestFactory, TransactionTestCase, override_settings
from django.urls import reverse, NoReverseMatch
from django.utils import timezone
from PIL import Image

from core.models import (
    FacilityUser, FunctionPermission, HealthRecord, Notebook, NotebookPhotoRelation, OperationHistory,
    PermissionRole, Photo, PhotoFacilityUserRelation, SystemUser,
)
from core.services.notebook_corrections import (
    NotebookCorrectionError, correct_published_notebook, correction_status,
    get_corrected_display, release_published_photo, replace_published_photo,
)
from core.services.notebooks import _publish_notebook_for_system_automation, _notebook_snapshot


@override_settings(MEDIA_ROOT="/tmp/project-a-23-3-media")
class NotebookCorrectionTests(TransactionTestCase):
    reset_sequences = False

    def setUp(self):
        self.created_file_names = []
        self.role = PermissionRole.objects.create(
            role_name="23-3訂正テスト", target_account_group=PermissionRole.AccountGroup.STAFF,
            status=PermissionRole.Status.ENABLED,
        )
        self.staff = SystemUser.objects.create_user(
            login_identifier="PA-NBCORR000001", password="Notebook-Correction-Test-Password-1",
            full_name="訂正職員", account_type=SystemUser.AccountType.STAFF,
            account_status=SystemUser.AccountStatus.ENABLED,
            credential_status=SystemUser.CredentialStatus.REGULAR, permission_role=self.role,
        )
        for code in ("NOTEBOOK_MANAGE", "PHOTO_MANAGE", "PHOTO_PUBLISH", "HEALTH_RECORD",
                     "BATH_RECORD", "MEAL_RECORD", "WATER_RECORD", "ACTIVITY_OBSERVATION",
                     "OTHER_RECORD"):
            FunctionPermission.objects.create(
                permission_role=self.role, business_function=code,
                view_permission="ALLOW", create_permission="ALLOW", edit_permission="ALLOW",
                delete_permission="ALLOW", confirm_permission="ALLOW", publish_permission="ALLOW",
                manage_permission="ALLOW",
            )
        self.user = FacilityUser.objects.create(
            full_name="訂正対象者", name_kana="テイセイタイショウシャ",
            care_level=FacilityUser.CareLevel.CARE_1, start_date=date(2020, 1, 1),
        )
        self.day = timezone.localdate()
        from core.models import FacilityOperationVersion, WeeklyPlanVersion
        FacilityOperationVersion.objects.create(
            effective_date=date(2000, 1, 1),
            **{name: FacilityOperationVersion.DayValue.OPEN for name in
               ("sunday", "monday", "tuesday", "wednesday", "thursday", "friday", "saturday")},
            holiday_policy=FacilityOperationVersion.HolidayPolicy.GENERALLY_OPEN,
        )
        WeeklyPlanVersion.objects.create(
            facility_user=self.user, effective_date=date(2020, 1, 1),
            **{f"attendance_{day}": WeeklyPlanVersion.DayValue.YES for day in
               ("sun", "mon", "tue", "wed", "thu", "fri", "sat")},
            **{f"bathing_{day}": WeeklyPlanVersion.DayValue.NO for day in
               ("sun", "mon", "tue", "wed", "thu", "fri", "sat")},
        )
        HealthRecord.objects.create(
            facility_user=self.user, target_date=self.day, confirmed_temperature=Decimal("36.5"),
            confirmed_systolic_blood_pressure=120, confirmed_diastolic_blood_pressure=70,
            confirmed_pulse=72, confirmed_oxygen_saturation=98,
            confirmation_status=HealthRecord.ConfirmationStatus.CONFIRMED,
            confirmed_by=self.staff, confirmed_at=timezone.now(),
        )
        self.request = RequestFactory().post("/staff/notebooks/")
        self.request.user = self.staff
        self.request.session = {}
        self.notebook = Notebook.objects.create(
            facility_user=self.user, target_date=self.day, body="公開本文",
            notebook_status=Notebook.Status.CONFIRMED, confirmer=self.staff,
            confirmed_at=timezone.now(), confirmed_temperature=Decimal("36.5"),
            confirmed_systolic_blood_pressure=120, confirmed_diastolic_blood_pressure=70,
            confirmed_pulse=72, confirmed_oxygen_saturation=98,
        )
        _publish_notebook_for_system_automation(
            notebook_id=self.notebook.pk, expected_updated_at=self.notebook.updated_at.isoformat())
        self.notebook.refresh_from_db()
        self.base_event = OperationHistory.objects.get(
            target_entity="No.26", target_record_id=str(self.notebook.pk),
            operation_type=OperationHistory.OperationType.STATUS_CHANGE,
            change_details__source="共通連絡帳公開処理")

    def tearDown(self):
        for name in self.created_file_names:
            Photo._meta.get_field("file_reference").storage.delete(name)

    def _correct(self, **kwargs):
        self.notebook.refresh_from_db()
        snapshot = _notebook_snapshot(self.notebook)
        self.request = RequestFactory().post("/staff/notebooks/", {"confirm_correction": "1"})
        self.request.user = self.staff
        kwargs.setdefault("expected_correction_id", correction_status(self.notebook)["latest_id"])
        return correct_published_notebook(
            self.request, notebook_id=self.notebook.pk, reason=kwargs.pop("reason", "誤記を訂正"),
            expected_updated_at=self.notebook.updated_at.isoformat(), expected_value=snapshot, **kwargs)

    def _photo(self, name="old.jpg"):
        image = Image.new("RGB", (2, 2), color="red")
        stream = BytesIO()
        image.save(stream, format="JPEG")
        photo = Photo.objects.create(recorder=self.staff, photo_category=Photo.Category.GENERAL,
                                     file_reference=name, captured_at=timezone.now())
        PhotoFacilityUserRelation.objects.create(photo=photo, facility_user=self.user)
        return photo

    def _set_permissions(self, notebook=(), photo=()):
        rows = {row.business_function: row for row in FunctionPermission.objects.filter(
            permission_role=self.role, business_function__in=("NOTEBOOK_MANAGE", "PHOTO_MANAGE",
                                                               "PHOTO_PUBLISH"))}
        for row in rows.values():
            for attr in ("view_permission", "create_permission", "edit_permission",
                         "delete_permission", "confirm_permission", "publish_permission",
                         "manage_permission"):
                setattr(row, attr, "DENY")
            if row.business_function == "NOTEBOOK_MANAGE":
                row.view_permission = "ALLOW"
            row.save()
        for operation in notebook:
            setattr(rows["NOTEBOOK_MANAGE"], f"{operation}_permission", "ALLOW")
        rows["NOTEBOOK_MANAGE"].save()
        for operation in photo:
            code, name = operation if isinstance(operation, tuple) else ("PHOTO_PUBLISH", operation)
            setattr(rows[code], f"{name}_permission", "ALLOW")
            rows[code].save()

    def _published_photo_relation(self):
        photo = self._photo()
        photo.captured_at = timezone.make_aware(
            timezone.datetime.combine(self.day, timezone.datetime.min.time()))
        photo.save(update_fields=("captured_at",))
        relation = NotebookPhotoRelation.objects.create(
            notebook=self.notebook, photo=photo, publish_status=NotebookPhotoRelation.PublishStatus.PUBLISHED)
        self.base_event.change_details["public_display"]["photos"] = [{
            "relation_id": relation.pk, "photo_id": photo.pk, "captured_at": photo.captured_at.isoformat()}]
        self.base_event.save(update_fields=("change_details",))
        return photo, relation

    def test_c01_only_published_notebooks_accept_corrections(self):
        self.notebook.notebook_status = Notebook.Status.CONFIRMED
        self.notebook.save(update_fields=("notebook_status",))
        with patch("core.services.notebook_corrections._actor", return_value=self.staff):
            with self.assertRaises(NotebookCorrectionError):
                self._correct(field_values={"body": "変更本文"})

    def test_c02_reason_and_explicit_confirmation_are_required(self):
        self.request = RequestFactory().post("/staff/notebooks/", {})
        self.request.user = self.staff
        with self.assertRaises(NotebookCorrectionError):
            correct_published_notebook(self.request, notebook_id=self.notebook.pk, reason="  ",
                expected_updated_at=self.notebook.updated_at.isoformat(),
                expected_value=_notebook_snapshot(self.notebook), field_values={"body": "変更"})
        self.request = RequestFactory().post("/staff/notebooks/", {})
        self.request.user = self.staff
        with self.assertRaises(NotebookCorrectionError):
            correct_published_notebook(self.request, notebook_id=self.notebook.pk, reason="理由",
                expected_updated_at=self.notebook.updated_at.isoformat(),
                expected_value=_notebook_snapshot(self.notebook), field_values={"body": "変更"})

    def test_c03_notebook_edit_is_required_for_body_correction(self):
        row = FunctionPermission.objects.get(permission_role=self.role, business_function="NOTEBOOK_MANAGE")
        row.edit_permission = "DENY"
        row.save(update_fields=("edit_permission",))
        with self.assertRaises(NotebookCorrectionError):
            self._correct(field_values={"body": "訂正"})
        row.edit_permission = "ALLOW"
        row.save(update_fields=("edit_permission",))

    def test_p01_p02_photo_release_requires_publish_only(self):
        _, relation = self._published_photo_relation()
        self._set_permissions(photo=(("PHOTO_PUBLISH", "publish"),))
        release_published_photo(self.request, notebook_id=self.notebook.pk, relation_id=relation.pk,
                                reason="掲載終了", confirm_correction="1")
        relation.refresh_from_db()
        self.assertEqual(relation.publish_status, NotebookPhotoRelation.PublishStatus.PRIVATE)

        _, relation = self._published_photo_relation()
        self._set_permissions(photo=(("PHOTO_MANAGE", "edit"),))
        with self.assertRaises(NotebookCorrectionError):
            release_published_photo(self.request, notebook_id=self.notebook.pk, relation_id=relation.pk,
                                    reason="掲載終了", confirm_correction="1")

    def test_p03_p04_photo_replacement_requires_create_and_publish_not_edit(self):
        photo, relation = self._published_photo_relation()
        self._set_permissions(photo=(("PHOTO_PUBLISH", "publish"), ("PHOTO_MANAGE", "create")))
        image = Image.new("RGB", (2, 2), color="green")
        stream = BytesIO()
        image.save(stream, format="JPEG")
        upload = SimpleUploadedFile("replacement.jpg", stream.getvalue(), content_type="image/jpeg")
        replace_published_photo(self.request, notebook_id=self.notebook.pk, relation_id=relation.pk,
                                uploaded=upload, reason="差替え", confirm_correction="1")
        relation.refresh_from_db()
        self.assertEqual(relation.publish_status, NotebookPhotoRelation.PublishStatus.PRIVATE)
        self.created_file_names.extend(Photo.objects.exclude(pk=photo.pk).values_list("file_reference", flat=True))

        _, relation = self._published_photo_relation()
        self._set_permissions(photo=(("PHOTO_PUBLISH", "publish"),))
        with self.assertRaises(NotebookCorrectionError):
            replace_published_photo(self.request, notebook_id=self.notebook.pk, relation_id=relation.pk,
                                    uploaded=upload, reason="差替え", confirm_correction="1")

        _, relation = self._published_photo_relation()
        self._set_permissions(photo=(("PHOTO_MANAGE", "create"),))
        image = Image.new("RGB", (2, 2), color="blue")
        stream = BytesIO()
        image.save(stream, format="JPEG")
        no_publish_upload = SimpleUploadedFile("no-publish.jpg", stream.getvalue(), content_type="image/jpeg")
        with self.assertRaises(NotebookCorrectionError):
            replace_published_photo(self.request, notebook_id=self.notebook.pk, relation_id=relation.pk,
                                    uploaded=no_publish_upload, reason="差替え", confirm_correction="1")

    def test_p05_p06_body_only_requires_edit_and_publish(self):
        self._set_permissions(notebook=("edit", "publish"))
        self._correct(field_values={"body": "本文訂正"})
        self.notebook.refresh_from_db()
        self.assertEqual(self.notebook.body, "本文訂正")
        self._set_permissions(notebook=("edit",))
        with self.assertRaises(NotebookCorrectionError):
            self._correct(field_values={"body": "拒否"})

    def test_p07_p08_vitals_only_requires_confirm_and_publish(self):
        self._set_permissions(notebook=("confirm", "publish"))
        self._correct(field_values={"confirmed_pulse": "80"})
        self.notebook.refresh_from_db()
        self.assertEqual(self.notebook.confirmed_pulse, 80)
        self._set_permissions(notebook=("confirm",))
        with self.assertRaises(NotebookCorrectionError):
            self._correct(field_values={"confirmed_pulse": "81"})

    def test_p09_body_and_vitals_together_require_all_three_permissions(self):
        self._set_permissions(notebook=("edit", "confirm", "publish"))
        self._correct(field_values={"body": "一体訂正", "confirmed_pulse": "79"})
        self.notebook.refresh_from_db()
        self.assertEqual((self.notebook.body, self.notebook.confirmed_pulse), ("一体訂正", 79))
        self._set_permissions(notebook=("edit", "publish"))
        with self.assertRaises(NotebookCorrectionError):
            self._correct(field_values={"body": "拒否", "confirmed_pulse": "78"})

    def test_p10_a2_2_shows_only_authorized_correction_fields_and_actions(self):
        client = Client()
        client.force_login(self.staff)
        url = reverse("notebook-detail", args=(self.user.pk,))
        _, relation = self._published_photo_relation()
        self._set_permissions(notebook=("edit", "publish"))
        response = client.get(url, {"date": self.day.isoformat()})
        self.assertContains(response, "本文の訂正")
        self.assertNotContains(response, "収縮期血圧")
        self.assertNotContains(response, "公開済み写真を解除")
        self._set_permissions(notebook=("confirm", "publish"))
        response = client.get(url, {"date": self.day.isoformat()})
        self.assertContains(response, "収縮期血圧")
        self.assertNotContains(response, "本文の訂正")
        self._set_permissions(photo=(("PHOTO_PUBLISH", "publish"),))
        response = client.get(url, {"date": self.day.isoformat()})
        self.assertContains(response, "公開済み写真を解除")
        self.assertNotContains(response, "差し替える")

    def test_p11_direct_post_rechecks_missing_operation_permission(self):
        client = Client()
        client.force_login(self.staff)
        url = reverse("notebook-detail", args=(self.user.pk,))
        self._set_permissions(notebook=("edit", "publish"))
        response = client.post(url, {"target_date": self.day.isoformat(), "action": "correction_preview",
                                    "reason": "理由", "body": "変更"})
        self.assertContains(response, "訂正前後の確認")
        response = client.post(url, {"target_date": self.day.isoformat(), "action": "correction_confirm",
                                    "confirm_correction": "1"})
        self.assertEqual(response.status_code, 302)
        self.notebook.refresh_from_db()
        self.assertEqual(self.notebook.body, "変更")
        self._set_permissions(notebook=("edit",))
        response = client.post(url, {"target_date": self.day.isoformat(), "action": "correction_preview",
                                    "reason": "理由", "body": "拒否"})
        self.assertNotContains(response, "訂正前後の確認")
        self.notebook.refresh_from_db()
        self.assertEqual(self.notebook.body, "変更")

    def test_p13_published_no24_edit_and_delete_keep_composite_permissions(self):
        from core.services.photos import PhotoOperationError, _require_published_permissions
        with patch("core.services.photos._has_published_relation", return_value=True), patch(
                "core.services.photos.has_staff_permission") as permitted:
            permitted.side_effect = lambda request, function, operation: (
                (function, operation) in {("PHOTO_MANAGE", "edit"), ("PHOTO_PUBLISH", "publish")})
            _require_published_permissions(self.request, 123)
            with self.assertRaises(PhotoOperationError):
                _require_published_permissions(self.request, 123, deleting=True)

            permitted.side_effect = lambda request, function, operation: (
                (function, operation) in {("PHOTO_MANAGE", "edit"), ("PHOTO_MANAGE", "delete")})
            with self.assertRaises(PhotoOperationError):
                _require_published_permissions(self.request, 123, deleting=True)

            permitted.side_effect = lambda request, function, operation: (
                (function, operation) in {("PHOTO_MANAGE", "edit"), ("PHOTO_MANAGE", "delete"),
                                          ("PHOTO_PUBLISH", "publish")})
            _require_published_permissions(self.request, 123, deleting=True)

    def test_c04_c05_c06_notebook_fields_keep_published_status_and_only_change_targets(self):
        self._correct(field_values={"confirmed_temperature": "37.2"})
        self.notebook.refresh_from_db()
        self.assertEqual(self.notebook.notebook_status, Notebook.Status.PUBLISHED)
        self.assertEqual(self.notebook.confirmed_temperature, Decimal("37.2"))
        self.assertEqual(self.notebook.body, "公開本文")
        before = _notebook_snapshot(self.notebook)
        self._correct(field_values={"body": "訂正本文", "confirmed_pulse": "75"})
        self.notebook.refresh_from_db()
        self.assertEqual(self.notebook.notebook_status, Notebook.Status.PUBLISHED)
        self.assertEqual(self.notebook.body, "訂正本文")
        self.assertEqual(self.notebook.confirmed_pulse, 75)
        self.assertEqual(self.notebook.confirmed_at.isoformat(), before["confirmed_at"])

    def test_c07_c08_c11_c12_c20_display_patch_is_append_only_and_folded(self):
        display = get_corrected_display(self.notebook)
        display["health_notes"] = [{"label": "特記事項", "text": "公開記録"}]
        from django.db import transaction
        with transaction.atomic():
            self.base_event.change_details["public_display"]["health_notes"] = display["health_notes"]
            self.base_event.save(update_fields=("change_details",))
        HealthRecord.objects.filter(facility_user=self.user, target_date=self.day).update(
            special_note="公開後に元記録側で変更された値")
        self.notebook.refresh_from_db()
        self._correct(display_path="health_notes.0.text", display_value="訂正後")
        folded = get_corrected_display(self.notebook)
        self.assertEqual(folded["health_notes"][0]["text"], "訂正後")
        self.base_event.refresh_from_db()
        self.assertEqual(self.base_event.change_details["public_display"]["health_notes"][0]["text"], "公開記録")
        status = correction_status(self.notebook)
        self.assertTrue(status["corrected"])
        self.assertIsNotNone(status["latest_at"])

    def test_c09_c10_audit_contains_reason_actor_time_and_rolls_back(self):
        with patch("core.services.notebook_corrections.OperationHistory.objects.create",
                   side_effect=DatabaseError("audit")):
            with self.assertRaises(NotebookCorrectionError):
                self._correct(field_values={"body": "失敗本文"})
        self.notebook.refresh_from_db()
        self.assertEqual(self.notebook.body, "公開本文")
        self._correct(field_values={"body": "成功本文"}, reason="家族から連絡")
        event = OperationHistory.objects.filter(target_entity="No.26", target_record_id=str(self.notebook.pk),
            operation_type=OperationHistory.OperationType.UPDATE,
            change_details__source="共通公開済み連絡帳訂正").latest("pk")
        self.assertEqual(event.change_details["reason"], "家族から連絡")
        self.assertEqual(event.actor_id, self.staff.pk)
        self.assertIsNotNone(event.operated_at)

    def test_c13_c14_invalid_base_and_stale_preview_fail_closed(self):
        self.base_event.delete()
        with self.assertRaises(NotebookCorrectionError):
            get_corrected_display(self.notebook)
        self._publish_again()
        duplicate = OperationHistory.objects.get(pk=self.base_event.pk)
        OperationHistory.objects.create(
            target_entity="No.26", target_record_id=str(self.notebook.pk),
            operation_type=OperationHistory.OperationType.STATUS_CHANGE,
            actor_type=OperationHistory.ActorType.SYSTEM, actor=None, operated_at=timezone.now(),
            change_details=duplicate.change_details,
        )
        with self.assertRaises(NotebookCorrectionError):
            get_corrected_display(self.notebook)
        OperationHistory.objects.filter(target_entity="No.26", target_record_id=str(self.notebook.pk),
            change_details__source="共通連絡帳公開処理").exclude(pk=self.base_event.pk).delete()
        base_payload = dict(self.base_event.change_details["public_display"])
        self.base_event.change_details["public_display"]["version"] = 99
        self.base_event.save(update_fields=("change_details",))
        with self.assertRaises(NotebookCorrectionError):
            get_corrected_display(self.notebook)
        self.base_event.change_details["public_display"] = base_payload
        self.base_event.save(update_fields=("change_details",))
        self.notebook.refresh_from_db()
        stale_updated = self.notebook.updated_at.isoformat()
        stale_snapshot = _notebook_snapshot(self.notebook)
        self._correct(field_values={"body": "先行訂正"})
        request = RequestFactory().post("/staff/notebooks/", {"confirm_correction": "1"})
        request.user = self.staff
        with self.assertRaises(NotebookCorrectionError):
            correct_published_notebook(request, notebook_id=self.notebook.pk, reason="競合",
                expected_updated_at=stale_updated, expected_value=stale_snapshot,
                field_values={"body": "後続"})

    def _publish_again(self):
        self.notebook.refresh_from_db()
        self.base_event = OperationHistory.objects.create(
            target_entity="No.26", target_record_id=str(self.notebook.pk),
            operation_type=OperationHistory.OperationType.STATUS_CHANGE,
            actor_type=OperationHistory.ActorType.SYSTEM, actor=None, operated_at=timezone.now(),
            change_details={"source": "共通連絡帳公開処理", "public_display": {
                "format": "project-a-notebook-public-display", "version": 1,
                "target_date": self.day.isoformat(), "bath": {"state": "no_plan", "items": []},
                "meals": {"state": "no_menu", "items": []}, "water": {"state": "no_record",
                    "estimated_ml": 0, "unit": "mL", "notes": []}, "health_notes": [],
                "observations": [], "insights": [], "photos": []}})

    def test_c15_c17_release_changes_only_one_relation_and_preserves_photo(self):
        old = self._photo("old.jpg")
        old.captured_at = timezone.make_aware(timezone.datetime.combine(self.day, timezone.datetime.min.time()))
        old.save(update_fields=("captured_at",))
        relation = NotebookPhotoRelation.objects.create(
            notebook=self.notebook, photo=old, publish_status=NotebookPhotoRelation.PublishStatus.PUBLISHED)
        self.base_event.change_details["public_display"]["photos"] = [{"relation_id": relation.pk,
            "photo_id": old.pk, "captured_at": old.captured_at.isoformat()}]
        self.base_event.save(update_fields=("change_details",))
        release_published_photo(self.request, notebook_id=self.notebook.pk,
                                relation_id=relation.pk, reason="本人希望非掲載", confirm_correction="1")
        relation.refresh_from_db()
        self.assertEqual(relation.publish_status, NotebookPhotoRelation.PublishStatus.PRIVATE)
        self.assertTrue(Photo.objects.filter(pk=old.pk).exists())
        self.assertEqual(get_corrected_display(self.notebook)["photos"], [])

    def test_c17_photo_correction_does_not_change_another_users_notebook_relation(self):
        old = self._photo("shared.jpg")
        old.captured_at = timezone.make_aware(timezone.datetime.combine(self.day, timezone.datetime.min.time()))
        old.save(update_fields=("captured_at",))
        first_relation = NotebookPhotoRelation.objects.create(
            notebook=self.notebook, photo=old, publish_status=NotebookPhotoRelation.PublishStatus.PUBLISHED)
        self.base_event.change_details["public_display"]["photos"] = [{"relation_id": first_relation.pk,
            "photo_id": old.pk, "captured_at": old.captured_at.isoformat()}]
        self.base_event.save(update_fields=("change_details",))
        other_user = FacilityUser.objects.create(
            full_name="別利用者", name_kana="ベツリヨウシャ",
            care_level=FacilityUser.CareLevel.CARE_1, start_date=date(2020, 1, 1),
        )
        other_notebook = Notebook.objects.create(
            facility_user=other_user, target_date=self.day, body="別連絡帳",
            notebook_status=Notebook.Status.CONFIRMED, confirmer=self.staff, confirmed_at=timezone.now(),
        )
        _publish_notebook_for_system_automation(
            notebook_id=other_notebook.pk, expected_updated_at=other_notebook.updated_at.isoformat())
        PhotoFacilityUserRelation.objects.create(photo=old, facility_user=other_user)
        other_relation = NotebookPhotoRelation.objects.create(
            notebook=other_notebook, photo=old, publish_status=NotebookPhotoRelation.PublishStatus.PRIVATE)
        release_published_photo(self.request, notebook_id=self.notebook.pk,
                                relation_id=first_relation.pk, reason="対象連絡帳のみ訂正",
                                confirm_correction="1")
        other_relation.refresh_from_db()
        other_notebook.refresh_from_db()
        self.assertEqual(other_relation.publish_status, NotebookPhotoRelation.PublishStatus.PRIVATE)
        self.assertEqual(other_notebook.body, "別連絡帳")
        self.assertEqual(other_notebook.notebook_status, Notebook.Status.PUBLISHED)

    def test_c16_c18_photo_replacement_creates_new_no24_25_27_and_audits(self):
        old = self._photo("old-replace.jpg")
        old.captured_at = timezone.make_aware(timezone.datetime.combine(self.day, timezone.datetime.min.time()))
        old.save(update_fields=("captured_at",))
        relation = NotebookPhotoRelation.objects.create(
            notebook=self.notebook, photo=old, publish_status=NotebookPhotoRelation.PublishStatus.PUBLISHED)
        self.base_event.change_details["public_display"]["photos"] = [{"relation_id": relation.pk,
            "photo_id": old.pk, "captured_at": old.captured_at.isoformat()}]
        self.base_event.save(update_fields=("change_details",))
        image = Image.new("RGB", (2, 2), color="blue")
        stream = BytesIO()
        image.save(stream, format="JPEG")
        upload = SimpleUploadedFile("new.jpg", stream.getvalue(), content_type="image/jpeg")
        notebook_before = Notebook.objects.get(pk=self.notebook.pk)
        replacement_request = RequestFactory().post("/staff/notebooks/", {"confirm_correction": "1"})
        replacement_request.user = self.staff
        replace_published_photo(replacement_request, notebook_id=self.notebook.pk,
                                relation_id=relation.pk, uploaded=upload,
                                reason="写真の取り違い", confirm_correction="1")
        self.created_file_names.append(Photo.objects.exclude(pk=old.pk).latest("pk").file_reference.name)
        relation.refresh_from_db()
        self.assertEqual(relation.publish_status, NotebookPhotoRelation.PublishStatus.PRIVATE)
        new_relation = NotebookPhotoRelation.objects.get(notebook=self.notebook, publish_status="公開")
        self.assertNotEqual(new_relation.photo_id, old.pk)
        self.assertTrue(PhotoFacilityUserRelation.objects.filter(photo_id=new_relation.photo_id,
                                                                 facility_user=self.user).exists())
        self.assertEqual(get_corrected_display(self.notebook)["photos"][0]["relation_id"], new_relation.pk)
        self.assertEqual(Notebook.objects.get(pk=self.notebook.pk).notebook_status,
                         Notebook.Status.PUBLISHED)

    def test_c18_photo_replacement_audit_failure_rolls_back_relations_and_file(self):
        old = self._photo("old-failure.jpg")
        old.captured_at = timezone.make_aware(timezone.datetime.combine(self.day, timezone.datetime.min.time()))
        old.save(update_fields=("captured_at",))
        relation = NotebookPhotoRelation.objects.create(
            notebook=self.notebook, photo=old, publish_status=NotebookPhotoRelation.PublishStatus.PUBLISHED)
        self.base_event.change_details["public_display"]["photos"] = [{"relation_id": relation.pk,
            "photo_id": old.pk, "captured_at": old.captured_at.isoformat()}]
        self.base_event.save(update_fields=("change_details",))
        image = Image.new("RGB", (2, 2), color="green")
        stream = BytesIO()
        image.save(stream, format="JPEG")
        upload = SimpleUploadedFile("failed-replacement.jpg", stream.getvalue(), content_type="image/jpeg")
        original_create = OperationHistory.objects.create

        def fail_no26_audit(*args, **kwargs):
            if kwargs.get("target_entity") == "No.26":
                raise DatabaseError("No.29 failure")
            return original_create(*args, **kwargs)

        request = RequestFactory().post("/staff/notebooks/", {"confirm_correction": "1"})
        request.user = self.staff
        storage = Photo._meta.get_field("file_reference").storage
        with patch("core.services.notebook_corrections.OperationHistory.objects.create",
                   side_effect=fail_no26_audit), patch.object(
                       storage, "delete", wraps=storage.delete) as delete_file:
            with self.assertRaises(NotebookCorrectionError):
                replace_published_photo(request, notebook_id=self.notebook.pk,
                    relation_id=relation.pk, uploaded=upload, reason="監査失敗試験",
                    confirm_correction="1")
        delete_file.assert_called_once()
        relation.refresh_from_db()
        self.assertEqual(relation.publish_status, NotebookPhotoRelation.PublishStatus.PUBLISHED)
        self.assertEqual(Photo.objects.count(), 1)
        self.assertFalse(OperationHistory.objects.filter(target_entity="No.26",
            target_record_id=str(self.notebook.pk), operation_type=OperationHistory.OperationType.UPDATE,
            change_details__source="共通公開済み連絡帳訂正").exists())

    def test_c21_a2_2_uses_existing_url_and_separates_preview_from_commit(self):
        client = Client()
        client.force_login(self.staff)
        url = reverse("notebook-detail", args=(self.user.pk,))
        response = client.get(url, {"date": self.day.isoformat()})
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "公開済み内容の共通例外訂正")
        response = client.post(url, {"target_date": self.day.isoformat(), "action": "correction_preview",
            "reason": "確認", "body": "プレビュー本文"})
        self.assertEqual(response.status_code, 200)
        self.notebook.refresh_from_db()
        self.assertEqual(self.notebook.body, "公開本文")
        self.assertContains(response, "訂正前後の確認")
        response = client.post(url, {"target_date": self.day.isoformat(),
            "action": "correction_confirm", "confirm_correction": "1"})
        self.assertEqual(response.status_code, 302)
        self.notebook.refresh_from_db()
        self.assertEqual(self.notebook.body, "プレビュー本文")
        self.assertEqual(self.notebook.notebook_status, Notebook.Status.PUBLISHED)

    def test_c22_no_family_or_message_route_is_added(self):
        resolver = __import__("django.urls", fromlist=["get_resolver"]).get_resolver()
        names = {pattern.name for pattern in resolver.url_patterns if getattr(pattern, "name", None)}
        self.assertNotIn("notebook-correction-message", names)
        self.assertNotIn("family-notebook-correction", names)

