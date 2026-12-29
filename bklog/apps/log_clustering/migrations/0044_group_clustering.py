from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("log_clustering", "0043_clustering_runtime_source")]

    operations = [
        migrations.AddField(
            model_name="clusteringconfig",
            name="is_group",
            field=models.BooleanField(db_index=True, default=False, verbose_name="是否索引组"),
        ),
        migrations.AddField(
            model_name="signaturestrategysettings",
            name="remark_id",
            field=models.IntegerField(db_index=True, default=0, verbose_name="备注ID"),
        ),
        migrations.AddField(
            model_name="signaturestrategysettings",
            name="notice_group_id",
            field=models.IntegerField(default=0, verbose_name="通知组ID"),
        ),
        migrations.AddIndex(
            model_name="signaturestrategysettings",
            index=models.Index(fields=["index_set_id", "strategy_type", "remark_id"], name="clustering_group_strategy"),
        ),
    ]
