from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("bkmonitor", "0214_bcslabel_drop_key_value_unique")]

    operations = [
        migrations.AddField(
            model_name="strategymodel",
            name="bcs_rule_key",
            field=models.CharField(editable=False, max_length=64, null=True, verbose_name="BCS 内置规则标识"),
        ),
        migrations.AddConstraint(
            model_name="strategymodel",
            constraint=models.UniqueConstraint(fields=("bk_biz_id", "bcs_rule_key"), name="uniq_biz_bcs_rule"),
        ),
    ]
