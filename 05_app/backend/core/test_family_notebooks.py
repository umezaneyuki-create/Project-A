"""24-3 family/person read-only access to published No.26 notebooks and photos."""

from datetime import date, timedelta
from io import BytesIO
from tempfile import TemporaryDirectory
from unittest.mock import patch
from uuid import uuid4

from django.contrib.sessions.models import Session
from django.core.files.base import ContentFile
from django.test import Client, TestCase, override_settings
from django.utils import timezone

from core.management.commands.initialize_facility import APPLICABLE_OPERATIONS
from core.models import (
    FacilityUser, FunctionPermission, Notebook, NotebookPhotoRelation, OperationHistory,
    PermissionRole, Photo, PhotoFacilityUserRelation, SystemUser,
)
from core.services.family_roles import FAMILY_ROLE_NAME, expected_family_permission_values
from core.services.notebook_corrections import CORRECTION_SOURCE
from core.photo_storage import private_photo_storage


BACKEND = "core.services.staff_authentication.StaffAuthenticationBackend"
PASSWORD = "Family-Notebook-Test-Password-1"


@override_settings(AUTHENTICATION_BACKENDS=[BACKEND])
class FamilyNotebookTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.family_role = PermissionRole.objects.create(
            role_name=FAMILY_ROLE_NAME,
            target_account_group=PermissionRole.AccountGroup.FAMILY_AND_PERSON,
            status=PermissionRole.Status.ENABLED,
        )
        FunctionPermission.objects.bulk_create([
            FunctionPermission(
                permission_role=cls.family_role,
                business_function=code,
                **expected_family_permission_values(code),
            )
            for code in APPLICABLE_OPERATIONS
        ])
        cls.staff_role = PermissionRole.objects.create(
            role_name="24-3テスト職員", target_account_group=PermissionRole.AccountGroup.STAFF,
            status=PermissionRole.Status.ENABLED,
        )
        cls.staff = SystemUser.objects.create_user(
            login_identifier="PA-FAMNOTE00001", password="Staff-Test-Password-1",
            full_name="架空の記録職員", account_type=SystemUser.AccountType.STAFF,
            account_status=SystemUser.AccountStatus.ENABLED,
            credential_status=SystemUser.CredentialStatus.REGULAR,
            permission_role=cls.staff_role,
        )

    def setUp(self):
        self.temp_root = TemporaryDirectory()
        self._storage_location = private_photo_storage.location
        private_photo_storage.location = self.temp_root.name
        self.addCleanup(setattr, private_photo_storage, "location", self._storage_location)
        self.addCleanup(self.temp_root.cleanup)
        self.facility_user = self.make_facility_user()
        self.account = self.make_family_account(self.facility_user)
        self.client = Client()
        self.login(self.client, self.account)

    def make_facility_user(self, *, name="架空の対象利用者", end_date=None):
        return FacilityUser.objects.create(
            full_name=name,
            name_kana="カクウノタイショウシャ",
            care_level=FacilityUser.CareLevel.CARE_1,
            start_date=date(2020, 1, 1),
            end_date=end_date,
        )

    def make_family_account(self, facility_user, *, account_type=SystemUser.AccountType.FAMILY, **changes):
        values = {
            "facility_user": facility_user,
            "permission_role": self.family_role,
            "full_name": "架空の家族" if account_type == SystemUser.AccountType.FAMILY else facility_user.full_name,
            "account_type": account_type,
            "account_status": SystemUser.AccountStatus.ENABLED,
            "credential_status": SystemUser.CredentialStatus.REGULAR,
            "auto_disable_setting": SystemUser.AutoDisableSetting.UNDETERMINED,
        }
        values.update(changes)
        number = SystemUser.objects.count() + 1
        account = SystemUser.objects.create_user(
            login_identifier=f"PA-FAM{number:09d}", password=PASSWORD, **values,
        )
        return account

    @staticmethod
    def login(client, account):
        return client.post("/family/login/", {
            "login_identifier": account.login_identifier,
            "password": PASSWORD,
        })

    def make_notebook(self, *, day=None, body="公開本文", status=Notebook.Status.PUBLISHED,
                      public_display=None, facility_user=None):
        facility_user = facility_user or self.facility_user
        day = day or timezone.localdate() + timedelta(
            days=Notebook.objects.filter(facility_user_id=facility_user.pk).count(),
        )
        confirmed = status != Notebook.Status.DRAFT
        notebook = Notebook.objects.create(
            facility_user=facility_user,
            target_date=day,
            body=body,
            notebook_status=status,
            confirmer=self.staff if confirmed else None,
            confirmed_at=timezone.now() if confirmed else None,
            confirmed_temperature="36.5" if confirmed else None,
            confirmed_systolic_blood_pressure=120 if confirmed else None,
            confirmed_diastolic_blood_pressure=70 if confirmed else None,
            confirmed_pulse=72 if confirmed else None,
            confirmed_oxygen_saturation=98 if confirmed else None,
        )
        if status == Notebook.Status.PUBLISHED:
            OperationHistory.objects.create(
                target_entity="No.26", target_record_id=str(notebook.pk),
                operation_type=OperationHistory.OperationType.STATUS_CHANGE,
                actor_type=OperationHistory.ActorType.SYSTEM, actor=None,
                operated_at=timezone.now(),
                change_details={
                    "source": "共通連絡帳公開処理",
                    "public_display": public_display or self.empty_public_display(day),
                },
            )
        return notebook

    @staticmethod
    def empty_public_display(day):
        return {
            "format": "project-a-notebook-public-display",
            "version": 1,
            "target_date": day.isoformat(),
            "bath": {"state": "no_plan", "items": []},
            "meals": {"state": "no_menu", "items": []},
            "water": {"state": "no_record", "estimated_ml": 0, "unit": "mL", "notes": []},
            "health_notes": [], "observations": [], "insights": [], "photos": [],
        }

    def make_photo(self, notebook, *, name="photo.jpg", public=True, comment="内部コメント"):
        stored_name = private_photo_storage.save(
            f"photos/{uuid4().hex}-{name}", ContentFile(b"private-image-bytes"),
        )
        photo = Photo.objects.create(
            recorder=self.staff,
            photo_category=Photo.Category.GENERAL,
            file_reference=stored_name,
            comment=comment,
            captured_at=timezone.make_aware(timezone.datetime.combine(
                notebook.target_date, timezone.datetime.min.time(),
            )),
        )
        photo.refresh_from_db()
        PhotoFacilityUserRelation.objects.create(photo=photo, facility_user=notebook.facility_user)
        relation = NotebookPhotoRelation.objects.create(
            notebook=notebook,
            photo=photo,
            publish_status=(NotebookPhotoRelation.PublishStatus.PUBLISHED if public
                            else NotebookPhotoRelation.PublishStatus.PRIVATE),
        )
        if public:
            event = OperationHistory.objects.get(
                target_entity="No.26", target_record_id=str(notebook.pk),
                operation_type=OperationHistory.OperationType.STATUS_CHANGE,
                change_details__source="共通連絡帳公開処理",
            )
            details = dict(event.change_details)
            payload = dict(details["public_display"])
            payload["photos"] = [{
                "relation_id": relation.pk,
                "photo_id": photo.pk,
                "captured_at": photo.captured_at.isoformat(),
            }]
            details["public_display"] = payload
            event.change_details = details
            event.save(update_fields=("change_details",))
        return photo, relation

    def correction_event(self, notebook, details):
        return OperationHistory.objects.create(
            target_entity="No.26", target_record_id=str(notebook.pk),
            operation_type=OperationHistory.OperationType.UPDATE,
            actor_type=OperationHistory.ActorType.SYSTEM_USER, actor=self.staff,
            operated_at=timezone.now(),
            change_details={
                "source": CORRECTION_SOURCE,
                "facility_user_id": notebook.facility_user_id,
                "target_date": notebook.target_date.isoformat(),
                "reason": "内部の訂正理由",
                **details,
            },
        )

    def test_family_list_contains_only_own_published_rows(self):
        own = self.make_notebook()
        other_user = self.make_facility_user(name="別利用者")
        other = self.make_notebook(facility_user=other_user, body="別利用者の秘密本文")
        self.make_notebook(status=Notebook.Status.DRAFT, body="下書き本文")

        response = self.client.get("/family/")

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, str(own.pk))
        self.assertNotContains(response, "別利用者の秘密本文")
        self.assertNotContains(response, "下書き本文")
        self.assertNotContains(response, f"notebooks/{other.pk}/")

    def test_family_home_reuses_the_completed_notebook_theme_and_keeps_primary_actions(self):
        notebook = self.make_notebook()
        response = self.client.get("/family/")
        self.assertContains(response, "core/notebook/notebook-theme.css")
        self.assertContains(response, "core/message-experience.css?v=1.3")
        self.assertContains(response, 'class="notebook-theme mx-family-home"')
        self.assertContains(response, 'href="/family/messages/"')
        self.assertContains(response, 'action="/family/logout/"')
        self.assertContains(response, f'href="/family/notebooks/{notebook.pk}/"')
        self.assertContains(response, 'class="nb-reply mx-home-read"')
        self.assertContains(response, 'name="date"')

    def test_person_account_can_list_own_published_notebook(self):
        self.client.post("/family/logout/")
        self.account.account_type = SystemUser.AccountType.PERSON
        self.account.full_name = self.facility_user.full_name
        self.account.save(update_fields=("account_type", "full_name"))
        self.login(self.client, self.account)
        notebook = self.make_notebook()

        response = self.client.get("/family/")

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, f"/family/notebooks/{notebook.pk}/")

    def test_home_shows_only_newest_published_notebook_and_ignores_page_parameter(self):
        days = [timezone.localdate() - timedelta(days=offset) for offset in range(12)]
        notebooks = [self.make_notebook(day=day, body=f"本文-{offset}") for offset, day in enumerate(days)]

        first = self.client.get("/family/")
        first_html = first.content.decode()
        self.assertEqual(first_html.count('class="nb-reply mx-home-read" href="/family/notebooks/'), 1)
        self.assertContains(first, f"/family/notebooks/{notebooks[0].pk}/")
        self.assertNotContains(first, f"/family/notebooks/{notebooks[1].pk}/")
        self.assertNotContains(first, "さらに表示")
        self.assertLess(first_html.index("最新の連絡帳"), first_html.index("日付で探す"))

        legacy_page = self.client.get("/family/?page=1")
        self.assertEqual(legacy_page.status_code, 200)
        self.assertContains(legacy_page, f"/family/notebooks/{notebooks[0].pk}/")
        self.assertNotContains(legacy_page, f"/family/notebooks/{notebooks[1].pk}/")

    def test_home_latest_is_by_target_date_and_excludes_newer_unpublished_record(self):
        older_published = self.make_notebook(day=timezone.localdate() - timedelta(days=10))
        latest_published = self.make_notebook(day=timezone.localdate() - timedelta(days=3))
        newer_draft = self.make_notebook(day=timezone.localdate(), status=Notebook.Status.DRAFT)
        older_published.updated_at = timezone.now() + timedelta(days=30)
        older_published.save(update_fields=("updated_at",))

        response = self.client.get("/family/")

        self.assertContains(response, f"/family/notebooks/{latest_published.pk}/")
        self.assertNotContains(response, f"/family/notebooks/{older_published.pk}/")
        self.assertNotContains(response, f"/family/notebooks/{newer_draft.pk}/")

    def test_date_search_returns_only_the_selected_published_date(self):
        old = self.make_notebook(day=timezone.localdate() - timedelta(days=2))
        selected_day = timezone.localdate() - timedelta(days=1)
        selected = self.make_notebook(day=selected_day)
        latest = self.make_notebook(day=timezone.localdate())

        response = self.client.get(f"/family/?date={selected_day.isoformat()}")

        self.assertContains(response, f"/family/notebooks/{selected.pk}/")
        self.assertNotContains(response, f"/family/notebooks/{old.pk}/")
        self.assertContains(response, "検索結果")
        self.assertLess(response.content.index("検索結果".encode()),
                        response.content.index("日付で探す".encode()))

        cleared = self.client.get("/family/")
        self.assertContains(cleared, f"/family/notebooks/{latest.pk}/")
        self.assertContains(cleared, "最新の連絡帳")

    def test_home_without_any_published_notebooks_shows_initial_empty_state(self):
        self.make_notebook(status=Notebook.Status.DRAFT)
        self.make_notebook(status=Notebook.Status.CONFIRMED)

        response = self.client.get("/family/")

        self.assertContains(response, "公開済みの連絡帳はありません")
        self.assertNotContains(response, "連絡帳を読む")

    def test_date_search_with_no_rows_shows_empty_state_without_other_counts(self):
        self.make_notebook()
        response = self.client.get("/family/?date=2020-01-01")
        self.assertContains(response, "選択した日付の公開済み連絡帳はありません")
        self.assertNotContains(response, "1件")

    def test_invalid_date_is_rejected_without_falling_back_to_latest_rows(self):
        self.make_notebook()
        response = self.client.get("/family/?date=not-a-date")
        self.assertContains(response, "日付を確認")
        self.assertNotContains(response, "連絡帳を読む")

    def test_draft_and_confirmed_notebooks_are_hidden_and_direct_urls_are_not_found(self):
        draft = self.make_notebook(status=Notebook.Status.DRAFT)
        confirmed = self.make_notebook(status=Notebook.Status.CONFIRMED)
        self.assertNotContains(self.client.get("/family/"), "連絡帳を読む")
        self.assertEqual(self.client.get(f"/family/notebooks/{draft.pk}/").status_code, 404)
        self.assertEqual(self.client.get(f"/family/notebooks/{confirmed.pk}/").status_code, 404)

    def test_detail_shows_confirmed_fields_and_public_snapshot_content(self):
        day = timezone.localdate()
        payload = self.empty_public_display(day)
        payload["health_notes"] = [{"label": "特記事項", "text": "公開時点の健康メモ"}]
        payload["observations"] = [{"category": "活動", "content": "公開時点の活動"}]
        payload["insights"] = [{"category": "気づき", "content": "公開時点の気づき"}]
        payload["water"] = {"state": "recorded", "estimated_ml": 350, "unit": "mL", "notes": []}
        notebook = self.make_notebook(body="家族向け本文", public_display=payload)

        response = self.client.get(f"/family/notebooks/{notebook.pk}/")

        self.assertEqual(response.status_code, 200)
        for expected in ("家族向け本文", "確認時の健康情報", "36.5", "120/70", "公開時点の健康メモ",
                         "公開時点の活動", "公開時点の気づき", "350"):
            self.assertContains(response, expected)
        self.assertNotContains(response, "内部の訂正理由")
        self.assertNotContains(response, "変更前")

    def test_detail_uses_closed_independent_cards_for_public_snapshot(self):
        day = timezone.localdate()
        payload = self.empty_public_display(day)
        payload["health_notes"] = [{"label": "特記事項", "text": "公開された健康メモ"}]
        payload["meals"] = {"state": "menus", "items": [{
            "state": "recorded", "meal_type": "昼食", "menu_content": "公開献立",
            "main_portion": "完食", "side_portion": "8割", "notes": [],
        }]}
        payload["water"] = {"state": "recorded", "estimated_ml": 600, "unit": "mL", "notes": []}
        payload["bath"] = {"state": "planned", "items": [{
            "state": "recorded", "implementation_status": "実施", "not_performed_reason": "",
            "skin_status": "確認済み", "notes": [],
        }]}
        payload["observations"] = [{"category": "活動", "content": "公開された活動観察"}]
        payload["insights"] = [{"category": "その他", "content": "公開された気づき"}]
        notebook = self.make_notebook(public_display=payload)
        _photo, relation = self.make_photo(notebook)

        response = self.client.get(f"/family/notebooks/{notebook.pk}/")
        html = response.content.decode()

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'href="/static/core/notebook/notebook-theme.css"')
        self.assertContains(response, 'src="/static/core/notebook/icons/svg/health.svg"')
        for card in ("health", "meal", "bath", "activity"):
            self.assertIn(f'<details class="nb-card {card}">', html)
        self.assertEqual(html.count("<details class=\"nb-card "), 4)
        self.assertNotIn("<details class=\"nb-card health\" open", html)
        self.assertIn("公開された健康メモ", html)
        self.assertIn("公開献立", html)
        self.assertIn("推定水分量：600 mL", html)
        self.assertIn("公開された活動観察", html)
        self.assertIn("公開された気づき", html)
        self.assertIn(f"/family/notebook-photos/{relation.pk}/image/?notebook_id={notebook.pk}", html)
        self.assertIn(f"/family/messages/new/?notebook_id={notebook.pk}", html)

    def test_photo_section_is_omitted_when_there_are_no_public_photos(self):
        notebook = self.make_notebook()

        response = self.client.get(f"/family/notebooks/{notebook.pk}/")

        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, "今日のひとこま")
        self.assertNotContains(response, "公開写真はありません")
        self.assertNotContains(response, "nb-photo-list")

    def test_detail_shows_all_published_photos_in_the_snapshot(self):
        notebook = self.make_notebook()
        first_photo, first_relation = self.make_photo(notebook, name="first.jpg")
        second_photo, second_relation = self.make_photo(notebook, name="second.jpg")
        event = OperationHistory.objects.get(
            target_entity="No.26", target_record_id=str(notebook.pk),
            change_details__source="共通連絡帳公開処理",
        )
        event.change_details["public_display"]["photos"] = [
            {"relation_id": relation.pk, "photo_id": photo.pk,
             "captured_at": photo.captured_at.isoformat()}
            for relation, photo in ((first_relation, first_photo), (second_relation, second_photo))
        ]
        event.save(update_fields=("change_details",))

        response = self.client.get(f"/family/notebooks/{notebook.pk}/")

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, f"/family/notebook-photos/{first_relation.pk}/image/?notebook_id={notebook.pk}")
        self.assertContains(response, f"/family/notebook-photos/{second_relation.pk}/image/?notebook_id={notebook.pk}")

    def test_other_users_notebook_id_is_not_found(self):
        other_user = self.make_facility_user(name="別対象")
        other = self.make_notebook(facility_user=other_user, body="他人の本文")
        response = self.client.get(f"/family/notebooks/{other.pk}/")
        self.assertEqual(response.status_code, 404)
        self.assertNotIn("他人の本文", response.content.decode())

    def test_public_photo_is_served_only_through_the_protected_family_route(self):
        notebook = self.make_notebook()
        _photo, relation = self.make_photo(notebook)

        with patch.object(private_photo_storage, "open", return_value=BytesIO(b"private-image-bytes")):
            response = self.client.get(
                f"/family/notebook-photos/{relation.pk}/image/?notebook_id={notebook.pk}"
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "image/jpeg")
        self.assertEqual(response["Cache-Control"], "private, no-store")
        self.assertEqual(b"".join(response.streaming_content), b"private-image-bytes")
        self.assertNotContains(self.client.get(f"/family/notebooks/{notebook.pk}/"), "内部コメント")

    def test_authorized_notebook_detail_and_photo_reads_refresh_session_expiry(self):
        now = timezone.now()
        notebook = self.make_notebook()
        _photo, relation = self.make_photo(notebook)
        client = Client()
        with patch("django.utils.timezone.now", return_value=now):
            self.assertEqual(self.login(client, self.account).status_code, 302)
        session_key = client.session.session_key

        with patch("django.utils.timezone.now", return_value=now + timedelta(minutes=20)):
            detail = client.get(f"/family/notebooks/{notebook.pk}/")
        self.assertEqual(detail.status_code, 200)
        expected_expiry = now + timedelta(minutes=50)
        self.assertEqual(Session.objects.get(session_key=session_key).expire_date, expected_expiry)

        with patch("django.utils.timezone.now", return_value=now + timedelta(minutes=31)):
            with patch.object(private_photo_storage, "open", return_value=BytesIO(b"private-image-bytes")):
                photo = client.get(
                    f"/family/notebook-photos/{relation.pk}/image/?notebook_id={notebook.pk}"
                )
        self.assertEqual(photo.status_code, 200)
        self.assertEqual(
            Session.objects.get(session_key=session_key).expire_date,
            now + timedelta(minutes=61),
        )

    def test_photo_response_does_not_expose_file_path_or_internal_comment(self):
        notebook = self.make_notebook()
        photo, relation = self.make_photo(notebook, comment="施設内部コメント非公開")
        with patch.object(private_photo_storage, "open", return_value=BytesIO(b"private-image-bytes")):
            response = self.client.get(f"/family/notebook-photos/{relation.pk}/image/")
        self.assertEqual(response.status_code, 200)
        self.assertNotIn(photo.file_reference.name.encode(), b"".join(response.streaming_content))

    def test_other_users_photo_relation_id_is_not_found(self):
        other_user = self.make_facility_user(name="別対象")
        other = self.make_notebook(facility_user=other_user)
        _photo, relation = self.make_photo(other)
        response = self.client.get(f"/family/notebook-photos/{relation.pk}/image/")
        self.assertEqual(response.status_code, 404)

    def test_private_photo_is_not_in_detail_or_retrievable_by_direct_id(self):
        notebook = self.make_notebook()
        _photo, relation = self.make_photo(notebook, public=False)
        response = self.client.get(f"/family/notebooks/{notebook.pk}/")
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, f"/family/notebook-photos/{relation.pk}/image/")
        self.assertEqual(self.client.get(f"/family/notebook-photos/{relation.pk}/image/").status_code, 404)

    def test_photo_url_notebook_id_mismatch_is_not_found(self):
        notebook = self.make_notebook()
        _photo, relation = self.make_photo(notebook)
        self.assertEqual(self.client.get(
            f"/family/notebook-photos/{relation.pk}/image/?notebook_id=999999"
        ).status_code, 404)

    def test_missing_public_snapshot_stops_detail_display(self):
        notebook = self.make_notebook()
        event = OperationHistory.objects.get(
            target_entity="No.26", target_record_id=str(notebook.pk),
            change_details__source="共通連絡帳公開処理",
        )
        event.change_details.pop("public_display")
        event.save(update_fields=("change_details",))
        self.assertEqual(self.client.get(f"/family/notebooks/{notebook.pk}/").status_code, 404)

    def test_non_unique_publication_history_stops_detail_display(self):
        notebook = self.make_notebook()
        source = OperationHistory.objects.get(
            target_entity="No.26", target_record_id=str(notebook.pk),
            change_details__source="共通連絡帳公開処理",
        )
        OperationHistory.objects.create(
            target_entity="No.26", target_record_id=str(notebook.pk),
            operation_type=OperationHistory.OperationType.STATUS_CHANGE,
            actor_type=OperationHistory.ActorType.SYSTEM, actor=None,
            operated_at=timezone.now(), change_details=source.change_details,
        )
        self.assertEqual(self.client.get(f"/family/notebooks/{notebook.pk}/").status_code, 404)

    def test_corrupt_publication_format_stops_detail_display(self):
        notebook = self.make_notebook()
        event = OperationHistory.objects.get(
            target_entity="No.26", target_record_id=str(notebook.pk),
            change_details__source="共通連絡帳公開処理",
        )
        event.change_details["public_display"]["version"] = 99
        event.save(update_fields=("change_details",))
        self.assertEqual(self.client.get(f"/family/notebooks/{notebook.pk}/").status_code, 404)

    def test_corrupt_correction_history_stops_detail_display(self):
        notebook = self.make_notebook()
        self.correction_event(notebook, {
            "display_patch": {"path": "insights.0.content", "before": "不一致", "after": "改訂", "value": "改訂"}
        })
        self.assertEqual(self.client.get(f"/family/notebooks/{notebook.pk}/").status_code, 404)

    def test_formal_display_correction_and_timestamp_are_shown_without_internal_details(self):
        day = timezone.localdate()
        payload = self.empty_public_display(day)
        payload["insights"] = [{"category": "気づき", "content": "公開時の内容"}]
        notebook = self.make_notebook(public_display=payload)
        corrected_at = timezone.now()
        correction = self.correction_event(notebook, {
            "display_patch": {"path": "insights.0.content", "before": "公開時の内容",
                              "after": "正式な訂正後", "value": "正式な訂正後"},
        })
        correction.operated_at = corrected_at
        correction.save(update_fields=("operated_at",))

        response = self.client.get(f"/family/notebooks/{notebook.pk}/")

        self.assertContains(response, "正式な訂正後")
        self.assertContains(response, "訂正済み")
        self.assertContains(response, corrected_at.strftime("%Y年"))
        self.assertNotContains(response, "内部の訂正理由")
        self.assertNotContains(response, "架空の記録職員")
        self.assertNotContains(response, "公開時の内容")

    def test_later_source_record_changes_do_not_replace_saved_public_snapshot(self):
        day = timezone.localdate()
        payload = self.empty_public_display(day)
        payload["health_notes"] = [{"label": "特記事項", "text": "公開時に固定した値"}]
        notebook = self.make_notebook(public_display=payload)
        with patch("core.services.notebooks._collect_public_display",
                   side_effect=AssertionError("public display must not be regenerated")):
            response = self.client.get(f"/family/notebooks/{notebook.pk}/")
        self.assertContains(response, "公開時に固定した値")
        event = OperationHistory.objects.get(
            target_entity="No.26", target_record_id=str(notebook.pk),
            change_details__source="共通連絡帳公開処理",
        )
        self.assertEqual(event.change_details["public_display"]["health_notes"][0]["text"], "公開時に固定した値")

    def test_photo_release_correction_removes_photo_from_family_detail_and_image_route(self):
        notebook = self.make_notebook()
        _photo, relation = self.make_photo(notebook)
        before = {"relation_id": relation.pk, "photo_id": relation.photo_id, "publish_status": "公開"}
        relation.publish_status = NotebookPhotoRelation.PublishStatus.PRIVATE
        relation.save(update_fields=("publish_status",))
        self.correction_event(notebook, {
            "photo_action": "release", "photo_before": before,
            "photo_after": {**before, "publish_status": "非公開"},
            "display_patch": {"path": f"photos.{relation.pk}", "before": {
                "relation_id": relation.pk, "photo_id": relation.photo_id,
                "captured_at": relation.photo.captured_at.isoformat(),
            }, "after": None, "value": None},
        })
        detail = self.client.get(f"/family/notebooks/{notebook.pk}/")
        self.assertEqual(detail.status_code, 200)
        self.assertNotContains(detail, f"/family/notebook-photos/{relation.pk}/image/")
        self.assertEqual(self.client.get(f"/family/notebook-photos/{relation.pk}/image/").status_code, 404)

    def test_photo_replacement_correction_serves_only_replacement(self):
        notebook = self.make_notebook()
        old_photo, old_relation = self.make_photo(notebook, name="old.jpg")
        new_photo, new_relation = self.make_photo(notebook, name="new.jpg", public=False)
        old_relation.publish_status = NotebookPhotoRelation.PublishStatus.PRIVATE
        old_relation.save(update_fields=("publish_status",))
        new_relation.publish_status = NotebookPhotoRelation.PublishStatus.PUBLISHED
        new_relation.save(update_fields=("publish_status",))
        new_display = {"relation_id": new_relation.pk, "photo_id": new_photo.pk,
                       "captured_at": new_photo.captured_at.isoformat()}
        self.correction_event(notebook, {
            "photo_action": "replace", "old_relation_id": old_relation.pk,
            "new_relation_id": new_relation.pk, "new_photo_id": new_photo.pk,
            "new_display": new_display,
        })

        detail = self.client.get(f"/family/notebooks/{notebook.pk}/")

        self.assertContains(detail, f"/family/notebook-photos/{new_relation.pk}/image/")
        self.assertNotContains(detail, f"/family/notebook-photos/{old_relation.pk}/image/")
        self.assertEqual(self.client.get(f"/family/notebook-photos/{old_relation.pk}/image/").status_code, 404)
        with patch.object(private_photo_storage, "open", return_value=BytesIO(b"replacement-bytes")):
            response = self.client.get(f"/family/notebook-photos/{new_relation.pk}/image/")
        self.assertEqual(response.status_code, 200)

    def test_reads_do_not_change_business_or_audit_rows(self):
        notebook = self.make_notebook()
        _photo, _relation = self.make_photo(notebook)
        before = {
            "notebook": (notebook.updated_at, notebook.body, notebook.notebook_status),
            "no27": list(NotebookPhotoRelation.objects.filter(notebook=notebook).values_list("pk", "publish_status")),
            "no29": list(OperationHistory.objects.filter(target_entity__in=("No.26", "No.27")).values_list("pk", "change_details")),
        }

        self.client.get("/family/")
        self.client.get(f"/family/notebooks/{notebook.pk}/")
        relation = NotebookPhotoRelation.objects.get(notebook=notebook)
        with patch.object(private_photo_storage, "open", return_value=BytesIO(b"private-image-bytes")):
            image_response = self.client.get(f"/family/notebook-photos/{relation.pk}/image/")

        notebook.refresh_from_db()
        self.assertEqual((notebook.updated_at, notebook.body, notebook.notebook_status), before["notebook"])
        self.assertEqual(list(NotebookPhotoRelation.objects.filter(notebook=notebook).values_list("pk", "publish_status")), before["no27"])
        self.assertEqual(list(OperationHistory.objects.filter(target_entity__in=("No.26", "No.27")).values_list("pk", "change_details")), before["no29"])

    def test_account_permission_role_corruption_invalidates_session_before_list(self):
        permission = FunctionPermission.objects.get(
            permission_role=self.family_role, business_function="NOTEBOOK_MANAGE",
        )
        permission.view_permission = FunctionPermission.PermissionValue.DENY
        permission.save(update_fields=("view_permission",))
        response = self.client.get("/family/")
        self.assertRedirects(response, "/family/login/")
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_disabled_account_invalidates_existing_session(self):
        self.account.account_status = SystemUser.AccountStatus.DISABLED
        self.account.save(update_fields=("account_status",))
        response = self.client.get("/family/")
        self.assertRedirects(response, "/family/login/")
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_revoked_credentials_invalidate_existing_session(self):
        self.account.credential_status = SystemUser.CredentialStatus.REVOKED
        self.account.save(update_fields=("credential_status",))
        response = self.client.get("/family/")
        self.assertRedirects(response, "/family/login/")
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_dec064_expired_account_cannot_view_notebooks(self):
        self.facility_user.end_date = timezone.localdate() - timedelta(days=2)
        self.facility_user.save(update_fields=("end_date",))
        self.account.auto_disable_setting = SystemUser.AutoDisableSetting.ON
        self.account.auto_disable_grace_days = 1
        self.account.save(update_fields=("auto_disable_setting", "auto_disable_grace_days"))
        response = self.client.get("/family/")
        self.assertRedirects(response, "/family/login/")
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_dec064_off_setting_allows_access_after_utilization_end(self):
        self.facility_user.end_date = timezone.localdate() - timedelta(days=1)
        self.facility_user.save(update_fields=("end_date",))
        self.account.auto_disable_setting = SystemUser.AutoDisableSetting.OFF
        self.account.save(update_fields=("auto_disable_setting",))
        notebook = self.make_notebook()
        response = self.client.get(f"/family/notebooks/{notebook.pk}/")
        self.assertEqual(response.status_code, 200)

    def test_logout_ends_access_to_detail_and_photo_routes(self):
        notebook = self.make_notebook()
        _photo, relation = self.make_photo(notebook)
        self.assertEqual(self.client.post("/family/logout/").status_code, 302)
        self.assertRedirects(self.client.get(f"/family/notebooks/{notebook.pk}/"), "/family/login/")
        self.assertRedirects(self.client.get(f"/family/notebook-photos/{relation.pk}/image/"), "/family/login/")

    def test_staff_user_is_forbidden_from_family_screens_and_images(self):
        staff_client = Client()
        staff = self.make_staff_account()
        staff_client.force_login(staff, backend=BACKEND)
        notebook = self.make_notebook()
        _photo, relation = self.make_photo(notebook)
        self.assertEqual(staff_client.get("/family/").status_code, 403)
        self.assertEqual(staff_client.get(f"/family/notebooks/{notebook.pk}/").status_code, 403)
        self.assertEqual(staff_client.get(f"/family/notebook-photos/{relation.pk}/image/").status_code, 403)

    def make_staff_account(self):
        number = SystemUser.objects.count() + 1
        return SystemUser.objects.create_user(
            login_identifier=f"PA-STAFF{number:07d}", password="Staff-Test-Password-2",
            full_name="別の架空職員", account_type=SystemUser.AccountType.STAFF,
            account_status=SystemUser.AccountStatus.ENABLED,
            credential_status=SystemUser.CredentialStatus.REGULAR,
            permission_role=self.staff_role,
        )

    def test_public_photo_payload_mismatch_fails_closed(self):
        notebook = self.make_notebook()
        _photo, relation = self.make_photo(notebook)
        event = OperationHistory.objects.get(
            target_entity="No.26", target_record_id=str(notebook.pk),
            change_details__source="共通連絡帳公開処理",
        )
        event.change_details["public_display"]["photos"][0]["photo_id"] += 1000
        event.save(update_fields=("change_details",))
        self.assertEqual(self.client.get(f"/family/notebooks/{notebook.pk}/").status_code, 404)
        self.assertEqual(self.client.get(f"/family/notebook-photos/{relation.pk}/image/").status_code, 404)

    def test_unauthenticated_list_detail_and_photo_requests_redirect_to_login(self):
        notebook = self.make_notebook()
        _photo, relation = self.make_photo(notebook)
        anonymous = Client()
        self.assertRedirects(anonymous.get("/family/"), "/family/login/")
        self.assertRedirects(anonymous.get(f"/family/notebooks/{notebook.pk}/"), "/family/login/")
        self.assertRedirects(anonymous.get(f"/family/notebook-photos/{relation.pk}/image/"), "/family/login/")

    def test_image_route_rejects_unknown_file_extension(self):
        notebook = self.make_notebook()
        _photo, relation = self.make_photo(notebook, name="private.svg")
        self.assertEqual(self.client.get(f"/family/notebook-photos/{relation.pk}/image/").status_code, 404)
