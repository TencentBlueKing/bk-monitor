"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

import base64
import json
from unittest.mock import call, patch

import pytest
from django.utils import timezone

from bkmonitor.utils.tenant import get_local_tenant_id, set_local_tenant_id
from metadata import models
from metadata.models.space.space_table_id_redis import SpaceTableIDRedis
from metadata.resources import (
    BulkCreateOrUpdateLogRouter,
    CleanLogRouter,
    CreateOrUpdateLogRouter,
    GetResultTableStorageResult,
)

non_exist_doris_table_id = "2_bklog.test_doris_non_exists"
exist_doris_table_id = "2_bklog.test_doris_exists"
origin_doris_table_id = "2_bklog.test_doris_origin"
origin_doris_table_id_new = "2_bklog.test_doris_origin_new"

non_exist_es_table_id = "2_bklog.test_es_non_exists"
exist_es_table_id = "2_bklog.test_es_exists"
origin_es_table_id = "2_bklog.test_es_origin"


@pytest.fixture
def create_or_delete_records(mocker):
    # ResultTable
    models.ResultTable.objects.create(
        table_id=exist_doris_table_id,
        bk_biz_id=1001,
        is_custom_table=False,
    )
    models.ResultTable.objects.create(
        table_id=exist_es_table_id,
        bk_biz_id=1001,
        is_custom_table=False,
    )
    models.ResultTable.objects.create(
        table_id=origin_doris_table_id,
        bk_biz_id=1001,
        is_custom_table=False,
        default_storage=models.ClusterInfo.TYPE_DORIS,
    )
    models.ResultTable.objects.create(
        table_id=origin_doris_table_id_new,
        bk_biz_id=1001,
        is_custom_table=False,
        default_storage=models.ClusterInfo.TYPE_DORIS,
    )
    models.ResultTable.objects.create(
        table_id=origin_es_table_id,
        bk_biz_id=1001,
        is_custom_table=False,
        default_storage=models.ClusterInfo.TYPE_ES,
    )

    # Space
    models.Space.objects.update_or_create(
        space_type_id="bkcc",
        space_id=2,
        defaults={
            "space_code": "2_space",
            "space_name": "2_space",
        },
    )

    # 平台公共默认Doris集群
    models.ClusterInfo.objects.create(
        domain_name="test.doris.db",
        cluster_name="default_doris",
        cluster_type=models.ClusterInfo.TYPE_DORIS,
        port=9200,
        is_default_cluster=True,
        cluster_id=10034,
    )

    # 用户Doris独立集群
    models.ClusterInfo.objects.create(
        domain_name="custom.doris.db",
        cluster_name="custom_doris",
        cluster_type=models.ClusterInfo.TYPE_DORIS,
        port=9200,
        is_default_cluster=False,
        cluster_id=10035,
    )

    # 平台公共默认Doris集群
    models.ClusterInfo.objects.create(
        domain_name="test.es.db",
        cluster_name="default_es",
        cluster_type=models.ClusterInfo.TYPE_ES,
        port=9200,
        is_default_cluster=True,
        cluster_id=10036,
    )

    # 用户Doris独立集群
    models.ClusterInfo.objects.create(
        domain_name="custom.es.db",
        cluster_name="custom_es",
        cluster_type=models.ClusterInfo.TYPE_ES,
        port=9200,
        is_default_cluster=False,
        cluster_id=10037,
    )
    models.ESStorage.objects.create(
        table_id=origin_es_table_id,
        storage_cluster_id=10036,
        source_type="bkdata",
        index_set="origin_es",
    )
    models.StorageClusterRecord.objects.bulk_create(
        [
            models.StorageClusterRecord(
                table_id=origin_doris_table_id,
                cluster_id=10034,
                is_current=True,
                enable_time=timezone.now(),
                creator="system",
            ),
            models.StorageClusterRecord(
                table_id=origin_doris_table_id_new,
                cluster_id=10035,
                is_current=True,
                enable_time=timezone.now(),
                creator="system",
            ),
            models.StorageClusterRecord(
                table_id=origin_es_table_id,
                cluster_id=10036,
                is_current=True,
                enable_time=timezone.now(),
                creator="system",
            ),
        ]
    )
    yield
    models.ResultTable.objects.filter(
        table_id__in=[
            non_exist_doris_table_id,
            exist_doris_table_id,
            origin_doris_table_id,
            origin_doris_table_id_new,
            origin_es_table_id,
            non_exist_es_table_id,
            exist_es_table_id,
        ]
    ).delete()
    models.ResultTableField.objects.filter(
        table_id__in=[non_exist_doris_table_id, exist_doris_table_id, non_exist_es_table_id, exist_es_table_id]
    ).delete()
    models.DorisStorage.objects.filter(
        table_id__in=[non_exist_doris_table_id, exist_doris_table_id, origin_doris_table_id, origin_doris_table_id_new]
    ).delete()
    models.ESStorage.objects.filter(
        table_id__in=[non_exist_es_table_id, exist_es_table_id, origin_es_table_id]
    ).delete()
    models.StorageClusterRecord.objects.filter(
        table_id__in=[origin_doris_table_id, origin_doris_table_id_new, origin_es_table_id]
    ).delete()
    models.ClusterInfo.objects.all().delete()
    models.Space.objects.all().delete()


