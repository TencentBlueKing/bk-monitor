from django.db import migrations

from apps.feature_toggle.plugins.constants import DORIS_DIRECT_QUERY

DEFAULTS = {
    "alias": "Doris 物理表直查",
    "status": "off",
    "is_viewed": False,
    "description": (
        "按业务灰度启用 unify-query Doris 物理表直查："
        "status=debug 时仅命中 biz_id_white_list（或未命中 biz_id_black_list）的业务携带 "
        'X-Bk-Query-Flags: {"doris_direct_query":true}；'
        "status=on 全量开启；status=off 全局关闭。"
    ),
    "biz_id_white_list": [],
    "biz_id_black_list": [],
}


def forwards_func(apps, schema_editor):
    feature_toggle = apps.get_model("feature_toggle", "FeatureToggle")
    feature_toggle.objects.filter(name=DORIS_DIRECT_QUERY, is_deleted=True).delete()
    feature_toggle.objects.get_or_create(name=DORIS_DIRECT_QUERY, defaults=DEFAULTS)


def backwards_func(apps, schema_editor):
    feature_toggle = apps.get_model("feature_toggle", "FeatureToggle")
    feature_toggle.objects.filter(name=DORIS_DIRECT_QUERY).delete()


class Migration(migrations.Migration):
    dependencies = [
        ("feature_toggle", "0014_init_bkbase_v4_data_sync_toggle"),
    ]

    operations = [migrations.RunPython(forwards_func, backwards_func)]
