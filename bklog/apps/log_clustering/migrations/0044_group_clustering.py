from copy import copy

from django.db import migrations, models


class AddFieldWithDatabaseDefault(migrations.AddField):
    def database_forwards(self, app_label, schema_editor, from_state, to_state):
        if schema_editor.connection.vendor == "mysql":
            # Django 4.2 默认在 ADD COLUMN 后删除默认值。滚动升级和应用回滚时，
            # 旧实例的 INSERT 不包含这些非空列，需从建列起就保留 DEFAULT 0。
            # 只覆盖本次操作的行为，沿用原编辑器的延迟索引队列。
            schema_editor = copy(schema_editor)
            schema_editor.skip_default_on_alter = lambda field: True
        super().database_forwards(app_label, schema_editor, from_state, to_state)


class Migration(migrations.Migration):
    dependencies = [("log_clustering", "0043_clustering_runtime_source")]

    operations = [
        AddFieldWithDatabaseDefault(
            model_name="clusteringconfig",
            name="is_group",
            field=models.BooleanField(db_index=True, default=False, verbose_name="是否索引组"),
        ),
        AddFieldWithDatabaseDefault(
            model_name="signaturestrategysettings",
            name="remark_id",
            field=models.IntegerField(db_index=True, default=0, verbose_name="备注ID"),
        ),
        AddFieldWithDatabaseDefault(
            model_name="signaturestrategysettings",
            name="notice_group_id",
            field=models.IntegerField(default=0, verbose_name="通知组ID"),
        ),
        migrations.AddIndex(
            model_name="signaturestrategysettings",
            index=models.Index(fields=["index_set_id", "strategy_type", "remark_id"], name="clustering_group_strategy"),
        ),
    ]
