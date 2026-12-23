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
from unittest.mock import Mock, PropertyMock, patch

import elasticsearch5
import pytest

from metadata.models import ESStorage
from metadata.task import tasks
from metadata.task.es_rotation import (
    BATCH_MODE_OFF,
    BATCH_MODE_SHADOW,
    BATCH_MODE_SKIP,
    _extract_es_alias_payload,
    check_rotation_batch,
    get_rotation_batch_mode,
    iter_rotation_batches,
)


def _make_storage(table_id="sample.logs", bk_tenant_id="example", cluster_id=1):
    storage = ESStorage(
        table_id=table_id,
        bk_tenant_id=bk_tenant_id,
        storage_cluster_id=cluster_id,
        slice_gap=1440,
        slice_size=1,
        retention=3,
        archive_index_days=0,
        warm_phase_days=0,
        time_zone=0,
        date_format="%Y%m%d",
        index_settings='{"number_of_shards": 1}',
        mapping_settings='{"properties": {"log": {"type": "text"}}}',
    )
    return storage


@pytest.fixture
def rotation():
    storage = _make_storage()
    now = datetime.datetime(2001, 1, 2, 23, 50, tzinfo=datetime.UTC)
    index = "v2_sample_logs_20010102_0"
    client = Mock()
    storage.get_client = Mock(return_value=client)
    storage.refresh_from_db = Mock()
    storage.is_mapping_same = Mock(return_value=True)

    stats = {"primaries": {"store": {"size_in_bytes": 1024}}}
    client.indices.stats.return_value = {"_shards": {"failed": 0}, "indices": {index: stats}}

    aliases = {}
    for date in ("20010102", "20010103"):
        aliases[f"write_{date}_sample_logs"] = {}
        aliases[f"sample_logs_{date}_read"] = {}
    client.indices.get_alias.return_value = {
        index: {"aliases": aliases},
        "v2_sample_logs_20010101_0": {"aliases": {"sample_logs_20010102_read": {}}},
    }
    client.indices.get_mapping.return_value = {index: {"mappings": {"properties": {"log": {"type": "text"}}}}}

    with patch.object(ESStorage, "now", new_callable=PropertyMock, return_value=now):
        yield storage, client, index


@pytest.mark.parametrize(
    ("cluster_id", "shadow_ids", "skip_ids", "expected"),
    [
        (10, [], [], BATCH_MODE_OFF),
        (10, [10], [], BATCH_MODE_SHADOW),
        (10, ["10"], [], BATCH_MODE_SHADOW),
        (10, [], [10], BATCH_MODE_SKIP),
        (10, [10], [10], BATCH_MODE_SKIP),
        (10, ["*"], [], BATCH_MODE_SHADOW),
        (10, ["*"], ["*"], BATCH_MODE_SKIP),
        (None, [10], [10], BATCH_MODE_OFF),
        (None, ["*"], [], BATCH_MODE_SHADOW),
    ],
)
def test_get_rotation_batch_mode(mocker, cluster_id, shadow_ids, skip_ids, expected):
    mocker.patch("metadata.task.es_rotation.settings.ES_INDEX_ROTATION_BATCH_SHADOW_CLUSTER_IDS", shadow_ids)
    mocker.patch("metadata.task.es_rotation.settings.ES_INDEX_ROTATION_BATCH_SKIP_CLUSTER_IDS", skip_ids)
    assert get_rotation_batch_mode(cluster_id) == expected


