"""Focused integration checks for Project A meal-menu scope T01-T09."""

from __future__ import annotations

import os
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.core.files.storage import FileSystemStorage
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, TransactionTestCase
from django.urls import Resolver404, resolve

from core.models import (
    FunctionPermission,
    MealMenu,
    MealMenuSource,
    OperationHistory,
    PermissionRole,
    SystemUser,
)


class MealMenuWorkflowIntegrationTests(TransactionTestCase):
    """Exercise cross-feature routes without changing production code."""

    reset_sequences = True

    def setUp(self):
        from django.test import RequestFactory
        from core.services import meal_menu_csv_import, meal_menu_sources

        self.tempdir = TemporaryDirectory()
        self.storage = FileSystemStorage(location=self.tempdir.name, base_url=None)
        self.source_storage_patch = patch.object(
            meal_menu_sources, "private_meal_menu_source_storage", self.storage
        )
        self.csv_storage_patch = patch.object(
            meal_menu_csv_import, "private_meal_menu_source_storage", self.storage
        )
        self.source_storage_patch.start()
        self.csv_storage_patch.start()
        self.addCleanup(self.source_storage_patch.stop)
        self.addCleanup(self.csv_storage_patch.stop)
        self.addCleanup(self.tempdir.cleanup)

        self.role = PermissionRole.objects.create(
            role_name="献立統合検証職員",
            target_account_group=PermissionRole.AccountGroup.STAFF,
            status=PermissionRole.Status.ENABLED,
        )
        self.staff = SystemUser.objects.create_user(
            login_identifier="PA-MENUINT00001",
            full_name="架空の献立統合検証職員",
            account_type=SystemUser.AccountType.STAFF,
            account_status=SystemUser.AccountStatus.ENABLED,
            credential_status=SystemUser.CredentialStatus.REGULAR,
            permission_role=self.role,
        )
        self.permission = FunctionPermission.objects.create(
            permission_role=self.role,
            business_function="MEAL_MENU",
            view_permission=FunctionPermission.PermissionValue.ALLOW,
            create_permission=FunctionPermission.PermissionValue.ALLOW,
            edit_permission=FunctionPermission.PermissionValue.ALLOW,
            delete_permission=FunctionPermission.PermissionValue.ALLOW,
            confirm_permission=FunctionPermission.PermissionValue.NOT_APPLICABLE,
            publish_permission=FunctionPermission.PermissionValue.NOT_APPLICABLE,
            manage_permission=FunctionPermission.PermissionValue.NOT_APPLICABLE,
        )
        self.client = Client()
        self.client.force_login(self.staff)
        self.factory = RequestFactory()
        self.request = self.factory.post("/staff/meal-menu-sources/")
        self.request.user = self.staff

    @staticmethod
    def _pdf():
        # Reuse the canonical valid PDF fixture builder from the existing No.7 tests.
        from core.tests import MealMenuSourceTests

        return MealMenuSourceTests._pdf("integration.pdf")

    @staticmethod
    def _image(name, image_format):
        from core.tests import MealMenuSourceTests

        return MealMenuSourceTests._image(name, image_format)

    def _register_source(self, uploaded, method):
        from core.services.meal_menu_sources import create_meal_menu_source, issue_source_create_token

        return create_meal_menu_source(
            self.request,
            token=issue_source_create_token(actor_id=self.staff.pk),
            target_month="2026-11",
            document_name=uploaded.name,
            registration_method=method,
            uploaded=uploaded,
            provider_name="架空の統合検証用給食センター",
            notes="No.7原本統合検証",
        )

    def test_t01_t06_all_source_formats_are_stored_and_view_permission_controls_download(self):
        cases = (
            (self._pdf(), MealMenuSource.RegistrationMethod.PDF),
            (self._image("integration.jpg", "JPEG"), MealMenuSource.RegistrationMethod.IMAGE),
            (self._image("integration.png", "PNG"), MealMenuSource.RegistrationMethod.IMAGE),
        )
        stored_sources = []
        for uploaded, method in cases:
            with self.subTest(filename=uploaded.name):
                result = self._register_source(uploaded, method)
                stored_sources.append(result.source)
                self.assertTrue(self.storage.exists(result.source.original_file_reference))
                self.assertEqual(MealMenu.objects.count(), 0, "No.7 registration must not create No.8")
                with self.storage.open(result.source.original_file_reference, "rb") as original:
                    expected = original.read()
                response = self.client.get(
                    f"/staff/meal-menu-sources/{result.source.pk}/original/"
                )
                self.assertEqual(response.status_code, 200)
                self.assertEqual(b"".join(response.streaming_content), expected)

        self.assertEqual(MealMenuSource.objects.count(), 3)
        self.permission.view_permission = FunctionPermission.PermissionValue.DENY
        self.permission.save(update_fields=("view_permission",))
        for source in stored_sources:
            with self.subTest(denied_source=source.pk):
                self.assertEqual(
                    self.client.get(f"/staff/meal-menu-sources/{source.pk}/original/").status_code,
                    403,
                )
        self.assertEqual(MealMenu.objects.count(), 0)

    def test_t03_abandoning_unconfirmed_csv_creates_no_records_or_original_file(self):
        start = self.client.get("/staff/meal-menu-csv/?month=2026-11")
        self.assertEqual(start.status_code, 200)
        begin = self.client.post("/staff/meal-menu-csv/?month=2026-11", {"action": "begin"})
        self.assertEqual(begin.status_code, 302)
        start = self.client.get(begin.url)
        response = self.client.post("/staff/meal-menu-csv/", {
            "import_token": start.context["import_token"],
            "target_month": "2026-11",
            "meal_type": MealMenu.MealType.LUNCH,
            "provider_name_new": "",
            "document_name": "abandoned.csv",
            "notes": "",
            "encoding": "utf-8",
            "csv_file": SimpleUploadedFile(
                "abandoned.csv",
                "対象日,料理名・内容,備考\n2026-11-04,確定前の候補,\n".encode("utf-8"),
                content_type="text/csv",
            ),
        })
        self.assertEqual(response.status_code, 302)
        review = self.client.get(response.url)
        self.assertEqual(review.status_code, 200)
        self.assertEqual(review.context["mode"], "review")

        # Leaving the review for A-3 is the supported cancel/abandon path; no commit is sent.
        dashboard = self.client.get("/staff/meal-menus/?date=2026-11-04&month=2026-11")
        self.assertEqual(dashboard.status_code, 200)
        self.assertEqual(MealMenuSource.objects.count(), 0)
        self.assertEqual(MealMenu.objects.count(), 0)
        self.assertEqual(OperationHistory.objects.count(), 0)
        self.assertEqual(
            sum(len(files) for _root, _dirs, files in os.walk(self.tempdir.name)), 0
        )

    def test_t08_monthly_daily_views_show_csv_and_manual_menu_with_correct_source_link(self):
        csv_bytes = "対象日,料理名・内容,備考\n2026-11-08,CSVの昼食,原本あり\n".encode("utf-8")
        csv_reference = self.storage.save(
            "meal-menu-sources/2026/11/display.csv", SimpleUploadedFile("display.csv", csv_bytes)
        )
        source = MealMenuSource.objects.create(
            target_month="2026-11",
            document_name="11月CSV原本",
            provider_name="架空の給食センター",
            original_file_reference=csv_reference,
            registration_method=MealMenuSource.RegistrationMethod.CSV,
            notes="表示統合検証",
        )
        MealMenu.objects.create(
            source_document=source,
            target_date="2026-11-08",
            meal_type=MealMenu.MealType.LUNCH,
            menu_content="CSVの昼食",
            notes="原本あり",
        )
        MealMenu.objects.create(
            source_document=None,
            target_date="2026-11-08",
            meal_type=MealMenu.MealType.DINNER,
            menu_content="手入力の夕食",
            notes="原本なし",
        )

        monthly = self.client.get("/staff/meal-menus/?date=2026-11-08&month=2026-11")
        self.assertEqual(monthly.status_code, 200)
        self.assertContains(monthly, "CSVの昼食")
        self.assertContains(monthly, "手入力の夕食")

        daily = self.client.get("/staff/meal-menus/?date=2026-11-08&month=2026-11")
        self.assertEqual(daily.status_code, 200)
        self.assertContains(daily, "CSVの昼食")
        self.assertContains(daily, "手入力の夕食")
        self.assertContains(daily, f'href="/staff/meal-menu-sources/{source.pk}/"', count=1)
        self.assertContains(daily, "施設作成")

        detail = self.client.get(f"/staff/meal-menu-sources/{source.pk}/")
        self.assertEqual(detail.status_code, 200)
        self.assertContains(detail, "原本をアプリ内で閲覧")
        original = self.client.get(f"/staff/meal-menu-sources/{source.pk}/original/")
        self.assertEqual(original.status_code, 200)
        self.assertEqual(b"".join(original.streaming_content), csv_bytes)

    def test_t09_ai_reading_is_unavailable_and_has_no_application_route(self):
        response = self.client.get("/staff/meal-menus/?date=2026-11-08")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "今後対応予定です。現在は未実装のため、AI読取は実行できません。")
        self.assertNotContains(response, "AI読取を開始")
        self.assertNotContains(response, "AI読取を実行")
        with self.assertRaises(Resolver404):
            resolve("/staff/meal-menus/ai/")

        from core.services.meal_menu_ai_interface import (
            MealMenuAIUnavailable,
            MealMenuReadRequest,
            read_meal_menu,
        )

        with self.assertRaises(MealMenuAIUnavailable):
            read_meal_menu(MealMenuReadRequest(
                original_bytes=b"synthetic only",
                filename="synthetic.pdf",
                file_format="pdf",
                target_month="2026-11",
            ))
