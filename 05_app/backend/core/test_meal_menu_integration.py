"""Focused integration checks for Project A meal-menu scope T01-T09."""

from __future__ import annotations

import os
from datetime import date
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from django.core.files.storage import FileSystemStorage
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, TransactionTestCase, override_settings
from django.urls import Resolver404, resolve

from core.models import (
    FunctionPermission,
    MealMenu,
    MealMenuSource,
    OperationHistory,
    PermissionRole,
    SystemUser,
)


class MealMenuCandidateContractUnitTests(unittest.TestCase):
    """Offline checks for the future, non-persistent AI candidate contract."""

    def test_meal_type_can_be_known_or_unread_without_substitution(self):
        from core.services.meal_menu_ai_interface import (
            MealMenuCandidate,
            MealMenuReviewInfo,
        )

        review = MealMenuReviewInfo(required=False)
        known = MealMenuCandidate(
            target_date=None,
            meal_type="昼食",
            menu_content="候補の料理",
            notes=None,
            review=review,
        )
        unread = MealMenuCandidate(
            target_date=None,
            meal_type=None,
            menu_content="候補の料理",
            notes=None,
            review=MealMenuReviewInfo(required=True, reason="食事区分を読み取れません。"),
        )

        self.assertEqual(known.meal_type, "昼食")
        self.assertIsNone(unread.meal_type)

    @staticmethod
    def _candidate(
        *, target_date=date(2026, 11, 4), meal_type="昼食", menu_content="献立候補", review_required=False
    ):
        from core.services.meal_menu_ai_interface import MealMenuCandidate, MealMenuReviewInfo

        return MealMenuCandidate(
            target_date=target_date,
            meal_type=meal_type,
            menu_content=menu_content,
            notes=None,
            review=MealMenuReviewInfo(
                required=review_required,
                reason="AI読取の確認が必要です。" if review_required else None,
            ),
        )

    def test_candidate_validation_classifies_required_fields_and_target_month(self):
        from core.services.meal_menu_ai_interface import validate_meal_menu_candidates

        cases = (
            (self._candidate(), "確認可能"),
            (self._candidate(target_date=None), "要確認"),
            (self._candidate(meal_type=None), "要確認"),
            (self._candidate(menu_content=None), "要確認"),
            (self._candidate(menu_content="  "), "要確認"),
            (self._candidate(review_required=True), "要確認"),
            (self._candidate(target_date=date(2026, 12, 1)), "要確認"),
        )
        for candidate, expected_status in cases:
            with self.subTest(candidate=candidate):
                result = validate_meal_menu_candidates((candidate,), target_month="2026-11")[0]
                self.assertEqual(result.status, expected_status)
        unread = validate_meal_menu_candidates(
            (self._candidate(meal_type=None),), target_month="2026-11"
        )[0]
        self.assertIsNone(unread.candidate.meal_type)

    def test_candidate_validation_marks_existing_and_input_duplicates(self):
        from core.services.meal_menu_ai_interface import validate_meal_menu_candidates

        candidate = self._candidate()
        existing = validate_meal_menu_candidates(
            (candidate,),
            target_month="2026-11",
            existing_keys=((date(2026, 11, 4), "昼食"),),
        )[0]
        self.assertEqual(existing.status, "重複要確認")
        self.assertTrue(any("既存メニュー" in reason for reason in existing.reasons))

        duplicate_results = validate_meal_menu_candidates(
            (candidate, self._candidate()), target_month="2026-11"
        )
        self.assertEqual(tuple(result.status for result in duplicate_results), ("重複要確認", "重複要確認"))
        self.assertTrue(all(any("入力候補内" in reason for reason in result.reasons) for result in duplicate_results))

        different_meals_same_day = validate_meal_menu_candidates(
            (candidate, self._candidate(meal_type="夕食")), target_month="2026-11"
        )
        self.assertEqual(
            tuple(result.status for result in different_meals_same_day),
            ("確認可能", "確認可能"),
        )

    def test_candidate_validation_preserves_all_reasons_and_does_not_mutate_input(self):
        from core.services.meal_menu_ai_interface import validate_meal_menu_candidates

        candidate = self._candidate(target_date=None, meal_type=None, menu_content="")
        before = (candidate.target_date, candidate.meal_type, candidate.menu_content, candidate.notes)
        results = validate_meal_menu_candidates(
            (candidate,),
            target_month="2026-11",
            existing_keys=((date(2026, 11, 4), "昼食"),),
        )
        result = results[0]
        self.assertEqual(result.status, "要確認")
        self.assertEqual(len(result.reasons), 3)
        self.assertEqual(
            (candidate.target_date, candidate.meal_type, candidate.menu_content, candidate.notes),
            before,
        )

        duplicate_with_missing_content = validate_meal_menu_candidates(
            (self._candidate(menu_content=""),),
            target_month="2026-11",
            existing_keys=((date(2026, 11, 4), "昼食"),),
        )[0]
        self.assertEqual(duplicate_with_missing_content.status, "要確認")
        self.assertEqual(len(duplicate_with_missing_content.reasons), 2)

    def test_ai_reader_remains_unimplemented_and_has_no_route(self):
        from core.services.meal_menu_ai_interface import (
            MealMenuAIUnavailable,
            MealMenuReadRequest,
            read_meal_menu,
        )

        request = MealMenuReadRequest(
            original_bytes=b"synthetic only",
            filename="synthetic.pdf",
            file_format="pdf",
            target_month="2026-11",
        )
        with self.assertRaises(MealMenuAIUnavailable):
            read_meal_menu(request)
        with self.assertRaises(Resolver404):
            resolve("/staff/meal-menus/ai/")


