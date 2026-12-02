from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("metadata", "0288_apm_tail_sampling_flow")]

    operations = [
        migrations.AddField(
            model_name="flowconfig",
            name="alias",
            field=models.CharField(blank=True, default="", max_length=100, verbose_name="Flow 别名"),
        ),
        migrations.AddField(
            model_name="flowconfig",
            name="input_result_tables",
            field=models.JSONField(blank=True, default=list, verbose_name="输入 BKBase 结果表引用"),
        ),
        migrations.AddField(
            model_name="flowconfig",
            name="output_table_ids",
            field=models.JSONField(blank=True, default=list, verbose_name="计算节点输出的 BKBase 结果表 ID"),
        ),
    ]
