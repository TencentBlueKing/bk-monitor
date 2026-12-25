import pytest
from django.test import TestCase
from rest_framework.exceptions import ValidationError

from metadata import config, models
from metadata.models.data_link.log_clustering import (
    _sync_clustering_routes,
    active_clustering_route_table_ids,
    parse_clustering_virtual_table_id,
)
from metadata.models.space.space_table_id_redis import SpaceTableIDRedis
from metadata.resources.log_datalink import BulkCreateOrUpdateLogRouter
from metadata.task.tasks import retry_clustering_routes


TENANT_ID = "system"
SPACE_ID = "2"
SOURCE_TABLE_ID = "2_bklog.group_source"
PATTERN_TABLE_ID = "2_bklog.group_pattern"
RESULT_TABLE_ID = "2_bklog.group_result"
ES_CLUSTER_ID = 820101
TARGET_CLUSTER_ID = 820102


def _create_route(table_id, origin_table_id, cluster_id, *, is_enable=True, is_deleted=False, data_label=""):
    models.ResultTable.objects.create(
        bk_tenant_id=TENANT_ID,
        table_id=table_id,
        default_storage=models.ClusterInfo.TYPE_ES,
        is_custom_table=True,
        is_enable=is_enable,
        is_deleted=is_deleted,
        data_label=data_label,
    )
    models.ESStorage.objects.create(
        bk_tenant_id=TENANT_ID,
        table_id=table_id,
        origin_table_id=origin_table_id,
        storage_cluster_id=cluster_id,
        source_type="log",
    )


@pytest.fixture
def group_route_env(mocker):
    models.Space.objects.create(
        bk_tenant_id=TENANT_ID,
        space_type_id="bkcc",
        space_id=SPACE_ID,
        space_code="group-route",
        space_name="group-route",
    )
    models.ClusterInfo.objects.create(
        bk_tenant_id=TENANT_ID,
        cluster_id=ES_CLUSTER_ID,
        cluster_name="group-route-es",
        cluster_type=models.ClusterInfo.TYPE_ES,
        domain_name="es.example.com",
        port=9200,
        is_default_cluster=False,
    )
    for table_id in (SOURCE_TABLE_ID, PATTERN_TABLE_ID, RESULT_TABLE_ID):
        models.ResultTable.objects.create(
            bk_tenant_id=TENANT_ID,
            table_id=table_id,
            is_custom_table=True,
            default_storage=models.ClusterInfo.TYPE_ES,
        )
        models.ESStorage.objects.create(
            bk_tenant_id=TENANT_ID,
            table_id=table_id,
            storage_cluster_id=ES_CLUSTER_ID,
            source_type="log",
        )
    sink = models.LogClusteringSinkConfig.objects.create(
        bk_tenant_id=TENANT_ID,
        namespace="bklog",
        bk_biz_id=int(SPACE_ID),
        data_link_name="group_route_link",
        name="group_route_sink",
        table_id=SOURCE_TABLE_ID,
        binding={"index_id": "42"},
        attached=True,
        pattern_store={"table_id": PATTERN_TABLE_ID},
        result={"mode": "append", "table_id": RESULT_TABLE_ID},
    )
    mocker.patch("metadata.resources.log_datalink.get_request_tenant_id", return_value=TENANT_ID)
    mocker.patch.object(SpaceTableIDRedis, "push_space_table_ids")
    mocker.patch.object(SpaceTableIDRedis, "push_table_id_detail")
    mocker.patch.object(SpaceTableIDRedis, "push_data_label_table_ids")
    mocker.patch.object(SpaceTableIDRedis, "push_clustering_routes")
    return sink


def test_parse_clustering_virtual_table_id():
    group = parse_clustering_virtual_table_id("bklog_index_set_7_c_42_clustered.__default__")
    assert (group.group_id, group.child_id, group.kind) == ("7", "42", "clustered")

    single = parse_clustering_virtual_table_id("bklog_index_set_42_pattern.__default__")
    assert (single.group_id, single.child_id, single.kind) == (None, "42", "pattern")

    assert parse_clustering_virtual_table_id("2_bklog.group_clustered.__default__") is None
    assert parse_clustering_virtual_table_id(f"bklog_index_set_7_c_42_clustered.{'x' * 130}") is None


