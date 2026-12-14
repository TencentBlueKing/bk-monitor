"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

from unittest.mock import Mock, patch

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError

from constants.data_source import DataTypeLabel
from metadata import models
from metadata.models.custom_report.event import Event
from metadata.models.space.constants import EtlConfigs
from metadata.resources.resources import DeleteEventGroupResource, GetEventGroupResource
from metadata.task.custom_report import check_custom_event_group_sleep
from monitor_web.custom_report.resources import event as event_resources
from monitor_web.custom_report.resources.event import DeleteCustomEventGroup, GetCustomEventGroup
from monitor_web.models.custom_report import CustomEventGroup

TABLE_ID = "shared_events.__default__"
SOURCE_TOKEN = "example-source-token"


@pytest.fixture
def event_source():
    tenant_id = "system"
    biz_id = 701
    data_id = 84001
    models.Label.objects.get_or_create(
        label_id="event_test_label",
        defaults={"label_name": "Events", "label_type": models.Label.LABEL_TYPE_RESULT_TABLE},
    )
    models.DataSource.objects.create(
        bk_data_id=data_id,
        bk_tenant_id=tenant_id,
        data_name="shared_events",
        mq_cluster_id=1,
        mq_config_id=1,
        space_uid=f"bkcc__{biz_id}",
        type_label=DataTypeLabel.EVENT,
        etl_config=EtlConfigs.BK_CUSTOM_FORMAT.value,
        token=SOURCE_TOKEN,
        is_platform_data_id=True,
        is_custom_source=True,
    )
    table = models.ResultTable.objects.create(
        table_id=TABLE_ID,
        bk_tenant_id=tenant_id,
        bk_biz_id=0,
        is_custom_table=True,
        default_storage=models.ClusterInfo.TYPE_ES,
        label="event_test_label",
        data_label="shared_events",
    )
    models.DataSourceResultTable.objects.create(bk_tenant_id=tenant_id, bk_data_id=data_id, table_id=TABLE_ID)
    models.ESStorage.objects.create(bk_tenant_id=tenant_id, table_id=TABLE_ID, storage_cluster_id=1)
    return {
        "bk_tenant_id": tenant_id,
        "bk_biz_id": biz_id,
        "bk_data_id": data_id,
        "table_id": table.table_id,
        "name": "Shared events",
        "operator": "test_operator",
    }


@pytest.mark.django_db(databases=["default", "monitor_api"], transaction=True)
def test_registration_can_resume_after_saas_write_failure(event_source):
    with patch.object(CustomEventGroup, "save", side_effect=RuntimeError("SaaS write failed")):
        with pytest.raises(RuntimeError, match="SaaS write failed"):
            call_command("register_existing_event_group", **event_source)
    group = models.EventGroup.objects.get(bk_data_id=event_source["bk_data_id"])
    assert not CustomEventGroup.objects.filter(pk=group.pk).exists()

    call_command("register_existing_event_group", **event_source)
    call_command("register_existing_event_group", **event_source)

    web_group = CustomEventGroup.objects.get(bk_data_id=event_source["bk_data_id"])
    assert web_group.pk == group.pk
    assert web_group.create_user == event_source["operator"]
    assert web_group.update_user == event_source["operator"]
    assert web_group.bk_biz_id == group.bk_biz_id == event_source["bk_biz_id"]
    assert web_group.is_platform
    assert not group.is_need_deploy_collector_config
    assert group.table_id == TABLE_ID
    assert models.ResultTable.objects.get(table_id=TABLE_ID).bk_biz_id == 0
    assert list(
        models.DataSourceResultTable.objects.filter(bk_data_id=event_source["bk_data_id"]).values_list(
            "table_id", flat=True
        )
    ) == [TABLE_ID]


@pytest.mark.django_db(databases=["default", "monitor_api"])
def test_registration_rejects_a_different_owner(event_source):
    with pytest.raises(CommandError, match="owning business"):
        call_command("register_existing_event_group", **dict(event_source, bk_biz_id=702))
    assert not models.EventGroup.objects.filter(table_id=TABLE_ID).exists()
    assert not CustomEventGroup.objects.filter(table_id=TABLE_ID).exists()


