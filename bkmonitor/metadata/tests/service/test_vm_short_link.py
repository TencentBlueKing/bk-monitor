"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

import pytest

from metadata import models
from metadata.models.space.constants import SpaceTypes
from metadata.service.vm_short_link import apply_vm_short_links, update_vm_short_links

pytestmark = pytest.mark.django_db(databases="__all__")


@pytest.fixture
def vm_short_link_context(mocker):
    bk_tenant_id = "system"
    bk_biz_id = 315
    vmrt = "315_demo_vmrt"
    table_id = f"{vmrt}.__default__"
    cluster_name = "vm_short_link_cluster"

    models.Space.objects.create(
        bk_tenant_id=bk_tenant_id,
        space_type_id=SpaceTypes.BKCC.value,
        space_id=str(bk_biz_id),
        space_name="vm short link biz",
    )
    models.ClusterInfo.objects.create(
        bk_tenant_id=bk_tenant_id,
        cluster_name=cluster_name,
        cluster_type=models.ClusterInfo.TYPE_VM,
        domain_name="vm-short-link.example.com",
        port=80,
        description="vm short link cluster",
        is_default_cluster=False,
    )
    mocker.patch(
        "metadata.service.vm_short_link.api.bkdata.get_result_table",
        return_value={
            "bk_biz_id": bk_biz_id,
            "result_table_name": "demo vmrt",
            "storages": {"vm": {"storage_cluster": {"cluster_name": cluster_name}}},
        },
    )
    mocker.patch.object(models.TimeSeriesGroup, "get_metrics_from_redis", return_value=[])
    mocker.patch.object(models.TimeSeriesGroup, "update_metrics", return_value=False)

    yield {
        "bk_tenant_id": bk_tenant_id,
        "bk_biz_id": bk_biz_id,
        "vmrt": vmrt,
        "table_id": table_id,
    }

    models.VMShortLinkRecord.objects.filter(bk_tenant_id=bk_tenant_id, table_id=table_id).delete()
    models.AccessVMRecord.objects.filter(bk_tenant_id=bk_tenant_id, result_table_id=table_id).delete()
    models.TimeSeriesGroup.objects.filter(bk_tenant_id=bk_tenant_id, table_id=table_id).delete()
    models.ResultTable.objects.filter(bk_tenant_id=bk_tenant_id, table_id=table_id).delete()
    models.ClusterInfo.objects.filter(bk_tenant_id=bk_tenant_id, cluster_name=cluster_name).delete()
    models.Space.objects.filter(
        bk_tenant_id=bk_tenant_id,
        space_type_id=SpaceTypes.BKCC.value,
        space_id=str(bk_biz_id),
    ).delete()


@pytest.mark.parametrize(
    "labels",
    [
        ["1short_link", "dbm_system.net"],
        ["a" * 63, "b" * 64],  # 两个标签含逗号分隔符共 128 个字符。
    ],
)
def test_apply_vm_short_links_supports_data_labels(vm_short_link_context, labels):
    ctx = vm_short_link_context

    result = apply_vm_short_links(
        vmrts=[ctx["vmrt"]],
        bk_tenant_id=ctx["bk_tenant_id"],
        bk_biz_id=ctx["bk_biz_id"],
        data_labels=labels,
        refresh_router=False,
    )

    result_table = models.ResultTable.objects.get(table_id=ctx["table_id"], bk_tenant_id=ctx["bk_tenant_id"])
    short_link = models.VMShortLinkRecord.objects.get(table_id=ctx["table_id"], bk_tenant_id=ctx["bk_tenant_id"])
    assert result_table.data_label == ",".join(labels)
    assert short_link.data_labels == labels
    assert result[0]["data_labels"] == labels
    assert result[0]["data_label"] == ",".join(labels)


def test_update_vm_short_links_supports_data_labels(vm_short_link_context):
    ctx = vm_short_link_context
    apply_vm_short_links(
        vmrts=[ctx["vmrt"]],
        bk_tenant_id=ctx["bk_tenant_id"],
        bk_biz_id=ctx["bk_biz_id"],
        data_labels=["short_link_label"],
        refresh_router=False,
    )

    result = update_vm_short_links(
        bk_tenant_id=ctx["bk_tenant_id"],
        bk_biz_id=ctx["bk_biz_id"],
        vmrts=[ctx["vmrt"]],
        data_labels=["updated_short_link_label", "updated.short_label"],
        refresh_bkbase=False,
        refresh_router=False,
    )

    result_table = models.ResultTable.objects.get(table_id=ctx["table_id"], bk_tenant_id=ctx["bk_tenant_id"])
    short_link = models.VMShortLinkRecord.objects.get(table_id=ctx["table_id"], bk_tenant_id=ctx["bk_tenant_id"])
    assert result_table.data_label == "updated_short_link_label,updated.short_label"
    assert short_link.data_labels == ["updated_short_link_label", "updated.short_label"]
    assert result[0]["data_labels"] == ["updated_short_link_label", "updated.short_label"]
    assert result[0]["data_label"] == "updated_short_link_label,updated.short_label"


