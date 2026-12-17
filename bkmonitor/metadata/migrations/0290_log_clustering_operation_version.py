from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("metadata", "0289_uptimecheck_time_series")]

    operations = [
        migrations.AddField(
            model_name="logclusteringsinkconfig",
            name="operation_version",
            field=models.PositiveBigIntegerField(default=0, verbose_name="聚类操作版本"),
        ),
    ]
