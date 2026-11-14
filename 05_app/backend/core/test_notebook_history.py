from datetime import date, timedelta

from django.core.exceptions import PermissionDenied
from django.test import RequestFactory, TestCase
from django.utils import timezone

from core.models import (
    FacilityUser, FunctionPermission, HealthRecord, Notebook, NotebookPhotoRelation,
    PermissionRole, Photo, PhotoFacilityUserRelation, SystemUser,
)


class NotebookHistoryTests(TestCase):
    def setUp(self):
        self.role = PermissionRole.objects.create(
            role_name="過去連絡帳テスト職員",
            target_account_group=PermissionRole.AccountGroup.STAFF,
            status=PermissionRole.Status.ENABLED,
        )
        self.staff = SystemUser.objects.create_user(
            login_identifier="PA-HISTORY00001",
            full_name="履歴テスト職員",
            account_type=SystemUser.AccountType.STAFF,
            account_status=SystemUser.AccountStatus.ENABLED,
            credential_status=SystemUser.CredentialStatus.REGULAR,
            permission_role=self.role,
        )
        for code in ("NOTEBOOK_MANAGE", "PHOTO_MANAGE", "HEALTH_RECORD"):
            FunctionPermission.objects.create(
                permission_role=self.role, business_function=code,
                view_permission="ALLOW", create_permission="ALLOW",
                edit_permission="ALLOW", delete_permission="ALLOW",
                confirm_permission="ALLOW", publish_permission="ALLOW",
                manage_permission="NOT_APPLICABLE",
            )
        self.user = FacilityUser.objects.create(
            full_name="履歴対象者", name_kana="リレキタイショウシャ",
            care_level=FacilityUser.CareLevel.CARE_1, start_date=date(2020, 1, 1),
        )
        self.today = timezone.localdate()
        self.factory = RequestFactory()

    def _request(self, path, query="", method="get"):
        request = getattr(self.factory, method)(path + query)
        request.user = self.staff
        return request

    def _notebook(self, day, body="履歴本文"):
        return Notebook.objects.create(facility_user=self.user, target_date=day, body=body)

    def test_h01_h02_latest_ten_descending_and_bounded_additional_page(self):
        from core.views import notebook_detail

        days = [self.today - timedelta(days=n) for n in range(12)]
        for day in days:
            self._notebook(day)
        response = notebook_detail(
            self._request(f"/staff/notebooks/{self.user.pk}/", "?history=1"), self.user.pk,
        )
        body = response.content.decode()
        self.assertEqual(body.count(f'href="/staff/notebooks/{self.user.pk}/?history=1&amp;date='), 10)
        self.assertIn("さらに10件表示", body)
        self.assertLess(body.index(days[0].isoformat()), body.index(days[1].isoformat()))
        response = notebook_detail(
            self._request(f"/staff/notebooks/{self.user.pk}/", "?history=1&page=1"), self.user.pk,
        )
        self.assertNotIn("さらに10件表示", response.content.decode())

    def test_h03_date_range_and_reversed_or_invalid_dates(self):
        from core.views import notebook_detail

        older, newer = self.today - timedelta(days=8), self.today - timedelta(days=2)
        self._notebook(older)
        self._notebook(newer)
        response = notebook_detail(self._request(
            f"/staff/notebooks/{self.user.pk}/",
            f"?history=1&start_date={newer.isoformat()}&end_date={newer.isoformat()}",
        ), self.user.pk)
        body = response.content.decode()
        self.assertIn(newer.isoformat(), body)
        self.assertNotIn(older.isoformat(), body)
        response = notebook_detail(self._request(
            f"/staff/notebooks/{self.user.pk}/",
            f"?history=1&start_date={newer.isoformat()}&end_date={older.isoformat()}",
        ), self.user.pk)
        self.assertIn("開始日は終了日以前", response.content.decode())
        with self.assertRaises(PermissionDenied):
            notebook_detail(self._request(
                f"/staff/notebooks/{self.user.pk}/", "?history=1&start_date=bad",
            ), self.user.pk)

    def test_h04_a2_search_includes_non_attendee_and_user_selection(self):
        from core.views import notebook_list

        response = notebook_list(self._request("/staff/notebooks/", "?history_search=1"))
        body = response.content.decode()
        self.assertIn("履歴対象者", body)
        response = notebook_list(self._request(
            "/staff/notebooks/", f"?history_search=1&facility_user_id={self.user.pk}",
        ))
        self.assertIn("履歴対象者さん", response.content.decode())

    def test_h05_history_detail_is_read_only_and_post_is_rejected(self):
        from core.views import notebook_detail

        day = self.today - timedelta(days=1)
        notebook = self._notebook(day, "参照専用本文")
        before = (Notebook.objects.count(), notebook.updated_at)
        response = notebook_detail(self._request(
            f"/staff/notebooks/{self.user.pk}/", f"?history=1&date={day.isoformat()}",
        ), self.user.pk)
        body = response.content.decode()
        self.assertIn("参照専用本文", body)
        self.assertNotIn("<form", body)
        self.assertNotIn("訂正を確定", body)
        with self.assertRaises(PermissionDenied):
            notebook_detail(self._request(
                f"/staff/notebooks/{self.user.pk}/?history=1", f"&date={day.isoformat()}", "post",
            ), self.user.pk)
        notebook.refresh_from_db()
        self.assertEqual((Notebook.objects.count(), notebook.updated_at), before)

    def test_h07_internal_display_respects_each_record_category_permission(self):
        from core.views import notebook_detail

        day = self.today - timedelta(days=2)
        self._notebook(day)
        HealthRecord.objects.create(
            facility_user=self.user, target_date=day,
            special_note="権限のない内部健康情報",
        )
        FunctionPermission.objects.filter(
            permission_role=self.role, business_function="HEALTH_RECORD",
        ).update(view_permission="DENY")
        response = notebook_detail(self._request(
            f"/staff/notebooks/{self.user.pk}/", f"?history=1&date={day.isoformat()}",
        ), self.user.pk)
        self.assertNotIn("権限のない内部健康情報", response.content.decode())

    def test_h06_current_a2_screen_opens_read_only_history_in_separate_tab(self):
        from core.views import notebook_detail

        response = notebook_detail(self._request(
            f"/staff/notebooks/{self.user.pk}/", f"?date={self.today.isoformat()}",
        ), self.user.pk)
        body = response.content.decode()
        self.assertIn('id="open-notebook-history"', body)
        self.assertIn('window.open(historyLink.href,"_blank")', body)
        self.assertIn("window.alert(", body)
        self.assertIn("name=\"body\"", body)

    def test_h11_viewing_history_does_not_write_and_public_mode_of_unpublished_is_empty(self):
        from core.views import notebook_detail

        day = self.today - timedelta(days=3)
        notebook = self._notebook(day, "非公開本文サンプル")
        count_before = Notebook.objects.count()
        response = notebook_detail(self._request(
            f"/staff/notebooks/{self.user.pk}/",
            f"?history=1&date={day.isoformat()}&public=1",
        ), self.user.pk)
        body = response.content.decode()
        self.assertIn("未公開のため公開情報はありません", body)
        self.assertNotIn("非公開本文サンプル", body)
        self.assertEqual(Notebook.objects.count(), count_before)
        notebook.refresh_from_db()
        self.assertEqual(notebook.notebook_status, Notebook.Status.DRAFT)

    def test_h08_public_mode_uses_corrected_public_payload_and_no_private_fields(self):
        from unittest.mock import patch
        from core.views import notebook_detail

        day = self.today - timedelta(days=1)
        notebook = Notebook.objects.create(
            facility_user=self.user, target_date=day, body="家族向け本文",
            notebook_status=Notebook.Status.PUBLISHED, confirmer=self.staff,
            confirmed_at=timezone.now(), confirmed_temperature="36.5",
        )
        health = HealthRecord.objects.create(
            facility_user=self.user, target_date=day,
            special_note="職員のみの元記録", special_note_publish_status="非公開",
        )
        photo = Photo.objects.create(
            recorder=self.staff, photo_category=Photo.Category.GENERAL,
            file_reference="photos/history-public.jpg", captured_at=timezone.now() - timedelta(days=1),
        )
        PhotoFacilityUserRelation.objects.create(photo=photo, facility_user=self.user)
        relation = NotebookPhotoRelation.objects.create(
            notebook=notebook, photo=photo, publish_status=NotebookPhotoRelation.PublishStatus.PUBLISHED,
        )
        payload = {
            "health_notes": [{"label": "特記事項", "text": "公開スナップショット"}],
            "bath": {"items": []}, "meals": {"items": []},
            "water": {"state": "no_record", "estimated_ml": 0, "notes": []},
            "observations": [], "insights": [],
            "photos": [{"relation_id": relation.pk, "photo_id": photo.pk}],
        }
        with patch("core.views.get_corrected_display", return_value=payload) as corrected:
            response = notebook_detail(self._request(
                f"/staff/notebooks/{self.user.pk}/",
                f"?history=1&date={day.isoformat()}&public=1",
            ), self.user.pk)
        body = response.content.decode()
        corrected.assert_called_once_with(notebook)
        self.assertIn("公開スナップショット", body)
        self.assertIn(f"/staff/photos/{photo.pk}/image/", body)
        self.assertNotIn("職員のみの元記録", body)
        self.assertEqual(HealthRecord.objects.get(pk=health.pk).special_note, "職員のみの元記録")

    def test_h09_history_requires_notebook_view_permission(self):
        from core.views import notebook_detail, notebook_list

        FunctionPermission.objects.filter(
            permission_role=self.role, business_function="NOTEBOOK_MANAGE",
        ).update(view_permission="DENY")
        with self.assertRaises(PermissionDenied):
            notebook_list(self._request("/staff/notebooks/", "?history_search=1"))
        with self.assertRaises(PermissionDenied):
            notebook_detail(self._request(
                f"/staff/notebooks/{self.user.pk}/", "?history=1",
            ), self.user.pk)

    def test_h09_invalid_facility_user_and_nonexistent_notebook_date_are_rejected(self):
        from django.http import Http404
        from core.views import notebook_detail, notebook_list

        with self.assertRaises(Http404):
            notebook_list(self._request(
                "/staff/notebooks/", "?history_search=1&facility_user_id=999999",
            ))
        with self.assertRaises(Http404):
            notebook_detail(self._request(
                f"/staff/notebooks/{self.user.pk}/",
                f"?history=1&date={(self.today - timedelta(days=1)).isoformat()}",
            ), self.user.pk)
