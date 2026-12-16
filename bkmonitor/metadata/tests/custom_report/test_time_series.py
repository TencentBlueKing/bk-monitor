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


@pytest.fixture
def whitelist_group(create_and_delete_records):
    group = models.TimeSeriesGroup.objects.get(time_series_group_id=DEFAULT_GROUP_ID)
    models.ResultTableOption.create_option(
        table_id=group.table_id,
        bk_tenant_id=group.bk_tenant_id,
        name=models.ResultTableOption.OPTION_ENABLE_FIELD_BLACK_LIST,
        value=False,
        creator="test",
    )
    return group


@pytest.mark.django_db(databases="__all__")
def test_delete_ts_metrics(whitelist_group):
    """白名单模式只删除被禁用的指标，其他分组的同名指标仍可更新。"""
    group = whitelist_group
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


@pytest.mark.django_db(databases="__all__")
@pytest.mark.parametrize(
    "mode_params",
    [{"enable_field_black_list": True}, {"options": {models.ResultTableOption.OPTION_ENABLE_FIELD_BLACK_LIST: True}}],
    ids=["explicit", "options"],
)
def test_enable_auto_discovery_keeps_disabled_metric(whitelist_group, mocker, mode_params):
    """白名单切到自动发现时，同次禁用的已有指标应保留原记录和配置。"""
    group = whitelist_group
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
    metric = models.TimeSeriesMetric.objects.get(group_id=group.pk, field_name="disk_usage1")
    metric.field_config = {"alias": "custom"}
    metric.save(update_fields=["field_config"])

    group.modify_time_series_group(
        operator="test",
        metric_info_list=[{"field_name": metric.field_name, "is_active": False}],
        **mode_params,
    )

    assert group.is_auto_discovery()
    apply_datalink.assert_called_once_with(force_update=True)
    metric.refresh_from_db()
    assert metric.field_config == {"alias": "custom"}
    assert metric.last_modify_time == make_aware(datetime.datetime(1970, 1, 1))
    assert {item["field_name"]: item["is_disabled"] for item in group.get_metric_info_list()} == {"disk_usage1": True}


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