@pytest.mark.django_db(databases="__all__")
def test_create_or_update_log_doris_router_resource_for_bkcc(create_or_delete_records):
    # 创建Doris链路,不指定存储集群即使用默认集群
    create_params = dict(
        space_type="bkcc",
        space_id="2",
        table_id=non_exist_doris_table_id,
        data_label="bkdata_index_set_7839",
        index_set="2_bklog_pure_doris,2_bklog_doris_log",
        source_type="bkdata",
        bkbase_table_id="2_bklog_pure_doris,2_bklog_doris_log",
        storage_type="doris",
        origin_table_id=origin_doris_table_id,
    )

    with patch("metadata.utils.redis_tools.RedisTools.hmset_to_redis") as mock_hmset_to_redis:
        with patch("metadata.utils.redis_tools.RedisTools.publish") as mock_publish:
            models.DorisStorage.objects.create(
                table_id=origin_doris_table_id,
                bkbase_table_id="2_bklog_origin_doris",
                storage_cluster_id=10034,
            )
            CreateOrUpdateLogRouter().request(**create_params)
            expected_space_router = {"bkcc__2": '{"2_bklog.test_doris_non_exists":{"filters":[]}}'}
            storage_record_enable_timestamp = int(
                models.StorageClusterRecord.objects.get(table_id=origin_doris_table_id).enable_time.timestamp()
            )
            expected_rt_detail = {
                "storage_type": "bk_sql",
                "storage_id": 10034,
                "storage_name": "default_doris",
                "cluster_name": "default_doris",
                "db": "2_bklog_pure_doris,2_bklog_doris_log",
                "measurement": "doris",
                "storage_cluster_records": [
                    {
                        "storage_id": 10034,
                        "storage_type": "bk_sql",
                        "storage_name": "default_doris",
                        "cluster_name": "default_doris",
                        "db": "2_bklog_pure_doris,2_bklog_doris_log",
                        "measurement": "doris",
                        "enable_time": storage_record_enable_timestamp,
                    }
                ],
                "data_label": "bkdata_index_set_7839",
                "labels": {},
                "field_alias": {},
                "options": {},
            }

            # 创建流程,先推送RT详情路由,再推送空间路由
            detail_call, space_call = mock_hmset_to_redis.call_args_list[:2]
            assert detail_call.args[0] == "bkmonitorv3:spaces:result_table_detail"
            assert json.loads(detail_call.args[1][non_exist_doris_table_id]) == expected_rt_detail
            assert space_call == call(
                "bkmonitorv3:spaces:space_to_result_table",
                expected_space_router,
            )

            mock_publish.assert_has_calls(
                [
                    call("bkmonitorv3:spaces:result_table_detail:channel", [non_exist_doris_table_id]),
                    call("bkmonitorv3:spaces:space_to_result_table:channel", ["bkcc__2"]),
                ]
            )

            doris_storage_ins = models.DorisStorage.objects.get(table_id=non_exist_doris_table_id)
            assert doris_storage_ins.bkbase_table_id == "2_bklog_pure_doris,2_bklog_doris_log"
            assert doris_storage_ins.origin_table_id == origin_doris_table_id
            assert doris_storage_ins.storage_cluster_id == 10034
            assert doris_storage_ins.index_set == "2_bklog_pure_doris,2_bklog_doris_log"
            assert doris_storage_ins.source_type == "bkdata"

            result_table_ins = models.ResultTable.objects.get(table_id=non_exist_doris_table_id)
            assert result_table_ins.data_label == "bkdata_index_set_7839"
            assert result_table_ins.default_storage == "doris"
            assert result_table_ins.bk_biz_id == 2
            assert not models.StorageClusterRecord.objects.filter(table_id=non_exist_doris_table_id).exists()

    actual_storage = GetResultTableStorageResult().request(
        bk_tenant_id="system",
        result_table_list=f"{non_exist_doris_table_id},{exist_doris_table_id}",
        storage_type="doris",
    )
    assert set(actual_storage.keys()) == {non_exist_doris_table_id}
    assert actual_storage[non_exist_doris_table_id]["storage_config"] == {
        "bkbase_table_id": "2_bklog_pure_doris,2_bklog_doris_log",
        "source_type": "bkdata",
        "index_set": "2_bklog_pure_doris,2_bklog_doris_log",
        "table_type": models.DorisStorage.PRIMARY_TABLE_TYPE,
        "field_config_mapping": {},
        "doris_storage_config": {},
        "expire_days": 30,
        "bk_tenant_id": "system",
    }
    assert actual_storage[non_exist_doris_table_id]["cluster_type"] == models.ClusterInfo.TYPE_DORIS
    assert actual_storage[non_exist_doris_table_id]["cluster_config"]["cluster_id"] == 10034
    assert "last_modify_time" not in actual_storage[non_exist_doris_table_id]["cluster_config"]
    assert json.loads(base64.b64decode(actual_storage[non_exist_doris_table_id]["auth_info"]).decode("utf-8")) == {
        "username": "",
        "password": "",
    }

    # 空间路由推送 后台任务方式
    with patch("metadata.utils.redis_tools.RedisTools.hmset_to_redis") as mock_hmset_to_redis:
        with patch("metadata.utils.redis_tools.RedisTools.publish") as mock_publish:
            space_client = SpaceTableIDRedis()
            space_client.push_space_table_ids("bkcc", "2", is_publish=True)
            expected_space_router = {"bkcc__2": '{"2_bklog.test_doris_non_exists":{"filters":[]}}'}

            mock_hmset_to_redis.assert_has_calls(
                [
                    call("bkmonitorv3:spaces:space_to_result_table", expected_space_router),
                ]
            )

            mock_publish.assert_has_calls(
                [
                    call("bkmonitorv3:spaces:space_to_result_table:channel", ["bkcc__2"]),
                ]
            )

    # 结果表详情路由推送 后台任务方式
    with patch("metadata.utils.redis_tools.RedisTools.hmset_to_redis") as mock_hmset_to_redis:
        with patch("metadata.utils.redis_tools.RedisTools.publish") as mock_publish:
            space_client = SpaceTableIDRedis()
            space_client.push_table_id_detail(
                bk_tenant_id="system", table_id_list=[non_exist_doris_table_id], is_publish=True
            )
            redis_key, redis_values = mock_hmset_to_redis.call_args.args
            assert redis_key == "bkmonitorv3:spaces:result_table_detail"
            assert json.loads(redis_values[non_exist_doris_table_id]) == expected_rt_detail

            mock_publish.assert_has_calls(
                [
                    call("bkmonitorv3:spaces:result_table_detail:channel", [non_exist_doris_table_id]),
                ]
            )

    modify_params = dict(
        space_type="bkcc",
        space_id="2",
        table_id=non_exist_doris_table_id,
        data_label="bkdata_index_set_7839",
        index_set="2_bklog_pure_doris",
        source_type="bkdata",
        bkbase_table_id="2_bklog_pure_doris",
        storage_type="doris",
        cluster_id=10035,
        origin_table_id=origin_doris_table_id_new,
    )

    with patch("metadata.utils.redis_tools.RedisTools.hmset_to_redis") as mock_hmset_to_redis:
        with patch("metadata.utils.redis_tools.RedisTools.publish") as mock_publish:
            models.DorisStorage.objects.create(
                table_id=origin_doris_table_id_new,
                bkbase_table_id="2_bklog_origin_doris_new",
                storage_cluster_id=10035,
            )
            CreateOrUpdateLogRouter().request(**modify_params)
            modified_storage_record_enable_timestamp = int(
                models.StorageClusterRecord.objects.get(table_id=origin_doris_table_id_new).enable_time.timestamp()
            )
            modified_rt_detail = {
                "storage_type": "bk_sql",
                "storage_id": 10035,
                "storage_name": "custom_doris",
                "cluster_name": "custom_doris",
                "db": "2_bklog_pure_doris",
                "measurement": "doris",
                "storage_cluster_records": [
                    {
                        "storage_id": 10035,
                        "storage_type": "bk_sql",
                        "storage_name": "custom_doris",
                        "cluster_name": "custom_doris",
                        "db": "2_bklog_pure_doris",
                        "measurement": "doris",
                        "enable_time": modified_storage_record_enable_timestamp,
                    }
                ],
                "data_label": "bkdata_index_set_7839",
                "labels": {},
                "field_alias": {},
                "options": {},
            }

            redis_key, redis_values = mock_hmset_to_redis.call_args.args
            assert redis_key == "bkmonitorv3:spaces:result_table_detail"
            assert json.loads(redis_values[non_exist_doris_table_id]) == modified_rt_detail

            mock_publish.assert_has_calls(
                [
                    call("bkmonitorv3:spaces:result_table_detail:channel", [non_exist_doris_table_id]),
                ]
            )

            doris_storage_ins = models.DorisStorage.objects.get(table_id=non_exist_doris_table_id)
            assert doris_storage_ins.bkbase_table_id == "2_bklog_pure_doris"
            assert doris_storage_ins.origin_table_id == origin_doris_table_id_new
            assert doris_storage_ins.storage_cluster_id == 10035
            assert doris_storage_ins.index_set == "2_bklog_pure_doris"
            assert doris_storage_ins.source_type == "bkdata"

            result_table_ins = models.ResultTable.objects.get(table_id=non_exist_doris_table_id)
            assert result_table_ins.data_label == "bkdata_index_set_7839"
            assert result_table_ins.default_storage == "doris"
            assert result_table_ins.bk_biz_id == 2


