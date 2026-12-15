from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("log_databus", "0055_remove_review_bkdata_data_id_schedule")]

    operations = [
        migrations.AddField(
            model_name="bcsrule",
            name="bk_app_code",
            field=models.CharField(blank=True, default="", max_length=64, verbose_name="接入的来源APP"),
        ),
        migrations.AddField(
            model_name="bcsrule",
            name="bk_biz_id",
            field=models.BigIntegerField(null=True, verbose_name="业务ID"),
        ),
        migrations.AddField(
            model_name="bcsrule",
            name="bcs_cluster_id",
            field=models.CharField(blank=True, default="", max_length=128, verbose_name="bcs集群ID"),
        ),
    ]