class MealMenuAIAdapterUnitTests(unittest.TestCase):
    @staticmethod
    def _request(original_bytes=b"synthetic-original-bytes"):
        from core.services.meal_menu_ai_interface import MealMenuReadRequest

        return MealMenuReadRequest(
            original_bytes=original_bytes,
            filename="synthetic-menu.pdf",
            file_format="pdf",
            target_month="2026-11",
        )

    @staticmethod
    def _row(**changes):
        row = {
            "target_date": "2026-11-04",
            "meal_type": "昼食",
            "menu_content": "焼き魚・ごはん",
            "notes": "",
            "needs_review": False,
            "review_reason": "",
        }
        row.update(changes)
        return row

    def test_adapts_multiple_dates_and_meal_types_without_mutation(self):
        import json
        from core.services.meal_menu_ai_adapter import adapt_ai_response

        payload = {"records": [
            self._row(target_date="2026-11-04", meal_type="朝食", menu_content="朝食候補"),
            self._row(target_date="2026-11-05", meal_type="夕食", menu_content="夕食候補", notes=None),
        ]}
        before = json.dumps(payload, ensure_ascii=False, sort_keys=True)
        original = self._request()
        candidates = adapt_ai_response(payload, source_request=original)

        self.assertEqual(((date(2026, 11, 4), "朝食"), (date(2026, 11, 5), "夕食")),
                         tuple((item.target_date, item.meal_type) for item in candidates))
        self.assertEqual("朝食候補", candidates[0].menu_content)
        self.assertIsNone(candidates[1].notes)
        self.assertEqual(before, json.dumps(payload, ensure_ascii=False, sort_keys=True))
        self.assertEqual(b"synthetic-original-bytes", original.original_bytes)

    def test_unread_meal_type_and_blank_content_remain_for_b1_to_flag(self):
        from core.services.meal_menu_ai_adapter import validate_ai_response

        candidates, checks = validate_ai_response(
            {"records": [self._row(meal_type=None, menu_content="", needs_review=True,
                                    review_reason="食事区分が判読できません。") ]},
            source_request=self._request(),
        )
        self.assertIsNone(candidates[0].meal_type)
        self.assertEqual("要確認", checks[0].status)
        self.assertTrue(any("食事区分" in reason for reason in checks[0].reasons))
        self.assertTrue(any("料理名・内容" in reason for reason in checks[0].reasons))
        self.assertTrue(any("判読できません" in reason for reason in checks[0].reasons))

    def test_b1_existing_duplicate_check_is_reused(self):
        from core.services.meal_menu_ai_adapter import validate_ai_response

        _candidates, checks = validate_ai_response(
            {"records": [self._row()]},
            source_request=self._request(),
            existing_keys=((date(2026, 11, 4), "昼食"),),
        )
        self.assertEqual("重複要確認", checks[0].status)
        self.assertTrue(any("既存メニュー" in reason for reason in checks[0].reasons))

    def test_review_reasons_are_retained_as_existing_review_info(self):
        from core.services.meal_menu_ai_adapter import adapt_ai_response

        candidate = adapt_ai_response(
            {"records": [self._row(needs_review=True, review_reason=["料理名が不鮮明です。", "備考欄を確認してください。"])]},
            source_request=self._request(),
        )[0]
        self.assertTrue(candidate.review.required)
        self.assertEqual("料理名が不鮮明です。\n備考欄を確認してください。", candidate.review.reason)

    def test_invalid_response_fails_before_b2_handoff(self):
        from core.services.meal_menu_ai_adapter import MealMenuAIAdapterError, prepare_ai_candidate_review

        with patch("core.services.meal_menu_ai_review.prepare_candidate_review") as prepare_b2:
            with self.assertRaises(MealMenuAIAdapterError):
                prepare_ai_candidate_review(
                    object(), {"records": [self._row(meal_type="朝ごはん") ]}, source_request=self._request()
                )
        prepare_b2.assert_not_called()

    def test_original_upload_recreation_is_in_memory_and_byte_exact(self):
        from core.services.meal_menu_ai_adapter import MealMenuAIReviewPreparation, original_upload_for_review

        original_bytes = b"%PDF-synthetic-original\x00bytes"
        preparation = MealMenuAIReviewPreparation(
            source_request=self._request(original_bytes), candidates=(), checks=(), review=None
        )
        upload = original_upload_for_review(preparation)
        self.assertEqual("synthetic-menu.pdf", upload.name)
        self.assertEqual("application/pdf", upload.content_type)
        self.assertEqual(original_bytes, upload.read())


