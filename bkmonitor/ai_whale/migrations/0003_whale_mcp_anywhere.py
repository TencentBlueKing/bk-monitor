import uuid

from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("ai_whale", "0002_generative_ui_query_context")]

    operations = [
        migrations.CreateModel(
            name="WhaleSessionBinding",
            fields=[
                ("id", models.BigAutoField(primary_key=True, serialize=False)),
                ("tenant_id", models.CharField(max_length=64)),
                ("username", models.CharField(max_length=64)),
                ("bk_biz_id", models.IntegerField()),
                ("session_code", models.CharField(max_length=128, unique=True)),
                (
                    "source",
                    models.CharField(
                        choices=[("web", "Web"), ("mcp", "MCP"), ("legacy", "Legacy")],
                        default="mcp",
                        max_length=16,
                    ),
                ),
                (
                    "state",
                    models.CharField(
                        choices=[
                            ("idle", "Idle"),
                            ("web_pending", "Web Pending"),
                            ("running", "Running"),
                            ("stopping", "Stopping"),
                            ("reconciling", "Reconciling"),
                        ],
                        default="idle",
                        max_length=24,
                    ),
                ),
                ("active_request_id", models.UUIDField(blank=True, null=True)),
                ("active_turn_id", models.CharField(blank=True, default="", max_length=128)),
                ("active_message_id", models.CharField(blank=True, default="", max_length=128)),
                ("lease_token", models.UUIDField(blank=True, null=True)),
                ("generation", models.PositiveBigIntegerField(default=0)),
                ("heartbeat_at", models.DateTimeField(blank=True, null=True)),
                ("lease_until", models.DateTimeField(blank=True, null=True)),
                ("cancel_requested_at", models.DateTimeField(blank=True, null=True)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
            ],
            options={
                "db_table": "ai_whale_session_binding",
            },
        ),
        migrations.AddIndex(
            model_name="whalesessionbinding",
            index=models.Index(
                fields=["tenant_id", "username", "bk_biz_id", "updated_at"],
                name="whale_bind_owner_biz_idx",
            ),
        ),
        migrations.AddIndex(
            model_name="whalesessionbinding",
            index=models.Index(
                fields=["state", "lease_until"],
                name="whale_bind_state_lease_idx",
            ),
        ),
        migrations.CreateModel(
            name="WhaleMCPRun",
            fields=[
                ("request_id", models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                ("tenant_id", models.CharField(max_length=64)),
                ("username", models.CharField(max_length=64)),
                ("bk_biz_id", models.IntegerField()),
                ("session_code", models.CharField(max_length=128)),
                ("idempotency_digest", models.CharField(max_length=64, unique=True)),
                ("input_digest", models.CharField(max_length=64)),
                ("turn_id", models.CharField(blank=True, default="", max_length=128)),
                ("user_message_id", models.CharField(blank=True, default="", max_length=128)),
                ("assistant_message_id", models.CharField(blank=True, default="", max_length=128)),
                (
                    "status",
                    models.CharField(
                        choices=[
                            ("initializing", "Initializing"),
                            ("queued", "Queued"),
                            ("running", "Running"),
                            ("stopping", "Stopping"),
                            ("reconciling", "Reconciling"),
                            ("succeeded", "Succeeded"),
                            ("failed", "Failed"),
                            ("cancelled", "Cancelled"),
                            ("timed_out", "Timed Out"),
                            ("needs_web", "Needs Web"),
                        ],
                        default="initializing",
                        max_length=24,
                    ),
                ),
                ("lease_token", models.UUIDField(blank=True, null=True)),
                ("generation", models.PositiveBigIntegerField(default=0)),
                ("dispatch_attempts", models.PositiveIntegerField(default=0)),
                ("next_dispatch_at", models.DateTimeField(blank=True, null=True)),
                ("last_dispatched_at", models.DateTimeField(blank=True, null=True)),
                ("started_at", models.DateTimeField(blank=True, null=True)),
                ("heartbeat_at", models.DateTimeField(blank=True, null=True)),
                ("lease_until", models.DateTimeField(blank=True, null=True)),
                ("cancel_requested_at", models.DateTimeField(blank=True, null=True)),
                ("finished_at", models.DateTimeField(blank=True, null=True)),
                ("deadline_at", models.DateTimeField()),
                ("expires_at", models.DateTimeField()),
                ("progress", models.JSONField(default=dict)),
                ("error_code", models.CharField(blank=True, default="", max_length=64)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
            ],
            options={
                "db_table": "ai_whale_mcp_run",
            },
        ),
        migrations.AddIndex(
            model_name="whalemcprun",
            index=models.Index(
                fields=["tenant_id", "username", "session_code", "created_at"],
                name="whale_run_owner_sess_idx",
            ),
        ),
        migrations.AddIndex(
            model_name="whalemcprun",
            index=models.Index(
                fields=["status", "next_dispatch_at"],
                name="whale_run_dispatch_idx",
            ),
        ),
        migrations.AddIndex(
            model_name="whalemcprun",
            index=models.Index(
                fields=["status", "lease_until"],
                name="whale_run_lease_idx",
            ),
        ),
        migrations.AddIndex(
            model_name="whalemcprun",
            index=models.Index(
                fields=["expires_at"],
                name="whale_run_expires_idx",
            ),
        ),
    ]
