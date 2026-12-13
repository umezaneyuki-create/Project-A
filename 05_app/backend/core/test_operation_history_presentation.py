from django.test import SimpleTestCase

from core.services.operation_history_presentation import (
    ENTITY_DISPLAY_CHOICES,
    ENTITY_PRESENTATION_MODELS,
    build_change_presentation,
    entity_display_name,
)


class OperationHistoryPresentationTests(SimpleTestCase):
    def test_known_entity_uses_japanese_model_name_and_keeps_number(self):
        self.assertEqual(entity_display_name("No.2"), "No.2 権限ロール")
        self.assertEqual(entity_display_name("No.41"), "No.41")

    def test_all_current_entity_choices_are_named_and_retired_numbers_stay_numeric(self):
        choices = dict(ENTITY_DISPLAY_CHOICES)
        active_numbers = set(range(1, 11)) | set(range(16, 36)) | {37, 38, 39, 40}
        retired_numbers = set(range(11, 16)) | {36}

        self.assertEqual(set(choices), {f"No.{number}" for number in range(1, 41)})
        self.assertEqual(set(ENTITY_PRESENTATION_MODELS), {f"No.{number}" for number in active_numbers})
        for entity in ENTITY_PRESENTATION_MODELS:
            self.assertTrue(choices[entity].startswith(f"{entity} "))
        for number in retired_numbers:
            entity = f"No.{number}"
            self.assertEqual(choices[entity], entity)

    def test_registration_and_deletion_show_saved_snapshots(self):
        created = build_change_presentation("No.2", "登録", {
            "before": None,
            "after": {"role_name": "閲覧担当", "description": ""},
        })
        deleted = build_change_presentation("No.2", "削除", {
            "before": {"role_name": "旧ロール"},
            "after": None,
        })

        self.assertEqual(created["mode"], "snapshot")
        self.assertEqual(created["rows"][0], {"label": "権限ロール名", "value": "閲覧担当"})
        self.assertEqual(created["rows"][1]["value"], "空欄（空文字列）")
        self.assertEqual(deleted["heading"], "削除前に保存されていた内容")
        self.assertEqual(deleted["rows"][0]["value"], "旧ロール")

    def test_update_keeps_null_blank_and_missing_values_distinct(self):
        result = build_change_presentation("No.2", "変更", {
            "before": {"role_name": "旧名称", "description": "", "status": None},
            "after": {"role_name": "新名称", "status": "有効", "target_account_group": "職員系"},
        })
        rows = {row["label"]: row for row in result["rows"]}

        self.assertEqual(rows["権限ロール名"]["before"], "旧名称")
        self.assertEqual(rows["権限ロール名"]["after"], "新名称")
        self.assertEqual(rows["権限ロール説明"]["before"], "空欄（空文字列）")
        self.assertEqual(rows["権限ロール説明"]["after"], "記録なし（キーなし）")
        self.assertEqual(rows["有効状態"]["before"], "null（JSON null）")

    def test_unknown_snapshot_shape_falls_back_to_json(self):
        self.assertIsNone(build_change_presentation("No.2", "変更", {"patch": ["unrecognized"]}))