@pytest.mark.django_db(databases="__all__")
def test_create_or_update_log_es_router_resource_for_bkcc(create_or_delete_records):
    # 创建ES链路,不指定存储集群即使用默认集群
    create_params = dict(
        space_type="bkcc",
        space_id="2",
        table_id=non_exist_es_table_id,
        data_label="bkdata_index_set_6788",
        index_set="2_bklog_pure_es,2_bklog_es_log",
        source_type="bkdata",
        bkbase_table_id="2_bklog_pure_es,2_bklog_es_log",
        storage_type="elasticsearch",
        origin_table_id=origin_es_table_id,
    )

    with patch("metadata.utils.redis_tools.RedisTools.hmset_to_redis") as mock_hmset_to_redis:
        with patch("metadata.utils.redis_tools.RedisTools.publish") as mock_publish:
            CreateOrUpdateLogRouter().request(**create_params)

            storage_record_enable_timestamp = int(
                models.StorageClusterRecord.objects.get(table_id=origin_es_table_id).enable_time.timestamp()
            )
            expected_space_router = {"bkcc__2": '{"2_bklog.test_es_non_exists":{"filters":[]}}'}

            expected_rt_detail = {
                "storage_id": 10036,
                "db": "2_bklog_pure_es,2_bklog_es_log",
                "measurement": "__default__",
                "source_type": "bkdata",
                "options": {},
                "storage_type": "elasticsearch",
                "storage_cluster_records": [
                    {
                        "storage_id": 10036,
                        "storage_type": "elasticsearch",
                        "db": "2_bklog_pure_es,2_bklog_es_log",
                        "measurement": "__default__",
                        "source_type": "bkdata",
                        "enable_time": storage_record_enable_timestamp,
                    }
                ],
                "data_label": "bkdata_index_set_6788",
                "labels": {},
                "field_alias": {},
            }

            # ESStorage 创建时会先推送一次详情；资源外层统一刷新详情后，再刷新空间和 data_label 路由。
            first_detail_call, second_detail_call, space_call, data_label_call = mock_hmset_to_redis.call_args_list
            for detail_call in [first_detail_call, second_detail_call]:
                assert detail_call.args[0] == "bkmonitorv3:spaces:result_table_detail"
                assert json.loads(detail_call.args[1][non_exist_es_table_id]) == expected_rt_detail
            assert space_call == call(
                "bkmonitorv3:spaces:space_to_result_table",
                expected_space_router,
            )
            assert data_label_call == call(
                "bkmonitorv3:spaces:data_label_to_result_table",
                {"bkdata_index_set_6788": '["2_bklog.test_es_non_exists"]'},
            )

            mock_publish.assert_has_calls(
                [
                    call("bkmonitorv3:spaces:result_table_detail:channel", [non_exist_es_table_id]),
                    call("bkmonitorv3:spaces:result_table_detail:channel", [non_exist_es_table_id]),
                    call("bkmonitorv3:spaces:space_to_result_table:channel", ["bkcc__2"]),
                    call("bkmonitorv3:spaces:data_label_to_result_table:channel", ["bkdata_index_set_6788"]),
                ]
            )

            es_storage_ins = models.ESStorage.objects.get(table_id=non_exist_es_table_id)
            assert es_storage_ins.index_set == "2_bklog_pure_es,2_bklog_es_log"
            assert es_storage_ins.storage_cluster_id == 10036
            assert es_storage_ins.source_type == "bkdata"
            assert es_storage_ins.origin_table_id == origin_es_table_id
            assert not models.StorageClusterRecord.objects.filter(table_id=non_exist_es_table_id).exists()

            result_table_ins = models.ResultTable.objects.get(table_id=non_exist_es_table_id)
            assert result_table_ins.data_label == "bkdata_index_set_6788"
            assert result_table_ins.default_storage == "elasticsearch"
            assert result_table_ins.bk_biz_id == 2

    # 空间路由推送 后台任务方式
    with patch("metadata.utils.redis_tools.RedisTools.hmset_to_redis") as mock_hmset_to_redis:
        with patch("metadata.utils.redis_tools.RedisTools.publish") as mock_publish:
            space_client = SpaceTableIDRedis()
            space_client.push_space_table_ids("bkcc", "2", is_publish=True)
            expected_space_router = {"bkcc__2": '{"2_bklog.test_es_non_exists":{"filters":[]}}'}

            mock_hmset_to_redis.assert_has_calls(
                [
                    call("bkmonitorv3:spaces:space_to_result_table", expected_space_router),
                ]
            )

            mock_publish.assert_has_calls(
                [
                    call("bkmonitorv3:spaces:space_to_result_table:channel", ["bkcc__2"]),
                ]
            )

    # 结果表详情路由推送 后台任务方式
    with patch("metadata.utils.redis_tools.RedisTools.hmset_to_redis") as mock_hmset_to_redis:
        with patch("metadata.utils.redis_tools.RedisTools.publish") as mock_publish:
            space_client = SpaceTableIDRedis()
            space_client.push_table_id_detail(
                table_id_list=[non_exist_es_table_id],
                is_publish=True,
                bk_tenant_id="system",
            )

            redis_key, redis_values = mock_hmset_to_redis.call_args.args
            assert redis_key == "bkmonitorv3:spaces:result_table_detail"
            assert json.loads(redis_values[non_exist_es_table_id]) == expected_rt_detail

            mock_publish.assert_has_calls(
                [
                    call("bkmonitorv3:spaces:result_table_detail:channel", [non_exist_es_table_id]),
                ]
            )

    modify_params = dict(
        space_type="bkcc",
        space_id="2",
        table_id=non_exist_es_table_id,
        data_label="bkdata_index_set_6788",
        index_set="2_bklog_pure_es",
        source_type="bkdata",
        storage_type="elasticsearch",
    )

    with patch("metadata.utils.redis_tools.RedisTools.hmset_to_redis") as mock_hmset_to_redis:
        with patch("metadata.utils.redis_tools.RedisTools.publish") as mock_publish:
            CreateOrUpdateLogRouter().request(**modify_params)

            modified_rt_detail = {
                **expected_rt_detail,
                "db": "2_bklog_pure_es",
                "storage_cluster_records": [
                    {
                        "storage_id": 10036,
                        "storage_type": "elasticsearch",
                        "db": "2_bklog_pure_es",
                        "measurement": "__default__",
                        "source_type": "bkdata",
                        "enable_time": storage_record_enable_timestamp,
                    }
                ],
            }

            redis_key, redis_values = mock_hmset_to_redis.call_args.args
            assert redis_key == "bkmonitorv3:spaces:result_table_detail"
            assert json.loads(redis_values[non_exist_es_table_id]) == modified_rt_detail

            mock_publish.assert_has_calls(
                [
                    call("bkmonitorv3:spaces:result_table_detail:channel", [non_exist_es_table_id]),
                ]
            )

            es_storage_ins = models.ESStorage.objects.get(table_id=non_exist_es_table_id)
            assert es_storage_ins.index_set == "2_bklog_pure_es"
            assert es_storage_ins.storage_cluster_id == 10036
            assert es_storage_ins.source_type == "bkdata"

            result_table_ins = models.ResultTable.objects.get(table_id=non_exist_es_table_id)
            assert result_table_ins.data_label == "bkdata_index_set_6788"
            assert result_table_ins.default_storage == "elasticsearch"
            assert result_table_ins.bk_biz_id == 2


