from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("apm", "0061_activeprofilingexecution_source_task_id")]

    operations = [
        migrations.CreateModel(
            name="MetricRollupBinding",
            fields=[
                ("application_id", models.BigIntegerField(primary_key=True, serialize=False)),
                ("bk_tenant_id", models.CharField(max_length=64)),
                ("bk_biz_id", models.IntegerField()),
                ("app_name", models.CharField(max_length=50)),
                ("cluster_id", models.PositiveIntegerField()),
                ("enabled", models.BooleanField(default=True)),
                ("bk_data_id", models.PositiveIntegerField(null=True)),
                ("source_table_id", models.CharField(default="", max_length=128)),
                ("available_from", models.BigIntegerField(null=True)),
                ("publish_pending", models.BooleanField(default=False)),
                ("raw_table_id", models.CharField(default="", max_length=128)),
                ("aggregate_table_id", models.CharField(default="", max_length=128)),
                ("started_at", models.DateTimeField(null=True)),
                ("next_check", models.DateTimeField(db_index=True, null=True)),
                ("status", models.CharField(default="waiting_for_metric", max_length=128)),
            ],
        ),
    ]
