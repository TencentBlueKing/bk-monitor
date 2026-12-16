"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

import datetime

import pytest
from django.utils.timezone import make_aware

from metadata import models

pytestmark = pytest.mark.django_db(databases="__all__")

DEFAULT_GROUP_ID = 1
DEFAULT_TABLE_ID = "test_demo.__default__"
BLACK_LIST_OPTION = models.ResultTableOption.OPTION_ENABLE_FIELD_BLACK_LIST


@pytest.fixture
def create_and_delete_records():
    models.TimeSeriesGroup.objects.create(
        bk_data_id=1,
        bk_biz_id=1,
        table_id=DEFAULT_TABLE_ID,
        is_split_measurement=True,
        time_series_group_id=DEFAULT_GROUP_ID,
    )
    models.TimeSeriesMetric.objects.bulk_create(
        [
            models.TimeSeriesMetric(
                **{
                    "group_id": DEFAULT_GROUP_ID,
                    "table_id": "test_demo.disk_usage",
                    "field_id": 1,
                    "field_name": "disk_usage",
                    "tag_list": [
                        "disk_name",
                        "bk_target_ip",
                    ],
                }
            ),
            models.TimeSeriesMetric(
                **{
                    "group_id": DEFAULT_GROUP_ID,
                    "table_id": "test_demo.disk_usage1",
                    "field_id": 2,
                    "field_name": "disk_usage1",
                    "tag_list": [
                        "disk_name",
                        "bk_target_ip",
                    ],
                }
            ),
            models.TimeSeriesMetric(
                **{
                    "group_id": DEFAULT_GROUP_ID,
                    "table_id": "test_demo.disk_usage2",
                    "field_id": 3,
                    "field_name": "disk_usage2",
                    "tag_list": [
                        "disk_name",
                        "bk_target_ip",
                    ],
                }
            ),
        ]
    )
    yield
    models.TimeSeriesGroup.objects.filter(table_id="test_demo.__default__").delete()
    models.TimeSeriesMetric.objects.filter(
        group_id=DEFAULT_GROUP_ID, field_name__in=["disk_usage", "disk_usage1", "disk_usage2"]
    ).delete()
    models.ResultTableField.objects.filter(table_id=DEFAULT_TABLE_ID).delete()


@pytest.mark.django_db(databases="__all__")
def test_create_ts_metrics(create_and_delete_records):
    metric_info_list = [
        {
            "field_name": "disk_usage4",
            "tag_value_list": {
                "endpoint": {"last_update_time": 1701506528, "values": None},
            },
            "last_modify_time": 1701506528,
        }
    ]
    group = models.TimeSeriesGroup.objects.get(time_series_group_id=DEFAULT_GROUP_ID)
    models.TimeSeriesMetric.bulk_refresh_ts_metrics(group=group, metric_info_list=metric_info_list)
    assert models.TimeSeriesMetric.objects.filter(group_id=DEFAULT_GROUP_ID).count() == 4

    objs = models.TimeSeriesMetric.objects.filter(group_id=DEFAULT_GROUP_ID, field_name="disk_usage4")
    assert objs.exists()
    assert objs.get().last_modify_time.strftime("%Y-%m-%d") == datetime.datetime.now().strftime("%Y-%m-%d")


@pytest.mark.django_db(databases="__all__")
def test_update_ts_metrics(create_and_delete_records):
    dt = datetime.datetime.now() + datetime.timedelta(days=2)
    curr_time = int(dt.timestamp())
    metric_info_list = [
        {
            "field_name": "disk_usage1",
            "tag_value_list": {
                "endpoint": {"last_update_time": curr_time, "values": None},
            },
            "last_modify_time": curr_time,
        }
    ]
    last_modify_time = models.TimeSeriesMetric.objects.get(
        group_id=DEFAULT_GROUP_ID, field_name="disk_usage1"
    ).last_modify_time
    assert last_modify_time.strftime("%Y-%m-%d") == datetime.datetime.now().strftime("%Y-%m-%d")
    group = models.TimeSeriesGroup.objects.get(time_series_group_id=DEFAULT_GROUP_ID)
    models.TimeSeriesMetric.bulk_refresh_ts_metrics(group=group, metric_info_list=metric_info_list)
    assert models.TimeSeriesMetric.objects.filter(group_id=DEFAULT_GROUP_ID).count() == 3

    objs = models.TimeSeriesMetric.objects.filter(group_id=DEFAULT_GROUP_ID, field_name="disk_usage1")
    assert objs.exists()
    assert objs.get().last_modify_time.strftime("%Y-%m-%d") == dt.strftime("%Y-%m-%d")