@pytest.mark.django_db(databases="__all__")
@pytest.mark.parametrize("multi_tenant,bk_tenant_id", [(False, "system"), (True, "tenant_a")])
def test_clean_log_router_single_and_multi_tenant(settings, multi_tenant, bk_tenant_id):
    settings.ENABLE_MULTI_TENANT_MODE = multi_tenant
    data_label = "bklog_index_set_9001"
    virtual_table_id = "bklog_index_set_9001_demo_doris.__default__"
    entity_table_id = "2_bklog.entity_table_keep"
    other_tenant_id = "tenant_other"
    other_tenant_virtual_table_id = "bklog_index_set_9001_other_tenant.__default__"

    models.Space.objects.update_or_create(
        space_type_id="bkcc",
        space_id="2",
        defaults={"space_code": "2_space", "space_name": "2_space", "bk_tenant_id": bk_tenant_id},
    )
    models.ResultTable.objects.create(
        bk_tenant_id=bk_tenant_id,
        table_id=virtual_table_id,
        bk_biz_id=2,
        is_custom_table=True,
        default_storage=models.ClusterInfo.TYPE_DORIS,
        data_label=data_label,
        is_enable=True,
        is_deleted=False,
    )
    models.ResultTable.objects.create(
        bk_tenant_id=bk_tenant_id,
        table_id=entity_table_id,
        bk_biz_id=2,
        is_custom_table=False,
        default_storage=models.ClusterInfo.TYPE_DORIS,
        data_label=data_label,
        is_enable=True,
        is_deleted=False,
    )
    if multi_tenant:
        models.ResultTable.objects.create(
            bk_tenant_id=other_tenant_id,
            table_id=other_tenant_virtual_table_id,
            bk_biz_id=2,
            is_custom_table=True,
            default_storage=models.ClusterInfo.TYPE_DORIS,
            data_label=data_label,
            is_enable=True,
            is_deleted=False,
        )

    expected_detail_field = f"{virtual_table_id}|{bk_tenant_id}" if multi_tenant else virtual_table_id

    previous_tenant_id = get_local_tenant_id()
    set_local_tenant_id(bk_tenant_id)
    try:
        with (
            patch.object(SpaceTableIDRedis, "push_space_table_ids") as mock_push_space,
            patch.object(SpaceTableIDRedis, "push_data_label_table_ids") as mock_push_dl,
            patch("metadata.utils.redis_tools.RedisTools.hdel") as mock_hdel,
            patch("metadata.utils.redis_tools.RedisTools.publish") as mock_publish,
        ):
            CleanLogRouter().request(bk_tenant_id=bk_tenant_id, data_label=data_label)
    finally:
        set_local_tenant_id(previous_tenant_id)

    virtual_rt = models.ResultTable.objects.get(bk_tenant_id=bk_tenant_id, table_id=virtual_table_id)
    assert virtual_rt.is_enable is False
    assert virtual_rt.is_deleted is True
    assert virtual_rt.data_label == ""

    entity_rt = models.ResultTable.objects.get(bk_tenant_id=bk_tenant_id, table_id=entity_table_id)
    assert entity_rt.is_enable is True
    assert entity_rt.is_deleted is False
    assert entity_rt.data_label == data_label

    if multi_tenant:
        other_rt = models.ResultTable.objects.get(bk_tenant_id=other_tenant_id, table_id=other_tenant_virtual_table_id)
        assert other_rt.is_enable is True
        assert other_rt.is_deleted is False
        assert other_rt.data_label == data_label

    mock_push_space.assert_called_once_with(space_type="bkcc", space_id="2", bk_tenant_id=bk_tenant_id, is_publish=True)
    mock_push_dl.assert_called_once_with(data_label_list=[data_label], bk_tenant_id=bk_tenant_id, is_publish=True)
    mock_hdel.assert_called_once_with("bkmonitorv3:spaces:result_table_detail", [expected_detail_field])
    mock_publish.assert_called_once_with(
        "bkmonitorv3:spaces:result_table_detail:channel:delete", [expected_detail_field]
    )


@pytest.mark.django_db(databases="__all__")
def test_clean_log_router_refreshes_related_bkcc_space(settings):
    settings.ENABLE_MULTI_TENANT_MODE = False
    data_label = "bklog_index_set_3001"
    virtual_table_id = "bklog_index_set_3001_k8s_log.__default__"

    bkci_space = models.Space.objects.create(
        space_type_id="bkci",
        space_id="demo_proj",
        space_code="demo_proj",
        space_name="demo_proj",
        bk_tenant_id="system",
    )
    related_bkcc = models.Space.objects.create(
        space_type_id="bkcc",
        space_id="99",
        space_code="99_space",
        space_name="99_space",
        bk_tenant_id="system",
    )
    models.ResultTable.objects.create(
        bk_tenant_id="system",
        table_id=virtual_table_id,
        bk_biz_id=-bkci_space.id,
        is_custom_table=True,
        default_storage=models.ClusterInfo.TYPE_ES,
        data_label=data_label,
        is_enable=True,
        is_deleted=False,
    )

    with (
        patch("metadata.resources.log_datalink.SpaceApi.get_related_space", return_value=related_bkcc),
        patch.object(SpaceTableIDRedis, "push_space_table_ids") as mock_push_space,
        patch.object(SpaceTableIDRedis, "push_data_label_table_ids") as mock_push_dl,
        patch("metadata.utils.redis_tools.RedisTools.hdel") as mock_hdel,
        patch("metadata.utils.redis_tools.RedisTools.publish") as mock_publish,
    ):
        CleanLogRouter().request(bk_tenant_id="system", data_label=data_label)

    mock_push_space.assert_has_calls(
        [
            call(space_type="bkci", space_id="demo_proj", bk_tenant_id="system", is_publish=True),
            call(space_type="bkcc", space_id="99", bk_tenant_id="system", is_publish=True),
        ]
    )
    mock_push_dl.assert_called_once_with(data_label_list=[data_label], bk_tenant_id="system", is_publish=True)
    mock_hdel.assert_called_once_with("bkmonitorv3:spaces:result_table_detail", [virtual_table_id])
    mock_publish.assert_called_once_with("bkmonitorv3:spaces:result_table_detail:channel:delete", [virtual_table_id])


