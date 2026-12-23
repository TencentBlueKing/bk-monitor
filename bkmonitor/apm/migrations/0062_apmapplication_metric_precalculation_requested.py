from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("apm", "0061_activeprofilingexecution_source_task_id")]

    operations = [
        migrations.AddField(
            model_name="apmapplication",
            name="metric_precalculation_requested",
            field=models.BooleanField(default=False, verbose_name="是否申请指标预计算"),
        ),
    ]
