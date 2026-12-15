from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("ai_whale", "0001_initial")]

    operations = [
        migrations.AddField(
            model_name="aiwhalegenerativeuipublication",
            name="query_context",
            field=models.JSONField(default=dict),
        ),
    ]