@pytest.mark.django_db(databases="__all__")
@pytest.mark.parametrize("multi_tenant,bk_tenant_id", [(False, "system"), (True, "tenant_b")])
def test_bulk_create_or_update_log_router_cleanup_excess_virtual_and_protect_entity(
    settings, multi_tenant, bk_tenant_id
):
    settings.ENABLE_MULTI_TENANT_MODE = multi_tenant
    data_label = "bklog_index_set_9002"
    kept_virtual_table_id = "bklog_index_set_9002_demo_active.__default__"
    excess_virtual_table_id = "bklog_index_set_9002_demo_removed.__default__"
    excess_entity_table_id = "2_bklog.entity_table_not_virtual"

    models.Space.objects.update_or_create(
        space_type_id="bkcc",
        space_id="2",
        defaults={"space_code": "2_space", "space_name": "2_space", "bk_tenant_id": bk_tenant_id},
    )
    models.ClusterInfo.objects.create(
        bk_tenant_id=bk_tenant_id,
        domain_name="cleanup.es.db",
        cluster_name="cleanup_es",
        cluster_type=models.ClusterInfo.TYPE_ES,
        port=9200,
        is_default_cluster=True,
        cluster_id=10088,
    )
    models.ResultTable.objects.create(
        bk_tenant_id=bk_tenant_id,
        table_id=excess_virtual_table_id,
        bk_biz_id=2,
        is_custom_table=True,
        default_storage=models.ClusterInfo.TYPE_ES,
        data_label=data_label,
        is_enable=True,
        is_deleted=False,
    )
    models.ResultTable.objects.create(
        bk_tenant_id=bk_tenant_id,
        table_id=excess_entity_table_id,
        bk_biz_id=2,
        is_custom_table=False,
        default_storage=models.ClusterInfo.TYPE_ES,
        data_label=data_label,
        is_enable=True,
        is_deleted=False,
    )

    expected_excess_field = f"{excess_virtual_table_id}|{bk_tenant_id}" if multi_tenant else excess_virtual_table_id

    previous_tenant_id = get_local_tenant_id()
    set_local_tenant_id(bk_tenant_id)
    try:
        with (
            patch.object(SpaceTableIDRedis, "push_space_table_ids"),
            patch.object(SpaceTableIDRedis, "push_table_id_detail"),
            patch.object(SpaceTableIDRedis, "push_data_label_table_ids"),
            patch("metadata.utils.redis_tools.RedisTools.hdel") as mock_hdel,
            patch("metadata.utils.redis_tools.RedisTools.publish") as mock_publish,
        ):
            BulkCreateOrUpdateLogRouter().request(
                bk_tenant_id=bk_tenant_id,
                space_type="bkcc",
                space_id="2",
                data_label=data_label,
                table_info=[
                    {
                        "table_id": kept_virtual_table_id,
                        "cluster_id": 10088,
                        "index_set": "2_bklog_active",
                        "source_type": "log",
                        "storage_type": models.ClusterInfo.TYPE_ES,
                        "is_enable": True,
                    }
                ],
            )

        excess_virtual_rt = models.ResultTable.objects.get(bk_tenant_id=bk_tenant_id, table_id=excess_virtual_table_id)
        assert excess_virtual_rt.data_label == ""
        assert excess_virtual_rt.is_enable is False
        assert excess_virtual_rt.is_deleted is True

        excess_entity_rt = models.ResultTable.objects.get(bk_tenant_id=bk_tenant_id, table_id=excess_entity_table_id)
        assert excess_entity_rt.data_label == ""
        assert excess_entity_rt.is_enable is True
        assert excess_entity_rt.is_deleted is False

        mock_hdel.assert_called_once_with("bkmonitorv3:spaces:result_table_detail", [expected_excess_field])
        mock_publish.assert_called_once_with(
            "bkmonitorv3:spaces:result_table_detail:channel:delete", [expected_excess_field]
        )

        # 重新加回之前被软删的虚拟表时，应自动恢复 is_enable=True 且 is_deleted=False
        with (
            patch.object(SpaceTableIDRedis, "push_space_table_ids"),
            patch.object(SpaceTableIDRedis, "push_table_id_detail"),
            patch.object(SpaceTableIDRedis, "push_data_label_table_ids"),
        ):
            BulkCreateOrUpdateLogRouter().request(
                bk_tenant_id=bk_tenant_id,
                space_type="bkcc",
                space_id="2",
                data_label=data_label,
                table_info=[
                    {
                        "table_id": excess_virtual_table_id,
                        "cluster_id": 10088,
                        "index_set": "2_bklog_removed_host",
                        "source_type": "log",
                        "storage_type": models.ClusterInfo.TYPE_ES,
                        "is_enable": True,
                    }
                ],
            )

        restored_rt = models.ResultTable.objects.get(bk_tenant_id=bk_tenant_id, table_id=excess_virtual_table_id)
        assert restored_rt.is_enable is True
        assert restored_rt.is_deleted is False
        assert restored_rt.data_label == data_label
    finally:
        set_local_tenant_id(previous_tenant_id)