def test_update_vm_short_links_refreshes_old_and_new_data_labels(vm_short_link_context, mocker):
    ctx = vm_short_link_context
    apply_vm_short_links(
        vmrts=[ctx["vmrt"]],
        bk_tenant_id=ctx["bk_tenant_id"],
        bk_biz_id=ctx["bk_biz_id"],
        data_labels=["old_label"],
        refresh_router=False,
    )
    refresh_short_link_spaces = mocker.patch("metadata.service.vm_short_link._refresh_short_link_spaces")

    update_vm_short_links(
        bk_tenant_id=ctx["bk_tenant_id"],
        bk_biz_id=ctx["bk_biz_id"],
        vmrts=[ctx["vmrt"]],
        data_labels=["new_label"],
        refresh_bkbase=False,
        refresh_router=True,
    )

    assert set(refresh_short_link_spaces.call_args.kwargs["data_labels"]) == {"old_label", "new_label"}


def test_apply_vm_short_links_overwrite_refreshes_old_and_new_data_labels(vm_short_link_context, mocker):
    ctx = vm_short_link_context
    apply_vm_short_links(
        vmrts=[ctx["vmrt"]],
        bk_tenant_id=ctx["bk_tenant_id"],
        bk_biz_id=ctx["bk_biz_id"],
        data_labels=["old_label"],
        refresh_router=False,
    )
    refresh_short_link_spaces = mocker.patch("metadata.service.vm_short_link._refresh_short_link_spaces")

    apply_vm_short_links(
        vmrts=[ctx["vmrt"]],
        bk_tenant_id=ctx["bk_tenant_id"],
        bk_biz_id=ctx["bk_biz_id"],
        data_labels=["new_label"],
        overwrite=True,
        refresh_router=True,
    )

    assert set(refresh_short_link_spaces.call_args.kwargs["data_labels"]) == {"old_label", "new_label"}


@pytest.mark.parametrize(
    "data_labels",
    [
        ["bad:label"],
        ["Bad"],
        ["bad-label"],
        ["bad,label"],
        ["a" * 64, "b" * 64],  # 分隔符使总长度达到 129。
        "bad_string",
    ],
)
def test_apply_vm_short_links_validates_data_labels(vm_short_link_context, data_labels):
    ctx = vm_short_link_context

    with pytest.raises(ValueError):
        apply_vm_short_links(
            vmrts=[ctx["vmrt"]],
            bk_tenant_id=ctx["bk_tenant_id"],
            bk_biz_id=ctx["bk_biz_id"],
            data_labels=data_labels,
            refresh_router=False,
        )


def test_short_link_multiple_query_routes(vm_short_link_context):
    from metadata.models.space.space_table_id_redis import SpaceTableIDRedis
    from metadata.resources.vm import ApplyVMShortLinkResource, UpdateVMShortLinkResource

    ctx = vm_short_link_context
    params = dict(vmrts=[ctx["vmrt"]], bk_tenant_id=ctx["bk_tenant_id"], bk_biz_id=ctx["bk_biz_id"])
    rules = [
        {"space_type": "bkci", "filter_key": "project_code", "filter_value": "space_id"},
        {"space_type": "bkcc", "exempt_owner": False},
        {"space_type": "bkci"},
    ]
    for resource in (ApplyVMShortLinkResource, UpdateVMShortLinkResource):
        field = resource.RequestSerializer().fields["query_router_config"]
        assert field.run_validation(rules) == rules
        assert field.run_validation(rules[0]) == rules[0]

    apply_vm_short_links(**params, query_router_config=rules, is_global=True, refresh_router=False)
    client = SpaceTableIDRedis()

    def route(space_type, space_id, tenant=ctx["bk_tenant_id"]):
        space = models.Space(space_type_id=space_type, space_id=space_id, bk_tenant_id=tenant)
        return client._compose_vm_short_link_table_ids(space).get(ctx["table_id"])

    owner = str(ctx["bk_biz_id"])
    assert route("bkci", "demo") == {"filters": [{"project_code": "demo"}]}
    assert route("bkcc", "2") == {"filters": [{"bk_biz_id": "2"}]}
    assert route("bkcc", owner) == {"filters": [{"bk_biz_id": owner}]}
    assert route("bkci", "demo", "other") is None
    assert route("bksaas", "app") is None

    update_vm_short_links(**params, query_router_config=rules[0], refresh_bkbase=False, refresh_router=False)
    assert route("bkcc", owner) == {"filters": []}
    assert route("bkcc", "2") is None
    assert route("bkci", "demo") == {"filters": [{"project_code": "demo"}]}


def test_short_link_query_route_inputs():
    from metadata.resources.vm import VMQueryRouterField
    from rest_framework.exceptions import ValidationError

    rule = {"space_type": "bkci", "filter_key": "project_code", "filter_value": "space_id"}
    for value in ([], [rule, None]):
        with pytest.raises(ValidationError):
            VMQueryRouterField().run_validation(value)
        with pytest.raises(ValueError):
            models.VMShortLinkRecord.normalize_query_router_config(value, "bkcc")
