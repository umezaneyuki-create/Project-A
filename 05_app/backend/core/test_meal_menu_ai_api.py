"""Offline-only tests for the business Responses API contract and disabled send boundary."""

from __future__ import annotations

import ast
import base64
from dataclasses import replace
from pathlib import Path
import unittest
from tempfile import TemporaryDirectory

from django.core.files.storage import FileSystemStorage
from django.test import TransactionTestCase
from unittest.mock import patch

from core.models import MealMenu, MealMenuSource, OperationHistory
from core.services import meal_menu_ai_api
from core.services.meal_menu_ai_interface import MealMenuReadRequest, MealMenuReadResult


def _request(file_format="pdf", original_bytes=b"synthetic-original"):
    suffix = {"pdf": "pdf", "jpeg": "jpg", "png": "png"}[file_format]
    return MealMenuReadRequest(
        original_bytes=original_bytes,
        filename=f"synthetic-menu.{suffix}",
        file_format=file_format,
        target_month="2026-11",
    )


def _record(**changes):
    value = {
        "target_date": "2026-11-06",
        "meal_type": "昼食",
        "menu_content": "模擬献立",
        "notes": None,
        "needs_review": False,
        "review_reason": "",
    }
    value.update(changes)
    return value


def _envelope(payload=None, *, content_type="output_text", response_status="completed"):
    if content_type == "refusal":
        content = [{"type": "refusal", "refusal": "synthetic refusal"}]
    else:
        content = [{"type": content_type, "text": payload}]
    return {
        "status": response_status,
        "output": [{"type": "message", "status": "completed", "content": content}],
    }


