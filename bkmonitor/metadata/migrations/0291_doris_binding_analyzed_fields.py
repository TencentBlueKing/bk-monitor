from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("metadata", "0290_merge_metric_doris_uptimecheck")]

    operations = [
        migrations.AddField(
            model_name="dorisstoragebindingconfig",
            name="analyzed_fields",
            field=models.JSONField(default=list, verbose_name="分词字段"),
        ),
    ]