@pytest.mark.django_db(databases=["default", "monitor_api"])
def test_platform_event_detail_only_returns_reporting_token_to_owner(event_source, monkeypatch):
    call_command("register_existing_event_group", **event_source)
    group = CustomEventGroup.objects.get(table_id=TABLE_ID)
    api = Mock()
    monkeypatch.setattr(event_resources, "api", api)
    api.metadata.get_event_group.request.refresh.side_effect = lambda **kwargs: GetEventGroupResource().perform_request(
        dict(kwargs, bk_tenant_id=event_source["bk_tenant_id"], with_result_table_info=False)
    )
    api.metadata.get_data_id.side_effect = lambda params: {
        "token": models.DataSource.objects.get(bk_data_id=params["bk_data_id"]).token
    }
    monkeypatch.setattr(event_resources, "get_label_display_dict", dict)
    resource = GetCustomEventGroup()
    params = {"bk_event_group_id": group.pk, "time_range": "now-1h", "need_refresh": False, "event_infos_limit": 1}

    assert resource.perform_request(dict(params, bk_biz_id=event_source["bk_biz_id"]))["access_token"] == SOURCE_TOKEN
    api.metadata.get_data_id.assert_called_once_with({"bk_data_id": event_source["bk_data_id"], "with_rt_info": False})
    api.metadata.get_data_id.reset_mock()
    other = resource.perform_request(dict(params, bk_biz_id=702))
    assert other["is_readonly"]
    assert other["access_token"] == ""
    api.metadata.get_data_id.assert_not_called()


@pytest.mark.django_db(databases=["default", "monitor_api"])
def test_registration_normalizes_name_and_operator(event_source):
    call_command(
        "register_existing_event_group",
        **dict(event_source, name=f" {event_source['name']} ", operator=f" {event_source['operator']} "),
    )

    group = models.EventGroup.objects.get(table_id=TABLE_ID)
    web_group = CustomEventGroup.objects.get(pk=group.pk)
    assert group.event_group_name == web_group.name == event_source["name"]
    assert group.creator == group.last_modify_user == event_source["operator"]
    assert web_group.create_user == web_group.update_user == event_source["operator"]


@pytest.mark.django_db(databases=["default", "monitor_api"])
@pytest.mark.parametrize("previously_registered", [False, True])
def test_registration_rejects_an_existing_saas_name(event_source, previously_registered):
    if previously_registered:
        models.EventGroup.objects.create(
            bk_data_id=event_source["bk_data_id"],
            bk_biz_id=event_source["bk_biz_id"],
            bk_tenant_id=event_source["bk_tenant_id"],
            table_id=TABLE_ID,
            event_group_name=event_source["name"],
            token="stale-group-token",
            is_delete=True,
            is_need_deploy_collector_config=False,
        )

    CustomEventGroup.objects.create(
        bk_event_group_id=584,
        bk_tenant_id=event_source["bk_tenant_id"],
        bk_biz_id=event_source["bk_biz_id"],
        bk_data_id=721,
        table_id="other_events",
        name=event_source["name"],
    )

    with pytest.raises(CommandError, match="name.*already exists"):
        call_command("register_existing_event_group", **event_source)

    groups = models.EventGroup.objects.filter(table_id=TABLE_ID)
    if previously_registered:
        group = groups.get()
        assert group.is_delete
        assert group.token == "stale-group-token"
    else:
        assert not groups.exists()


@pytest.mark.django_db(databases=["default", "monitor_api"])
def test_registration_promotes_existing_owner_group(event_source):
    group = models.EventGroup.objects.create(
        bk_data_id=event_source["bk_data_id"],
        bk_biz_id=event_source["bk_biz_id"],
        bk_tenant_id=event_source["bk_tenant_id"],
        table_id=TABLE_ID,
        event_group_name=event_source["name"],
        label="event_test_label",
        token="stale-group-token",
        is_need_deploy_collector_config=False,
    )
    CustomEventGroup.origin_objects.create(
        pk=group.pk,
        bk_data_id=group.bk_data_id,
        bk_biz_id=group.bk_biz_id,
        bk_tenant_id=group.bk_tenant_id,
        table_id=group.table_id,
        name=group.event_group_name,
        is_platform=False,
    )

    call_command("register_existing_event_group", **event_source)

    group.refresh_from_db()
    web_group = CustomEventGroup.objects.get(pk=group.pk)
    assert group.token == ""
    assert web_group.is_platform
    assert web_group.update_user == event_source["operator"]


