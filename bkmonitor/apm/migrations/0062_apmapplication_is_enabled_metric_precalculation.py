from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("apm", "0061_activeprofilingexecution_source_task_id")]

    operations = [
        migrations.AddField(
            model_name="apmapplication",
            name="is_enabled_metric_precalculation",
            field=models.BooleanField(default=False, verbose_name="是否开启指标预计算"),
        ),
    ]