@pytest.mark.django_db(databases="__all__")
def test_disable_ts_metrics(create_and_delete_records):
    """自动发现模式保留禁用指标，并立即写入过期时间。"""
    group = models.TimeSeriesGroup.objects.get(time_series_group_id=DEFAULT_GROUP_ID)
    metric = models.TimeSeriesMetric.objects.get(group_id=group.pk, field_name="disk_usage1")

    group.update_metrics([{"field_name": metric.field_name, "is_active": False}])

    metric.refresh_from_db()
    assert metric.last_modify_time == make_aware(datetime.datetime(1970, 1, 1))
    assert models.TimeSeriesMetric.objects.filter(group_id=group.pk).count() == 3
    assert {item["field_name"]: item["is_disabled"] for item in group.get_metric_info_list()} == {"disk_usage1": True}


def set_auto_discovery(group, enabled):
    models.ResultTableOption.create_option(
        table_id=group.table_id,
        bk_tenant_id=group.bk_tenant_id,
        name=BLACK_LIST_OPTION,
        value=enabled,
        creator="test",
    )


@pytest.mark.django_db(databases="__all__")
def test_delete_ts_metrics(create_and_delete_records):
    """白名单模式只删除被禁用的指标，其他分组的同名指标仍可更新。"""
    group = models.TimeSeriesGroup.objects.get(time_series_group_id=DEFAULT_GROUP_ID)
    set_auto_discovery(group, False)
    other = models.TimeSeriesMetric.objects.create(group_id=group.pk, field_name="disk_usage1", field_scope="other")

    group.update_metrics(
        [
            {"field_name": "disk_usage1", "is_active": False},
            {"field_name": "disk_usage1", "field_scope": "other", "tag_list": [{"field_name": "endpoint"}]},
        ],
    )

    assert models.TimeSeriesMetric.objects.filter(group_id=group.pk).count() == 3
    remaining = models.TimeSeriesMetric.objects.get(group_id=group.pk, field_name="disk_usage1")
    assert remaining.field_id == other.field_id
    assert set(remaining.tag_list) == {"endpoint", "target"}


@pytest.fixture
def plugin_group(create_and_delete_records, mocker):
    group = models.TimeSeriesGroup.objects.get(time_series_group_id=DEFAULT_GROUP_ID)
    models.ResultTable.objects.create(
        table_id=group.table_id,
        bk_tenant_id=group.bk_tenant_id,
        is_custom_table=True,
        schema_type=models.ResultTable.SCHEMA_TYPE_FREE,
        default_storage=group.DEFAULT_STORAGE,
    )
    mocker.patch.object(
        models.ResultTable, "get_related_datasource", return_value=models.DataSource(etl_config="bk_exporter")
    )
    mocker.patch("metadata.models.space.utils.get_space_by_table_id", return_value={})
    apply_datalink = mocker.patch.object(models.ResultTable, "apply_datalink")
    return group, apply_datalink