@pytest.mark.django_db(databases=["default", "monitor_api"])
@pytest.mark.filterwarnings(
    "ignore:DateTimeField CustomEventGroup.update_time received a naive datetime:RuntimeWarning"
)
def test_delete_registration_preserves_external_table_and_index_rotation(event_source, monkeypatch):
    call_command("register_existing_event_group", **event_source)
    group = models.EventGroup.objects.get(table_id=TABLE_ID)
    api = Mock()
    monkeypatch.setattr(event_resources, "api", api)
    api.metadata.delete_event_group.side_effect = lambda **kwargs: DeleteEventGroupResource().perform_request(
        dict(kwargs, bk_tenant_id=event_source["bk_tenant_id"])
    )

    with patch.object(models.ResultTable, "modify") as modify:
        DeleteCustomEventGroup().perform_request(
            {"bk_biz_id": event_source["bk_biz_id"], "bk_event_group_id": group.pk}
        )
    modify.assert_not_called()
    group.refresh_from_db()
    assert group.is_delete
    assert not CustomEventGroup.objects.filter(pk=group.pk).exists()
    assert models.ResultTable.objects.filter(table_id=TABLE_ID, is_enable=True, is_deleted=False).exists()
    assert models.DataSourceResultTable.objects.filter(bk_data_id=group.bk_data_id, table_id=TABLE_ID).exists()
    assert models.ESStorage.objects.get(table_id=TABLE_ID).is_index_enable()

    call_command("register_existing_event_group", **event_source)

    group.refresh_from_db()
    assert not group.is_delete
    assert CustomEventGroup.objects.get(pk=group.pk).is_platform


@pytest.mark.django_db(databases=["default", "monitor_api"])
def test_sleep_check_leaves_external_storage_alone(event_source, settings):
    call_command("register_existing_event_group", **event_source)
    settings.ENABLE_CUSTOM_EVENT_SLEEP = True

    with patch.object(models.ESStorage, "get_index_stats") as index_stats:
        check_custom_event_group_sleep()

    index_stats.assert_not_called()
    assert models.EventGroup.objects.get(table_id=TABLE_ID).is_enable


@pytest.mark.django_db(databases=["default", "monitor_api"])
def test_delete_managed_event_group_still_disables_its_table(event_source):
    models.DataSource.objects.filter(bk_data_id=event_source["bk_data_id"]).update(etl_config="bk_standard_v2_event")
    group = models.EventGroup.objects.create(
        bk_data_id=event_source["bk_data_id"],
        bk_biz_id=event_source["bk_biz_id"],
        bk_tenant_id=event_source["bk_tenant_id"],
        table_id=TABLE_ID,
        event_group_name=event_source["name"],
    )

    with patch.object(models.ResultTable, "modify") as modify:
        group.delete_event_group(operator=event_source["operator"])

    modify.assert_called_once_with(is_enable=False, operator=event_source["operator"])
    assert models.ResultTable.objects.filter(table_id=TABLE_ID, is_enable=False, is_deleted=True).exists()


def test_event_discovery_uses_physical_read_alias_for_canonical_table(mocker):
    group = models.EventGroup(event_group_id=701, table_id=TABLE_ID)
    persist = mocker.patch.object(Event, "modify_event_list")
    client = mocker.Mock()
    client.search.side_effect = [
        {"aggregations": {"find_event_name": {"buckets": [{"key": "link_event"}]}}},
        {"hits": {"hits": [{"_source": {"dimensions": {"region": "example"}}}]}},
    ]

    assert group.update_event_dimensions_from_es(client)
    assert [call.kwargs["index"] for call in client.search.call_args_list] == ["shared_events___default___*_read"] * 2
    persist.assert_called_once_with(group.pk, [{"event_name": "link_event", "dimension_list": ["region"]}])