@pytest.mark.django_db(databases="__all__")
def test_clean_log_router_not_rewritten_by_full_or_targeted_detail_refresh(settings):
    """清理后再次执行全量或定向详情刷新，已软删的日志虚拟表不得被重新写回 Redis；历史孤立 Storage 保持兼容。"""
    settings.ENABLE_MULTI_TENANT_MODE = False
    settings.ENABLE_BMW_ROUTE_REFRESH = False
    data_label = "bklog_index_set_4001"
    virtual_table_id = "bklog_index_set_4001_es_log.__default__"
    orphan_storage_table_id = "2_bklog.legacy_orphan_es_only"

    models.Space.objects.update_or_create(
        space_type_id="bkcc",
        space_id="2",
        defaults={"space_code": "2_space", "space_name": "2_space", "bk_tenant_id": "system"},
    )
    models.ClusterInfo.objects.create(
        bk_tenant_id="system",
        domain_name="refresh.es.db",
        cluster_name="refresh_es",
        cluster_type=models.ClusterInfo.TYPE_ES,
        port=9200,
        is_default_cluster=True,
        cluster_id=10089,
    )
    models.ResultTable.objects.create(
        bk_tenant_id="system",
        table_id=virtual_table_id,
        bk_biz_id=2,
        is_custom_table=True,
        default_storage=models.ClusterInfo.TYPE_ES,
        data_label=data_label,
        is_enable=True,
        is_deleted=False,
    )
    models.ESStorage.objects.create(
        bk_tenant_id="system",
        table_id=virtual_table_id,
        storage_cluster_id=10089,
        index_set="2_bklog_es_log",
        source_type="log",
    )
    # 历史孤立 ESStorage（无 ResultTable 记录）应保持兼容
    models.ESStorage.objects.create(
        bk_tenant_id="system",
        table_id=orphan_storage_table_id,
        storage_cluster_id=10089,
        index_set="2_bklog_legacy_orphan",
        source_type="log",
    )

    with (
        patch.object(SpaceTableIDRedis, "push_space_table_ids"),
        patch.object(SpaceTableIDRedis, "push_data_label_table_ids"),
        patch("metadata.utils.redis_tools.RedisTools.hdel"),
        patch("metadata.utils.redis_tools.RedisTools.publish"),
    ):
        CleanLogRouter().request(bk_tenant_id="system", data_label=data_label)

    # 1. 定向刷新该已清理的虚拟表：不得写回 Redis
    with (
        patch("metadata.models.space.space_table_id_redis.RedisTools.hmset_to_redis") as mock_hmset,
        patch("metadata.models.space.space_table_id_redis.RedisTools.publish"),
    ):
        SpaceTableIDRedis().push_table_id_detail(
            bk_tenant_id="system",
            table_id_list=[virtual_table_id],
            is_publish=True,
        )
        for hmset_call in mock_hmset.call_args_list:
            assert virtual_table_id not in hmset_call.args[1]

    # 2. 全量刷新：不得写回已清理的虚拟表，同时保留历史孤立 Storage 的兼容写入
    with (
        patch("metadata.models.space.space_table_id_redis.RedisTools.hmset_to_redis") as mock_hmset,
        patch("metadata.models.space.space_table_id_redis.RedisTools.publish"),
    ):
        SpaceTableIDRedis().push_table_id_detail(
            bk_tenant_id="system",
            table_id_list=None,
            is_publish=True,
        )
        written_keys = set()
        for hmset_call in mock_hmset.call_args_list:
            written_keys.update(hmset_call.args[1].keys())
        assert virtual_table_id not in written_keys
        assert orphan_storage_table_id in written_keys


@pytest.mark.django_db(databases="__all__")
def test_clean_log_router_retry_after_failure_and_skip_reenabled(settings):
    """首次清理中途失败后按补偿模式重试应补做清理，且跳过重试开始前与重试期间重新启用的路由。"""
    settings.ENABLE_MULTI_TENANT_MODE = False
    data_label = "bklog_index_set_4002"
    table_to_clean = "bklog_index_set_4002_host_1.__default__"
    table_reenabled_before_retry = "bklog_index_set_4002_host_2.__default__"
    table_reenabled_during_retry = "bklog_index_set_4002_host_3.__default__"
    all_target_tables = [table_to_clean, table_reenabled_before_retry, table_reenabled_during_retry]

    models.Space.objects.update_or_create(
        space_type_id="bkcc",
        space_id="2",
        defaults={"space_code": "2_space", "space_name": "2_space", "bk_tenant_id": "system"},
    )
    for tid in all_target_tables:
        models.ResultTable.objects.create(
            bk_tenant_id="system",
            table_id=tid,
            bk_biz_id=2,
            is_custom_table=True,
            default_storage=models.ClusterInfo.TYPE_ES,
            data_label=data_label,
            is_enable=True,
            is_deleted=False,
        )

    # 首次执行在空间路由刷新阶段失败
    with patch.object(SpaceTableIDRedis, "push_space_table_ids", side_effect=RuntimeError("redis timeout")):
        with pytest.raises(RuntimeError, match="redis timeout"):
            CleanLogRouter().request(bk_tenant_id="system", data_label=data_label)

    # 失败后虚拟表已停用/软删，但 data_label 仍保留以便补偿定位
    rt1 = models.ResultTable.objects.get(bk_tenant_id="system", table_id=table_to_clean)
    assert rt1.is_enable is False
    assert rt1.is_deleted is True
    assert rt1.data_label == data_label

    # 模拟在补偿重试开始前，用户已经重新添加并启用了 table_reenabled_before_retry
    models.ResultTable.objects.filter(bk_tenant_id="system", table_id=table_reenabled_before_retry).update(
        is_enable=True, is_deleted=False
    )

    # 模拟补偿重试执行过程中，table_reenabled_during_retry 在空间刷新期间被并发重新启用
    def _reenable_during_space_push(*args, **kwargs):
        models.ResultTable.objects.filter(bk_tenant_id="system", table_id=table_reenabled_during_retry).update(
            is_enable=True, is_deleted=False
        )

    with (
        patch.object(SpaceTableIDRedis, "push_space_table_ids", side_effect=_reenable_during_space_push) as mock_space,
        patch.object(SpaceTableIDRedis, "push_data_label_table_ids") as mock_dl,
        patch("metadata.utils.redis_tools.RedisTools.hdel") as mock_hdel,
        patch("metadata.utils.redis_tools.RedisTools.publish") as mock_publish,
    ):
        CleanLogRouter().request(
            bk_tenant_id="system",
            data_label=data_label,
            compensate_only=True,
            table_ids=all_target_tables,
        )

    mock_space.assert_called_once_with(space_type="bkcc", space_id="2", bk_tenant_id="system", is_publish=True)
    mock_dl.assert_called_once_with(data_label_list=[data_label], bk_tenant_id="system", is_publish=True)
    mock_hdel.assert_called_once_with("bkmonitorv3:spaces:result_table_detail", [table_to_clean])
    mock_publish.assert_called_once_with("bkmonitorv3:spaces:result_table_detail:channel:delete", [table_to_clean])

    rt1.refresh_from_db()
    assert rt1.is_enable is False
    assert rt1.is_deleted is True
    assert rt1.data_label == ""

    rt_before = models.ResultTable.objects.get(bk_tenant_id="system", table_id=table_reenabled_before_retry)
    assert rt_before.is_enable is True
    assert rt_before.is_deleted is False
    assert rt_before.data_label == data_label

    rt_during = models.ResultTable.objects.get(bk_tenant_id="system", table_id=table_reenabled_during_retry)
    assert rt_during.is_enable is True
    assert rt_during.is_deleted is False
    assert rt_during.data_label == data_label