class MealMenuAIBusinessAPIUnitTests(unittest.TestCase):
    def test_pdf_request_uses_input_file_store_false_and_null_capable_schema(self):
        request = _request("pdf", b"synthetic-pdf-bytes")
        before = request.original_bytes
        body = meal_menu_ai_api.build_responses_request(request, model_id="model-not-selected-yet")
        content = body["input"][1]["content"]
        media = content[1]

        self.assertEqual("model-not-selected-yet", body["model"])
        self.assertIs(body["store"], False)
        self.assertEqual("input_file", media["type"])
        self.assertEqual(request.filename, media["filename"])
        self.assertTrue(media["file_data"].startswith("data:application/pdf;base64,"))
        self.assertEqual(before, request.original_bytes)
        schema = body["text"]["format"]["schema"]["properties"]["records"]["items"]
        self.assertEqual(
            ["target_date", "meal_type", "menu_content", "notes", "needs_review", "review_reason"],
            schema["required"],
        )
        self.assertIn(None, schema["properties"]["meal_type"]["enum"])

    def test_image_requests_use_input_image_for_jpeg_and_png(self):
        for image_format, mime in (("jpeg", "image/jpeg"), ("png", "image/png")):
            with self.subTest(image_format=image_format):
                body = meal_menu_ai_api.build_responses_request(_request(image_format), model_id="explicit-test-model")
                media = body["input"][1]["content"][1]
                self.assertEqual("input_image", media["type"])
                self.assertEqual("high", media["detail"])
                self.assertTrue(media["image_url"].startswith(f"data:{mime};base64,"))

    def test_request_builder_rejects_missing_bytes_bad_format_and_missing_model(self):
        for request, model in (
            (_request(original_bytes=b""), "test-model"),
            (MealMenuReadRequest(b"x", "x.bmp", "bmp", "2026-11"), "test-model"),
            (_request(), ""),
        ):
            with self.subTest(request=request, model=model):
                with self.assertRaises(meal_menu_ai_api.MealMenuAIAPIError):
                    meal_menu_ai_api.build_responses_request(request, model_id=model)

    def test_completed_response_keeps_null_and_reason_and_uses_existing_read_contract(self):
        import json

        response = _envelope(json.dumps({"records": [_record(
            meal_type=None,
            menu_content=None,
            needs_review=True,
            review_reason="食事区分を確認してください。\n料理内容を確認してください。",
        )]}, ensure_ascii=False))
        request = _request()
        result = meal_menu_ai_api.read_result_from_mock_response(request, response)

        self.assertIsInstance(result, MealMenuReadResult)
        candidate = result.candidates[0]
        self.assertIsNone(candidate.meal_type)
        self.assertIsNone(candidate.menu_content)
        self.assertTrue(candidate.review.required)
        self.assertEqual("食事区分を確認してください。\n料理内容を確認してください。", candidate.review.reason)
        self.assertEqual(b"synthetic-original", request.original_bytes)

    def test_bad_json_and_invalid_candidate_values_are_rejected_without_raw_text(self):
        malformed = _envelope("this is not JSON")
        with self.assertRaises(meal_menu_ai_api.MealMenuAIAPIError) as raised:
            meal_menu_ai_api.read_result_from_mock_response(_request(), malformed)
        self.assertEqual("invalid_output_json", raised.exception.category)
        self.assertNotIn("this is not JSON", str(raised.exception))

        invalid = _envelope(__import__("json").dumps({"records": [_record(meal_type="brunch")]}))
        with self.assertRaises(meal_menu_ai_api.MealMenuAIAPIError) as raised:
            meal_menu_ai_api.read_result_from_mock_response(_request(), invalid)
        self.assertEqual("invalid_meal_type", raised.exception.category)

        bad_date = _envelope(__import__("json").dumps({"records": [_record(target_date="2026-02-30")]}))
        with self.assertRaises(meal_menu_ai_api.MealMenuAIAPIError) as raised:
            meal_menu_ai_api.read_result_from_mock_response(_request(), bad_date)
        self.assertEqual("invalid_candidate_value", raised.exception.category)

    def test_http_error_timeout_and_unknown_response_fail_closed_with_unknown_spend(self):
        cases = (
            ({"http_status": 400}, "http_error", 400),
            ({"http_status": 429}, "http_error", 429),
            ({"http_status": 500}, "http_error", 500),
            ({"timed_out": True}, "timeout", None),
            ({"response_known": False}, "response_unknown", None),
        )
        for options, category, status in cases:
            with self.subTest(options=options):
                with self.assertRaises(meal_menu_ai_api.MealMenuAIAPIError) as raised:
                    meal_menu_ai_api.parse_responses_output(None, **options)
                self.assertEqual(category, raised.exception.category)
                self.assertEqual(status, raised.exception.http_status)
                self.assertEqual("unknown", raised.exception.spend_state)

    def test_incomplete_refusal_and_missing_output_text_are_rejected(self):
        cases = (
            (_envelope(response_status="incomplete"), "incomplete_output"),
            (_envelope(content_type="refusal"), "refusal"),
            (_envelope(content_type="output_audio"), "missing_output_text"),
        )
        for response, category in cases:
            with self.subTest(category=category):
                with self.assertRaises(meal_menu_ai_api.MealMenuAIAPIError) as raised:
                    meal_menu_ai_api.parse_responses_output(response)
                self.assertEqual(category, raised.exception.category)

    def test_unknown_spend_or_unapproved_send_conditions_are_denied(self):
        default = meal_menu_ai_api.MealMenuAISendPolicy()
        cases = (
            (default, True, "unknown_spend_stop"),
            (replace(default, unknown_spend=False), True, "model_not_approved"),
            (replace(default, unknown_spend=False, model_id="candidate", model_approved=True),
             True, "business_budget_not_approved"),
            (replace(default, unknown_spend=False, model_id="candidate", model_approved=True,
                     business_budget_usd="5.00", business_budget_approved=True),
             True, "usage_unknown"),
            (replace(default, unknown_spend=False, model_id="candidate", model_approved=True,
                     business_budget_usd="5.00", business_budget_approved=True,
                     usage_amount_usd="0.00", usage_known=True),
             True, "price_card_undefined"),
            (replace(default, unknown_spend=False, model_id="candidate", model_approved=True,
                     business_budget_usd="5.00", business_budget_approved=True,
                     usage_amount_usd="0.00", usage_known=True, price_card_defined=True),
             False, "explicit_send_approval_required"),
        )
        for policy, approval, category in cases:
            with self.subTest(category=category):
                with self.assertRaises(meal_menu_ai_api.MealMenuAIAPIError) as raised:
                    meal_menu_ai_api.send_responses_request(policy=policy, explicit_send_approval=approval)
                self.assertEqual(category, raised.exception.category)

    def test_even_fully_populated_policy_cannot_enable_transmission(self):
        policy = meal_menu_ai_api.MealMenuAISendPolicy(
            model_id="explicit-model",
            model_approved=True,
            business_budget_usd="5.00",
            business_budget_approved=True,
            unknown_spend=False,
            usage_amount_usd="0.00",
            usage_known=True,
            price_card_defined=True,
        )
        with self.assertRaises(meal_menu_ai_api.MealMenuAITransmissionDisabled) as raised:
            meal_menu_ai_api.send_responses_request(policy=policy, explicit_send_approval=True)
        self.assertEqual("transmission_disabled_in_offline_phase", raised.exception.category)

    def test_api_module_has_no_network_or_secret_lookup_imports(self):
        path = Path(meal_menu_ai_api.__file__)
        tree = ast.parse(path.read_text(encoding="utf-8"))
        imported_roots = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported_roots.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported_roots.add(node.module.split(".")[0])
        self.assertFalse(imported_roots & {"urllib", "requests", "httpx", "socket", "os", "subprocess"})


