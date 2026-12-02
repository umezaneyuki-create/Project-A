"""Cross-role E2E checks for the staff-to-family notebook workflow."""

from datetime import datetime
from io import BytesIO
import re
from tempfile import TemporaryDirectory
from types import SimpleNamespace

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, RequestFactory, TestCase, override_settings
from django.utils import timezone
from PIL import Image

from core.management.commands.initialize_facility import APPLICABLE_OPERATIONS
from core.models import (
    ContactMessage, ContactMessageDraft, FacilityUser, FunctionPermission, Notebook,
    NotebookPhotoRelation, OperationHistory, PermissionRole, SystemSetting,
    SystemUser, WaterRecord,
)
from core.photo_storage import private_photo_storage
from core.services.family_roles import FAMILY_ROLE_NAME, expected_family_permission_values
from core.services.photos import (
    create_photo, issue_photo_create_token,
)


@override_settings(AUTHENTICATION_BACKENDS=["core.services.staff_authentication.StaffAuthenticationBackend"])
class StaffFamilyNotebookE2ETests(TestCase):
    staff_password = "E2E-Staff-Password-2026!"
    family_password = "E2E-Family-Password-2026!"

    def setUp(self):
        self.photo_directory = TemporaryDirectory()
        old_location = private_photo_storage.location
        private_photo_storage.location = self.photo_directory.name
        self.addCleanup(setattr, private_photo_storage, "location", old_location)
        self.addCleanup(self.photo_directory.cleanup)

        self.target_date = timezone.localdate()
        self.staff_role = PermissionRole.objects.create(
            role_name="E2E架空職員ロール",
            target_account_group=PermissionRole.AccountGroup.STAFF,
            status=PermissionRole.Status.ENABLED,
        )
        staff_functions = (
            "WATER_RECORD", "NOTEBOOK_MANAGE", "PHOTO_MANAGE", "PHOTO_PUBLISH", "MESSAGE_MANAGE",
        )
        FunctionPermission.objects.bulk_create([
            FunctionPermission(
                permission_role=self.staff_role,
                business_function=code,
                view_permission="ALLOW",
                create_permission="ALLOW",
                edit_permission="ALLOW",
                delete_permission="ALLOW",
                confirm_permission="ALLOW",
                publish_permission="ALLOW",
                manage_permission="NOT_APPLICABLE",
            ) for code in staff_functions
        ])
        self.staff = SystemUser.objects.create_user(
            login_identifier="PA-E2ESTAFF0001",
            password=self.staff_password,
            full_name="架空E2E職員",
            account_type=SystemUser.AccountType.STAFF,
            account_status=SystemUser.AccountStatus.ENABLED,
            credential_status=SystemUser.CredentialStatus.REGULAR,
            permission_role=self.staff_role,
        )

        self.family_role = PermissionRole.objects.create(
            role_name=FAMILY_ROLE_NAME,
            target_account_group=PermissionRole.AccountGroup.FAMILY_AND_PERSON,
            status=PermissionRole.Status.ENABLED,
        )
        FunctionPermission.objects.bulk_create([
            FunctionPermission(
                permission_role=self.family_role,
                business_function=code,
                **expected_family_permission_values(code),
            ) for code in APPLICABLE_OPERATIONS
        ])

        self.facility_user = FacilityUser.objects.create(
            full_name="架空E2E対象利用者",
            name_kana="カクウイーツーイータイショウ",
            care_level=FacilityUser.CareLevel.CARE_1,
            start_date=self.target_date,
        )
        from core.models import FacilityOperationVersion, WeeklyPlanVersion
        FacilityOperationVersion.objects.create(
            effective_date=self.target_date,
            **{name: FacilityOperationVersion.DayValue.OPEN for name in
               ("sunday", "monday", "tuesday", "wednesday", "thursday", "friday", "saturday")},
            holiday_policy=FacilityOperationVersion.HolidayPolicy.GENERALLY_OPEN,
        )
        WeeklyPlanVersion.objects.create(
            facility_user=self.facility_user, effective_date=self.target_date,
            **{f"attendance_{day}": WeeklyPlanVersion.DayValue.YES for day in
               ("sun", "mon", "tue", "wed", "thu", "fri", "sat")},
            **{f"bathing_{day}": WeeklyPlanVersion.DayValue.NO for day in
               ("sun", "mon", "tue", "wed", "thu", "fri", "sat")},
        )
        self.family = SystemUser.objects.create_user(
            login_identifier="PA-FAM000000001",
            password=self.family_password,
            permission_role=self.family_role,
            facility_user=self.facility_user,
            full_name="架空E2E家族",
            account_type=SystemUser.AccountType.FAMILY,
            account_status=SystemUser.AccountStatus.ENABLED,
            credential_status=SystemUser.CredentialStatus.REGULAR,
            auto_disable_setting=SystemUser.AutoDisableSetting.UNDETERMINED,
        )
        SystemSetting.objects.create(
            setting_code="WATER_CUP_STANDARD_ML",
            setting_name="水分1杯の標準換算量",
            setting_category="水分",
            setting_value="200",
            value_type="整数",
            unit="mL",
            is_active=True,
        )

        self.staff_client = Client()
        response = self.staff_client.post("/staff/login/", {
            "login_identifier": self.staff.login_identifier,
            "password": self.staff_password,
        })
        self.assertEqual(response.status_code, 302)

    def _uploaded_png(self):
        image = Image.new("RGB", (2, 2), color=(80, 120, 160))
        data = BytesIO()
        image.save(data, format="PNG")
        return SimpleUploadedFile("e2e.png", data.getvalue(), content_type="image/png")

    def test_e2e01_staff_records_publish_family_reply_and_response(self):
        # A day record is created through the authenticated staff screen and re-read.
        water_page = self.staff_client.get(f"/staff/water-records/{self.facility_user.pk}/")
        self.assertEqual(water_page.status_code, 200)
        water_token = water_page.context["water_token"]
        water_response = self.staff_client.post(
            f"/staff/water-records/{self.facility_user.pk}/add/",
            {"water_token": water_token},
        )
        self.assertEqual(water_response.status_code, 302)
        water = WaterRecord.objects.get(facility_user=self.facility_user)
        self.assertEqual(water.cup_count, 1)
        self.assertEqual(self.staff_client.get(water_response.url).status_code, 200)

        # Register a fictional photo through the existing audited photo service.
        request = RequestFactory().post("/internal/e2e/photo/")
        request.user = self.staff
        photo = create_photo(
            request,
            token=issue_photo_create_token(actor_id=self.staff.pk),
            uploaded=self._uploaded_png(),
            facility_users=[self.facility_user],
            captured_at=timezone.now(),
        )
        self.assertTrue(OperationHistory.objects.filter(
            target_entity="No.24", target_record_id=str(photo.pk),
            operation_type=OperationHistory.OperationType.CREATE,
        ).exists())

        # Create and confirm one notebook for the same user and business date.
        notebook_url = f"/staff/notebooks/{self.facility_user.pk}/"
        created = self.staff_client.post(notebook_url, {
            "target_date": self.target_date.isoformat(),
            "action": "create",
            "body": "本日の水分記録と活動の様子をお知らせします。",
        })
        self.assertEqual(created.status_code, 302)
        notebook = Notebook.objects.get(facility_user=self.facility_user, target_date=self.target_date)
        relation = NotebookPhotoRelation.objects.get(notebook=notebook, photo=photo)
        self.assertEqual(relation.publish_status, NotebookPhotoRelation.PublishStatus.PRIVATE)

        photo_publication = self.staff_client.post(notebook_url, {
            "target_date": self.target_date.isoformat(),
            "action": "photo_publication",
            "relation_id": relation.pk,
            "publish_status": NotebookPhotoRelation.PublishStatus.PUBLISHED,
            "expected_status": NotebookPhotoRelation.PublishStatus.PRIVATE,
        })
        self.assertEqual(photo_publication.status_code, 302)
        notebook.refresh_from_db()
        confirmed_response = self.staff_client.post(notebook_url, {
            "target_date": self.target_date.isoformat(),
            "action": "confirm",
            "updated_at": notebook.updated_at.isoformat(),
        })
        self.assertEqual(confirmed_response.status_code, 302)
        notebook.refresh_from_db()
        self.assertEqual(notebook.notebook_status, Notebook.Status.CONFIRMED)
        publish_page = self.staff_client.get(f"{notebook_url}?date={self.target_date.isoformat()}")
        self.assertEqual(publish_page.status_code, 200)
        self.assertContains(publish_page, 'value="publish"')
        stale_publish = self.staff_client.post(notebook_url, {
            "target_date": self.target_date.isoformat(),
            "action": "publish",
            "updated_at": "2000-01-01T00:00:00+00:00",
        })
        self.assertEqual(stale_publish.status_code, 200)
        self.assertContains(stale_publish, "別の操作で更新されています")
        notebook.refresh_from_db()
        self.assertEqual(notebook.notebook_status, Notebook.Status.CONFIRMED)
        publish_response = self.staff_client.post(notebook_url, {
            "target_date": self.target_date.isoformat(),
            "action": "publish",
            "updated_at": notebook.updated_at.isoformat(),
        })
        self.assertEqual(publish_response.status_code, 302)
        notebook.refresh_from_db()
        published = notebook
        self.assertEqual(published.notebook_status, Notebook.Status.PUBLISHED)
        publication_history = OperationHistory.objects.get(
            target_entity="No.26", target_record_id=str(notebook.pk),
            operation_type=OperationHistory.OperationType.STATUS_CHANGE,
            change_details__source="共通連絡帳公開処理",
        )
        public_snapshot = publication_history.change_details["public_display"]
        self.assertEqual(public_snapshot["water"]["estimated_ml"], 200)
        self.assertEqual(public_snapshot["photos"][0]["photo_id"], photo.pk)

        # The family account uses its own login/session and can read only the public snapshot/photo.
        family_client = Client()
        family_login = family_client.post("/family/login/", {
            "login_identifier": self.family.login_identifier,
            "password": self.family_password,
        })
        self.assertEqual(family_login.status_code, 302)
        self.assertNotEqual(
            self.staff_client.session.get("_auth_user_id"),
            family_client.session.get("_auth_user_id"),
        )
        detail = family_client.get(f"/family/notebooks/{notebook.pk}/")
        self.assertEqual(detail.status_code, 200)
        self.assertContains(detail, "本日の水分記録と活動の様子をお知らせします。")
        self.assertContains(detail, f"/family/notebook-photos/{relation.pk}/image/")
        image_response = family_client.get(f"/family/notebook-photos/{relation.pk}/image/")
        self.assertEqual(image_response.status_code, 200)
        close_image_file = image_response._resource_closers[0]
        try:
            image_bytes = b"".join(image_response.streaming_content)
        finally:
            close_image_file()
        self.assertTrue(image_bytes)

        # Family confirms a notebook reply before sending; staff receives it and records its response status.
        reply_body = "連絡帳を確認しました。ありがとうございます。"
        draft_page = family_client.post("/family/messages/new/", {
            "notebook_id": notebook.pk,
            "content": reply_body,
        })
        self.assertEqual(draft_page.status_code, 302)
        draft = ContactMessageDraft.objects.get(author=self.family, notebook=notebook)
        review = family_client.post(f"/family/messages/drafts/{draft.pk}/", {
            "action": "review", "content": reply_body,
        })
        self.assertEqual(review.status_code, 200)
        self.assertFalse(ContactMessage.objects.filter(sender=self.family).exists())
        sent = family_client.post(f"/family/messages/drafts/{draft.pk}/", {
            "action": "send_confirmed",
            "review_token": review.context["review_token"],
            "content": reply_body,
        })
        self.assertEqual(sent.status_code, 302)
        message = ContactMessage.objects.get(sender=self.family, notebook=notebook)
        self.assertEqual(message.facility_user_id, self.facility_user.pk)
        self.assertEqual(message.message_type, ContactMessage.MessageType.NOTEBOOK_REPLY)
        self.assertEqual(message.response_status, ContactMessage.ResponseStatus.UNHANDLED)
        self.assertTrue(OperationHistory.objects.filter(
            target_entity="No.28", target_record_id=str(message.pk),
            operation_type=OperationHistory.OperationType.CREATE,
        ).exists())

        inbox_detail = self.staff_client.get(
            f"/staff/messages/users/{self.facility_user.pk}/?message={message.pk}"
        )
        self.assertEqual(inbox_detail.status_code, 200)
        progress = self.staff_client.post(f"/staff/messages/{message.pk}/status/", {
            "response_status": ContactMessage.ResponseStatus.IN_PROGRESS,
        })
        self.assertEqual(progress.status_code, 302)
        completed = self.staff_client.post(f"/staff/messages/{message.pk}/status/", {
            "response_status": ContactMessage.ResponseStatus.COMPLETED,
        })
        self.assertEqual(completed.status_code, 302)
        message.refresh_from_db()
        self.assertEqual(message.response_status, ContactMessage.ResponseStatus.COMPLETED)
        self.assertEqual(message.confirmation_status, None)
        self.assertEqual(OperationHistory.objects.filter(
            target_entity="No.28", target_record_id=str(message.pk),
            operation_type=OperationHistory.OperationType.STATUS_CHANGE,
        ).count(), 2)

    def test_manual_publish_screen_requires_publish_permission(self):
        notebook_url = f"/staff/notebooks/{self.facility_user.pk}/"
        created = self.staff_client.post(notebook_url, {
            "target_date": self.target_date.isoformat(),
            "action": "create",
            "body": "公開権限拒否の確認用です。",
        })
        self.assertEqual(created.status_code, 302)
        notebook = Notebook.objects.get(facility_user=self.facility_user, target_date=self.target_date)
        confirmed = self.staff_client.post(notebook_url, {
            "target_date": self.target_date.isoformat(),
            "action": "confirm",
            "updated_at": notebook.updated_at.isoformat(),
        })
        self.assertEqual(confirmed.status_code, 302)
        notebook.refresh_from_db()
        audit_count = OperationHistory.objects.count()

        FunctionPermission.objects.filter(
            permission_role=self.staff_role, business_function="NOTEBOOK_MANAGE",
        ).update(publish_permission="DENY")
        page = self.staff_client.get(f"{notebook_url}?date={self.target_date.isoformat()}")
        self.assertEqual(page.status_code, 200)
        self.assertNotContains(page, 'value="publish"')
        denied = self.staff_client.post(notebook_url, {
            "target_date": self.target_date.isoformat(),
            "action": "publish",
            "updated_at": notebook.updated_at.isoformat(),
        })
        self.assertEqual(denied.status_code, 403)
        notebook.refresh_from_db()
        self.assertEqual(notebook.notebook_status, Notebook.Status.CONFIRMED)
        self.assertEqual(OperationHistory.objects.count(), audit_count)

    def test_notebook_screen_timestamp_offset_confirms_and_publishes(self):
        notebook_url = f"/staff/notebooks/{self.facility_user.pk}/"
        created = self.staff_client.post(notebook_url, {
            "target_date": self.target_date.isoformat(),
            "action": "create",
            "body": "画面トークンのタイムゾーン照合テストです。",
        })
        self.assertEqual(created.status_code, 302)

        def screen_updated_at_token():
            page = self.staff_client.get(f"{notebook_url}?date={self.target_date.isoformat()}")
            self.assertEqual(page.status_code, 200)
            match = re.search(rb'name="updated_at" value="([^"]+)"', page.content)
            self.assertIsNotNone(match)
            token = match.group(1).decode("ascii")
            parsed = datetime.fromisoformat(token)
            notebook = Notebook.objects.get(
                facility_user=self.facility_user, target_date=self.target_date,
            )
            self.assertTrue(timezone.is_aware(parsed))
            self.assertEqual(parsed, notebook.updated_at)
            self.assertEqual(parsed, timezone.localtime(notebook.updated_at))
            return token

        confirm_token = screen_updated_at_token()
        confirmed = self.staff_client.post(notebook_url, {
            "target_date": self.target_date.isoformat(),
            "action": "confirm",
            "updated_at": confirm_token,
        })
        self.assertEqual(confirmed.status_code, 302)
        notebook = Notebook.objects.get(
            facility_user=self.facility_user, target_date=self.target_date,
        )
        self.assertEqual(notebook.notebook_status, Notebook.Status.CONFIRMED)

        publish_token = screen_updated_at_token()
        published = self.staff_client.post(notebook_url, {
            "target_date": self.target_date.isoformat(),
            "action": "publish",
            "updated_at": publish_token,
        })
        self.assertEqual(published.status_code, 302)
        notebook.refresh_from_db()
        self.assertEqual(notebook.notebook_status, Notebook.Status.PUBLISHED)