@pytest.mark.parametrize(
    ("change", "expected_skip", "expected_reason"),
    [
        ("none", True, "current"),
        ("size", False, "over_slice_size"),
        ("missing_read", False, "read_alias_mismatch"),
        ("wrong_write", False, "write_alias_mismatch"),
        ("duplicate_write", False, "write_alias_mismatch"),
        ("mapping_changed", False, "mapping_changed"),
        ("mapping_missing", False, "mapping_missing"),
        ("expired", False, "expired"),
        ("archive", False, "need_archive"),
        ("warm", False, "need_warm_phase"),
        ("ahead_of_now", False, "ahead_of_now"),
        ("invalid_slice_gap", False, "invalid_slice_gap"),
        ("partial_shards", False, "batch_snapshot_unavailable"),
        ("batch_failed", False, "batch_snapshot_unavailable"),
        ("prefix", False, "index_missing"),
        ("route", False, "route_changed"),
        ("invalid_settings", False, "invalid_settings"),
        ("v1_index", False, "index_missing"),
    ],
)
def test_check_rotation_batch_decisions(rotation, change, expected_skip, expected_reason):
    storage, client, index = rotation
    stats = client.indices.stats.return_value
    aliases = client.indices.get_alias.return_value
    mappings = client.indices.get_mapping.return_value

    if change == "size":
        stats["indices"][index]["primaries"]["store"]["size_in_bytes"] = 1024**3 + 1
    elif change == "missing_read":
        del aliases[index]["aliases"]["sample_logs_20010103_read"]
    elif change == "wrong_write":
        del aliases[index]["aliases"]["write_20010103_sample_logs"]
    elif change == "duplicate_write":
        aliases["other_index"] = {"aliases": {"write_20010103_sample_logs": {}}}
    elif change == "mapping_changed":
        storage.is_mapping_same.return_value = False
    elif change == "mapping_missing":
        mappings.clear()
    elif change == "expired":
        storage.retention = 0
    elif change == "archive":
        storage.archive_index_days = 1
        stats["indices"]["v2_sample_logs_20010101_0"] = stats["indices"].pop(index)
        aliases["v2_sample_logs_20010101_0"] = aliases.pop(index)
        mappings["v2_sample_logs_20010101_0"] = mappings.pop(index)
    elif change == "warm":
        storage.warm_phase_days = 1
        stats["indices"]["v2_sample_logs_20010101_0"] = stats["indices"].pop(index)
        aliases["v2_sample_logs_20010101_0"] = aliases.pop(index)
        mappings["v2_sample_logs_20010101_0"] = mappings.pop(index)
    elif change == "ahead_of_now":
        ahead = "v2_sample_logs_20010103_0"
        stats["indices"][ahead] = stats["indices"].pop(index)
        aliases[ahead] = aliases.pop(index)
        mappings[ahead] = mappings.pop(index)
    elif change == "invalid_slice_gap":
        storage.slice_gap = -1
    elif change == "partial_shards":
        stats["_shards"]["failed"] = 1
    elif change == "batch_failed":
        client.indices.get_alias.side_effect = TimeoutError("es timeout")
    elif change == "prefix":
        stats["indices"]["v2_sample_logs_longer_20010102_0"] = stats["indices"].pop(index)
    elif change == "route":
        storage.refresh_from_db.side_effect = lambda: setattr(storage, "storage_cluster_id", 2)
    elif change == "invalid_settings":
        storage.index_settings = "{}"
    elif change == "v1_index":
        v1 = "sample_logs_20010102_0"
        stats["indices"][v1] = stats["indices"].pop(index)
        aliases[v1] = aliases.pop(index)
        mappings[v1] = mappings.pop(index)

    [(row, snapshot)] = iter_rotation_batches([storage])
    result = check_rotation_batch(row, snapshot)

    assert result.can_skip is expected_skip
    assert result.reason == expected_reason


def test_previous_write_day_alias_triggers_fallback(rotation, settings):
    storage, client, index = rotation
    settings.ES_STORAGE_OFFSET_HOURS = 8
    now = datetime.datetime(2001, 1, 2, 0, 5, tzinfo=datetime.UTC)
    with patch.object(ESStorage, "now", new_callable=PropertyMock, return_value=now):
        [(row, snapshot)] = iter_rotation_batches([storage])
        result = check_rotation_batch(row, snapshot)

    assert result.can_skip is False
    assert result.reason == "write_alias_mismatch"
    assert result.target_dates == ("20010101", "20010102", "20010103")


