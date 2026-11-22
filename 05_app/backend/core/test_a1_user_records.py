from datetime import datetime, time, timedelta
from types import SimpleNamespace
from unittest.mock import patch

from django.test import TestCase
from django.utils import timezone

from .models import (
    ActivityMaster,
    ActivityObservationRecord,
    ActivityPlan,
    ActivityRecord,
    BathPlan,
    BathRecord,
    BathSlot,
    FacilityUser,
    FunctionPermission,
    HealthMeasurementRecord,
    HealthRecord,
    MealMenu,
    MealRecord,
    OperationHistory,
    OtherRecord,
    PermissionRole,
    SystemLog,
    SystemUser,
    WaterRecord,
)


class A1UserRecordsTests(TestCase):
    def setUp(self):
        self.today = timezone.localdate()
        self.role = PermissionRole.objects.create(
            role_name="A-1利用者ビュー試験",
            target_account_group=PermissionRole.AccountGroup.STAFF,
            status=PermissionRole.Status.ENABLED,
        )
        self.staff = SystemUser.objects.create_user(
            login_identifier="PA-A1USERRECORD",
            password="A1-User-Records-Test-Password-1!",
            permission_role=self.role,
            full_name="利用者ビュー職員",
            account_type=SystemUser.AccountType.STAFF,
            account_status=SystemUser.AccountStatus.ENABLED,
            credential_status=SystemUser.CredentialStatus.REGULAR,
        )
        self.user = FacilityUser.objects.create(
            full_name="過去記録対象者",
            name_kana="カコキロクタイショウシャ",
            care_level=FacilityUser.CareLevel.CARE_1,
            start_date=self.today - timedelta(days=40),
            end_date=self.today - timedelta(days=1),
            resident_address="非表示住所",
            health_notes="非表示ケア情報",
        )
        self.client.force_login(self.staff)

    def _permission(self, code, *, view="DENY", create="DENY", edit="DENY", delete="DENY",
                    confirm="DENY", publish="DENY", manage="NOT_APPLICABLE"):
        row, _ = FunctionPermission.objects.update_or_create(
            permission_role=self.role,
            business_function=code,
            defaults={
                "view_permission": view,
                "create_permission": create,
                "edit_permission": edit,
                "delete_permission": delete,
                "confirm_permission": confirm,
                "publish_permission": publish,
                "manage_permission": manage,
            },
        )
        return row

    def _past_day(self):
        return self.today - timedelta(days=2)

    def test_user_view_uses_a1_entry_without_client_manage_and_lists_ended_users_minimally(self):
        self._permission("ACTIVITY_RECORD", view="ALLOW")
        response = self.client.get("/staff/user-records/")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "過去記録対象者")
        self.assertContains(response, "カコキロクタイショウシャ")
        self.assertNotContains(response, "非表示住所")
        self.assertNotContains(response, "非表示ケア情報")
        self.assertNotContains(response, "0件")
        self.assertNotContains(response, "未記録")
        self.assertContains(self.client.get("/staff/today/"), '<a href="/staff/user-records/">利用者ビュー（当日・過去）</a>', html=True)

    def test_past_health_measurements_are_separate_and_not_counted_as_combined_total(self):
        self._permission("HEALTH_RECORD", view="ALLOW")
        target_date = self._past_day()
        record = HealthRecord.objects.create(
            facility_user=self.user,
            target_date=target_date,
            confirmed_temperature="36.5",
        )
        measurement = HealthMeasurementRecord.objects.create(
            health_record=record,
            measured_at=timezone.make_aware(datetime.combine(target_date, time(9, 0))),
            measured_by=self.staff,
            temperature="36.5",
        )
        record.confirmed_temperature_source = measurement
        record.save(update_fields=("confirmed_temperature_source",))
        response = self.client.get("/staff/user-records/", {
            "facility_user_id": self.user.pk,
            "target_date": target_date.isoformat(),
        })
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "健康記録（No.16 確定値）")
        self.assertContains(response, "健康測定履歴（No.17）")
        self.assertContains(response, "現在採用中")
        self.assertNotContains(response, "合計")
        self.assertNotContains(response, "非表示住所")
        self.assertEqual(HealthMeasurementRecord.objects.filter(pk=measurement.pk).count(), 1)


    def test_no22_view_does_not_reveal_parent_activity_details(self):
        self._permission("ACTIVITY_OBSERVATION", view="ALLOW")
        master = ActivityMaster.objects.create(
            activity_name="親活動秘密",
            activity_category=ActivityMaster.Category.OTHER,
        )
        parent = ActivityRecord.objects.create(
            facility_user=self.user,
            activity_master=master,
            recorder=self.staff,
            attendance=ActivityRecord.Attendance.PARTICIPATED,
            supplement="親の補足秘密",
        )
        ActivityObservationRecord.objects.create(
            activity_record=parent,
            recorder=self.staff,
            record_category=ActivityObservationRecord.RecordCategory.REACTION,
            content="閲覧可能な観察内容",
            publish_status=ActivityObservationRecord.PublishStatus.PRIVATE,
        )
        response = self.client.get("/staff/user-records/", {
            "facility_user_id": self.user.pk,
            "target_date": self.today.isoformat(),
        })
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "閲覧可能な観察内容")
        self.assertNotContains(response, "親活動秘密")
        self.assertNotContains(response, "親の補足秘密")

    def test_insight_categories_require_their_existing_composite_view_permissions(self):
        self._permission("OTHER_RECORD", view="ALLOW")
        health = OtherRecord.objects.create(
            record_category=OtherRecord.RecordCategory.HEALTH,
            facility_user=self.user,
            recorder=self.staff,
            content="健康分類の秘密",
            publish_status=OtherRecord.PublishStatus.PRIVATE,
        )
        other = OtherRecord.objects.create(
            record_category=OtherRecord.RecordCategory.OTHER,
            facility_user=self.user,
            recorder=self.staff,
            content="閲覧可能なその他分類",
            publish_status=OtherRecord.PublishStatus.PRIVATE,
        )
        response = self.client.get("/staff/user-records/", {
            "facility_user_id": self.user.pk,
            "target_date": self.today.isoformat(),
        })
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, "健康分類の秘密")
        self.assertContains(response, "閲覧可能なその他分類")
        self.assertEqual(OtherRecord.objects.filter(pk__in=(health.pk, other.pk)).count(), 2)

    def test_explicit_unavailable_type_and_revoked_permission_are_denied(self):
        permission = self._permission("HEALTH_RECORD", view="ALLOW")
        self._permission("ACTIVITY_RECORD", view="ALLOW")
        allowed = self.client.get("/staff/user-records/", {"record_type": "health"})
        self.assertEqual(allowed.status_code, 200)
        permission.view_permission = FunctionPermission.PermissionValue.DENY
        permission.save(update_fields=("view_permission",))
        denied = self.client.get("/staff/user-records/", {"record_type": "health"})
        self.assertEqual(denied.status_code, 403)

    def test_family_account_cannot_open_direct_a1_url(self):
        family_role = PermissionRole.objects.create(
            role_name="家族・本人",
            target_account_group=PermissionRole.AccountGroup.FAMILY_AND_PERSON,
            status=PermissionRole.Status.ENABLED,
        )
        family = SystemUser.objects.create_user(
            login_identifier="PA-A1FAMILY0001",
            password="A1-Family-Test-Password-1!",
            permission_role=family_role,
            full_name="家族利用者",
            account_type=SystemUser.AccountType.FAMILY,
            account_status=SystemUser.AccountStatus.ENABLED,
            credential_status=SystemUser.CredentialStatus.REGULAR,
            facility_user=self.user,
        )
        self.client.force_login(family)
        response = self.client.get("/staff/user-records/", {"facility_user_id": self.user.pk})
        self.assertEqual(response.status_code, 403)

    def test_water_read_is_scoped_to_user_and_target_local_date(self):
        self._permission("WATER_RECORD", view="ALLOW")
        target_date = self._past_day()
        created_at = timezone.make_aware(datetime.combine(target_date, time(10, 0)))
        visible = WaterRecord.objects.create(
            facility_user=self.user,
            recorded_by=self.staff,
            cup_count=1,
            cup_ml=200,
            created_at=created_at,
        )
        other_user = FacilityUser.objects.create(
            full_name="別の利用者", name_kana="ベツノリヨウシャ", care_level=FacilityUser.CareLevel.CARE_1,
        )
        WaterRecord.objects.create(
            facility_user=other_user, recorded_by=self.staff, cup_count=3, cup_ml=200, created_at=created_at,
        )
        response = self.client.get("/staff/user-records/", {
            "facility_user_id": self.user.pk,
            "target_date": target_date.isoformat(),
            "record_type": "water",
        })
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "提供杯数")
        self.assertEqual(len(response.context["entries"]), 1)
        self.assertContains(response, "200")
        self.assertNotContains(response, "600")
        self.assertTrue(WaterRecord.objects.filter(pk=visible.pk).exists())

    def test_meal_records_reuse_date_rows_but_only_return_selected_users_record(self):
        self._permission("MEAL_RECORD", view="ALLOW")
        target_date = self._past_day()
        menu = MealMenu.objects.create(
            target_date=target_date,
            meal_type=MealMenu.MealType.LUNCH,
            menu_content="魚の定食",
        )
        MealRecord.objects.create(
            facility_user=self.user,
            meal_menu=menu,
            recorder=self.staff,
            main_portion=MealRecord.Portion.FULL,
            side_portion=MealRecord.Portion.NINE_TENTHS,
            special_note="選択した利用者の食事メモ",
            note_publish_status=MealRecord.PublishStatus.PRIVATE,
        )
        other_user = FacilityUser.objects.create(
            full_name="別の食事利用者", name_kana="ベツノショクジリヨウシャ",
            care_level=FacilityUser.CareLevel.CARE_1,
            start_date=target_date - timedelta(days=1),
        )
        MealRecord.objects.create(
            facility_user=other_user,
            meal_menu=menu,
            recorder=self.staff,
            main_portion=MealRecord.Portion.NONE,
            side_portion=MealRecord.Portion.NONE,
            special_note="別利用者だけの食事メモ",
            note_publish_status=MealRecord.PublishStatus.PRIVATE,
        )
        response = self.client.get("/staff/user-records/", {
            "facility_user_id": self.user.pk,
            "target_date": target_date.isoformat(),
            "record_type": "meal",
        })
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "選択した利用者の食事メモ")
        self.assertNotContains(response, "別利用者だけの食事メモ")
        self.assertEqual(len(response.context["entries"]), 1)

    def test_bath_and_activity_records_use_their_existing_view_permissions(self):
        target_date = self._past_day()
        slot = BathSlot.objects.create(
            slot_number=1, start_time=time(9, 0), end_time=time(10, 0),
            slot_type=BathSlot.SlotType.AM,
        )
        bath_plan = BathPlan.objects.create(target_date=target_date, bath_slot=slot, facility_user=self.user)
        BathRecord.objects.create(
            bath_plan=bath_plan,
            recorded_by=self.staff,
            implementation_status=BathRecord.ImplementationStatus.NOT_PERFORMED,
            not_performed_reason="入浴記録の閲覧確認",
            special_note_publish_status=BathRecord.PublishStatus.PRIVATE,
        )
        master = ActivityMaster.objects.create(
            activity_name="閲覧権限テスト活動", activity_category=ActivityMaster.Category.OTHER,
        )
        ActivityRecord.objects.create(
            facility_user=self.user, activity_master=master, recorder=self.staff,
            attendance=ActivityRecord.Attendance.PARTICIPATED, supplement="活動記録の閲覧確認",
        )

        self._permission("ACTIVITY_RECORD", view="ALLOW")
        denied_bath = self.client.get("/staff/user-records/", {
            "facility_user_id": self.user.pk,
            "target_date": target_date.isoformat(),
            "record_type": "bath",
        })
        self.assertEqual(denied_bath.status_code, 403)
        self.assertNotContains(denied_bath, "入浴記録の閲覧確認", status_code=403)
        self.assertNotContains(denied_bath, "1件", status_code=403)

        allowed_activity = self.client.get("/staff/user-records/", {
            "facility_user_id": self.user.pk,
            "target_date": self.today.isoformat(),
            "record_type": "activity",
        })
        self.assertEqual(allowed_activity.status_code, 200)
        self.assertContains(allowed_activity, "活動記録の閲覧確認")

        self._permission("BATH_RECORD", view="ALLOW")
        allowed_bath = self.client.get("/staff/user-records/", {
            "facility_user_id": self.user.pk,
            "target_date": target_date.isoformat(),
            "record_type": "bath",
        })
        self.assertEqual(allowed_bath.status_code, 200)
        self.assertEqual([entry["record"].bath_plan.facility_user_id
                          for entry in allowed_bath.context["entries"]], [self.user.pk])

    def test_past_bath_activity_observation_and_insight_use_business_date(self):
        target_date = self._past_day()
        self._permission("BATH_RECORD", view="ALLOW")
        self._permission("ACTIVITY_RECORD", view="ALLOW")
        self._permission("ACTIVITY_OBSERVATION", view="ALLOW")
        self._permission("OTHER_RECORD", view="ALLOW")

        slot = BathSlot.objects.create(
            slot_number=1, start_time=time(9, 0), end_time=time(10, 0),
            slot_type=BathSlot.SlotType.AM,
        )
        bath_plan = BathPlan.objects.create(target_date=target_date, bath_slot=slot, facility_user=self.user)
        bath_record = BathRecord.objects.create(
            bath_plan=bath_plan,
            recorded_by=self.staff,
            implementation_status=BathRecord.ImplementationStatus.NOT_PERFORMED,
            not_performed_reason="対象日で検索する入浴記録",
            special_note_publish_status=BathRecord.PublishStatus.PRIVATE,
            recorded_at=timezone.make_aware(datetime.combine(self.today, time(11, 0))),
        )

        master = ActivityMaster.objects.create(
            activity_name="過去対象日活動", activity_category=ActivityMaster.Category.OTHER,
        )
        plan = ActivityPlan.objects.create(activity_master=master, target_date=target_date)
        planned = ActivityRecord.objects.create(
            facility_user=self.user, activity_plan=plan, recorder=self.staff,
            attendance=ActivityRecord.Attendance.PARTICIPATED, supplement="予定活動の対象日",
        )
        ActivityRecord.objects.filter(pk=planned.pk).update(
            created_at=timezone.make_aware(datetime.combine(self.today, time(12, 0)))
        )
        ActivityObservationRecord.objects.create(
            activity_record=planned, recorder=self.staff,
            record_category=ActivityObservationRecord.RecordCategory.REACTION,
            content="親予定日から導出する観察", publish_status=ActivityObservationRecord.PublishStatus.PRIVATE,
        )

        unplanned = ActivityRecord.objects.create(
            facility_user=self.user, activity_master=master, recorder=self.staff,
            attendance=ActivityRecord.Attendance.PARTICIPATED, supplement="予定外活動の作成日",
        )
        ActivityRecord.objects.filter(pk=unplanned.pk).update(
            created_at=timezone.make_aware(datetime.combine(target_date, time(13, 0)))
        )

        insight = OtherRecord.objects.create(
            record_category=OtherRecord.RecordCategory.OTHER,
            facility_user=self.user, recorder=self.staff, content="作成ローカル日付の気づき",
            publish_status=OtherRecord.PublishStatus.PRIVATE,
        )
        OtherRecord.objects.filter(pk=insight.pk).update(
            created_at=timezone.make_aware(datetime.combine(target_date, time(14, 0)))
        )

        response = self.client.get("/staff/user-records/", {
            "facility_user_id": self.user.pk, "target_date": target_date.isoformat(),
        })
        self.assertEqual(response.status_code, 200)
        returned_ids = {entry["record"].pk for entry in response.context["entries"]}
        self.assertIn(bath_record.pk, returned_ids)
        self.assertIn(planned.pk, returned_ids)
        self.assertIn(unplanned.pk, returned_ids)
        self.assertIn(insight.pk, returned_ids)
        self.assertTrue(any(entry["record"].content == "親予定日から導出する観察"
                            for entry in response.context["entries"]
                            if isinstance(entry["record"], ActivityObservationRecord)))
        self.assertEqual(self.user.end_date, self.today - timedelta(days=1))

        wrong_day = self.client.get("/staff/user-records/", {
            "facility_user_id": self.user.pk, "target_date": self.today.isoformat(),
        })
        self.assertEqual(wrong_day.status_code, 200)
        wrong_day_ids = {entry["record"].pk for entry in wrong_day.context["entries"]}
        self.assertNotIn(bath_record.pk, wrong_day_ids)
        self.assertNotIn(planned.pk, wrong_day_ids)
        self.assertNotIn(unplanned.pk, wrong_day_ids)
        self.assertNotIn(insight.pk, wrong_day_ids)
        self.assertFalse(any(entry["record"].content == "親予定日から導出する観察"
                             for entry in wrong_day.context["entries"]
                             if isinstance(entry["record"], ActivityObservationRecord)))

    def test_timed_records_are_newest_first_and_untimed_records_have_no_fake_time(self):
        self._permission("WATER_RECORD", view="ALLOW")
        self._permission("BATH_RECORD", view="ALLOW")
        target_date = self._past_day()
        water_old = WaterRecord.objects.create(
            facility_user=self.user, recorded_by=self.staff, cup_count=1, cup_ml=150,
            created_at=timezone.make_aware(datetime.combine(target_date, time(8, 0))),
        )
        water_new = WaterRecord.objects.create(
            facility_user=self.user, recorded_by=self.staff, cup_count=2, cup_ml=150,
            created_at=timezone.make_aware(datetime.combine(target_date, time(15, 0))),
        )
        slot = BathSlot.objects.create(
            slot_number=1, start_time=time(9, 0), end_time=time(10, 0),
            slot_type=BathSlot.SlotType.AM,
        )
        plan = BathPlan.objects.create(target_date=target_date, bath_slot=slot, facility_user=self.user)
        untimed = BathRecord.objects.create(
            bath_plan=plan, recorded_by=self.staff,
            implementation_status=BathRecord.ImplementationStatus.NOT_PERFORMED,
            not_performed_reason="時刻指定なし記録",
            special_note_publish_status=BathRecord.PublishStatus.PRIVATE,
        )
        response = self.client.get("/staff/user-records/", {
            "facility_user_id": self.user.pk, "target_date": target_date.isoformat(),
        })
        self.assertEqual(response.status_code, 200)
        timed = response.context["timed_entries"]
        self.assertEqual([entry["record"].pk for entry in timed], [water_new.pk, water_old.pk])
        self.assertEqual(
            [timezone.localtime(entry["timestamp"]).strftime("%H:%M") for entry in timed],
            [timezone.localtime(water_new.created_at).strftime("%H:%M"),
             timezone.localtime(water_old.created_at).strftime("%H:%M")],
        )
        untimed_entries = response.context["untimed_entries"]
        self.assertEqual([entry["record"].pk for entry in untimed_entries], [untimed.pk])
        self.assertIsNone(untimed_entries[0]["timestamp"])
        self.assertEqual(untimed_entries[0]["timestamp_text"], "")
        self.assertEqual(untimed_entries[0]["timestamp_label"], "")

    def test_get_does_not_change_record_or_audit_counts_or_timestamps(self):
        self._permission("WATER_RECORD", view="ALLOW")
        target_date = self._past_day()
        slot = BathSlot.objects.create(
            slot_number=1, start_time=time(9, 0), end_time=time(10, 0),
            slot_type=BathSlot.SlotType.AM,
        )
        bath_plan = BathPlan.objects.create(target_date=target_date, bath_slot=slot, facility_user=self.user)
        bath_record = BathRecord.objects.create(
            bath_plan=bath_plan, recorded_by=self.staff,
            implementation_status=BathRecord.ImplementationStatus.NOT_PERFORMED,
            not_performed_reason="更新日時比較",
            special_note_publish_status=BathRecord.PublishStatus.PRIVATE,
        )
        record = WaterRecord.objects.create(
            facility_user=self.user, recorded_by=self.staff, cup_count=1, cup_ml=200,
            created_at=timezone.make_aware(datetime.combine(target_date, time(10, 0))),
        )
        tracked_models = (
            HealthRecord, HealthMeasurementRecord, BathRecord, MealRecord, WaterRecord,
            ActivityRecord, ActivityObservationRecord, OtherRecord, OperationHistory, SystemLog,
        )
        before_counts = {model: model.objects.count() for model in tracked_models}
        before_record = WaterRecord.objects.get(pk=record.pk)
        before_values = (before_record.created_at, before_record.cup_count)
        before_bath_updated_at = BathRecord.objects.get(pk=bath_record.pk).updated_at
        before_audit = list(OperationHistory.objects.values_list("pk", "operated_at"))
        before_logs = list(SystemLog.objects.values_list("pk", "occurred_at"))

        response = self.client.get("/staff/user-records/", {
            "facility_user_id": self.user.pk, "target_date": target_date.isoformat(),
        })

        self.assertEqual(response.status_code, 200)
        self.assertEqual({model: model.objects.count() for model in tracked_models}, before_counts)
        after_record = WaterRecord.objects.get(pk=record.pk)
        self.assertEqual((after_record.created_at, after_record.cup_count), before_values)
        self.assertEqual(BathRecord.objects.get(pk=bath_record.pk).updated_at, before_bath_updated_at)
        self.assertEqual(list(OperationHistory.objects.values_list("pk", "operated_at")), before_audit)
        self.assertEqual(list(SystemLog.objects.values_list("pk", "occurred_at")), before_logs)


