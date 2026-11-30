from datetime import datetime, time, timedelta
from types import SimpleNamespace
from unittest.mock import patch

from django.test import TestCase
from django.utils import timezone

from .services.a1_user_records import record_sections_for_display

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
        self.assertContains(self.client.get("/staff/today/"), '<a href="/staff/user-records/">利用者別記録（当日・過去）</a>', html=True)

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
        self.assertContains(response, "健康記録（確定値）")
        self.assertContains(response, "健康測定履歴")
        self.assertNotContains(response, "No.16")
        self.assertNotContains(response, "No.17")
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
        section = response.context["record_sections"][0]
        self.assertEqual(section["key"], "activity")
        self.assertEqual(section["label"], "活動観察")
        self.assertEqual([entry["record_type"] for entry in section["entries"]], ["observation"])

        filtered = self.client.get("/staff/user-records/", {
            "facility_user_id": self.user.pk,
            "target_date": self.today.isoformat(),
            "record_type": "observation",
        })
        self.assertEqual(filtered.status_code, 200)
        self.assertContains(filtered, "閲覧可能な観察内容")
        self.assertNotContains(filtered, "親活動秘密")
        self.assertNotContains(filtered, "親の補足秘密")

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
        parent = ActivityRecord.objects.filter(facility_user=self.user).first()
        ActivityObservationRecord.objects.create(
            activity_record=parent, recorder=self.staff,
            record_category=ActivityObservationRecord.RecordCategory.REACTION,
            content="活動観察権限外の秘密",
            publish_status=ActivityObservationRecord.PublishStatus.PRIVATE,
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
        self.assertNotContains(allowed_activity, "活動観察権限外の秘密")
        self.assertNotContains(allowed_activity, "ur-observations")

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

    def test_activity_name_is_a_dynamic_display_detail_without_repeating_activity_title(self):
        self._permission("ACTIVITY_RECORD", view="ALLOW")
        target_date = self._past_day()
        master = ActivityMaster.objects.create(
            activity_name="音楽鑑賞", activity_category=ActivityMaster.Category.MUSIC,
        )
        activity = ActivityRecord.objects.create(
            facility_user=self.user, activity_master=master, recorder=self.staff,
            attendance=ActivityRecord.Attendance.PARTICIPATED, supplement="一緒に歌われた",
        )
        ActivityRecord.objects.filter(pk=activity.pk).update(
            created_at=timezone.make_aware(datetime.combine(target_date, time(14, 0))),
        )
        response = self.client.get("/staff/user-records/", {
            "facility_user_id": self.user.pk, "target_date": target_date.isoformat(),
        })
        self.assertEqual(response.status_code, 200)
        entry = response.context["record_sections"][0]["entries"][0]
        self.assertEqual(entry["display_title"], "活動記録")
        self.assertIn(("活動名", "音楽鑑賞"), entry["details"])
        self.assertContains(response, "活動名")
        self.assertContains(response, "音楽鑑賞")
        self.assertNotContains(response, "活動記録（音楽鑑賞）")

    def test_activities_group_multiple_observations_by_parent_id_and_keep_independent_details(self):
        self._permission("ACTIVITY_RECORD", view="ALLOW")
        self._permission("ACTIVITY_OBSERVATION", view="ALLOW")
        target_date = self._past_day()
        master = ActivityMaster.objects.create(
            activity_name="同名の活動", activity_category=ActivityMaster.Category.OTHER,
        )
        first = ActivityRecord.objects.create(
            facility_user=self.user, activity_master=master, recorder=self.staff,
            attendance=ActivityRecord.Attendance.PARTICIPATED, supplement="  ",
        )
        second = ActivityRecord.objects.create(
            facility_user=self.user, activity_master=master, recorder=self.staff,
            attendance=ActivityRecord.Attendance.ABSENT, supplement="活動補足あり",
        )
        ActivityRecord.objects.filter(pk=first.pk).update(
            created_at=timezone.make_aware(datetime.combine(target_date, time(14, 0))),
        )
        ActivityRecord.objects.filter(pk=second.pk).update(
            created_at=timezone.make_aware(datetime.combine(target_date, time(13, 0))),
        )
        reaction = ActivityObservationRecord.objects.create(
            activity_record=first, recorder=self.staff,
            record_category=ActivityObservationRecord.RecordCategory.REACTION,
            content="反応記録A", publish_status=ActivityObservationRecord.PublishStatus.PRIVATE,
        )
        note = ActivityObservationRecord.objects.create(
            activity_record=first, recorder=self.staff,
            record_category=ActivityObservationRecord.RecordCategory.SPECIAL,
            content="特記事項記録B", publish_status=ActivityObservationRecord.PublishStatus.PRIVATE,
        )
        second_note = ActivityObservationRecord.objects.create(
            activity_record=second, recorder=self.staff,
            record_category=ActivityObservationRecord.RecordCategory.SPECIAL,
            content="別活動の特記事項", publish_status=ActivityObservationRecord.PublishStatus.PRIVATE,
        )
        ActivityObservationRecord.objects.filter(pk=reaction.pk).update(
            created_at=timezone.make_aware(datetime.combine(target_date, time(15, 0))),
        )
        ActivityObservationRecord.objects.filter(pk=note.pk).update(
            created_at=timezone.make_aware(datetime.combine(target_date, time(14, 30))),
        )
        ActivityObservationRecord.objects.filter(pk=second_note.pk).update(
            created_at=timezone.make_aware(datetime.combine(target_date, time(13, 30))),
        )
        other_user = FacilityUser.objects.create(
            full_name="別の観察対象者", name_kana="ベツノカンサツタイショウシャ",
            care_level=FacilityUser.CareLevel.CARE_1,
        )
        other_user_activity = ActivityRecord.objects.create(
            facility_user=other_user, activity_master=master, recorder=self.staff,
            attendance=ActivityRecord.Attendance.PARTICIPATED, supplement="別利用者の親情報",
        )
        ActivityRecord.objects.filter(pk=other_user_activity.pk).update(
            created_at=timezone.make_aware(datetime.combine(target_date, time(12, 0))),
        )
        ActivityObservationRecord.objects.create(
            activity_record=other_user_activity, recorder=self.staff,
            record_category=ActivityObservationRecord.RecordCategory.REACTION,
            content="別利用者の観察情報", publish_status=ActivityObservationRecord.PublishStatus.PRIVATE,
        )
        other_day = target_date - timedelta(days=1)
        other_day_activity = ActivityRecord.objects.create(
            facility_user=self.user, activity_master=master, recorder=self.staff,
            attendance=ActivityRecord.Attendance.PARTICIPATED, supplement="別日の親情報",
        )
        ActivityRecord.objects.filter(pk=other_day_activity.pk).update(
            created_at=timezone.make_aware(datetime.combine(other_day, time(12, 0))),
        )
        ActivityObservationRecord.objects.create(
            activity_record=other_day_activity, recorder=self.staff,
            record_category=ActivityObservationRecord.RecordCategory.SPECIAL,
            content="別日の観察情報", publish_status=ActivityObservationRecord.PublishStatus.PRIVATE,
        )

        response = self.client.get("/staff/user-records/", {
            "facility_user_id": self.user.pk, "target_date": target_date.isoformat(),
        })
        self.assertEqual(response.status_code, 200)
        section = response.context["record_sections"][0]
        self.assertEqual([item["record_type"] for item in section["entries"]], ["activity", "activity"])
        grouped = section["entries"]
        self.assertEqual([item["record"].pk for item in grouped], [first.pk, second.pk])
        self.assertEqual([item["record"].pk for item in grouped[0]["observations"]],
                         [reaction.pk, note.pk])
        self.assertEqual([item["record"].pk for item in grouped[1]["observations"]], [second_note.pk])
        self.assertEqual(grouped[0]["detail_url"],
                         f"/staff/activity-records/?date={target_date.isoformat()}&record_id={first.pk}")
        self.assertEqual(grouped[0]["observations"][0]["detail_url"],
                         f"/staff/activity-observations/?date={target_date.isoformat()}&record_id={reaction.pk}")
        # The flat, permission-filtered source list remains available to callers unchanged.
        self.assertEqual(sum(entry["record_type"] == "activity" for entry in response.context["entries"]), 2)
        self.assertEqual(sum(entry["record_type"] == "observation" for entry in response.context["entries"]), 3)
        self.assertContains(response, "活動観察")
        self.assertContains(response, "様子・反応")
        self.assertContains(response, "特記事項")
        self.assertContains(response, "反応記録A")
        self.assertContains(response, "特記事項記録B")
        self.assertContains(response, "別活動の特記事項")
        self.assertContains(response, "活動補足あり")
        self.assertNotContains(response, "別利用者の観察情報")
        self.assertNotContains(response, "別利用者の親情報")
        self.assertNotContains(response, "別日の観察情報")
        self.assertNotContains(response, "別日の親情報")
        self.assertEqual(response.content.decode().count("活動内容補足"), 1)
        self.assertEqual(response.content.decode().count("活動観察</h4>"), 2)
        self.assertEqual(response.content.decode().count("反応記録A"), 1)
        self.assertEqual(response.content.decode().count("特記事項記録B"), 1)

    def test_activity_without_observations_has_no_empty_observation_area_and_blank_supplement(self):
        self._permission("ACTIVITY_RECORD", view="ALLOW")
        self._permission("ACTIVITY_OBSERVATION", view="ALLOW")
        target_date = self._past_day()
        master = ActivityMaster.objects.create(
            activity_name="観察なし活動", activity_category=ActivityMaster.Category.OTHER,
        )
        activity = ActivityRecord.objects.create(
            facility_user=self.user, activity_master=master, recorder=self.staff,
            attendance=ActivityRecord.Attendance.PARTICIPATED, supplement=" \t ",
        )
        ActivityRecord.objects.filter(pk=activity.pk).update(
            created_at=timezone.make_aware(datetime.combine(target_date, time(10, 0))),
        )
        response = self.client.get("/staff/user-records/", {
            "facility_user_id": self.user.pk, "target_date": target_date.isoformat(),
        })
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "観察なし活動")
        self.assertNotContains(response, "ur-observations")
        self.assertNotContains(response, "活動内容補足")
        self.assertNotContains(response, "記録なし")
        activity_filter = self.client.get("/staff/user-records/", {
            "facility_user_id": self.user.pk, "target_date": target_date.isoformat(),
            "record_type": "activity",
        })
        self.assertEqual(activity_filter.status_code, 200)
        self.assertContains(activity_filter, "観察なし活動")
        self.assertNotContains(activity_filter, "ur-observations")
        observation_filter = self.client.get("/staff/user-records/", {
            "facility_user_id": self.user.pk, "target_date": target_date.isoformat(),
            "record_type": "observation",
        })
        self.assertEqual(observation_filter.status_code, 200)
        self.assertContains(observation_filter, "記録なし")

    def test_activity_and_observation_filters_keep_independent_query_boundaries(self):
        self._permission("ACTIVITY_RECORD", view="ALLOW")
        self._permission("ACTIVITY_OBSERVATION", view="ALLOW")
        target_date = self._past_day()
        master = ActivityMaster.objects.create(
            activity_name="検索境界活動", activity_category=ActivityMaster.Category.OTHER,
        )
        activity = ActivityRecord.objects.create(
            facility_user=self.user, activity_master=master, recorder=self.staff,
            attendance=ActivityRecord.Attendance.PARTICIPATED, supplement="親だけの内容",
        )
        ActivityRecord.objects.filter(pk=activity.pk).update(
            created_at=timezone.make_aware(datetime.combine(target_date, time(11, 0))),
        )
        observation = ActivityObservationRecord.objects.create(
            activity_record=activity, recorder=self.staff,
            record_category=ActivityObservationRecord.RecordCategory.REACTION,
            content="観察のみの内容", publish_status=ActivityObservationRecord.PublishStatus.PRIVATE,
        )
        activity_only = self.client.get("/staff/user-records/", {
            "facility_user_id": self.user.pk, "target_date": target_date.isoformat(),
            "record_type": "activity",
        })
        self.assertEqual(activity_only.status_code, 200)
        self.assertEqual([entry["record_type"] for entry in activity_only.context["entries"]], ["activity"])
        self.assertNotContains(activity_only, "観察のみの内容")

        observation_only = self.client.get("/staff/user-records/", {
            "facility_user_id": self.user.pk, "target_date": target_date.isoformat(),
            "record_type": "observation",
        })
        self.assertEqual(observation_only.status_code, 200)
        self.assertEqual([entry["record_type"] for entry in observation_only.context["entries"]], ["observation"])
        self.assertContains(observation_only, "観察のみの内容")
        self.assertNotContains(observation_only, "検索境界活動")
        self.assertNotContains(observation_only, "親だけの内容")
        self.assertEqual(observation_only.content.decode().count('class="ur-section-heading"'), 1)

    def test_authorized_empty_sections_show_empty_state_without_revealing_other_types(self):
        self._permission("HEALTH_RECORD", view="ALLOW")
        self._permission("WATER_RECORD", view="ALLOW")
        response = self.client.get("/staff/user-records/", {
            "facility_user_id": self.user.pk, "target_date": self._past_day().isoformat(),
        })
        self.assertEqual(response.status_code, 200)
        sections = response.context["record_sections"]
        self.assertEqual([section["key"] for section in sections], ["health", "water"])
        self.assertTrue(all(not section["has_records"] for section in sections))
        self.assertEqual(response.content.decode().count("記録なし"), 2)
        self.assertContains(response, "閲覧可能な記録はありません。")
        self.assertNotContains(response, "ur-section-bath")
        self.assertNotContains(response, "ur-section-meal")

    def test_individual_type_filter_limits_sections_and_preserves_insight_category_boundary(self):
        self._permission("HEALTH_RECORD", view="ALLOW")
        self._permission("OTHER_RECORD", view="ALLOW")
        target_date = self._past_day()
        health_insight = OtherRecord.objects.create(
            record_category=OtherRecord.RecordCategory.HEALTH,
            facility_user=self.user, recorder=self.staff, content="健康分類の閲覧可能記録",
            publish_status=OtherRecord.PublishStatus.PRIVATE,
        )
        other_insight = OtherRecord.objects.create(
            record_category=OtherRecord.RecordCategory.OTHER,
            facility_user=self.user, recorder=self.staff, content="その他分類の閲覧可能記録",
            publish_status=OtherRecord.PublishStatus.PRIVATE,
        )
        created_at = timezone.make_aware(datetime.combine(target_date, time(10, 0)))
        OtherRecord.objects.filter(pk__in=(health_insight.pk, other_insight.pk)).update(created_at=created_at)
        response = self.client.get("/staff/user-records/", {
            "facility_user_id": self.user.pk, "target_date": target_date.isoformat(),
            "record_type": "insight_health",
        })
        self.assertEqual(response.status_code, 200)
        self.assertEqual([section["key"] for section in response.context["record_sections"]], ["insight"])
        self.assertContains(response, "気づき（健康）")
        self.assertNotContains(response, "ur-section-health")
        self.assertContains(response, "健康分類の閲覧可能記録")
        self.assertNotContains(response, "その他分類の閲覧可能記録")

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

