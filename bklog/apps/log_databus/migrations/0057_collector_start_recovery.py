from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("log_databus", "0056_bcs_rule_owner")]

    operations = [
        migrations.CreateModel(
            name="CollectorStartRecovery",
            fields=[
                ("id", models.AutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("collector_config_id", models.IntegerField(db_index=True)),
                ("bk_tenant_id", models.CharField(default="", max_length=255)),
                ("action", models.CharField(max_length=32)),
                ("payload", models.JSONField()),
                ("retry_at", models.DateTimeField(db_index=True, null=True)),
            ],
        ),
    ]