@pytest.mark.django_db(databases="__all__")
def test_clean_log_router_skips_missing_and_cross_tenant_spaces_without_blocking(settings):
    """缺失或跨租户空间应跳过，不得阻断后续 data_label 与 result_table_detail 清理。"""
    settings.ENABLE_MULTI_TENANT_MODE = True
    data_label = "bklog_index_set_4003"
    virtual_table_id = "bklog_index_set_4003_demo_log.__default__"

    models.Space.objects.create(
        space_type_id="bkcc",
        space_id="888",
        space_code="888_space",
        space_name="888_space",
        bk_tenant_id="tenant_other",
    )
    models.ResultTable.objects.create(
        bk_tenant_id="tenant_a",
        table_id=virtual_table_id,
        bk_biz_id=777,
        is_custom_table=True,
        default_storage=models.ClusterInfo.TYPE_ES,
        data_label=data_label,
        is_enable=True,
        is_deleted=False,
    )

    previous_tenant_id = get_local_tenant_id()
    set_local_tenant_id("tenant_a")
    try:
        with (
            patch.object(SpaceTableIDRedis, "push_space_table_ids") as mock_push_space,
            patch.object(SpaceTableIDRedis, "push_data_label_table_ids") as mock_push_dl,
            patch("metadata.utils.redis_tools.RedisTools.hdel") as mock_hdel,
            patch("metadata.utils.redis_tools.RedisTools.publish") as mock_publish,
        ):
            CleanLogRouter().request(
                bk_tenant_id="tenant_a",
                data_label=data_label,
                space_type="bkcc",
                space_id="888",
            )
    finally:
        set_local_tenant_id(previous_tenant_id)

    mock_push_space.assert_not_called()
    mock_push_dl.assert_called_once_with(data_label_list=[data_label], bk_tenant_id="tenant_a", is_publish=True)
    mock_hdel.assert_called_once_with("bkmonitorv3:spaces:result_table_detail", [f"{virtual_table_id}|tenant_a"])
    mock_publish.assert_called_once_with(
        "bkmonitorv3:spaces:result_table_detail:channel:delete", [f"{virtual_table_id}|tenant_a"]
    )
    rt = models.ResultTable.objects.get(bk_tenant_id="tenant_a", table_id=virtual_table_id)
    assert rt.is_enable is False
    assert rt.is_deleted is True
    assert rt.data_label == ""


@pytest.mark.django_db(databases="__all__")
def test_push_space_table_ids_writes_empty_json_when_last_route_removed(settings):
    """空间内最后一张虚拟表被清理后，push_space_table_ids 仍应写入 '{}' 再广播，避免旧缓存残留。"""
    settings.ENABLE_MULTI_TENANT_MODE = True
    settings.ENABLE_BMW_ROUTE_REFRESH = False
    models.Space.objects.create(
        space_type_id="bkcc",
        space_id="909",
        space_code="909_space",
        space_name="909_space",
        bk_tenant_id="tenant_empty",
    )

    with (
        patch.object(SpaceTableIDRedis, "_compose_bkcc_space_table_ids", return_value={}),
        patch("metadata.models.space.space_table_id_redis.RedisTools.hmset_to_redis") as mock_hmset,
        patch("metadata.models.space.space_table_id_redis.RedisTools.publish") as mock_publish,
    ):
        SpaceTableIDRedis().push_space_table_ids(space_type="bkcc", space_id="909", is_publish=True)

    mock_hmset.assert_called_once_with("bkmonitorv3:spaces:space_to_result_table", {"bkcc__909|tenant_empty": "{}"})
    mock_publish.assert_called_once_with(
        "bkmonitorv3:spaces:space_to_result_table:channel",
        ["bkcc__909|tenant_empty"],
    )


@pytest.mark.django_db(databases="__all__")
def test_bulk_create_or_update_log_router_two_phase_excess_cleanup_order_and_retry(settings):
    """BulkCreateOrUpdateLogRouter 多余虚拟表须在空间/标签刷新后删 detail，失败时保留 data_label 供补偿。"""
    settings.ENABLE_MULTI_TENANT_MODE = False
    data_label = "bklog_index_set_4004"
    kept_table_id = "bklog_index_set_4004_kept.__default__"
    excess_table_id = "bklog_index_set_4004_excess.__default__"

    models.Space.objects.update_or_create(
        space_type_id="bkcc",
        space_id="2",
        defaults={"space_code": "2_space", "space_name": "2_space", "bk_tenant_id": "system"},
    )
    models.ClusterInfo.objects.create(
        bk_tenant_id="system",
        domain_name="twophase.es.db",
        cluster_name="twophase_es",
        cluster_type=models.ClusterInfo.TYPE_ES,
        port=9200,
        is_default_cluster=True,
        cluster_id=10090,
    )
    models.ResultTable.objects.create(
        bk_tenant_id="system",
        table_id=excess_table_id,
        bk_biz_id=2,
        is_custom_table=True,
        default_storage=models.ClusterInfo.TYPE_ES,
        data_label=data_label,
        is_enable=True,
        is_deleted=False,
    )

    with (
        patch.object(SpaceTableIDRedis, "push_space_table_ids"),
        patch.object(SpaceTableIDRedis, "push_table_id_detail"),
        patch.object(SpaceTableIDRedis, "push_data_label_table_ids", side_effect=RuntimeError("dl push failed")),
        patch("metadata.utils.redis_tools.RedisTools.hdel") as mock_hdel,
    ):
        with pytest.raises(RuntimeError, match="dl push failed"):
            BulkCreateOrUpdateLogRouter().request(
                bk_tenant_id="system",
                space_type="bkcc",
                space_id="2",
                data_label=data_label,
                table_info=[
                    {
                        "table_id": kept_table_id,
                        "cluster_id": 10090,
                        "index_set": "2_bklog_kept",
                        "source_type": "log",
                        "storage_type": models.ClusterInfo.TYPE_ES,
                        "is_enable": True,
                    }
                ],
            )

    # 刷新 data_label 失败时，未提前 HDEL，且保留 data_label 便于重试或 CleanLogRouter 补偿
    mock_hdel.assert_not_called()
    excess_rt = models.ResultTable.objects.get(bk_tenant_id="system", table_id=excess_table_id)
    assert excess_rt.is_enable is False
    assert excess_rt.is_deleted is True
    assert excess_rt.data_label == data_label

    call_order: list[str] = []
    with (
        patch.object(SpaceTableIDRedis, "push_space_table_ids", side_effect=lambda *a, **k: call_order.append("space")),
        patch.object(
            SpaceTableIDRedis, "push_table_id_detail", side_effect=lambda *a, **k: call_order.append("detail")
        ),
        patch.object(
            SpaceTableIDRedis, "push_data_label_table_ids", side_effect=lambda *a, **k: call_order.append("data_label")
        ),
        patch("metadata.utils.redis_tools.RedisTools.hdel", side_effect=lambda *a, **k: call_order.append("hdel")),
        patch(
            "metadata.utils.redis_tools.RedisTools.publish",
            side_effect=lambda *a, **k: call_order.append("publish_delete"),
        ),
    ):
        BulkCreateOrUpdateLogRouter().request(
            bk_tenant_id="system",
            space_type="bkcc",
            space_id="2",
            data_label=data_label,
            table_info=[
                {
                    "table_id": kept_table_id,
                    "cluster_id": 10090,
                    "index_set": "2_bklog_kept",
                    "source_type": "log",
                    "storage_type": models.ClusterInfo.TYPE_ES,
                    "is_enable": True,
                }
            ],
        )

    assert call_order == ["space", "detail", "data_label", "hdel", "publish_delete"]
    excess_rt.refresh_from_db()
    assert excess_rt.data_label == ""