class A1TodayFacilityUsersTests(TestCase):
    def setUp(self):
        self.today = timezone.localdate()
        self.role = PermissionRole.objects.create(
            role_name="A-1本日の利用者一覧試験",
            target_account_group=PermissionRole.AccountGroup.STAFF,
            status=PermissionRole.Status.ENABLED,
        )
        self.staff = SystemUser.objects.create_user(
            login_identifier="PA-A1TODAYUSERS",
            password="A1-Today-Users-Test-Password-1!",
            permission_role=self.role,
            full_name="A-1試験職員",
            account_type=SystemUser.AccountType.STAFF,
            account_status=SystemUser.AccountStatus.ENABLED,
            credential_status=SystemUser.CredentialStatus.REGULAR,
        )
        FunctionPermission.objects.create(
            permission_role=self.role,
            business_function="HEALTH_RECORD",
            view_permission=FunctionPermission.PermissionValue.ALLOW,
            create_permission=FunctionPermission.PermissionValue.DENY,
            edit_permission=FunctionPermission.PermissionValue.DENY,
            delete_permission=FunctionPermission.PermissionValue.DENY,
            confirm_permission=FunctionPermission.PermissionValue.DENY,
            publish_permission=FunctionPermission.PermissionValue.DENY,
            manage_permission=FunctionPermission.PermissionValue.NOT_APPLICABLE,
        )
        self.basic = self._resident("山田　デモ子", "ヤマダ　デモコ")
        self.extra = self._resident("青木　デモ男", "アオキ　デモオ")
        self.other = self._resident("西川　デモ子", "ニシカワ　デモコ")
        self.ended = self._resident(
            "加藤　デモ男", "カトウ　デモオ", end_date=self.today - timedelta(days=1),
        )
        self.client.force_login(self.staff)

    def _resident(self, full_name, name_kana, *, end_date=None):
        start_date = self.today - timedelta(days=40) if end_date else self.today
        return FacilityUser.objects.create(
            full_name=full_name,
            name_kana=name_kana,
            care_level=FacilityUser.CareLevel.CARE_1,
            start_date=start_date,
            end_date=end_date,
        )

    def test_default_list_contains_only_basic_and_additional_visits_in_kana_order(self):
        statuses = {
            self.basic.pk: "基本利用",
            self.extra.pk: "追加利用",
            self.other.pk: "来所予定なし",
            self.ended.pk: "基本利用",
        }
        with patch("core.views.derive_daily_visit", side_effect=lambda user, _day: SimpleNamespace(
                status=statuses[user.pk])):
            response = self.client.get("/staff/today/")

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, self.basic.full_name)
        self.assertContains(response, self.extra.full_name)
        self.assertNotContains(response, self.other.full_name)
        self.assertNotContains(response, self.ended.full_name)
        self.assertLess(response.content.index(self.extra.full_name.encode()),
                        response.content.index(self.basic.full_name.encode()))
        for shortcut in ("健康", "水分＋", "気づき", "写真"):
            self.assertContains(response, shortcut)

    def test_search_finds_other_active_residents_by_name_or_kana_and_empty_schedule_stays_empty(self):
        statuses = {user.pk: "来所予定なし" for user in (self.basic, self.extra, self.other, self.ended)}
        with patch("core.views.derive_daily_visit", side_effect=lambda user, _day: SimpleNamespace(
                status=statuses[user.pk])):
            initial = self.client.get("/staff/today/")
            by_kana = self.client.get("/staff/today/", {"q": "ニシカワ"})
            by_name = self.client.get("/staff/today/", {"q": "青木"})
            all_matching = self.client.get("/staff/today/", {"q": "デモ"})

        self.assertEqual(initial.status_code, 200)
        self.assertNotContains(initial, self.basic.full_name)
        self.assertContains(initial, "本日の来所予定者はいません")
        self.assertNotContains(initial, self.extra.full_name)
        self.assertNotContains(initial, self.other.full_name)
        self.assertContains(by_kana, self.other.full_name)
        self.assertNotContains(by_kana, self.basic.full_name)
        self.assertContains(by_name, self.extra.full_name)
        self.assertNotContains(by_name, self.ended.full_name)
        for resident in (self.extra, self.basic, self.other):
            self.assertContains(all_matching, resident.full_name)
        self.assertNotContains(all_matching, self.ended.full_name)
        self.assertLess(all_matching.content.index(self.extra.full_name.encode()),
                        all_matching.content.index(self.other.full_name.encode()))
        self.assertLess(all_matching.content.index(self.other.full_name.encode()),
                        all_matching.content.index(self.basic.full_name.encode()))