def test_cross_day_alias_precreation_triggers_fallback(rotation, settings):
    settings.ES_STORAGE_OFFSET_HOURS = 8
    storage, client, index = rotation

    # 跨日前（23:50）：20010102 与 20010103 别名均已存在 -> 可跳过
    [(row, snapshot)] = iter_rotation_batches([storage])
    before_midnight = check_rotation_batch(row, snapshot)
    assert before_midnight.can_skip is True
    assert before_midnight.target_dates == ("20010102", "20010103")

    # 跨日后（次日 00:05）：需要预建 20010104 别名，批量快照不含次日别名 -> 必须回退原流程
    after_midnight = datetime.datetime(2001, 1, 3, 0, 5, tzinfo=datetime.UTC)
    with patch.object(ESStorage, "now", new_callable=PropertyMock, return_value=after_midnight):
        result = check_rotation_batch(row, snapshot)

    assert result.can_skip is False
    assert result.reason == "write_alias_mismatch"
    assert result.target_dates == ("20010102", "20010103", "20010104")


def test_es56_partial_404_with_new_table_preserves_healthy_tables(rotation):
    storage, client, index = rotation
    new_table = _make_storage(table_id="sample.new_table")
    new_table.get_client = Mock(return_value=client)
    new_table.refresh_from_db = Mock()
    new_table.is_mapping_same = Mock(return_value=True)

    index_aliases = client.indices.get_alias.return_value
    # 模拟 ES 5.6.16 多模式 get_alias：顶层同时包含 error/status 与健康表的已命中条目
    partial_write_body = {
        "error": "alias [write_*_sample_new_table] missing",
        "status": 404,
        index: {
            "aliases": {
                "write_20010102_sample_logs": {},
                "write_20010103_sample_logs": {},
            }
        },
    }
    client.indices.get_alias.side_effect = [
        index_aliases,
        elasticsearch5.NotFoundError(404, "alias missing", partial_write_body),
    ]

    [(healthy_row, healthy_snapshot), (new_row, new_snapshot)] = iter_rotation_batches([storage, new_table])

    assert check_rotation_batch(healthy_row, healthy_snapshot).can_skip is True
    new_result = check_rotation_batch(new_row, new_snapshot)
    assert new_result.can_skip is False
    assert new_result.reason == "index_missing"
    assert _extract_es_alias_payload({"error": {"type": "alias_not_found_exception"}, "status": 404}) == {}


@pytest.mark.parametrize("mapping_matches", [True, False])
def test_batch_reuses_prefetched_mapping_without_per_table_get_mapping(rotation, mapping_matches):
    storage, client, index = rotation
    del storage.is_mapping_same
    storage.es_client = Mock()
    db_properties = (
        {"log": {"type": "text"}} if mapping_matches else {"log": {"type": "text"}, "extra": {"type": "long"}}
    )
    with (
        patch.object(ESStorage, "es_version", new_callable=PropertyMock, return_value=7),
        patch.object(
            ESStorage,
            "index_body",
            new_callable=PropertyMock,
            return_value={"mappings": {"properties": db_properties}},
        ),
    ):
        [(row, snapshot)] = iter_rotation_batches([storage])
        result = check_rotation_batch(row, snapshot)

    assert result.can_skip is mapping_matches
    client.indices.get_mapping.assert_called_once_with(index=index, ignore_unavailable=True)
    storage.es_client.indices.get_mapping.assert_not_called()


def test_batch_mapping_failure_falls_back_without_per_table_read(rotation):
    storage, client, _ = rotation
    client.indices.get_mapping.side_effect = TimeoutError("mapping timeout")

    [(row, snapshot)] = iter_rotation_batches([storage])
    result = check_rotation_batch(row, snapshot)

    assert snapshot is not None
    assert snapshot.index_mappings == {}
    assert result.can_skip is False
    assert result.reason == "mapping_missing"
    storage.is_mapping_same.assert_not_called()


def test_queries_are_shared_only_within_cluster_and_tenant(rotation):
    storage, _, _ = rotation
    others = []
    for tenant, cluster in [("example", 1), (None, 1), ("example", 2)]:
        other = _make_storage(table_id="sample.second", bk_tenant_id=tenant, cluster_id=cluster)
        other.get_client = Mock()
        other.get_client.return_value.indices.stats.return_value = {"_shards": {"failed": 0}, "indices": {}}
        other.get_client.return_value.indices.get_alias.return_value = {}
        other.get_client.return_value.indices.get_mapping.return_value = {}
        others.append(other)

    list(iter_rotation_batches([storage, *others]))
    assert [s.get_client.call_count for s in [storage, *others]] == [1, 0, 1, 1]


