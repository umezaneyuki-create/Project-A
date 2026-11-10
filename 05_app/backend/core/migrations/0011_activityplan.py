# Generated for No.6 活動予定.
import django.db.models.deletion
import django.db.models.expressions
import django.db.models.functions.text
import django.db.models.lookups
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0010_activitymaster"),
    ]

    operations = [
        migrations.CreateModel(
            name="ActivityPlan",
            fields=[
                ("id", models.BigAutoField(primary_key=True, serialize=False, verbose_name="活動予定ID")),
                ("created_at", models.DateTimeField(auto_now_add=True, verbose_name="作成日時")),
                ("updated_at", models.DateTimeField(auto_now=True, verbose_name="更新日時")),
                ("target_date", models.DateField(verbose_name="実施予定日")),
                ("start_time", models.TimeField(blank=True, null=True, verbose_name="開始予定時刻")),
                ("end_time", models.TimeField(blank=True, null=True, verbose_name="終了予定時刻")),
                ("plan_description", models.TextField(blank=True, verbose_name="予定内容・説明")),
                ("place", models.TextField(default="施設内", verbose_name="実施場所")),
                ("notes", models.TextField(blank=True, verbose_name="備考")),
                ("activity_master", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="activity_plans", to="core.activitymaster", verbose_name="活動マスタID")),
                ("assigned_staff", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name="assigned_activity_plans", to="core.systemuser", verbose_name="担当職員ID")),
            ],
            options={
                "verbose_name": "活動予定",
                "verbose_name_plural": "活動予定",
                "constraints": [
                    models.CheckConstraint(condition=models.Q(models.Q(("end_time__isnull", True), ("start_time__isnull", True)), models.Q(("end_time__gt", models.F("start_time")), ("end_time__isnull", False), ("start_time__isnull", False)), _connector="OR"), name="core_activity_plan_time_pair"),
                    models.CheckConstraint(condition=django.db.models.expressions.NegatedExpression(django.db.models.lookups.Exact(django.db.models.functions.text.Trim("place"), models.Value(""))), name="core_activity_plan_place_nonblank"),
                ],
            },
        ),
    ]