@pytest.mark.parametrize(
    "mode_params",
    [
        {"enable_field_black_list": True},
        {"options": {BLACK_LIST_OPTION: True}},
        {"options": {BLACK_LIST_OPTION: "true"}},
        {"options": {BLACK_LIST_OPTION: "1"}},
    ],
    ids=["explicit", "options", "string-true", "string-one"],
)
def test_enable_auto_discovery_keeps_disabled_metric(plugin_group, mode_params):
    """白名单切到自动发现时，同次禁用的已有指标应保留原记录和配置。"""
    group, apply_datalink = plugin_group
    set_auto_discovery(group, False)
    metric = models.TimeSeriesMetric.objects.get(group_id=group.pk, field_name="disk_usage1")
    metric.field_config = {"alias": "custom"}
    metric.save(update_fields=["field_config"])

    group.modify_time_series_group(
        operator="test",
        metric_info_list=[{"field_name": metric.field_name, "is_active": False}],
        **mode_params,
    )

    assert group.is_auto_discovery()
    assert models.ResultTableOption.objects.get(table_id=group.table_id, name=BLACK_LIST_OPTION).get_value() is True
    apply_datalink.assert_called_once_with(force_update=True)
    metric.refresh_from_db()
    assert metric.field_config == {"alias": "custom"}
    assert metric.last_modify_time == make_aware(datetime.datetime(1970, 1, 1))
    assert {item["field_name"]: item["is_disabled"] for item in group.get_metric_info_list()} == {"disk_usage1": True}


@pytest.mark.parametrize("initial_mode", [True, None, 0], ids=["auto", "default", "legacy-int"])
@pytest.mark.parametrize(
    "mode_params",
    [
        {"enable_field_black_list": False},
        {"options": {BLACK_LIST_OPTION: False}},
        {"options": {BLACK_LIST_OPTION: "false"}},
        {"options": {BLACK_LIST_OPTION: "0"}},
    ],
    ids=["explicit", "options", "string-false", "string-zero"],
)
def test_switch_to_whitelist_excludes_disabled_metrics(plugin_group, initial_mode, mode_params):
    """切回白名单时清理已有禁用指标，且不创建同批新增的禁用指标。"""
    group, apply_datalink = plugin_group
    if initial_mode is not None:
        set_auto_discovery(group, initial_mode)
    assert group.is_auto_discovery()
    group.modify_time_series_group(
        operator="test",
        metric_info_list=[
            {"field_name": "disk_usage1", "is_active": False},
            {"field_name": "new_metric", "is_active": False},
            {"field_name": "disk_usage2", "is_active": True},
        ],
        **mode_params,
    )

    assert not group.is_auto_discovery()
    assert models.ResultTableOption.objects.get(table_id=group.table_id, name=BLACK_LIST_OPTION).get_value() is False
    apply_datalink.assert_called_once_with(force_update=True)
    assert not models.TimeSeriesMetric.objects.filter(
        group_id=group.pk, field_name__in=["disk_usage1", "new_metric"]
    ).exists()
    whitelist = models.DataLink(bk_tenant_id=group.bk_tenant_id)._compose_time_series_field_whitelist(group.table_id)
    assert whitelist["metrics"] == ["disk_usage2"]


@pytest.mark.parametrize("initial_mode", [False, True])
@pytest.mark.parametrize("explicit_mode", [False, True])
def test_explicit_mode_overrides_conflicting_option(plugin_group, initial_mode, explicit_mode):
    """显式开关优先，即使与库内值相同也不能被 options 覆盖。"""
    group, _ = plugin_group
    set_auto_discovery(group, initial_mode)
    options = {BLACK_LIST_OPTION: not explicit_mode, "enable_default_value": False}
    original_options = options.copy()
    group.modify_time_series_group(
        operator="test",
        enable_field_black_list=explicit_mode,
        options=options,
        metric_info_list=[{"field_name": "disk_usage1", "is_active": False}],
    )

    assert options == original_options
    assert group.is_auto_discovery() is explicit_mode
    assert models.TimeSeriesMetric.objects.filter(group_id=group.pk, field_name="disk_usage1").exists() is explicit_mode
    assert (
        models.ResultTableOption.objects.get(table_id=group.table_id, name="enable_default_value").get_value() is False
    )