def _stub_lifecycle_methods(storage):
    storage.get_rotation_state = Mock(return_value=(True, set()))
    storage.create_index_and_aliases = Mock()
    storage.update_index_and_aliases = Mock()
    storage.create_snapshot = Mock()
    storage.clean_index_v2 = Mock()
    storage.clean_history_es_index = Mock()
    storage.clean_snapshot = Mock()
    storage.reallocate_index = Mock()


def test_cluster_lock_off_mode_runs_original_flow_without_batch_queries(rotation, mocker):
    storage, client, _ = rotation
    _stub_lifecycle_methods(storage)
    mocker.patch("metadata.task.es_rotation.settings.ES_INDEX_ROTATION_BATCH_SHADOW_CLUSTER_IDS", [])
    mocker.patch("metadata.task.es_rotation.settings.ES_INDEX_ROTATION_BATCH_SKIP_CLUSTER_IDS", [])
    mocker.patch.object(tasks.settings, "ES_INDEX_ROTATION_SLEEP_INTERVAL_SECONDS", 3)
    mocker.patch.object(tasks.models.ESStorage.objects, "filter", return_value=[storage])
    mocker.patch.object(
        tasks.models.ResultTable.objects, "filter"
    ).return_value.exclude.return_value.exists.return_value = False
    mocker.patch.object(tasks.metrics, "report_all")
    sleep = mocker.patch.object(tasks.time, "sleep")
    mock_iter = mocker.patch.object(tasks, "iter_rotation_batches")

    tasks._manage_es_storage_with_cluster_lock([1], cluster_id=1)

    mock_iter.assert_not_called()
    client.indices.stats.assert_not_called()
    storage.get_rotation_state.assert_called_once_with()
    storage.update_index_and_aliases.assert_called_once_with(ahead_time=1440, cleanup_candidates=set())
    storage.clean_index_v2.assert_called_once_with(cleanup_candidates=set())
    storage.reallocate_index.assert_called_once_with()
    sleep.assert_called_once_with(3)


def test_cluster_lock_skip_mode_skips_only_rotation_and_keeps_cleanup_and_sleep(rotation, mocker):
    storage, _, _ = rotation
    _stub_lifecycle_methods(storage)
    fallback = _make_storage(table_id="sample.fallback")
    fallback.get_client = storage.get_client
    fallback.refresh_from_db = Mock()
    fallback.is_mapping_same = Mock(return_value=True)
    _stub_lifecycle_methods(fallback)

    mocker.patch("metadata.task.es_rotation.settings.ES_INDEX_ROTATION_BATCH_SHADOW_CLUSTER_IDS", [])
    mocker.patch("metadata.task.es_rotation.settings.ES_INDEX_ROTATION_BATCH_SKIP_CLUSTER_IDS", [1])
    mocker.patch.object(tasks.settings, "ES_INDEX_ROTATION_SLEEP_INTERVAL_SECONDS", 3)
    mocker.patch.object(tasks.models.ESStorage.objects, "filter", return_value=[storage, fallback])
    mocker.patch.object(
        tasks.models.ResultTable.objects, "filter"
    ).return_value.exclude.return_value.exists.return_value = False
    mocker.patch.object(tasks.metrics, "report_all")
    sleep = mocker.patch.object(tasks.time, "sleep")

    tasks._manage_es_storage_with_cluster_lock([1, 2], cluster_id=1)

    # 健康表仅跳过轮转判断与写入，清理/冷热维护与原有节流完全保留
    storage.get_rotation_state.assert_not_called()
    storage.update_index_and_aliases.assert_not_called()
    storage.create_snapshot.assert_called_once_with()
    storage.clean_index_v2.assert_called_once_with(cleanup_candidates={"v2_sample_logs_20010101_0"})
    storage.clean_history_es_index.assert_called_once_with()
    storage.clean_snapshot.assert_called_once_with()
    storage.reallocate_index.assert_called_once_with()

    # 信息缺失的表回退原流程
    fallback.get_rotation_state.assert_called_once_with()
    fallback.update_index_and_aliases.assert_called_once_with(ahead_time=1440, cleanup_candidates=set())
    fallback.clean_index_v2.assert_called_once_with(cleanup_candidates=set())
    fallback.reallocate_index.assert_called_once_with()
    assert [call.args[0] for call in sleep.call_args_list] == [3, 3]