class MealMenuAIBusinessAPIHandoffTests(TransactionTestCase):
    def setUp(self):
        from core.models import FunctionPermission, PermissionRole, SystemUser
        from django.test import RequestFactory

        self.tempdir = TemporaryDirectory()
        self.addCleanup(self.tempdir.cleanup)
        self.storage_patch = patch(
            "core.services.meal_menu_sources.private_meal_menu_source_storage",
            FileSystemStorage(location=self.tempdir.name, base_url=None),
        )
        self.storage_patch.start()
        self.addCleanup(self.storage_patch.stop)
        role = PermissionRole.objects.create(
            role_name="献立APIオフライン検証職員",
            target_account_group=PermissionRole.AccountGroup.STAFF,
            status=PermissionRole.Status.ENABLED,
        )
        user = SystemUser.objects.create_user(
            login_identifier="PA-MENUAPI00001",
            full_name="架空のオフライン検証職員",
            account_type=SystemUser.AccountType.STAFF,
            account_status=SystemUser.AccountStatus.ENABLED,
            credential_status=SystemUser.CredentialStatus.REGULAR,
            permission_role=role,
        )
        FunctionPermission.objects.create(
            permission_role=role,
            business_function="MEAL_MENU",
            view_permission=FunctionPermission.PermissionValue.ALLOW,
            create_permission=FunctionPermission.PermissionValue.ALLOW,
            edit_permission=FunctionPermission.PermissionValue.ALLOW,
            delete_permission=FunctionPermission.PermissionValue.ALLOW,
            confirm_permission=FunctionPermission.PermissionValue.NOT_APPLICABLE,
            publish_permission=FunctionPermission.PermissionValue.NOT_APPLICABLE,
            manage_permission=FunctionPermission.PermissionValue.NOT_APPLICABLE,
        )
        self.request = RequestFactory().post("/staff/meal-menu-sources/")
        self.request.user = user

    def test_mock_response_flows_through_interface_b1_b2_without_persistence(self):
        import json

        from core.services.meal_menu_ai_adapter import original_upload_for_review

        source_request = _request("pdf", b"%PDF-business-api-offline-source")
        response = _envelope(json.dumps({"records": [_record(
            meal_type=None,
            menu_content="",
            needs_review=True,
            review_reason="食事区分を確認してください。",
        )]}, ensure_ascii=False))
        before_counts = (MealMenuSource.objects.count(), MealMenu.objects.count(), OperationHistory.objects.count())
        before_files = set(Path(self.tempdir.name).iterdir())

        preparation = meal_menu_ai_api.prepare_review_from_mock_response(
            source_request,
            review_request=self.request,
            response=response,
        )

        self.assertIsNone(preparation.candidates[0].meal_type)
        self.assertEqual("要確認", preparation.checks[0].status)
        self.assertFalse(preparation.review.confirmed)
        upload = original_upload_for_review(preparation)
        self.assertEqual(source_request.original_bytes, upload.read())
        self.assertEqual(before_counts, (MealMenuSource.objects.count(), MealMenu.objects.count(), OperationHistory.objects.count()))
        self.assertEqual(before_files, set(Path(self.tempdir.name).iterdir()))