class MealMenuAIReaderUnitTests(unittest.TestCase):
    @staticmethod
    def _request(original_bytes=b"offline-reader-original"):
        from core.services.meal_menu_ai_interface import MealMenuReadRequest

        return MealMenuReadRequest(
            original_bytes=original_bytes,
            filename="offline-menu.pdf",
            file_format="pdf",
            target_month="2026-11",
        )

    @staticmethod
    def _row(**changes):
        row = {
            "target_date": "2026-11-06",
            "meal_type": "昼食",
            "menu_content": "模擬献立",
            "notes": None,
            "needs_review": False,
            "review_reason": "",
        }
        row.update(changes)
        return row

    def test_injected_mock_response_returns_existing_read_result(self):
        from core.services.meal_menu_ai_interface import MealMenuReadResult, read_meal_menu

        request = self._request()
        seen = []
        result = read_meal_menu(
            request,
            response_provider=lambda received: seen.append(received) or {"records": [
                self._row(), self._row(target_date="2026-11-07", meal_type="夕食", menu_content="夕食候補")
            ]},
        )

        self.assertIsInstance(result, MealMenuReadResult)
        self.assertEqual((request,), tuple(seen))
        self.assertEqual(("昼食", "夕食"), tuple(candidate.meal_type for candidate in result.candidates))
        self.assertEqual(("模擬献立", "夕食候補"), tuple(candidate.menu_content for candidate in result.candidates))
        self.assertEqual(b"offline-reader-original", request.original_bytes)

    def test_unread_values_and_ai_review_reason_are_preserved(self):
        from core.services.meal_menu_ai_interface import read_meal_menu, validate_meal_menu_candidates

        request = self._request()
        result = read_meal_menu(
            request,
            response_provider=lambda _request: {"records": [self._row(
                meal_type=None,
                menu_content="",
                needs_review=True,
                review_reason=["食事区分を判読できません。", "料理内容を確認してください。"],
            )]},
        )
        candidate = result.candidates[0]
        self.assertIsNone(candidate.meal_type)
        self.assertEqual("", candidate.menu_content)
        self.assertTrue(candidate.review.required)
        self.assertEqual("食事区分を判読できません。\n料理内容を確認してください。", candidate.review.reason)
        check = validate_meal_menu_candidates(result.candidates, target_month="2026-11")[0]
        self.assertEqual("要確認", check.status)
        self.assertTrue(any("食事区分" in reason for reason in check.reasons))

    def test_reader_without_injected_provider_stays_unavailable(self):
        from core.services.meal_menu_ai_interface import MealMenuAIUnavailable, read_meal_menu

        with self.assertRaises(MealMenuAIUnavailable):
            read_meal_menu(self._request())

    def test_mock_timeout_stops_without_retry(self):
        from core.services.meal_menu_ai_reader import MealMenuAIReadFailure
        from core.services.meal_menu_ai_interface import read_meal_menu

        calls = []

        def timeout(_request):
            calls.append("called")
            raise TimeoutError()

        with self.assertRaisesRegex(MealMenuAIReadFailure, "timeout") as raised:
            read_meal_menu(self._request(), response_provider=timeout)
        self.assertEqual("timeout", raised.exception.category)
        self.assertEqual(["called"], calls)

    def test_mock_http_400_and_500_stop_without_retry(self):
        from core.services.meal_menu_ai_reader import MealMenuAIHTTPFailure
        from core.services.meal_menu_ai_interface import read_meal_menu

        for status in (400, 500):
            calls = []

            def fail(_request, code=status):
                calls.append(code)
                raise MealMenuAIHTTPFailure(code)

            with self.assertRaises(MealMenuAIHTTPFailure) as raised:
                read_meal_menu(self._request(), response_provider=fail)
            self.assertEqual(status, raised.exception.status_code)
            self.assertEqual([status], calls)

    def test_invalid_json_and_invalid_candidate_shape_stop_before_result(self):
        from core.services.meal_menu_ai_reader import MealMenuAIReadFailure
        from core.services.meal_menu_ai_interface import read_meal_menu

        for payload in ("not-json", {"records": [{**self._row(), "unexpected": "value"}]}):
            with self.assertRaises(MealMenuAIReadFailure) as raised:
                read_meal_menu(self._request(), response_provider=lambda _request, value=payload: value)
            self.assertEqual("invalid_response", raised.exception.category)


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
        self.assertContains(response, "AI読取（準備中）")
        self.assertContains(response, "現在、通常のAI読取は実行できません。")
        self.assertNotContains(response, "AI読取を開始")
        self.assertNotContains(response, "AI読取を実行")
        self.assertNotContains(response, "開発用：既存原本から模擬候補を確認")
        self.assertEqual(self.client.get("/staff/meal-menu-sources/1/ai-mock/").status_code, 404)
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

    def _mock_review_post(self, source_id, review_id, token, *, action, target_date="2026-11-06",
                          meal_type="昼食", menu_content="原本照合済み料理", notes="", acknowledge=False,
                          duplicate_action=""):
        data = {
            "review_token": token,
            "action": action,
            "target_date_0": target_date,
            "meal_type_0": meal_type,
            "menu_content_0": menu_content,
            "notes_0": notes,
            "disposition_0": "include",
            "duplicate_action_0": duplicate_action,
        }
        if acknowledge:
            data["acknowledge_review_0"] = "yes"
        return self.client.post(
            f"/staff/meal-menu-sources/{source_id}/ai-mock/{review_id}/", data
        )

    def test_t10_mock_candidate_screen_reuses_source_and_saves_only_on_final_confirm(self):
        from core.models import MealMenuSource

        source = self._register_source(self._pdf(), MealMenuSource.RegistrationMethod.PDF).source
        with self.storage.open(source.original_file_reference, "rb") as original:
            original_before = original.read()
        before = (
            MealMenuSource.objects.count(), MealMenu.objects.count(),
            OperationHistory.objects.count(),
        )
        with patch.dict(os.environ, {"PROJECT_A_ENABLE_MEAL_MENU_AI_MOCK_UI": "1"}), override_settings(DEBUG=True):
            dashboard = self.client.get("/staff/meal-menus/?date=2026-11-06")
            self.assertContains(dashboard, "開発用：既存原本から模擬候補を確認")
            from core.views import _meal_menu_ai_mock_ui_enabled
            self.assertTrue(_meal_menu_ai_mock_ui_enabled())
            start = self.client.get(f"/staff/meal-menu-sources/{source.pk}/ai-mock/")
            self.assertEqual(start.status_code, 302, start.content[:500])
            page = self.client.get(start.url)
            self.assertEqual(page.status_code, 200)
            self.assertContains(page, "固定の模擬応答です")
            self.assertContains(page, "実AIは原本を解析していません")
            self.assertContains(page, "食事区分を読み取れない")
            state = page.context["state"]
            review_id, token = state["review_id"], state["token"]

            blocked = self._mock_review_post(source.pk, review_id, token, action="confirm")
            self.assertEqual(blocked.status_code, 200)
            self.assertContains(blocked, "要確認候補を修正するか")
            self.assertEqual(before, (
                MealMenuSource.objects.count(), MealMenu.objects.count(),
                OperationHistory.objects.count(),
            ))

            revised = self._mock_review_post(
                source.pk, review_id, token, action="revise", acknowledge=True,
            )
            self.assertEqual(revised.status_code, 200)
            self.assertContains(revised, "確認可能")
            self.assertEqual(before, (
                MealMenuSource.objects.count(), MealMenu.objects.count(),
                OperationHistory.objects.count(),
            ))

            confirmed = self._mock_review_post(
                source.pk, review_id, token, action="confirm", acknowledge=True,
            )
            self.assertEqual(confirmed.status_code, 200)
            self.assertContains(confirmed, "ここではまだ保存されていません")
            self.assertEqual(before, (
                MealMenuSource.objects.count(), MealMenu.objects.count(),
                OperationHistory.objects.count(),
            ))

            commit = self.client.post(
                f"/staff/meal-menu-sources/{source.pk}/ai-mock/{review_id}/finalize/",
                {"review_token": token},
            )
        self.assertEqual(commit.status_code, 302)
        menu = MealMenu.objects.get()
        self.assertEqual(menu.source_document_id, source.pk)
        self.assertEqual(menu.menu_content, "原本照合済み料理")
        self.assertEqual(MealMenuSource.objects.count(), 1)
        self.assertEqual(OperationHistory.objects.filter(target_entity="No.7").count(), 1)
        self.assertEqual(OperationHistory.objects.filter(target_entity="No.8").count(), 1)
        with self.storage.open(source.original_file_reference, "rb") as original:
            self.assertEqual(original_before, original.read())

    def test_t12_mock_duplicate_keep_and_referenced_overwrite_protection(self):
        from core.models import MealMenuSource
        from core.services import meal_menu_ai_review

        source = self._register_source(self._pdf(), MealMenuSource.RegistrationMethod.PDF).source
        existing = MealMenu.objects.create(
            source_document=source, target_date="2026-11-06", meal_type="昼食",
            menu_content="既存メニュー", notes="保持する備考",
        )
        with patch.dict(os.environ, {"PROJECT_A_ENABLE_MEAL_MENU_AI_MOCK_UI": "1"}), override_settings(DEBUG=True):
            start = self.client.get(f"/staff/meal-menu-sources/{source.pk}/ai-mock/")
            page = self.client.get(start.url)
            state = page.context["state"]
            revised = self._mock_review_post(
                source.pk, state["review_id"], state["token"], action="revise",
                meal_type="昼食", acknowledge=True,
            )
            self.assertContains(revised, "同じ対象日・食事区分の既存メニューがあります")
            kept = self._mock_review_post(
                source.pk, state["review_id"], state["token"], action="confirm",
                meal_type="昼食", acknowledge=True, duplicate_action="keep",
            )
            self.assertContains(kept, "ここではまだ保存されていません")
            keep_commit = self.client.post(
                f"/staff/meal-menu-sources/{source.pk}/ai-mock/{state['review_id']}/finalize/",
                {"review_token": state["token"]},
            )
            self.assertEqual(keep_commit.status_code, 302)
            existing.refresh_from_db()
            self.assertEqual((existing.menu_content, existing.notes), ("既存メニュー", "保持する備考"))
            self.assertEqual(MealMenuSource.objects.count(), 1)

            start = self.client.get(f"/staff/meal-menu-sources/{source.pk}/ai-mock/")
            page = self.client.get(start.url)
            overwrite_state = page.context["state"]
            self._mock_review_post(
                source.pk, overwrite_state["review_id"], overwrite_state["token"], action="revise",
                meal_type="昼食", acknowledge=True,
            )
            confirm = self._mock_review_post(
                source.pk, overwrite_state["review_id"], overwrite_state["token"], action="confirm",
                meal_type="昼食", acknowledge=True, duplicate_action="overwrite",
            )
            self.assertContains(confirm, "ここではまだ保存されていません")
            with patch.object(
                meal_menu_ai_review.meal_menu_csv_import,
                "_has_registered_references",
                return_value=True,
            ):
                blocked = self.client.post(
                    f"/staff/meal-menu-sources/{source.pk}/ai-mock/{overwrite_state['review_id']}/finalize/",
                    {"review_token": overwrite_state["token"]},
                )
            self.assertEqual(blocked.status_code, 200)
            self.assertContains(blocked, "変更は取り消されました")
        existing.refresh_from_db()
        self.assertEqual((existing.menu_content, existing.notes), ("既存メニュー", "保持する備考"))
        self.assertEqual(MealMenuSource.objects.count(), 1)

    def test_t11_mock_candidate_access_is_hidden_and_permission_checked(self):
        from core.models import MealMenuSource

        source = self._register_source(self._pdf(), MealMenuSource.RegistrationMethod.PDF).source
        with patch.dict(os.environ, {"PROJECT_A_ENABLE_MEAL_MENU_AI_MOCK_UI": "1"}), override_settings(DEBUG=True):
            self.permission.view_permission = FunctionPermission.PermissionValue.DENY
            self.permission.save(update_fields=("view_permission",))
            self.assertEqual(
                self.client.get(f"/staff/meal-menu-sources/{source.pk}/ai-mock/").status_code,
                403,
            )
            self.permission.view_permission = FunctionPermission.PermissionValue.ALLOW
            self.permission.save(update_fields=("view_permission",))
            start = self.client.get(f"/staff/meal-menu-sources/{source.pk}/ai-mock/")
            page = self.client.get(start.url)
            state = page.context["state"]
            self.permission.create_permission = FunctionPermission.PermissionValue.DENY
            self.permission.save(update_fields=("create_permission",))
            denied = self.client.post(
                f"/staff/meal-menu-sources/{source.pk}/ai-mock/{state['review_id']}/finalize/",
                {"review_token": state["token"]},
            )
            self.assertEqual(denied.status_code, 403)
        self.assertEqual(MealMenu.objects.count(), 0)
        self.assertEqual(MealMenuSource.objects.count(), 1)

    def _ai_candidate(self, *, target_date=date(2026, 11, 4), meal_type="昼食",
                      menu_content="AI候補の料理", notes=None, review_required=False):
        from core.services.meal_menu_ai_interface import MealMenuCandidate, MealMenuReviewInfo

        return MealMenuCandidate(
            target_date=target_date,
            meal_type=meal_type,
            menu_content=menu_content,
            notes=notes,
            review=MealMenuReviewInfo(
                required=review_required,
                reason="読み取り内容を確認してください。" if review_required else None,
            ),
        )

    def test_b3a_adapts_and_hands_candidates_to_b1_and_b2_without_persistence(self):
        from core.services.meal_menu_ai_adapter import (
            original_upload_for_review,
            prepare_ai_candidate_review,
        )
        from core.services.meal_menu_ai_interface import MealMenuReadRequest

        original_bytes = b"%PDF-B3A-synthetic-original"
        source_request = MealMenuReadRequest(
            original_bytes=original_bytes,
            filename="b3a-synthetic.pdf",
            file_format="pdf",
            target_month="2026-11",
        )
        response = {"records": [
            {
                "target_date": "2026-11-04",
                "meal_type": "朝食",
                "menu_content": "模擬朝食",
                "notes": "原本の備考",
                "needs_review": True,
                "review_reason": "朝食区分を原本と照合してください。",
            },
            {
                "target_date": "2026-11-05",
                "meal_type": "夕食",
                "menu_content": "模擬夕食",
                "notes": None,
                "needs_review": False,
                "review_reason": "",
            },
        ]}
        before_counts = (MealMenuSource.objects.count(), MealMenu.objects.count(), OperationHistory.objects.count())
        before_files = set(os.listdir(self.tempdir.name))

        preparation = prepare_ai_candidate_review(
            self.request, response, source_request=source_request
        )

        after_counts = (MealMenuSource.objects.count(), MealMenu.objects.count(), OperationHistory.objects.count())
        after_files = set(os.listdir(self.tempdir.name))
        self.assertEqual(before_counts, after_counts)
        self.assertEqual(before_files, after_files)
        self.assertEqual(original_bytes, preparation.source_request.original_bytes)
        self.assertEqual(("朝食", "夕食"), tuple(item.meal_type for item in preparation.candidates))
        self.assertEqual(("要確認", "確認可能"), tuple(check.status for check in preparation.checks))
        self.assertTrue(preparation.review.rows[0].check.candidate.review.required)
        self.assertIn("朝食区分を原本と照合", " ".join(preparation.review.rows[0].check.reasons))
        self.assertFalse(preparation.review.confirmed)
        self.assertEqual(preparation.checks, tuple(row.check for row in preparation.review.rows))

        upload = original_upload_for_review(preparation)
        self.assertEqual(original_bytes, upload.read())
        self.assertEqual(before_counts, (MealMenuSource.objects.count(), MealMenu.objects.count(), OperationHistory.objects.count()))
        self.assertEqual(before_files, set(os.listdir(self.tempdir.name)))

    def test_b3b1_reader_hands_mock_result_to_b1_and_b2_without_persistence(self):
        from core.services.meal_menu_ai_adapter import original_upload_for_review
        from core.services.meal_menu_ai_interface import MealMenuReadRequest
        from core.services.meal_menu_ai_reader import prepare_mock_candidate_review

        original_bytes = b"%PDF-B3B1-offline-source\x00original"
        source_request = MealMenuReadRequest(
            original_bytes=original_bytes,
            filename="b3b1-offline.pdf",
            file_format="pdf",
            target_month="2026-11",
        )
        mock_response = {"records": [{
            "target_date": "2026-11-06",
            "meal_type": None,
            "menu_content": "",
            "notes": "確認用備考",
            "needs_review": True,
            "review_reason": ["食事区分を判読できません。", "料理内容を確認してください。"],
        }]}
        calls = []

        def provider(request):
            calls.append(request)
            return mock_response

        before_counts = (MealMenuSource.objects.count(), MealMenu.objects.count(), OperationHistory.objects.count())
        before_files = set(os.listdir(self.tempdir.name))
        preparation = prepare_mock_candidate_review(
            source_request,
            review_request=self.request,
            response_provider=provider,
        )

        self.assertEqual([source_request], calls)
        self.assertEqual(1, len(preparation.candidates))
        self.assertIsNone(preparation.candidates[0].meal_type)
        self.assertEqual("要確認", preparation.checks[0].status)
        self.assertIn("食事区分を判読できません", " ".join(preparation.checks[0].reasons))
        self.assertIn("料理内容を確認してください", " ".join(preparation.checks[0].reasons))
        self.assertFalse(preparation.review.confirmed)
        self.assertEqual(original_bytes, preparation.source_request.original_bytes)

        upload = original_upload_for_review(preparation)
        self.assertEqual(original_bytes, upload.read())
        self.assertEqual(before_counts, (MealMenuSource.objects.count(), MealMenu.objects.count(), OperationHistory.objects.count()))
        self.assertEqual(before_files, set(os.listdir(self.tempdir.name)))

    def test_b2_confirm_is_read_only_and_finalizes_mixed_meals_with_one_source(self):
        from django.template.loader import render_to_string
        from core.models import MealMenuSource
        from core.services.meal_menu_ai_review import (
            confirm_candidate_review,
            finalize_candidate_review,
            prepare_candidate_review,
        )

        candidates = (
            self._ai_candidate(meal_type="朝食", menu_content="朝食候補"),
            self._ai_candidate(meal_type="昼食", menu_content="昼食候補"),
        )
        review = prepare_candidate_review(self.request, candidates, target_month="2026-11")
        before = (MealMenuSource.objects.count(), MealMenu.objects.count(), OperationHistory.objects.count())
        confirmed = confirm_candidate_review(review)
        self.assertEqual(
            (MealMenuSource.objects.count(), MealMenu.objects.count(), OperationHistory.objects.count()),
            before,
        )
        display = render_to_string("core/meal_menu_ai_candidate_review_test.html", {"review": confirmed})
        self.assertIn("朝食候補", display)
        self.assertIn("昼食候補", display)
        self.assertIn("確認可能", display)

        result = finalize_candidate_review(
            self.request,
            confirmed,
            uploaded=self._pdf(),
            document_name="模擬AI候補原本.pdf",
        )
        self.assertEqual((result.created, result.updated, result.kept), (2, 0, 0))
        self.assertFalse(result.no_change)
        self.assertEqual(MealMenuSource.objects.count(), 1)
        menus = list(MealMenu.objects.all())
        self.assertEqual({menu.meal_type for menu in menus}, {"朝食", "昼食"})
        self.assertTrue(all(menu.source_document_id == result.source_id for menu in menus))
        self.assertEqual(OperationHistory.objects.filter(target_entity="No.7").count(), 1)
        self.assertEqual(OperationHistory.objects.filter(target_entity="No.8").count(), 2)

    def test_b2_requires_correction_and_never_registers_missing_meal_type(self):
        from dataclasses import replace
        from core.models import MealMenuSource
        from core.services.meal_menu_ai_review import (
            MealMenuAIReviewError,
            confirm_candidate_review,
            finalize_candidate_review,
            prepare_candidate_review,
            revise_candidate,
        )

        review = prepare_candidate_review(
            self.request,
            (self._ai_candidate(meal_type=None, menu_content="", review_required=True),),
            target_month="2026-11",
        )
        with self.assertRaises(MealMenuAIReviewError):
            confirm_candidate_review(review)
        forged_row = replace(
            review.rows[0],
            check=replace(review.rows[0].check, status="確認可能", reasons=()),
        )
        forged_confirmed = replace(review, rows=(forged_row,), confirmed=True)
        with self.assertRaisesRegex(MealMenuAIReviewError, "正式登録に必要な食事区分"):
            finalize_candidate_review(
                self.request, forged_confirmed, uploaded=self._pdf(), document_name="欠損候補.pdf"
            )
        self.assertEqual(MealMenu.objects.count(), 0)
        self.assertEqual(MealMenuSource.objects.count(), 0)

        corrected = revise_candidate(
            review,
            0,
            target_date=date(2026, 11, 4),
            meal_type="昼食",
            menu_content="職員が修正した料理",
            notes="",
            acknowledge_review=True,
        )
        confirmed = confirm_candidate_review(corrected)
        result = finalize_candidate_review(
            self.request, confirmed, uploaded=self._pdf(), document_name="修正候補.pdf"
        )
        self.assertEqual(result.created, 1)
        self.assertEqual(MealMenu.objects.get().meal_type, "昼食")

    def test_b2_duplicate_keep_is_noop_and_overwrite_is_explicit(self):
        from core.services.meal_menu_ai_review import (
            MealMenuAIReviewError,
            confirm_candidate_review,
            finalize_candidate_review,
            prepare_candidate_review,
            set_candidate_choice,
        )

        existing = MealMenu.objects.create(
            target_date="2026-11-04", meal_type="昼食", menu_content="既存内容", notes="既存備考"
        )
        keep_review = prepare_candidate_review(
            self.request, (self._ai_candidate(menu_content="保持選択候補"),), target_month="2026-11"
        )
        with self.assertRaises(MealMenuAIReviewError):
            confirm_candidate_review(keep_review)
        keep_review = set_candidate_choice(keep_review, 0, duplicate_action="keep")
        keep_review = confirm_candidate_review(keep_review)
        kept = finalize_candidate_review(
            self.request, keep_review, uploaded=None, document_name="使用されない原本.pdf"
        )
        existing.refresh_from_db()
        self.assertTrue(kept.no_change)
        self.assertEqual((existing.menu_content, existing.notes), ("既存内容", "既存備考"))
        self.assertEqual(MealMenuSource.objects.count(), 0)

        overwrite_review = prepare_candidate_review(
            self.request, (self._ai_candidate(menu_content="明示上書き候補"),), target_month="2026-11"
        )
        overwrite_review = set_candidate_choice(overwrite_review, 0, duplicate_action="overwrite")
        overwrite_review = confirm_candidate_review(overwrite_review)
        self.permission.edit_permission = FunctionPermission.PermissionValue.DENY
        self.permission.save(update_fields=("edit_permission",))
        with self.assertRaisesRegex(MealMenuAIReviewError, "編集権限"):
            finalize_candidate_review(
                self.request,
                overwrite_review,
                uploaded=self._pdf(),
                document_name="権限拒否原本.pdf",
            )
        self.permission.edit_permission = FunctionPermission.PermissionValue.ALLOW
        self.permission.save(update_fields=("edit_permission",))
        result = finalize_candidate_review(
            self.request,
            overwrite_review,
            uploaded=self._pdf(),
            document_name="上書き原本.pdf",
        )
        existing.refresh_from_db()
        self.assertEqual(result.updated, 1)
        self.assertEqual(existing.menu_content, "明示上書き候補")
        self.assertIsNotNone(existing.source_document_id)

    def test_b2_referenced_or_unverifiable_overwrite_is_rejected(self):
        from core.services import meal_menu_ai_review
        from core.services.meal_menus import MealMenuOperationError
        from core.services.meal_menu_ai_review import (
            MealMenuAIReviewError,
            confirm_candidate_review,
            finalize_candidate_review,
            prepare_candidate_review,
            set_candidate_choice,
        )

        existing = MealMenu.objects.create(
            target_date="2026-11-04", meal_type="昼食", menu_content="参照保護対象", notes=""
        )
        review = prepare_candidate_review(
            self.request, (self._ai_candidate(menu_content="禁止上書き"),), target_month="2026-11"
        )
        review = confirm_candidate_review(set_candidate_choice(review, 0, duplicate_action="overwrite"))
        for error in (True, MealMenuOperationError("参照確認不能")):
            with self.subTest(error=type(error).__name__):
                with patch.object(
                    meal_menu_ai_review.meal_menu_csv_import,
                    "_has_registered_references",
                    side_effect=error if isinstance(error, Exception) else None,
                    return_value=error if isinstance(error, bool) else False,
                ):
                    with self.assertRaises(MealMenuAIReviewError):
                        finalize_candidate_review(
                            self.request,
                            review,
                            uploaded=self._pdf(),
                            document_name="参照候補.pdf",
                        )
                existing.refresh_from_db()
                self.assertEqual(existing.menu_content, "参照保護対象")
                self.assertEqual(MealMenuSource.objects.count(), 0)

    def test_b2_menu_audit_failure_rolls_back_source_menu_history_and_file(self):
        from core.models import MealMenuSource
        from core.services import meal_menu_ai_review
        from core.services.meal_menu_ai_review import (
            MealMenuAIReviewError,
            confirm_candidate_review,
            finalize_candidate_review,
            prepare_candidate_review,
        )

        review = confirm_candidate_review(prepare_candidate_review(
            self.request, (self._ai_candidate(),), target_month="2026-11"
        ))
        with patch.object(
            meal_menu_ai_review.meal_menu_csv_import,
            "_write_menu_history",
            side_effect=RuntimeError("simulated audit failure"),
        ):
            with self.assertRaises(RuntimeError):
                finalize_candidate_review(
                    self.request,
                    review,
                    uploaded=self._pdf(),
                    document_name="監査失敗原本.pdf",
                )
        self.assertEqual(MealMenuSource.objects.count(), 0)
        self.assertEqual(MealMenu.objects.count(), 0)
        self.assertEqual(OperationHistory.objects.count(), 0)
        self.assertEqual(sum(len(files) for _, _, files in os.walk(self.tempdir.name)), 0)
