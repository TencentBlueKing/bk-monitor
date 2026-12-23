from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("metadata", "0290_merge_metric_doris_uptimecheck")]

    operations = [
        migrations.AddField(
            model_name="metricdorispipeline",
            name="query_route",
            field=models.JSONField(null=True),
        ),
    ]