@pytest.mark.parametrize("error", [tasks.RetryError(Mock()), RuntimeError()])
def test_skip_mode_lifecycle_error_does_not_count_as_skipped(rotation, mocker, error):
    storage, _, _ = rotation
    _stub_lifecycle_methods(storage)
    storage.create_snapshot.side_effect = error
    mocker.patch.object(tasks, "get_rotation_batch_mode", return_value=BATCH_MODE_SKIP)
    mocker.patch.object(tasks.models.ESStorage.objects, "filter", return_value=[storage])
    result_tables = mocker.patch.object(tasks.models.ResultTable.objects, "filter")
    result_tables.return_value.exclude.return_value.exists.return_value = False
    mocker.patch.object(tasks.metrics, "report_all")
    mocker.patch.object(tasks.time, "sleep")
    info_log = mocker.patch.object(tasks.logger, "info")

    tasks._manage_es_storage_with_cluster_lock([1], cluster_id=1)

    storage.get_rotation_state.assert_not_called()
    storage.create_snapshot.assert_called_once_with()
    summary = next(call for call in info_log.call_args_list if "would_skip->[%s]" in call.args[0])
    assert summary.args[4:6] == (1, 0)
    assert not any("skip rotation" in call.args[0] for call in info_log.call_args_list)


def test_skip_mode_falls_back_if_snapshot_expires_during_result_table_query(rotation, mocker):
    storage, _, _ = rotation
    _stub_lifecycle_methods(storage)
    monotonic = mocker.patch.object(tasks.time, "monotonic", return_value=100.0)

    def slow_exists():
        monotonic.return_value += 16.0
        return False

    mocker.patch.object(tasks, "get_rotation_batch_mode", return_value=BATCH_MODE_SKIP)
    mocker.patch.object(tasks.models.ESStorage.objects, "filter", return_value=[storage])
    result_tables = mocker.patch.object(tasks.models.ResultTable.objects, "filter")
    result_tables.return_value.exclude.return_value.exists.side_effect = slow_exists
    mocker.patch.object(tasks.metrics, "report_all")
    mocker.patch.object(tasks.time, "sleep")
    info_log = mocker.patch.object(tasks.logger, "info")

    tasks._manage_es_storage_with_cluster_lock([1], cluster_id=1)

    storage.get_rotation_state.assert_called_once_with()
    storage.update_index_and_aliases.assert_called_once_with(ahead_time=storage.slice_gap, cleanup_candidates=set())
    storage.clean_index_v2.assert_called_once_with(cleanup_candidates=set())
    summary = next(call for call in info_log.call_args_list if "would_skip->[%s]" in call.args[0])
    assert summary.args[4:6] == (1, 0)