class A1UserRecordsVisualTests(TestCase):
    def _render(self, timed=(), untimed=(), **overrides):
        from datetime import date
        from django.template.loader import render_to_string
        user = SimpleNamespace(full_name="表示対象")
        entries = list(timed) + list(untimed)
        for entry in entries:
            record_type = entry["record_type"]
            entry.setdefault("section_key", {
                "health": "health", "bath": "bath", "meal": "meal", "water": "water",
                "activity": "activity", "observation": "observation",
                "insight_health": "insight", "insight_meal": "insight", "insight_other": "insight",
            }[record_type])
            entry.setdefault("display_title", entry.get("title", ""))
            entry.setdefault("display_kind", "")
        context = {"today": date(2026, 11, 21), "target_date": date(2026, 11, 21),
                   "selected_user": user, "has_search": True, "entries": entries,
                   "timed_entries": timed, "untimed_entries": untimed, "users": [], "type_choices": [],
                   "record_type": "all"}
        context.update(overrides)
        if not context["type_choices"] and not context.get("no_visible_types"):
            context["type_choices"] = [(key, key) for key in (
                "health", "bath", "meal", "water", "activity", "observation",
                "insight_health", "insight_meal", "insight_other",
            )]
        context["record_sections"] = record_sections_for_display(
            entries, context["type_choices"], context["record_type"],
        ) if context.get("has_search") and not context.get("no_visible_types") else []
        return render_to_string("core/a1_user_records.html", context)

    def test_title_zero_and_empty_values_in_both_groups(self):
        entry = {"record_type": "health", "record_type_label": "健康", "title": "健康記録（No.16 確定値）",
                 "display_title": "健康記録（確定値）", "display_kind": "health_confirmed",
                 "timestamp_label": "対象日", "timestamp": None, "details": [("確定体温", 0),
                 ("空欄A", None), ("空欄B", "")], "detail_url": "/example/"}
        timed = dict(entry, title="健康測定履歴（No.17）", display_title="健康測定履歴",
                     display_kind="health_measurement", timestamp=timezone.now(),
                     timestamp_text="2026-11-21 10:00")
        html = self._render([timed], [entry])
        self.assertIn("<title>利用者別記録（当日・過去） | Project A</title>", html)
        self.assertIn("<h1>利用者別記録（当日・過去）</h1>", html)
        self.assertEqual(html.count("0 ℃"), 2)
        self.assertNotIn("空欄A", html)
        self.assertNotIn("空欄B", html)
        self.assertIn("健康記録（確定値）", html)
        self.assertIn("健康測定履歴", html)
        self.assertNotIn("No.16", html)
        self.assertNotIn("No.17", html)
        self.assertLess(html.index("健康記録（確定値）"), html.index("健康測定履歴"))
        self.assertEqual(html.count('href="/example/"'), 2)

    def test_meal_portions_preserve_values_and_bar_width(self):
        for value, width in [("完食",100), ("9割",90), ("8割",80), ("7割",70), ("6割",60),
                             ("5割",50), ("4割",40), ("3割",30), ("2割",20), ("1割",10), ("0割",0),
                             ("提供なし",None), ("不明値",None)]:
            with self.subTest(value=value):
                entry = {"record_type":"meal", "record_type_label":"食事", "title":"食事記録",
                         "timestamp_label":"", "timestamp":None,
                         "details":[("主食摂取量",value),("副食摂取量","8割")], "detail_url":""}
                html = self._render(untimed=[entry])
                self.assertIn(f"<strong>{value}</strong>", html)
                self.assertIn("width:80%", html)
                if width is None:
                    self.assertEqual(html.count('class="ur-bar"'), 1)
                else:
                    self.assertIn(f"width:{width}%", html)
                    self.assertEqual(html.count('class="ur-bar"'), 2)
                self.assertNotIn('class="ur-detail"', html)

    def test_empty_states_are_distinct(self):
        self.assertNotIn("閲覧可能な記録はありません。", self._render(has_search=False))
        self.assertIn("閲覧可能な記録はありません。", self._render())
        self.assertIn("閲覧できる記録種別がありません。", self._render(no_visible_types=True))

    def test_sections_follow_fixed_order_and_keep_same_type_rows_in_input_order(self):
        rows = [
            {"record_type": "water", "title": "水分記録（No.20）", "display_title": "水分記録",
             "timestamp": timezone.now(), "details": [("特記事項", "新しい水分記録")]},
            {"record_type": "health", "title": "健康測定履歴（No.17）", "display_title": "健康測定履歴",
             "display_kind": "health_measurement", "timestamp": timezone.now(), "details": []},
            {"record_type": "activity", "title": "活動記録（季節の制作活動）", "display_title": "活動記録",
             "record": SimpleNamespace(pk=77), "timestamp": timezone.now(),
             "details": [("活動名", "季節の制作活動")]},
            {"record_type": "insight_health", "title": "気づき記録（健康）", "display_title": "気づき（健康）",
             "timestamp": timezone.now(), "details": [("記録内容", "健康の気づき")]},
            {"record_type": "health", "title": "健康記録（No.16 確定値）", "display_title": "健康記録（確定値）",
             "display_kind": "health_confirmed", "timestamp": None, "details": [("確定体温", 36.5)]},
            {"record_type": "water", "title": "水分記録（No.20）", "display_title": "水分記録",
             "timestamp": timezone.now() - timedelta(hours=1), "details": [("特記事項", "古い水分記録")]},
            {"record_type": "bath", "title": "入浴記録（No.18）", "display_title": "入浴記録",
             "timestamp": None, "details": [("実施状態", "実施")]},
            {"record_type": "meal", "title": "食事記録（昼食）", "display_title": "昼食",
             "timestamp": timezone.now(), "details": [("主食摂取量", "完食"), ("副食摂取量", "8割")]},
            {"record_type": "observation", "title": "活動観察（No.22）", "display_title": "活動観察",
             "record": SimpleNamespace(activity_record_id=77,
                 get_record_category_display=lambda: "様子・反応"),
             "timestamp": timezone.now(), "timestamp_text": "2026-11-21 10:00",
             "timestamp_label": "記録日時", "detail_url": "/observation/77/",
             "details": [("記録区分", "様子・反応"), ("記録内容", "活動への反応")]},
        ]
        allowed = [(key, key) for key in (
            "health", "bath", "meal", "water", "activity", "observation", "insight_health",
        )]
        html = self._render(timed=rows, type_choices=allowed)
        section_classes = [
            "ur-section-health", "ur-section-bath", "ur-section-meal", "ur-section-water",
            "ur-section-activity", "ur-section-insight",
        ]
        positions = [html.index(name) for name in section_classes]
        self.assertEqual(positions, sorted(positions))
        self.assertLess(html.index("健康記録（確定値）"), html.index("健康測定履歴"))
        self.assertLess(html.index("新しい水分記録"), html.index("古い水分記録"))
        self.assertNotIn("No.16", html)
        self.assertNotIn("No.17", html)
        self.assertNotIn("No.18", html)
        self.assertNotIn("No.20", html)
        self.assertNotIn("No.22", html)
        self.assertNotIn("時刻を確認できる記録", html)
        self.assertNotIn("時刻指定なし", html)
        self.assertIn("活動への反応", html)
        self.assertIn('href="/observation/77/"', html)

    def test_meal_rows_stack_vertically_on_all_viewports(self):
        css_path = __import__("pathlib").Path(__file__).parent / "static/core/staff-user-records/staff-user-records-theme.css"
        css = css_path.read_text(encoding="utf-8")
        self.assertIn(".user-records .ur-meal{grid-column:1/-1;display:grid", css)
        self.assertIn("grid-template-columns:minmax(6.5rem,8rem) minmax(0,1fr)", css)
        self.assertIn("@media(max-width:359px)", css)
        self.assertIn("grid-template-columns:minmax(0,1fr)", css)