@pytest.mark.parametrize("initial_mode", [False, True])
def test_modify_metrics_without_mode_uses_stored_option(plugin_group, initial_mode):
    group, apply_datalink = plugin_group
    set_auto_discovery(group, initial_mode)

    group.modify_time_series_group(
        operator="test", metric_info_list=[{"field_name": "disk_usage1", "is_active": False}]
    )

    assert models.TimeSeriesMetric.objects.filter(group_id=group.pk, field_name="disk_usage1").exists() is initial_mode
    apply_datalink.assert_not_called()


@pytest.mark.django_db(databases="__all__")
def test_bulk_refresh_rt_fields_with_none_values(create_and_delete_records):
    group = models.TimeSeriesGroup.objects.get(table_id=DEFAULT_TABLE_ID)
    metric_info_list = [
        {
            "field_name": "disk_usage4",
            "tag_value_list": {
                "endpoint": {"last_update_time": 1701506528, "values": None},
            },
            "last_modify_time": 1701506528,
        }
    ]

    group.bulk_refresh_rt_fields(DEFAULT_TABLE_ID, metric_info_list)

    assert models.ResultTableField.objects.filter(
        table_id=DEFAULT_TABLE_ID,
        field_name="disk_usage4",
        tag=models.ResultTableField.FIELD_TAG_METRIC,
    ).exists()
    assert models.ResultTableField.objects.filter(
        table_id=DEFAULT_TABLE_ID,
        field_name="endpoint",
        tag=models.ResultTableField.FIELD_TAG_DIMENSION,
    ).exists()


@pytest.mark.django_db(databases="__all__")
def test_bulk_refresh_rt_fields_with_tag_list(create_and_delete_records):
    group = models.TimeSeriesGroup.objects.get(table_id=DEFAULT_TABLE_ID)
    metric_info_list = [
        {
            "field_name": "disk_usage4",
            "field_scope": "scope_a",
            "tag_list": [{"field_name": "endpoint", "description": "Endpoint"}],
            "is_active": False,
        },
        {
            "field_name": "disk_usage4",
            "field_scope": "scope_b",
            "tag_list": [{"field_name": "service", "description": "Service"}],
            "is_active": True,
        },
        {
            "field_name": "disk_usage5",
            "tag_list": [{"field_name": "instance", "description": "Instance"}],
            "is_active": False,
        },
    ]

    group.bulk_refresh_rt_fields(DEFAULT_TABLE_ID, metric_info_list)

    assert not models.ResultTableField.objects.get(
        table_id=DEFAULT_TABLE_ID,
        field_name="disk_usage4",
        tag=models.ResultTableField.FIELD_TAG_METRIC,
    ).is_disabled
    assert models.ResultTableField.objects.get(
        table_id=DEFAULT_TABLE_ID,
        field_name="disk_usage5",
        tag=models.ResultTableField.FIELD_TAG_METRIC,
    ).is_disabled

    dimensions = {
        field.field_name: field.description
        for field in models.ResultTableField.objects.filter(
            table_id=DEFAULT_TABLE_ID,
            tag=models.ResultTableField.FIELD_TAG_DIMENSION,
        )
    }
    assert dimensions == {
        "endpoint": "Endpoint",
        "service": "Service",
        "instance": "Instance",
    }


def test_get_metric_from_bkdata_uses_group_tenant(mocker):
    for tenant in ("tenant_a", "tenant_b"):
        models.AccessVMRecord.objects.create(
            bk_tenant_id=tenant,
            result_table_id=DEFAULT_TABLE_ID,
            bk_base_data_id=1,
            vm_result_table_id=f"{tenant}_rt",
        )

    query = mocker.patch(
        "metadata.models.custom_report.time_series.api.bkdata.query_metric_and_dimension", return_value=[]
    )
    group = models.TimeSeriesGroup(bk_tenant_id="tenant_b", table_id=DEFAULT_TABLE_ID)
    group.get_metric_from_bkdata()

    assert query.call_args.kwargs["bk_tenant_id"] == "tenant_b"
    assert query.call_args.kwargs["result_table_id"] == "tenant_b_rt"