@pytest.mark.parametrize(
    "divergence_case",
    [
        "none",
        "index_missing",
        "live_alias_missing",
        "read_alias_options_changed",
        "write_alias_options_changed",
        "post_index_changed",
    ],
)
def test_cluster_lock_shadow_mode_runs_original_flow_and_logs_divergences(rotation, mocker, divergence_case):
    storage, client, index = rotation
    storage.es_client = client
    _stub_lifecycle_methods(storage)

    base_latest = {
        "datetime_object": datetime.datetime(2001, 1, 2, 0, 0, tzinfo=datetime.UTC),
        "index": 0,
        "size": 1024,
    }
    batch_aliases = client.indices.get_alias.return_value
    if divergence_case == "index_missing":
        storage.get_rotation_state.return_value = (False, set())
        storage.current_index_info = Mock(side_effect=elasticsearch5.NotFoundError(404, "index not found", {}))
    elif divergence_case == "live_alias_missing":
        storage.current_index_info = Mock(return_value=base_latest)
        # 批读 2 次正常，旁路实时校验时写别名缺失触发分歧
        client.indices.get_alias.side_effect = [
            batch_aliases,
            batch_aliases,
            {index: batch_aliases[index]},
            elasticsearch5.NotFoundError(404, "alias missing", {}),
        ]
    elif divergence_case == "read_alias_options_changed":
        storage.current_index_info = Mock(return_value=base_latest)
        mutated_attached = {
            "aliases": {
                **batch_aliases[index]["aliases"],
                "sample_logs_20010102_read": {"filter": {"term": {"env": "prod"}}},
            }
        }
        client.indices.get_alias.side_effect = [
            batch_aliases,
            batch_aliases,
            {index: mutated_attached},
            {index: {"aliases": {"write_20010102_sample_logs": {}}}},
            {index: {"aliases": {"write_20010103_sample_logs": {}}}},
        ]
    elif divergence_case == "write_alias_options_changed":
        storage.current_index_info = Mock(return_value=base_latest)
        client.indices.get_alias.side_effect = [
            batch_aliases,
            batch_aliases,
            {index: batch_aliases[index]},
            {index: {"aliases": {"write_20010102_sample_logs": {"routing": "1"}}}},
        ]
    else:
        storage.current_index_info = (
            Mock(side_effect=[base_latest, {**base_latest, "index": 1}])
            if divergence_case == "post_index_changed"
            else Mock(return_value=base_latest)
        )
        # 批读 2 次 + 旁路实时校验 3 次（index 别名 + 今日/次日写别名）
        client.indices.get_alias.side_effect = [
            batch_aliases,
            batch_aliases,
            {index: batch_aliases[index]},
            {index: {"aliases": {"write_20010102_sample_logs": {}}}},
            {index: {"aliases": {"write_20010103_sample_logs": {}}}},
        ]

    mocker.patch("metadata.task.es_rotation.settings.ES_INDEX_ROTATION_BATCH_SHADOW_CLUSTER_IDS", [1])
    mocker.patch("metadata.task.es_rotation.settings.ES_INDEX_ROTATION_BATCH_SKIP_CLUSTER_IDS", [])
    mocker.patch.object(tasks.settings, "ES_INDEX_ROTATION_SLEEP_INTERVAL_SECONDS", 3)
    mocker.patch.object(tasks.models.ESStorage.objects, "filter", return_value=[storage])
    mocker.patch.object(
        tasks.models.ResultTable.objects, "filter"
    ).return_value.exclude.return_value.exists.return_value = False
    mocker.patch.object(tasks.metrics, "report_all")
    sleep = mocker.patch.object(tasks.time, "sleep")
    warn_log = mocker.patch.object(tasks.logger, "warning")

    tasks._manage_es_storage_with_cluster_lock([1], cluster_id=1)

    # 旁路模式无论是否发现分歧，都始终执行原流程与原节流
    storage.get_rotation_state.assert_called_once_with()
    if divergence_case == "index_missing":
        storage.create_index_and_aliases.assert_called_once_with(1440)
        storage.update_index_and_aliases.assert_not_called()
    else:
        storage.update_index_and_aliases.assert_called_once_with(ahead_time=1440, cleanup_candidates=set())
    storage.clean_index_v2.assert_called_once_with(cleanup_candidates=set())
    storage.reallocate_index.assert_called_once_with()
    sleep.assert_called_once_with(3)

    if divergence_case == "none":
        warn_log.assert_not_called()
    else:
        warn_log.assert_called_once()
        divergence_arg = warn_log.call_args.args[-1]
        if divergence_case == "index_missing":
            assert divergence_arg == "live_index_missing"
        elif divergence_case in ("live_alias_missing", "write_alias_options_changed"):
            assert divergence_arg.startswith("write_alias_mismatch:")
        elif divergence_case == "read_alias_options_changed":
            assert divergence_arg.startswith("read_alias_mismatch:")
        else:
            assert divergence_arg.startswith("post_latest_index_changed:")