@pytest.mark.django_db(databases="__all__")
def test_pending_cleanup_retries_only_unfinished_virtual_routes(settings, mocker):
    """重试按租户和标签隔离，广播失败保留锚点；不清理正常停用、重新启用或刚删除的表。"""
    from datetime import timedelta

    from metadata.task.tasks import reconcile_log_router_cleanup

    settings.ENABLE_MULTI_TENANT_MODE = True
    previous = get_local_tenant_id()
    label = "bklog_index_set_501"
    table_id = f"{label}_demo.__default__"
    for tenant in ("tenant_a", "tenant_b"):
        for tid, enabled, deleted in (
            (table_id, False, True),
            (f"{label}_restored", True, False),
            (f"{label}_disabled", False, False),
            ("demo.entity", False, True),
        ):
            models.ResultTable.objects.create(
                bk_tenant_id=tenant,
                table_id=tid,
                data_label=label,
                is_enable=enabled,
                is_deleted=deleted,
                is_custom_table=True,
                default_storage=models.ClusterInfo.TYPE_ES,
                bk_biz_id=0,
            )

    mocker.patch.object(SpaceTableIDRedis, "push_data_label_table_ids")
    hdel = mocker.patch("metadata.utils.redis_tools.RedisTools.hdel")
    publish = mocker.patch(
        "metadata.utils.redis_tools.RedisTools.publish", side_effect=[RuntimeError("timeout"), None, None]
    )
    reconcile_log_router_cleanup.run()
    hdel.assert_not_called()
    rows = models.ResultTable.objects.filter(data_label=label)
    rows.update(last_modify_time=timezone.now() - timedelta(minutes=10))
    reconcile_log_router_cleanup.run()
    assert get_local_tenant_id() == previous
    assert list(rows.filter(table_id=table_id).values_list("bk_tenant_id", flat=True)) == ["tenant_a"]
    reconcile_log_router_cleanup.run()
    reconcile_log_router_cleanup.run()
    assert not rows.filter(table_id=table_id).exists()
    assert rows.count() == 6
    assert [c.args[1] for c in hdel.call_args_list] == [
        [f"{table_id}|tenant_a"],
        [f"{table_id}|tenant_b"],
        [f"{table_id}|tenant_a"],
    ]
    assert publish.call_count == 3


@pytest.mark.django_db(databases="__all__", transaction=True)
@pytest.mark.parametrize("cleanup", [True, False])
def test_log_router_holds_row_lock_through_redis_publish(settings, mocker, cleanup):
    """用独立连接验证写入和删除的广播期间，另一事务都不能改变同一张表。"""
    from concurrent.futures import ThreadPoolExecutor

    from django.db import OperationalError, connections, transaction

    from metadata import config
    from metadata.models.space.space_table_id_redis import finalize_inactive_virtual_tables

    db = config.DATABASE_CONNECTION_NAME
    if not connections[db].features.has_select_for_update_nowait:
        pytest.skip("requires NOWAIT row locks")
    settings.ENABLE_BMW_ROUTE_REFRESH = False
    table_id = "bklog_index_set_502_demo.__default__"
    rt = models.ResultTable.objects.create(
        bk_tenant_id="system",
        table_id=table_id,
        is_enable=not cleanup,
        is_deleted=cleanup,
        is_custom_table=True,
        default_storage=models.ClusterInfo.TYPE_ES,
    )

    def try_lock():
        try:
            with transaction.atomic(using=db):
                models.ResultTable.objects.using(db).select_for_update(nowait=True).get(pk=rt.pk)
        finally:
            connections[db].close()

    def check_lock(*args):
        with ThreadPoolExecutor(max_workers=1) as pool:
            with pytest.raises(OperationalError) as exc:
                pool.submit(try_lock).result(timeout=5)
            if connections[db].vendor == "mysql":
                assert exc.value.args[0] == 3572

    mocker.patch("metadata.utils.redis_tools.RedisTools.hdel")
    mocker.patch("metadata.utils.redis_tools.RedisTools.hmset_to_redis")
    publish = mocker.patch("metadata.utils.redis_tools.RedisTools.publish", side_effect=check_lock)
    if cleanup:
        finalize_inactive_virtual_tables(bk_tenant_id="system", candidate_table_ids=[table_id])
    else:
        mocker.patch.object(SpaceTableIDRedis, "_compose_metric_table_id_detail", return_value={})
        mocker.patch.object(
            SpaceTableIDRedis, "_compose_log_table_id_detail", return_value=({table_id: {}}, {table_id})
        )
        SpaceTableIDRedis().push_table_id_detail(
            bk_tenant_id="system", table_id_list=[table_id], is_publish=True, raise_on_log_error=True
        )
    publish.assert_called_once()


@pytest.mark.django_db(databases="__all__")
@pytest.mark.parametrize("bmw", [True, False])
def test_log_refresh_racing_with_cleanup(settings, mocker, bmw):
    """重现组装完成后、写 Redis 前表已被清理的交错顺序。"""
    settings.ENABLE_BMW_ROUTE_REFRESH = bmw
    settings.ENABLE_MULTI_TENANT_MODE = False
    table_id = "bklog_index_set_503_demo.__default__"
    rt = models.ResultTable.objects.create(
        bk_tenant_id="system",
        table_id=table_id,
        is_enable=True,
        is_custom_table=True,
        default_storage=models.ClusterInfo.TYPE_ES,
    )

    def stale_snapshot(**kwargs):
        models.ResultTable.objects.filter(pk=rt.pk).update(is_enable=False, is_deleted=True)
        return {table_id: {}}, {table_id}

    if bmw:
        mocker.patch(
            "metadata.models.space.space_table_id_redis.api.bmw.refresh_result_table_route", side_effect=stale_snapshot
        )
    else:
        mocker.patch.object(SpaceTableIDRedis, "_compose_metric_table_id_detail", return_value={})
        mocker.patch.object(SpaceTableIDRedis, "_compose_log_table_id_detail", side_effect=stale_snapshot)
    write = mocker.patch("metadata.utils.redis_tools.RedisTools.hmset_to_redis")
    hdel = mocker.patch("metadata.utils.redis_tools.RedisTools.hdel")
    publish = mocker.patch("metadata.utils.redis_tools.RedisTools.publish")
    SpaceTableIDRedis().push_table_id_detail(
        bk_tenant_id="system", table_id_list=[table_id], is_publish=True, raise_on_log_error=True
    )
    write.assert_not_called()
    if bmw:
        hdel.assert_called_once_with("bkmonitorv3:spaces:result_table_detail", [table_id])
        publish.assert_called_once_with("bkmonitorv3:spaces:result_table_detail:channel:delete", [table_id])
    else:
        publish.assert_not_called()
