# Generated manually to match Django 4.2 schema for ai_whale.AIWhaleGenerativeUIPublication

from django.db import migrations, models


class Migration(migrations.Migration):
    initial = True

    dependencies = []

    operations = [
        migrations.CreateModel(
            name="AIWhaleGenerativeUIPublication",
            fields=[
                ("publication_id", models.CharField(max_length=64, primary_key=True, serialize=False)),
                ("tenant_id", models.CharField(blank=True, default="", max_length=64)),
                ("session_code", models.CharField(max_length=128)),
                ("username", models.CharField(max_length=64)),
                ("bk_biz_id", models.IntegerField(blank=True, null=True)),
                ("turn_id", models.CharField(blank=True, default="", max_length=128)),
                ("assistant_message_id", models.CharField(blank=True, default="", max_length=128)),
                ("sequence", models.PositiveSmallIntegerField(default=0)),
                (
                    "status",
                    models.CharField(
                        choices=[("staged", "Staged"), ("bound", "Bound")],
                        default="staged",
                        max_length=16,
                    ),
                ),
                ("source_alert_id", models.CharField(blank=True, default="", max_length=64)),
                ("contract_version", models.CharField(default="0.1.3", max_length=32)),
                ("card_type", models.CharField(max_length=64)),
                ("component", models.CharField(max_length=128)),
                ("block_id", models.CharField(blank=True, default="", max_length=128)),
                ("content_digest", models.CharField(blank=True, default="", max_length=64)),
                ("title", models.CharField(blank=True, default="", max_length=200)),
                ("spec", models.JSONField(default=dict)),
                ("fallback_text", models.TextField(blank=True, default="")),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
            ],
            options={
                "db_table": "ai_whale_generative_ui_publication",
                "indexes": [
                    models.Index(
                        fields=["username", "session_code", "status", "created_at"],
                        name="whale_genui_sess_stat_idx",
                    ),
                    models.Index(
                        fields=["username", "session_code", "bk_biz_id", "status", "created_at"],
                        name="whale_genui_biz_stat_idx",
                    ),
                    models.Index(
                        fields=["turn_id", "content_digest"],
                        name="whale_genui_turn_dig_idx",
                    ),
                ],
            },
        ),
    ]