def test_iter_rotation_batches_refreshes_stale_snapshot_for_remaining_tables(rotation, mocker):
    from metadata.task import es_rotation

    first, client, first_index = rotation
    second = _make_storage(table_id="sample.second")
    second.get_client = Mock(return_value=client)
    second.refresh_from_db = Mock()
    second.is_mapping_same = Mock(return_value=True)
    second_index = "v2_sample_second_20010102_0"

    both_stats = {
        "_shards": {"failed": 0},
        "indices": {
            first_index: {"primaries": {"store": {"size_in_bytes": 1024}}},
            second_index: {"primaries": {"store": {"size_in_bytes": 1024}}},
        },
    }
    second_aliases_initial = {
        "write_20010102_sample_second": {},
        "sample_second_20010102_read": {},
        "write_20010103_sample_second": {},
        "sample_second_20010103_read": {},
    }
    initial_aliases = {
        first_index: client.indices.get_alias.return_value[first_index],
        second_index: {"aliases": second_aliases_initial},
    }
    refreshed_aliases = {
        second_index: {"aliases": {"sample_second_20010102_read": {}, "sample_second_20010103_read": {}}}
    }
    client.indices.stats.side_effect = [
        both_stats,
        {"_shards": {"failed": 0}, "indices": {second_index: {"primaries": {"store": {"size_in_bytes": 1024}}}}},
    ]
    client.indices.get_alias.side_effect = [
        initial_aliases,
        initial_aliases,
        refreshed_aliases,
        refreshed_aliases,
    ]
    client.indices.get_mapping.return_value = {
        first_index: {"mappings": {"properties": {"log": {"type": "text"}}}},
        second_index: {"mappings": {"properties": {"log": {"type": "text"}}}},
    }

    clock = {"now": 100.0}
    mocker.patch.object(es_rotation.time, "monotonic", side_effect=lambda: clock["now"])

    batch_iter = iter_rotation_batches([first, second], max_age_seconds=15.0)
    row1, snap1 = next(batch_iter)
    assert check_rotation_batch(row1, snap1, max_age_seconds=15.0).can_skip is True

    # 处理第一张表耗时超过快照有效期，第二张表的写别名在此期间被移除 -> 应对剩余表自动重读
    clock["now"] = 120.0
    assert check_rotation_batch(second, snap1, max_age_seconds=15.0).reason == "snapshot_stale"

    row2, snap2 = next(batch_iter)
    assert snap2 is not snap1
    result2 = check_rotation_batch(row2, snap2, max_age_seconds=15.0)
    assert result2.can_skip is False
    assert result2.reason == "write_alias_mismatch"
    assert client.indices.stats.call_count == 2


def test_cluster_lock_rereads_batch_mode_at_batch_boundary(rotation, mocker):
    first, _, _ = rotation
    _stub_lifecycle_methods(first)
    second = _make_storage(table_id="sample.second")
    second.get_client = first.get_client
    second.refresh_from_db = Mock()
    second.is_mapping_same = Mock(return_value=True)
    _stub_lifecycle_methods(second)

    mocker.patch.object(tasks, "ROTATION_BATCH_SIZE", 1)
    mocker.patch.object(tasks, "get_rotation_batch_mode", side_effect=[BATCH_MODE_SKIP, BATCH_MODE_OFF])
    mocker.patch.object(tasks.settings, "ES_INDEX_ROTATION_SLEEP_INTERVAL_SECONDS", 0)
    mocker.patch.object(tasks.models.ESStorage.objects, "filter", return_value=[first, second])
    mocker.patch.object(
        tasks.models.ResultTable.objects, "filter"
    ).return_value.exclude.return_value.exists.return_value = False
    mocker.patch.object(tasks.metrics, "report_all")

    tasks._manage_es_storage_with_cluster_lock([1, 2], cluster_id=1)

    first.get_rotation_state.assert_not_called()
    second.get_rotation_state.assert_called_once_with()
    second.update_index_and_aliases.assert_called_once_with(ahead_time=1440, cleanup_candidates=set())


