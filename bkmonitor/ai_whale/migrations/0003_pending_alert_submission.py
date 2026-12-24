from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("ai_whale", "0002_generative_ui_query_context")]

    operations = [
        migrations.CreateModel(
            name="AIWhalePendingAlertSubmission",
            fields=[
                ("scope_digest", models.CharField(max_length=64, primary_key=True, serialize=False)),
                ("request_key", models.CharField(max_length=64)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
            ],
            options={"db_table": "ai_whale_pending_alert_submission"},
        )
    ]
