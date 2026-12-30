from django.db import migrations


def restore_group_column_defaults(apps, schema_editor):
    """为已执行原版 0044 的 MySQL 库补齐默认值，首次升级无需重复执行 DDL。"""
    connection = schema_editor.connection
    if connection.vendor != "mysql":
        return

    quote = schema_editor.quote_name
    for model_name, fields in (
        ("ClusteringConfig", ("is_group",)),
        ("SignatureStrategySettings", ("remark_id", "notice_group_id")),
    ):
        meta = apps.get_model("log_clustering", model_name)._meta
        with connection.cursor() as cursor:
            columns = connection.introspection.get_table_description(cursor, meta.db_table)
        defaults = {column.name: column.default for column in columns}
        changes = []
        for name in fields:
            column = meta.get_field(name).column
            if defaults[column] is None:
                changes.append(f"ALTER COLUMN {quote(column)} SET DEFAULT 0")
        if changes:
            schema_editor.execute(f"ALTER TABLE {quote(meta.db_table)} {', '.join(changes)}")


class Migration(migrations.Migration):
    dependencies = [("log_clustering", "0044_group_clustering")]

    # 修正后的 0044 本身就保留默认值，回退到 0044 时也应保留。
    operations = [migrations.RunPython(restore_group_column_defaults, migrations.RunPython.noop, atomic=False)]
