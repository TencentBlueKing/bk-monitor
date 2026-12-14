from django.db import migrations


def set_lock_wait_timeout(apps, schema_editor):
    # 删索引要短暂持有元数据锁；排在长事务后会堵住整张表的读写，拿不到锁就快速失败
    if schema_editor.connection.vendor == "mysql":
        schema_editor.execute("SET SESSION lock_wait_timeout = 5")


def reset_lock_wait_timeout(apps, schema_editor):
    if schema_editor.connection.vendor == "mysql":
        schema_editor.execute("SET SESSION lock_wait_timeout = DEFAULT")


class Migration(migrations.Migration):
    dependencies = [("bkmonitor", "0213_incident_notice_delivery")]

    operations = [
        migrations.RunPython(set_lock_wait_timeout, reset_lock_wait_timeout),
        migrations.AlterUniqueTogether(name="bcslabel", unique_together=set()),
        migrations.RunPython(reset_lock_wait_timeout, set_lock_wait_timeout),
    ]
