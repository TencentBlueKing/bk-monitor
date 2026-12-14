from django.db import migrations

from apps.feature_toggle.plugins.constants import FEATURE_BKBASE_V4_DATA_SYNC

DEFAULTS = {
    "alias": "BKBase V4 DataID 数据同步",
    "status": "off",
    "is_viewed": True,
    "description": """
        【环境级开关】
        与按业务的 log_v4_data_link 不同维度，默认按环境生效；
        支持 debug + 业务白名单按业务灰度；
        开启：展示采集列表数据加工入口，并停止 BKBase V3 DataID 自动注册；
        关闭：隐藏入口，V3 自动注册照旧。
    """,
    "biz_id_white_list": [],
    "biz_id_black_list": [],
}


def forwards_func(apps, schema_editor):
    feature_toggle = apps.get_model("feature_toggle", "FeatureToggle")
    feature_toggle.objects.filter(name=FEATURE_BKBASE_V4_DATA_SYNC, is_deleted=True).delete()
    feature_toggle.objects.get_or_create(name=FEATURE_BKBASE_V4_DATA_SYNC, defaults=DEFAULTS)


def backwards_func(apps, schema_editor):
    feature_toggle = apps.get_model("feature_toggle", "FeatureToggle")
    feature_toggle.objects.filter(name=FEATURE_BKBASE_V4_DATA_SYNC).delete()


class Migration(migrations.Migration):
    dependencies = [
        ("feature_toggle", "0013_merge_nodeman_v3_and_sharded_export"),
    ]

    operations = [migrations.RunPython(forwards_func, backwards_func)]
