from django.db import migrations, models
import django.utils.timezone


class Migration(migrations.Migration):
    dependencies = [
        ("metadata", "0290_merge_metric_doris_uptimecheck"),
    ]

    operations = [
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
                ("marked_at", models.DateTimeField(default=django.utils.timezone.now)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("finished_at", models.DateTimeField(null=True)),
                ("attempts", models.PositiveIntegerField(default=0)),
                ("next_retry_at", models.DateTimeField(null=True)),
                ("last_error", models.CharField(default="", max_length=128)),
                ("last_delete_at", models.DateTimeField(null=True)),
                ("last_reallocate_at", models.DateTimeField(null=True)),
            ],
            options={
                "unique_together": {("bk_tenant_id", "cluster_id", "index_name")},
                "indexes": [
                    models.Index(fields=["cluster_id", "status", "operation", "marked_at"], name="es_op_queue"),
                    models.Index(fields=["cluster_id", "last_delete_at"], name="es_op_delete"),
                    models.Index(fields=["cluster_id", "last_reallocate_at"], name="es_op_reallocate"),
                ],
                "constraints": [],
            },
        ),
    ]