@pytest.mark.django_db(databases="__all__")
@pytest.mark.parametrize(
    ("data_label", "table_id", "origin_table_id", "expected_error"),
    [
        (
            "bklog_index_set_7_clustered",
            "bklog_index_set_7_c_42_clustered.__default__",
            RESULT_TABLE_ID,
            None,
        ),
        (
            "bklog_index_set_8_clustered",
            "bklog_index_set_7_c_42_clustered.__default__",
            RESULT_TABLE_ID,
            "no longer current",
        ),
        (
            "bklog_index_set_7_pattern",
            "bklog_index_set_7_c_42_clustered.__default__",
            RESULT_TABLE_ID,
            "no longer current",
        ),
        (
            "bklog_index_set_7_pattern",
            "bklog_index_set_7_c_42_pattern.__default__",
            RESULT_TABLE_ID,
            "no longer current",
        ),
        (
            "bklog_index_set_7_clustered",
            "bklog_index_set_7_c_43_clustered.__default__",
            RESULT_TABLE_ID,
            "has no matching sink",
        ),
    ],
)
def test_group_route_registration_validates_label_child_and_origin(
    group_route_env, data_label, table_id, origin_table_id, expected_error
):
    params = {
        "bk_tenant_id": TENANT_ID,
        "space_type": "bkcc",
        "space_id": SPACE_ID,
        "data_label": data_label,
        "table_info": [
            {
                "table_id": table_id,
                "origin_table_id": origin_table_id,
                "follow_origin_storage": True,
                "is_enable": True,
                "source_type": "log",
                "index_set": "group-route",
                "query_alias_settings": [{"field_name": "__log_signature", "query_alias": "signature"}],
            }
        ],
    }
    if expected_error:
        with pytest.raises(ValidationError, match=expected_error):
            BulkCreateOrUpdateLogRouter().request(**params)
        return

    BulkCreateOrUpdateLogRouter().request(**params)
    storage = models.ESStorage.objects.get(bk_tenant_id=TENANT_ID, table_id=table_id)
    assert storage.storage_cluster_id == ES_CLUSTER_ID
    assert storage.origin_table_id == origin_table_id
    assert models.ESFieldQueryAliasOption.objects.filter(
        bk_tenant_id=TENANT_ID, table_id=table_id, query_alias="signature", field_path="__log_signature"
    ).exists()
    SpaceTableIDRedis.push_clustering_routes.assert_called_once_with(TENANT_ID, [table_id])


@pytest.mark.django_db(databases="__all__")
def test_group_route_registration_rejects_detached_sink(group_route_env):
    sink = group_route_env
    sink.attached = False
    sink.save(update_fields=["attached"])
    with pytest.raises(ValidationError, match="no longer current"):
        BulkCreateOrUpdateLogRouter().request(
            bk_tenant_id=TENANT_ID,
            space_type="bkcc",
            space_id=SPACE_ID,
            data_label="bklog_index_set_7_pattern",
            table_info=[
                {
                    "table_id": "bklog_index_set_7_c_42_pattern.__default__",
                    "origin_table_id": PATTERN_TABLE_ID,
                    "follow_origin_storage": True,
                }
            ],
        )


@pytest.mark.django_db(databases="__all__")
@pytest.mark.parametrize("result_mode", ["append", "update_original"])
def test_sync_updates_single_and_parent_group_routes(group_route_env, mocker, result_mode):
    sink = group_route_env
    clustered_origin = RESULT_TABLE_ID if result_mode == "append" else SOURCE_TABLE_ID
    sink.result = {"mode": result_mode, **({"table_id": RESULT_TABLE_ID} if result_mode == "append" else {})}
    sink.save(update_fields=["result"])

    active_routes = {
        "bklog_index_set_42_pattern.__default__": PATTERN_TABLE_ID,
        "bklog_index_set_42_clustered.__default__": clustered_origin,
        "bklog_index_set_7_c_42_pattern.__default__": PATTERN_TABLE_ID,
        "bklog_index_set_7_c_42_clustered.__default__": clustered_origin,
        "bklog_index_set_8_c_42_clustered.__default__": clustered_origin,
    }
    for table_id, origin in active_routes.items():
        _create_route(table_id, origin, ES_CLUSTER_ID)
    excluded = {
        "bklog_index_set_9_c_42_clustered.__default__": (clustered_origin, {"is_enable": False}),
        "bklog_index_set_10_c_42_clustered.__default__": (clustered_origin, {"is_deleted": True}),
        "bklog_index_set_11_c_43_clustered.__default__": (clustered_origin, {}),
        "bklog_index_set_12_c_42_clustered.__default__": (PATTERN_TABLE_ID, {}),
    }
    for table_id, (origin, flags) in excluded.items():
        _create_route(table_id, origin, ES_CLUSTER_ID, **flags)
    _create_route("bklog_index_set_13_c_42_clustered.__default__", clustered_origin, ES_CLUSTER_ID)
    models.ResultTable.objects.filter(
        bk_tenant_id=TENANT_ID, table_id="bklog_index_set_13_c_42_clustered.__default__"
    ).delete()

    assert active_clustering_route_table_ids(sink) == [
        "bklog_index_set_42_pattern.__default__",
        "bklog_index_set_42_clustered.__default__",
        "bklog_index_set_7_c_42_clustered.__default__",
        "bklog_index_set_7_c_42_pattern.__default__",
        "bklog_index_set_8_c_42_clustered.__default__",
    ]

    enqueue = mocker.patch.object(retry_clustering_routes, "apply_async")
    with TestCase.captureOnCommitCallbacks(using=config.DATABASE_CONNECTION_NAME, execute=True):
        _sync_clustering_routes(sink, TARGET_CLUSTER_ID)
        enqueue.assert_not_called()
    enqueue.assert_called_once_with(
        args=(
            TENANT_ID,
            [
                "bklog_index_set_42_pattern.__default__",
                "bklog_index_set_42_clustered.__default__",
                "bklog_index_set_7_c_42_clustered.__default__",
                "bklog_index_set_7_c_42_pattern.__default__",
                "bklog_index_set_8_c_42_clustered.__default__",
            ],
        ),
        retry=False,
    )

    for table_id in active_routes:
        assert (
            models.ESStorage.objects.get(bk_tenant_id=TENANT_ID, table_id=table_id).storage_cluster_id
            == TARGET_CLUSTER_ID
        )
    for table_id in excluded:
        assert (
            models.ESStorage.objects.get(bk_tenant_id=TENANT_ID, table_id=table_id).storage_cluster_id == ES_CLUSTER_ID
        )