def test_get_rotation_batch_mode_falls_back_to_off_on_settings_error(rotation, mocker):
    from metadata.task import es_rotation

    storage, _, _ = rotation
    _stub_lifecycle_methods(storage)

    class BrokenSettings:
        def __getattr__(self, name):
            if name.startswith("ES_INDEX_ROTATION_BATCH_"):
                raise RuntimeError("redis unavailable")
            raise AttributeError(name)

    mocker.patch.object(es_rotation, "settings", BrokenSettings())
    assert get_rotation_batch_mode(1) == BATCH_MODE_OFF

    mocker.patch.object(tasks.settings, "ES_INDEX_ROTATION_SLEEP_INTERVAL_SECONDS", 0)
    mocker.patch.object(tasks.models.ESStorage.objects, "filter", return_value=[storage])
    mocker.patch.object(
        tasks.models.ResultTable.objects, "filter"
    ).return_value.exclude.return_value.exists.return_value = False
    mocker.patch.object(tasks.metrics, "report_all")

    tasks._manage_es_storage_with_cluster_lock([1], cluster_id=1)

    storage.get_rotation_state.assert_called_once_with()
    storage.update_index_and_aliases.assert_called_once_with(ahead_time=1440, cleanup_candidates=set())


def test_cluster_lock_migrated_table_runs_original_flow_even_when_task_cluster_skips(rotation, mocker):
    migrated, client, _ = rotation
    migrated.storage_cluster_id = 2
    _stub_lifecycle_methods(migrated)

    mocker.patch("metadata.task.es_rotation.settings.ES_INDEX_ROTATION_BATCH_SHADOW_CLUSTER_IDS", [])
    mocker.patch("metadata.task.es_rotation.settings.ES_INDEX_ROTATION_BATCH_SKIP_CLUSTER_IDS", [1])
    mocker.patch.object(tasks.settings, "ES_INDEX_ROTATION_SLEEP_INTERVAL_SECONDS", 0)
    mocker.patch.object(tasks.models.ESStorage.objects, "filter", return_value=[migrated])
    mocker.patch.object(
        tasks.models.ResultTable.objects, "filter"
    ).return_value.exclude.return_value.exists.return_value = False
    mocker.patch.object(tasks.metrics, "report_all")

    tasks._manage_es_storage_with_cluster_lock([1], cluster_id=1)

    client.indices.stats.assert_not_called()
    migrated.get_rotation_state.assert_called_once_with()
    migrated.update_index_and_aliases.assert_called_once_with(ahead_time=1440, cleanup_candidates=set())


def test_cluster_lock_shadow_mode_counts_verify_errors_separately(rotation, mocker):
    storage, client, index = rotation
    storage.es_client = client
    _stub_lifecycle_methods(storage)

    base_latest = {
        "datetime_object": datetime.datetime(2001, 1, 2, 0, 0, tzinfo=datetime.UTC),
        "index": 0,
        "size": 1024,
    }
    storage.current_index_info = Mock(return_value=base_latest)
    batch_aliases = client.indices.get_alias.return_value
    client.indices.get_alias.side_effect = [
        batch_aliases,
        batch_aliases,
        {index: batch_aliases[index]},
        TimeoutError("es read timeout"),
    ]

    mocker.patch("metadata.task.es_rotation.settings.ES_INDEX_ROTATION_BATCH_SHADOW_CLUSTER_IDS", [1])
    mocker.patch("metadata.task.es_rotation.settings.ES_INDEX_ROTATION_BATCH_SKIP_CLUSTER_IDS", [])
    mocker.patch.object(tasks.settings, "ES_INDEX_ROTATION_SLEEP_INTERVAL_SECONDS", 0)
    mocker.patch.object(tasks.models.ESStorage.objects, "filter", return_value=[storage])
    mocker.patch.object(
        tasks.models.ResultTable.objects, "filter"
    ).return_value.exclude.return_value.exists.return_value = False
    mocker.patch.object(tasks.metrics, "report_all")
    info_log = mocker.patch.object(tasks.logger, "info")

    tasks._manage_es_storage_with_cluster_lock([1], cluster_id=1)

    summary_calls = [call for call in info_log.call_args_list if "verify_errors->[%s]" in call.args[0]]
    assert len(summary_calls) == 1
    # cluster_id, batch_modes, total, would_skip, skipped, verified, divergences, verify_errors
    assert summary_calls[0].args[1:] == (1, "shadow", 1, 1, 0, 0, 0, 1)
