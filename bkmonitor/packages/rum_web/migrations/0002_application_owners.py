from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("rum_web", "0001_initial"),
    ]

    operations = [
        migrations.AddField(
            model_name="application",
            name="owners",
            field=models.JSONField("负责人列表", blank=True, default=list),
        ),
    ]
