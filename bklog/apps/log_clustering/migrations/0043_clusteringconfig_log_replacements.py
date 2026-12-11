from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("log_clustering", "0042_remove_pattern_index"),
    ]

    operations = [
        migrations.AddField(
            model_name="clusteringconfig",
            name="log_replacements",
            field=models.JSONField(blank=True, default=list, verbose_name="聚类日志替换规则"),
        ),
    ]
