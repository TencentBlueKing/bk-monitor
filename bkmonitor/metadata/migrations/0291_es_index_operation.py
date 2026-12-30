from django.db import migrations, models
import django.utils.timezone
import metadata.models.es_index_operation


class Migration(migrations.Migration):
    dependencies = [
        ("metadata", "0290_merge_metric_doris_uptimecheck"),
    ]

    operations = [
        migrations.CreateModel(
            name="ESIndexMaintenancePolicy",
            fields=[
                ("id", models.BigAutoField(primary_key=True, serialize=False)),
                ("bk_tenant_id", models.CharField(blank=True, default="", max_length=64)),
                ("cluster_id", models.BigIntegerField(default=0)),
                ("enabled", models.BooleanField(null=True)),
                ("paused", models.BooleanField(null=True)),
                ("plan_ahead_days", models.PositiveIntegerField(null=True)),
                ("execution_mode", models.CharField(max_length=16, null=True)),
                ("max_concurrency", models.PositiveIntegerField(null=True)),
                ("time_windows", models.JSONField(null=True)),
                ("delete_config", models.JSONField(default=dict)),
                ("warm_config", models.JSONField(default=dict)),
                ("description", models.TextField(blank=True, default="")),
                ("create_time", models.DateTimeField(auto_now_add=True)),
                ("update_time", models.DateTimeField(auto_now=True)),
            ],
            options={
                "unique_together": {("bk_tenant_id", "cluster_id")},
                "indexes": [],
                "constraints": [],
            },
        ),
        migrations.CreateModel(
            name="ESIndexOperation",
            fields=[
                ("id", models.BigAutoField(primary_key=True, serialize=False)),
                ("bk_tenant_id", models.CharField(max_length=256)),
                ("cluster_id", models.BigIntegerField()),
                ("table_id", models.CharField(max_length=128)),
                ("index_name", models.CharField(max_length=255)),
                ("operation", models.CharField(max_length=16)),
                ("reason", models.CharField(max_length=24)),
                ("status", models.CharField(default="PENDING", max_length=16)),
                ("plan_date", models.DateField(default=metadata.models.es_index_operation.local_day)),
                ("scheduled_at", models.DateTimeField(default=django.utils.timezone.now)),
                ("index_size_bytes", models.BigIntegerField(null=True)),
                ("shard_count", models.PositiveIntegerField(null=True)),
                ("marked_at", models.DateTimeField(default=django.utils.timezone.now)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("started_at", models.DateTimeField(null=True)),
                ("submitted_at", models.DateTimeField(null=True)),
                ("next_check_at", models.DateTimeField(null=True)),
                ("execution_policy", models.CharField(default="completion", max_length=16)),
                ("target", models.JSONField(default=dict)),
                ("finished_at", models.DateTimeField(null=True)),
                ("attempts", models.PositiveIntegerField(default=0)),
                ("next_retry_at", models.DateTimeField(null=True)),
                ("last_error", models.CharField(default="", max_length=128)),
            ],
            options={
                "unique_together": {("bk_tenant_id", "cluster_id", "index_name", "plan_date", "operation")},
                "indexes": [
                    models.Index(
                        fields=["cluster_id", "status", "operation", "plan_date", "scheduled_at"], name="es_op_queue"
                    ),
                    models.Index(fields=["cluster_id", "status", "next_check_at"], name="es_op_confirm"),
                    models.Index(fields=["cluster_id", "operation", "submitted_at"], name="es_op_submit"),
                ],
                "constraints": [],
            },
        ),
    ]
