"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

import json
from datetime import datetime, timedelta
from unittest import mock

import elasticsearch
import elasticsearch5
import elasticsearch6
import pytest
from dateutil import tz
from elasticsearch import NotFoundError
from tenacity import RetryError

from metadata.models import ESStorage
from metadata.task.tasks import _manage_es_storage


@pytest.fixture
def es_storage():
    # 创建一个mock的返回值
    es_storage_ins = ESStorage(
        table_id="2_bklog.test_rotation", need_create_index=True, slice_gap=1440, time_zone=0, date_format="%Y%m%d"
    )

    # 计数器来控制 mock 返回值
    call_count = 0

    def mock_current_index_info():
        nonlocal call_count
        if call_count == 0:
            # 第一次返回超前的 datetime 对象
            call_count += 1
            return {
                "index_version": "v2",
                "datetime_object": datetime(2024, 10, 16, 0, 0, tzinfo=tz.tzutc()),
                "index": 0,
                "size": 18498270403,
            }
        else:
            # 第二次返回不过期的 datetime 对象
            return {
                "index_version": "v2",
                "datetime_object": datetime(2024, 10, 15, 0, 0, tzinfo=tz.tzutc()),
                "index": 0,
                "size": 18498270403,
            }

    es_storage_ins.is_index_enable = mock.Mock(return_value=True)
    es_storage_ins.current_index_info = mock.Mock(side_effect=mock_current_index_info)
    es_storage_ins.slice_size = 10
    es_storage_ins.retention = 30
    es_storage_ins.warm_phase_days = 0

    es_storage_ins.is_mapping_same = mock.Mock(return_value=True)
    # 使用 patch.object 来模拟 now 属性
    with mock.patch.object(ESStorage, "now", new_callable=mock.PropertyMock) as mock_now:
        # 定义 now 属性返回的模拟值
        mock_now.return_value = datetime(2024, 10, 15, 10, 0, tzinfo=tz.tzutc())
        yield es_storage_ins


@pytest.fixture
def mock_es_client():
    client = mock.Mock()
    # Mock the return value of indices.stats to simulate a real response
    client.indices.stats.return_value = {"indices": {"ready_index": {"total": {"store": {"size_in_bytes": 123456}}}}}
    client.indices.indices.delete.return_value = None
    return client


EXPECTED_CURRENT_ALIAS = "write_20241015_2_bklog_test_rotation"
EXPECTED_FUTURE_ALIAS = "write_20241016_2_bklog_test_rotation"
EXPECTED_FUTURE_INDEX = "v2_2_bklog_test_rotation_20241016_0"
PAST_AVAILABLE_INDEX = "v2_2_bklog_test_rotation_20241015_0"
PREFIX_COLLISION_TABLE_ID = "2_bklog.application"
PREFIX_COLLISION_V2_INDEX = "v2_2_bklog_application_extra_20260915_0"
VALID_V2_INDEX = "v2_2_bklog_application_20260915_0"
VALID_V1_INDEX = "2_bklog_application_20260915_0"


@pytest.fixture
def prefix_collision_es_storage():
    storage = ESStorage(table_id=PREFIX_COLLISION_TABLE_ID, time_zone=0, date_format="%Y%m%d")
    storage.es_client = mock.Mock()
    return storage


def test_get_index_stats_filters_longer_v2_index_prefix(prefix_collision_es_storage):
    valid_index_info = {"primaries": {"store": {"size_in_bytes": 1}}}
    prefix_collision_es_storage.es_client.indices.stats.return_value = {
        "indices": {
            PREFIX_COLLISION_V2_INDEX: {"primaries": {"store": {"size_in_bytes": 2}}},
            VALID_V2_INDEX: valid_index_info,
        }
    }

    index_info_map, index_version = prefix_collision_es_storage.get_index_stats()

    assert index_version == "v2"
    assert index_info_map == {VALID_V2_INDEX: valid_index_info}
    prefix_collision_es_storage.es_client.indices.stats.assert_called_once_with(
        index=prefix_collision_es_storage.search_format_v2()
    )


def test_get_index_stats_ignores_v1_after_v2_prefix_collision(prefix_collision_es_storage):
    prefix_collision_es_storage.es_client.indices.stats.return_value = {
        "indices": {PREFIX_COLLISION_V2_INDEX: {}, VALID_V1_INDEX: {}},
    }

    assert prefix_collision_es_storage.get_index_stats() == ({}, "")
    prefix_collision_es_storage.es_client.indices.stats.assert_called_once_with(
        index=prefix_collision_es_storage.search_format_v2()
    )


def test_current_index_info_treats_prefix_collisions_as_not_found(prefix_collision_es_storage):
    prefix_collision_es_storage.es_client.indices.stats.return_value = {
        "indices": {PREFIX_COLLISION_V2_INDEX: {}},
    }

    with pytest.raises(elasticsearch5.NotFoundError):
        ESStorage.current_index_info.__wrapped__(prefix_collision_es_storage)


@pytest.mark.django_db(databases="__all__")
def test_should_create_index_logic(es_storage):
    """
    测试_should_create_index方法的逻辑，包括归档时间的验证
    """

    # Mock返回current_index_info的不同情况
    def mock_current_index_info_before_archive():
        return {
            "index_version": "v2",
            "datetime_object": datetime(2024, 10, 10, 0, 0, tzinfo=tz.tzutc()),  # 早于归档时间点
            "index": 0,
            "size": 1 * 1024**3,
        }

    def mock_current_index_info_after_archive():
        return {
            "index_version": "v2",
            "datetime_object": datetime(2024, 10, 18, 0, 0, tzinfo=tz.tzutc()),  # 晚于归档时间点
            "index": 0,
            "size": 1 * 1024**3,
        }

    # Mock方法和属性
    es_storage.is_mapping_same = mock.Mock(return_value=True)  # 默认mapping相同
    es_storage.archive_index_days = 7  # 设置归档时间为 7 天

    # 使用 mock.patch.object 覆盖 now 属性
    with mock.patch.object(type(es_storage), "now", new=datetime(2024, 10, 20, 0, 0, tzinfo=tz.tzutc())):
        # 场景：索引在归档时间之前
        es_storage.current_index_info = mock.Mock(side_effect=mock_current_index_info_before_archive)
        assert es_storage._should_create_index() is True, "Index is before archive time, should create index."

        # 场景：索引在归档时间之后
        es_storage.current_index_info = mock.Mock(side_effect=mock_current_index_info_after_archive)
        assert es_storage._should_create_index() is False, "Index is after archive time, no need to create."


@pytest.mark.django_db(databases="__all__")
def test_alias_creation_with_ready_index(es_storage, mock_es_client):
    # 场景1：新索引就绪，能够正常创建当前和明天的别名及其对应的索引绑定关系
    es_storage.es_client = mock_es_client
    es_storage.is_index_ready = mock.Mock(return_value=True)
    es_storage.get_current_index_name = mock.Mock(return_value="ready_index")

    mock_es_client.indices.get_alias.side_effect = NotFoundError
    mock_es_client.indices.update_aliases.return_value = {}
    es_storage.create_or_update_aliases()

    update_aliases_calls = mock_es_client.indices.update_aliases.call_args_list
    # 验证第一个调用的参数,即当天的索引->新别名 的绑定关系切换
    first_call_args = update_aliases_calls[0][1]["body"]  # 获取第一个调用的参数
    assert "actions" in first_call_args
    assert "add" in first_call_args["actions"][0]
    assert first_call_args["actions"][0]["add"]["alias"] == EXPECTED_CURRENT_ALIAS
    assert first_call_args["actions"][0]["add"]["index"] == EXPECTED_FUTURE_INDEX

    # 验证第二个调用的参数，即明天的索引->新别名 的绑定关系创建/切换
    second_call_args = update_aliases_calls[1][1]["body"]
    assert "actions" in second_call_args
    assert "add" in second_call_args["actions"][0]
    assert second_call_args["actions"][0]["add"]["alias"] == EXPECTED_FUTURE_ALIAS
    assert second_call_args["actions"][0]["add"]["index"] == EXPECTED_FUTURE_INDEX

    assert mock_es_client.indices.update_aliases.call_count == 2


@pytest.mark.django_db(databases="__all__")
def test_create_or_update_aliases_index_not_ready(es_storage, mock_es_client):
    # 模拟新索引未就绪，那么未来的别名将绑定上次可用的索引
    mock_es_client.cluster.health.return_value = {
        "indices": {
            EXPECTED_FUTURE_INDEX: {"status": "yellow"},  # 设置索引状态为 yellow，表示未就绪
            PAST_AVAILABLE_INDEX: {"status": "green"},  # 设置上次可用的索引状态为 green，表示就绪
        }
    }

    es_storage.es_client = mock_es_client
    with pytest.raises(RetryError):
        is_index_ready = es_storage.is_index_ready(EXPECTED_FUTURE_INDEX)  # noqa

    mock_es_client.indices.get_alias.return_value = {PAST_AVAILABLE_INDEX: {}}

    es_storage.create_or_update_aliases()

    update_aliases_calls = mock_es_client.indices.update_aliases.call_args_list

    # 验证第一个调用的参数,即明天的索引->新别名 的绑定关系切换，此处不应出现当天的别名切换，因为新索引未就绪
    first_call_args = update_aliases_calls[0][1]["body"]  # 获取第一个调用的参数
    assert "actions" in first_call_args
    assert "add" in first_call_args["actions"][0]
    assert first_call_args["actions"][0]["add"]["alias"] == EXPECTED_FUTURE_ALIAS
    assert first_call_args["actions"][0]["add"]["index"] == PAST_AVAILABLE_INDEX

    assert mock_es_client.indices.update_aliases.call_count == 1


class AliasES:
    """只保存别名指向的 ES：别名 -> 索引集合"""

    def __init__(self, aliases):
        self.aliases = {alias: set(indices) for alias, indices in aliases.items()}
        self.indices = self
        self.updated = []

    def get_alias(self, name=None, index=None):
        if name is None:
            return {index: {}}
        if not self.aliases.get(name):
            raise NotFoundError(404, "alias missing", None)
        return {index: {} for index in self.aliases[name]}

    def update_aliases(self, body, **kwargs):
        self.updated.append(body["actions"][0]["add"]["alias"])
        for action in body["actions"]:
            for operation, target in action.items():
                bound = self.aliases.setdefault(target["alias"], set())
                bound.add(target["index"]) if operation == "add" else bound.remove(target["index"])
        return {"acknowledged": True}


def _rotate_aliases(storage, now, latest_index, aliases, ready_indexes, **kwargs):
    storage.es_client = AliasES(aliases)
    storage.current_index_info = mock.Mock(return_value={"datetime_object": latest_index[0], "index": latest_index[1]})
    storage.is_index_ready = mock.Mock(side_effect=lambda index: index in ready_indexes)
    with mock.patch.object(ESStorage, "now", new_callable=mock.PropertyMock, return_value=now):
        assert storage.create_or_update_aliases(**kwargs) is True
    return storage.es_client.aliases


@pytest.mark.parametrize(
    "date_format,slice_gap,now,ahead_time,expected_dates",
    [
        # 轮转时间比数据时间早 8 小时换日：02:00 时数据还写前一天的别名
        ("%Y%m%d", 1440, datetime(2024, 10, 16, 2, 0, tzinfo=tz.tzutc()), 1440, {"20241015", "20241016", "20241017"}),
        ("%Y%m%d", 1440, datetime(2024, 10, 16, 7, 59, tzinfo=tz.tzutc()), 0, {"20241015", "20241016"}),
        # 数据时间也换日后，不再改前一天的别名
        ("%Y%m%d", 1440, datetime(2024, 10, 16, 8, 0, tzinfo=tz.tzutc()), 1440, {"20241016", "20241017"}),
        # 按小时切分时，数据写的始终是 8 小时前的别名
        (
            "%Y%m%d%H",
            120,
            datetime(2024, 10, 16, 12, 30, tzinfo=tz.tzutc()),
            120,
            {"2024101604", "2024101612", "2024101614"},
        ),
        # slice_gap 为 0 时只处理当前周期，不能死循环
        ("%Y%m%d", 0, datetime(2024, 10, 16, 2, 0, tzinfo=tz.tzutc()), 1440, {"20241015", "20241016"}),
    ],
)
def test_write_alias_in_use_follows_latest_index(
    es_storage, settings, date_format, slice_gap, now, ahead_time, expected_dates
):
    settings.ES_STORAGE_OFFSET_HOURS = 8
    es_storage.date_format = date_format
    es_storage.slice_gap = slice_gap
    old_index = "v2_2_bklog_test_rotation_old_0"
    latest_index = f"v2_2_bklog_test_rotation_{now.strftime(date_format)}_3"
    old_aliases = {f"write_{date}_2_bklog_test_rotation": {old_index} for date in expected_dates}
    old_aliases |= {f"2_bklog_test_rotation_{date}_read": {old_index} for date in expected_dates}
    untouched = {"write_20241014_2_bklog_test_rotation": {old_index}}

    aliases = _rotate_aliases(es_storage, now, (now, 3), old_aliases | untouched, {latest_index}, ahead_time=ahead_time)

    # 写别名换到最新索引；读别名两边都留，切换前写入的数据仍能查到
    expected = {f"write_{date}_2_bklog_test_rotation": {latest_index} for date in expected_dates}
    expected |= {f"2_bklog_test_rotation_{date}_read": {old_index, latest_index} for date in expected_dates}
    assert aliases == expected | untouched


@pytest.mark.parametrize("offset_hours", [0, -5])
def test_write_alias_already_covered_is_not_processed_twice(es_storage, settings, offset_hours):
    # 没有偏移，或者偏移为负、轮转时间比数据时间晚：现有周期已经包含数据正在写的别名
    settings.ES_STORAGE_OFFSET_HOURS = offset_hours
    now = datetime(2024, 10, 16, 22, 0, tzinfo=tz.tzutc())
    _rotate_aliases(es_storage, now, (now, 0), {}, {"v2_2_bklog_test_rotation_20241016_0"})

    assert es_storage.es_client.updated == [
        "write_20241016_2_bklog_test_rotation",
        "write_20241017_2_bklog_test_rotation",
    ]


def test_write_alias_in_use_does_not_pull_current_alias_back_when_latest_index_not_ready(es_storage, settings):
    # 前一天的别名还停在更旧的索引上，最新索引 _1 又没有就绪：三个别名都用当天别名已经指向的 _0
    settings.ES_STORAGE_OFFSET_HOURS = 8
    now = datetime(2024, 10, 16, 2, 0, tzinfo=tz.tzutc())
    older, current = "v2_2_bklog_test_rotation_20241015_3", "v2_2_bklog_test_rotation_20241016_0"
    aliases = _rotate_aliases(
        es_storage,
        now,
        (now, 1),
        {
            "write_20241015_2_bklog_test_rotation": {older},
            "write_20241016_2_bklog_test_rotation": {current},
            "write_20241017_2_bklog_test_rotation": {current},
        },
        {older, current},
    )

    assert {alias: indices for alias, indices in aliases.items() if alias.startswith("write_")} == {
        "write_20241015_2_bklog_test_rotation": {current},
        "write_20241016_2_bklog_test_rotation": {current},
        "write_20241017_2_bklog_test_rotation": {current},
    }


def test_is_index_ready_rejects_empty_health_response(es_storage, mock_es_client):
    es_storage.es_client = mock_es_client
    mock_es_client.cluster.health.return_value = {"indices": {}}

    assert ESStorage.is_index_ready.__wrapped__(es_storage, EXPECTED_FUTURE_INDEX) is False


def test_create_or_update_aliases_strict_mode_raises_when_index_not_ready(es_storage, mock_es_client):
    es_storage.es_client = mock_es_client
    es_storage.is_index_ready = mock.Mock(side_effect=RetryError(mock.Mock()))
    mock_es_client.indices.get_alias.side_effect = NotFoundError

    with pytest.raises(RetryError):
        es_storage.create_or_update_aliases(ahead_time=0, strict=True)

    mock_es_client.indices.update_aliases.assert_not_called()


def test_update_aliases_rejects_unacknowledged_response(es_storage, mock_es_client):
    es_storage.es_client = mock_es_client
    es_storage.is_index_ready = mock.Mock(return_value=True)
    mock_es_client.indices.update_aliases.return_value = {"acknowledged": False}

    with pytest.raises(RuntimeError, match="未被集群确认"):
        ESStorage._update_aliases_with_retry.__wrapped__(
            es_storage,
            actions=[{"add": {"index": EXPECTED_FUTURE_INDEX, "alias": EXPECTED_CURRENT_ALIAS}}],
            new_index_name=EXPECTED_FUTURE_INDEX,
        )


def test_strict_mode_ignores_diagnostic_alias_read_failure(es_storage, mock_es_client):
    es_storage.es_client = mock_es_client
    es_storage.is_index_ready = mock.Mock(return_value=True)
    es_storage._update_aliases_with_retry = mock.Mock(return_value=None)
    mock_es_client.indices.get_alias.side_effect = [NotFoundError, RuntimeError("diagnostic read failed")]

    assert es_storage.create_or_update_aliases(ahead_time=0, strict=True) is True
    es_storage._update_aliases_with_retry.assert_called_once()


@pytest.mark.parametrize("force_rotate", [False, True])
@pytest.mark.parametrize("visible_docs", [0, 1])
def test_rotation_keeps_index_bound_to_write_alias(es_storage, mocker, settings, visible_docs, force_rotate):
    """字段变化触发轮转时，写别名指向的索引即使还查不到数据也不删，数据可能刚写入、还没 refresh"""
    settings.ES_STORAGE_OFFSET_HOURS = 8
    now = datetime(2024, 10, 16, 2, 0, tzinfo=tz.tzutc())
    writing_index = "v2_2_bklog_test_rotation_20241016_0"
    client = mock.Mock()
    client.count.return_value = {"count": visible_docs}
    client.indices.get_alias.return_value = {
        writing_index: {
            "aliases": {
                "write_20241015_2_bklog_test_rotation": {},
                "write_20241016_2_bklog_test_rotation": {},
                "2_bklog_test_rotation_20241016_read": {},
            }
        }
    }
    es_storage.es_client = client
    es_storage.current_index_info = mock.Mock(
        return_value={"index_version": "v2", "datetime_object": now.replace(hour=0), "index": 0, "size": 0}
    )
    es_storage.is_mapping_same = mock.Mock(return_value=False)
    es_storage._create_index_with_retry = mock.Mock(return_value={"acknowledged": True})
    mocker.patch.object(es_storage, "refresh_from_db")

    with mock.patch.object(ESStorage, "now", new_callable=mock.PropertyMock, return_value=now):
        assert es_storage.update_index_v2(force_rotate=force_rotate) is True

    client.indices.delete.assert_not_called()
    es_storage._create_index_with_retry.assert_called_once_with("v2_2_bklog_test_rotation_20241016_1")


@pytest.mark.parametrize("force_rotate,created", [(False, []), (True, ["v2_2_bklog_test_rotation_20241016_1"])])
def test_rotation_waits_for_index_without_alias(es_storage, mocker, force_rotate, created):
    """上一轮建的索引还没绑定别名时不再新建，强制轮转除外"""
    now = datetime(2024, 10, 16, 2, 0, tzinfo=tz.tzutc())
    client = mock.Mock()
    client.count.return_value = {"count": 0}
    client.indices.get_alias.return_value = {"v2_2_bklog_test_rotation_20241016_0": {"aliases": {}}}
    es_storage.es_client = client
    es_storage.current_index_info = mock.Mock(
        return_value={"index_version": "v2", "datetime_object": now.replace(hour=0), "index": 0, "size": 0}
    )
    es_storage.is_mapping_same = mock.Mock(return_value=False)
    es_storage._create_index_with_retry = mock.Mock(return_value={"acknowledged": True})
    mocker.patch.object(es_storage, "refresh_from_db")

    with mock.patch.object(ESStorage, "now", new_callable=mock.PropertyMock, return_value=now):
        es_storage.update_index_v2(force_rotate=force_rotate)

    client.indices.delete.assert_not_called()
    assert [call.args[0] for call in es_storage._create_index_with_retry.call_args_list] == created


READ_ALIAS = "2_bklog_test_rotation_20241015_read"
OLD_INDEX = "v2_2_bklog_test_rotation_20241015_9"
LATEST_INDEX = "v2_2_bklog_test_rotation_20241015_10"


@pytest.fixture
def rotation(es_storage, mocker, settings):
    """运行周期任务的别名切换和清理步骤，模拟索引已经创建、等待绑定写别名。"""
    settings.ES_STORAGE_OFFSET_HOURS = 0
    es_storage.index_settings = es_storage.mapping_settings = '{"enabled": true}'
    es_storage.current_index_info = mock.Mock(return_value={"datetime_object": es_storage.now, "index": 10})
    es_storage.is_index_ready = mock.Mock(return_value=True)
    for method in (
        "update_index_v2",
        "can_delete",
        "create_snapshot",
        "clean_history_es_index",
        "clean_snapshot",
        "reallocate_index",
    ):
        mocker.patch.object(es_storage, method, return_value=True)
    mocker.patch("metadata.task.tasks.metrics.report_all")
    mocker.patch.object(ESStorage, "have_snapshot_conf", new_callable=mock.PropertyMock, return_value=True)
    client = AliasES({READ_ALIAS: {OLD_INDEX}, EXPECTED_CURRENT_ALIAS: {OLD_INDEX}})
    es_storage.es_client = client
    client.cat = mock.Mock()
    client.docs = {OLD_INDEX: 0, LATEST_INDEX: 0}

    def get_alias(name=None, index=None, **kwargs):
        if name:
            return AliasES.get_alias(client, name=name)
        return {
            key: {"aliases": {alias: {} for alias, bound in client.aliases.items() if key in bound}}
            for key in client.docs
        }

    client.indexing = {}

    def stats(index, metric=None):
        return {
            "_shards": {"successful": len(client.docs), "total": len(client.docs)},
            "indices": {
                key: {
                    "primaries": {
                        "docs": {"count": count},
                        "indexing": client.indexing.get(key, {"index_total": 0, "index_current": 0}),
                        "store": {"size_in_bytes": 1},
                    }
                }
                for key, count in client.docs.items()
            },
        }

    client.get_alias = mock.Mock(side_effect=get_alias)
    client.stats = mock.Mock(side_effect=stats)
    client.refresh = mock.Mock(side_effect=AssertionError("unexpected refresh"))
    client.delete = mock.Mock()
    client.count = mock.Mock(side_effect=AssertionError("unexpected count"))
    return client


@pytest.mark.parametrize("indices, exists", [([], False), ([LATEST_INDEX], True)])
def test_rotation_state_ignores_other_tables_and_skips_stats_for_single_index(es_storage, rotation, indices, exists):
    rotation.docs = dict.fromkeys([*indices, "v2_2_bklog_test_rotation_extra_20241015_0"], 0)
    assert es_storage.get_rotation_state() == (exists, set())
    rotation.stats.assert_not_called()


@pytest.mark.django_db(databases="__all__")
@pytest.mark.parametrize("cross_day", [False, True])
def test_skip_index_until_round_after_write_alias_switch(es_storage, rotation, cross_day):
    client = rotation
    _manage_es_storage(es_storage)
    assert client.aliases[EXPECTED_CURRENT_ALIAS] == {LATEST_INDEX}
    client.refresh.assert_not_called()
    client.stats.assert_not_called()
    client.delete.assert_not_called()

    next_round = es_storage.now.replace(day=16) if cross_day else es_storage.now
    if cross_day:
        client.docs[EXPECTED_FUTURE_INDEX] = 0
        es_storage.current_index_info.return_value = {"datetime_object": next_round, "index": 0}
    with mock.patch.object(ESStorage, "now", next_round):
        _manage_es_storage(es_storage)
    client.refresh.assert_not_called()
    client.stats.assert_called_once_with(index=es_storage.search_format_v2(), metric="docs,indexing")
    client.delete.assert_called_once_with(index=OLD_INDEX)
    client.count.assert_not_called()


@pytest.mark.django_db(databases="__all__")
def test_skip_nonempty_protected_and_still_writable_indices(es_storage, rotation):
    client = rotation
    previous = "v2_2_bklog_test_rotation_20241014"
    populated, missing, retained, late, custom = [f"{previous}_{i}" for i in range(5)]
    client.docs.update({populated: 1, missing: None, retained: 0, late: 0, custom: 0})
    client.aliases[READ_ALIAS].update(client.docs)
    client.aliases["write_20241014_2_bklog_test_rotation"] = {late}
    client.aliases["custom"] = {custom}
    es_storage.long_term_storage_settings = json.dumps([retained])
    _manage_es_storage(es_storage)
    assert client.aliases[EXPECTED_CURRENT_ALIAS] == {LATEST_INDEX}
    client.refresh.assert_not_called()
    client.delete.assert_not_called()
    client.count.assert_not_called()


@pytest.mark.django_db(databases="__all__")
def test_keep_latest_without_alias_and_previous_write_target(es_storage, rotation):
    # 最新索引尚未就绪，旧写别名继续服务。序号 10 比 9 新。
    es_storage.is_index_ready.return_value = False
    _manage_es_storage(es_storage)
    assert rotation.aliases[EXPECTED_CURRENT_ALIAS] == {OLD_INDEX}
    rotation.refresh.assert_not_called()
    rotation.delete.assert_not_called()


@pytest.mark.django_db(databases="__all__")
def test_standalone_expiry_does_not_query_empty_indices(es_storage, rotation):
    rotation.aliases[EXPECTED_CURRENT_ALIAS] = {LATEST_INDEX}
    assert es_storage.clean_index_v2() is True
    rotation.stats.assert_not_called()
    rotation.refresh.assert_not_called()
    rotation.count.assert_not_called()
    rotation.delete.assert_not_called()


@pytest.mark.django_db(databases="__all__")
@pytest.mark.parametrize(
    "indexing",
    [
        {"index_total": 1, "index_current": 0},
        {"index_total": 0, "index_current": 1},
        {"index_total": 0},
        {},
    ],
)
def test_keep_index_with_unrefreshed_or_unknown_writes(es_storage, rotation, indexing):
    rotation.aliases[EXPECTED_CURRENT_ALIAS] = {LATEST_INDEX}
    rotation.indexing[OLD_INDEX] = indexing
    _manage_es_storage(es_storage)
    rotation.delete.assert_not_called()
    rotation.refresh.assert_not_called()
    rotation.count.assert_not_called()


@pytest.mark.django_db(databases="__all__")
def test_incomplete_stats_skip_empty_cleanup_but_continue_rotation(es_storage, rotation):
    rotation.aliases[EXPECTED_CURRENT_ALIAS] = {LATEST_INDEX}
    response = rotation.stats.side_effect(index="*")
    response["_shards"]["successful"] = 1
    rotation.stats.side_effect = None
    rotation.stats.return_value = response
    _manage_es_storage(es_storage)
    es_storage.update_index_v2.assert_called_once()
    rotation.delete.assert_not_called()


@pytest.mark.django_db(databases="__all__")
def test_concurrent_alias_switch_keeps_old_index_this_round(es_storage, rotation):
    # 管理接口在周期任务读取初始别名后抢先完成切换。
    def switch_alias():
        rotation.aliases[EXPECTED_CURRENT_ALIAS] = {LATEST_INDEX}
        return True

    es_storage.update_index_v2.side_effect = switch_alias
    _manage_es_storage(es_storage)
    assert rotation.aliases[EXPECTED_CURRENT_ALIAS] == {LATEST_INDEX}
    rotation.delete.assert_not_called()


@pytest.mark.django_db(databases="__all__")
def test_rebound_write_alias_keeps_empty_index(es_storage, rotation):
    rotation.aliases[EXPECTED_CURRENT_ALIAS] = {LATEST_INDEX}
    es_storage.create_snapshot.side_effect = lambda: rotation.aliases.update(
        {"write_20241014_2_bklog_test_rotation": {OLD_INDEX}}
    )
    _manage_es_storage(es_storage)
    rotation.stats.assert_not_called()
    rotation.delete.assert_not_called()


@pytest.mark.django_db(databases="__all__")
def test_skip_index_temporarily_bound_during_rotation(es_storage, rotation):
    # 入口、清理时都只剩读别名，但中途被管理接口切回，周期任务又把它切走。
    rotation.aliases[EXPECTED_CURRENT_ALIAS] = {LATEST_INDEX}

    def rebind():
        rotation.aliases[EXPECTED_CURRENT_ALIAS] = {OLD_INDEX}
        return True

    es_storage.update_index_v2.side_effect = rebind
    _manage_es_storage(es_storage)
    assert rotation.aliases[EXPECTED_CURRENT_ALIAS] == {LATEST_INDEX}
    rotation.stats.assert_not_called()
    rotation.delete.assert_not_called()


@pytest.mark.django_db(databases="__all__")
@pytest.mark.parametrize("visible", [True, False])
def test_write_completed_during_snapshot_keeps_old_index(es_storage, rotation, visible):
    rotation.aliases[EXPECTED_CURRENT_ALIAS] = {LATEST_INDEX}

    def finish_write():
        rotation.docs[OLD_INDEX] = int(visible)
        rotation.indexing[OLD_INDEX] = {"index_total": 1, "index_current": 0}

    es_storage.create_snapshot.side_effect = finish_write
    _manage_es_storage(es_storage)
    rotation.stats.assert_called_once_with(index=es_storage.search_format_v2(), metric="docs,indexing")
    rotation.delete.assert_not_called()


@pytest.mark.django_db(databases="__all__")
def test_no_stats_when_only_candidate_is_retained(es_storage, rotation):
    rotation.aliases[EXPECTED_CURRENT_ALIAS] = {LATEST_INDEX}
    es_storage.long_term_storage_settings = json.dumps([OLD_INDEX])
    _manage_es_storage(es_storage)
    rotation.stats.assert_not_called()
    rotation.delete.assert_not_called()


@pytest.mark.django_db(databases="__all__")
def test_failed_empty_index_stats_does_not_block_expired_alias_cleanup(es_storage, rotation):
    rotation.aliases[EXPECTED_CURRENT_ALIAS] = {LATEST_INDEX}
    expired = "2_bklog_test_rotation_20240101_read"
    previous = "v2_2_bklog_test_rotation_20241014_0"
    rotation.docs[previous] = 1
    rotation.aliases[expired] = {previous}
    rotation.aliases[READ_ALIAS].add(previous)
    rotation.delete_alias = mock.Mock()
    rotation.stats.side_effect = TimeoutError()
    _manage_es_storage(es_storage)
    rotation.delete.assert_not_called()
    rotation.delete_alias.assert_called_once_with(index=previous, name=expired)
    es_storage.clean_history_es_index.assert_called_once()


@pytest.mark.django_db(databases="__all__")
def test_many_empty_indices_reuse_stats_and_continue_after_delete_failure(es_storage, rotation):
    client = rotation
    client.aliases[EXPECTED_CURRENT_ALIAS] = {LATEST_INDEX}
    previous = [f"v2_2_bklog_test_rotation_20241014_{i}" for i in range(150)]
    client.docs.update(dict.fromkeys(previous, 0))
    client.aliases[READ_ALIAS].update(previous)
    client.delete.side_effect = [RuntimeError("snapshot in progress")] + [None] * len(previous)
    calls = mock.Mock()
    calls.attach_mock(client.stats, "stats")
    calls.attach_mock(client.get_alias, "get_alias")
    calls.attach_mock(client.delete, "delete")
    _manage_es_storage(es_storage)
    client.refresh.assert_not_called()
    client.stats.assert_called_once_with(index=es_storage.search_format_v2(), metric="docs,indexing")
    assert client.delete.call_args_list == [mock.call(index=name) for name in [OLD_INDEX, *previous]]
    # 清理时先查别名，再统一判空，紧接着发起删除。
    calls.assert_has_calls(
        [
            mock.call.get_alias(index=es_storage.search_format_v2(), ignore_unavailable=True, allow_no_indices=True),
            mock.call.stats(
                index=es_storage.search_format_v2(),
                metric="docs,indexing",
            ),
            mock.call.delete(index=OLD_INDEX),
        ]
    )
    client.count.assert_not_called()


@pytest.mark.django_db(databases="__all__")
@pytest.mark.parametrize("empty_count", [0, 1, 150])
@pytest.mark.parametrize("mark_only", [False, True])
def test_rotation_query_count(es_storage, rotation, mocker, empty_count, mark_only):
    """轮转扫描复用全量查询。仅直接删除时批量复判。"""
    from metadata.models import ESIndexMaintenancePolicy, ESIndexOperation

    es_storage.storage_cluster_id = 1
    if mark_only:
        ESIndexMaintenancePolicy.objects.create(cluster_id=1, enabled=True)
    enable_warm(es_storage, mocker)
    del es_storage.current_index_info
    mocker.stop(es_storage.update_index_v2)
    mocker.patch.object(es_storage, "refresh_from_db")
    rotation.aliases[EXPECTED_CURRENT_ALIAS] = {LATEST_INDEX}
    rotation.docs[OLD_INDEX] = 1
    older = [f"v2_2_bklog_test_rotation_20241014_{i}" for i in range(empty_count)]
    rotation.aliases[READ_ALIAS].update(older)
    rotation.docs.update(dict.fromkeys(older, 0))

    _manage_es_storage(es_storage)

    assert rotation.delete.call_count == (0 if mark_only else empty_count)
    assert ESIndexOperation.objects.filter(reason="EMPTY").count() == (empty_count if mark_only else 0)
    assert rotation.updated == [EXPECTED_CURRENT_ALIAS, EXPECTED_FUTURE_ALIAS]
    verify = int(not mark_only and empty_count > 0)
    assert rotation.stats.call_count == 2 + verify
    assert rotation.stats.call_args_list[:2] == [mock.call(index=es_storage.search_format_v2())] * 2
    # 一次全量别名查询，两个指定别名各读两次。
    assert rotation.get_alias.call_count == 5 + verify
    if verify:
        scope = older[0] if empty_count == 1 else es_storage.search_format_v2()
        rotation.stats.assert_called_with(index=scope, metric="docs,indexing")
        rotation.get_alias.assert_called_with(index=scope, ignore_unavailable=True, allow_no_indices=True)
    rotation.count.assert_not_called()
    rotation.refresh.assert_not_called()


@pytest.fixture
def rotate_index(es_storage, rotation, mocker):
    """在给定时间走一次真实的轮转决策，返回要新建的索引"""
    del es_storage.current_index_info
    mocker.stop(es_storage.update_index_v2)
    mocker.patch.object(es_storage, "refresh_from_db")
    es_storage._create_index_with_retry = mock.Mock(return_value={"acknowledged": True})

    def run(now):
        with mock.patch.object(ESStorage, "now", now):
            es_storage.update_index_v2()
        return [call.args[0] for call in es_storage._create_index_with_retry.call_args_list]

    return run


@pytest.mark.parametrize("slice_size, created", [(10, []), (0, ["v2_2_bklog_test_rotation_20241016_1"])])
def test_ahead_index_is_kept_and_sliced_by_size(es_storage, rotation, rotate_index, slice_size, created):
    """ES_STORAGE_OFFSET_HOURS 从 8 调到 0，时间回到 10-15，数据还在写 10-16 的索引，写满后要能切到新索引"""
    es_storage.slice_size = slice_size
    rotation.docs = {LATEST_INDEX: 1, EXPECTED_FUTURE_INDEX: 0}
    rotation.aliases = {EXPECTED_CURRENT_ALIAS: {EXPECTED_FUTURE_INDEX}}

    assert rotate_index(datetime(2024, 10, 15, 23, 0, tzinfo=tz.tzutc())) == created
    rotation.delete.assert_not_called()


@pytest.mark.parametrize("hour", [0, 7, 8, 23])
def test_index_of_current_day_is_kept_when_time_zone_is_positive(es_storage, rotation, rotate_index, hour):
    """now 已经加过 time_zone，10-16 全天写的都是 10-16 的索引"""
    es_storage.time_zone = 8
    rotation.docs = {LATEST_INDEX: 1, EXPECTED_FUTURE_INDEX: 0}

    assert rotate_index(datetime(2024, 10, 16, hour, 0, tzinfo=tz.tzutc())) == []
    rotation.delete.assert_not_called()


@pytest.fixture
def unready_ahead_index(es_storage, rotation):
    """还没就绪的索引没有别名：过去的可以处理，当天和超前的马上要写；超前索引的别名都过期后按过期处理"""
    past, today, ahead, expired = (f"v2_2_bklog_test_rotation_202410{day}" for day in ("15_1", "16_1", "17_1", "17_0"))
    rotation.docs = dict.fromkeys((past, today, ahead, expired), 0)
    rotation.aliases = {"write_20240901_2_bklog_test_rotation": {expired}}
    with mock.patch.object(ESStorage, "now", datetime(2024, 10, 16, 10, 0, tzinfo=tz.tzutc())):
        yield {past, expired}


@pytest.mark.django_db(databases="__all__")
def test_unready_ahead_index_is_not_cleaned(es_storage, rotation, mocker, unready_ahead_index):
    mocker.patch.object(ESStorage, "have_snapshot_conf", new_callable=mock.PropertyMock, return_value=False)
    es_storage.clean_index_v2()
    assert {call.kwargs["index"] for call in rotation.delete.call_args_list} == unready_ahead_index


def test_unready_ahead_index_is_not_moved_to_warm_nodes(es_storage, mocker, unready_ahead_index):
    mocker.stop(es_storage.reallocate_index)
    index_list = mocker.patch("metadata.models.storage.IndexList")
    index_list.return_value.indices = []
    es_storage.warm_phase_days = 1
    es_storage.warm_phase_settings = dict.fromkeys(("allocation_attr_name", "allocation_attr_value", "allocation_type"))

    es_storage.reallocate_index()

    assert set(index_list.call_args.kwargs["index_names"]) == unready_ahead_index


def test_filter_reallocate_index_list():
    """
    测试冷热切换过程中的double_check是否正常工作
    """
    filter_result = {
        "v2_test_bklog_report_20241027_9": {
            "expired_alias": ["test_bklog_report_20241028_read"],
            "not_expired_alias": [],
        },
        "v2_test_bklog_report_20241027_1": {
            "expired_alias": ["test_bklog_report_20241028_read"],
            "not_expired_alias": [],
        },
        "v2_test_bklog_report_20241031_84": {
            "expired_alias": ["test_bklog_report_20241031_read", "test_bklog_report_20241101_read"],
            "not_expired_alias": [],
        },
        "v2_test_bklog_report_20241031_78": {
            "expired_alias": ["test_bklog_report_20241031_read", "test_bklog_report_20241101_read"],
            "not_expired_alias": [],
        },
        "v2_test_bklog_report_20241028_6": {
            "expired_alias": ["test_bklog_report_20241028_read", "test_bklog_report_20241029_read"],
            "not_expired_alias": [],
        },
    }

    date_range = ["1031"]

    reallocate_index_list = [
        index_name
        for index_name, alias in filter_result.items()
        if not alias["not_expired_alias"] and not any(date in index_name for date in date_range)
    ]

    expected = ["v2_test_bklog_report_20241027_9", "v2_test_bklog_report_20241027_1", "v2_test_bklog_report_20241028_6"]

    assert reallocate_index_list == expected


# ES 5.4 按 {"type": ..., "include_in_all": False} 建索引后 get_mapping 实际返回的内容
@pytest.mark.parametrize(
    "database_config, es_config, same",
    [
        ({"type": "boolean", "include_in_all": False}, {"type": "boolean"}, True),
        ({"type": "geo_point", "include_in_all": False}, {"type": "geo_point"}, True),
        ({"type": "binary", "include_in_all": False}, {"type": "binary"}, True),
        (
            {"type": "token_count", "analyzer": "standard", "include_in_all": False},
            {"type": "token_count", "analyzer": "standard"},
            True,
        ),
        ({"type": "keyword", "include_in_all": False}, {"type": "keyword", "include_in_all": False}, True),
        # 会返回这个设置的类型，没有返回说明建索引之后才配置，仍要轮转
        ({"type": "keyword", "include_in_all": False}, {"type": "keyword"}, False),
        # 类型和其他设置照常比较
        ({"type": "boolean", "include_in_all": False}, {"type": "keyword"}, False),
        ({"type": "boolean", "include_in_all": False, "doc_values": False}, {"type": "boolean"}, False),
    ],
)
def test_is_mapping_same_ignores_include_in_all_not_returned_by_es(mocker, database_config, es_config, same):
    storage = ESStorage(table_id="2_bklog.test_rotation")
    storage.es_client = mock.Mock()
    storage.es_client.indices.get_mapping.return_value = {
        "index": {"mappings": {storage.table_id: {"properties": {"f": es_config}}}}
    }
    mocker.patch.object(ESStorage, "es_version", new_callable=mock.PropertyMock, return_value=5)
    index_body = {"mappings": {storage.table_id: {"properties": {"f": database_config}}}}
    mocker.patch.object(ESStorage, "index_body", new_callable=mock.PropertyMock, return_value=index_body)

    assert storage.is_mapping_same("index") is same


@pytest.mark.django_db(databases="__all__")
def test_marking_keeps_deletion_priority(es_storage, rotation, mocker, unready_ahead_index):
    from metadata.models import ESIndexOperation

    es_storage.storage_cluster_id = 1
    mocker.patch.object(ESStorage, "have_snapshot_conf", new_callable=mock.PropertyMock, return_value=False)
    es_storage.clean_index_v2(mark_only=True)
    rotation.delete.assert_not_called()
    mocker.stop(es_storage.reallocate_index)
    mocker.patch("metadata.models.storage.IndexList").return_value.indices = list(unready_ahead_index)
    allocation = mocker.patch("metadata.models.storage.curator.Allocation")
    es_storage.warm_phase_days = 1
    es_storage.warm_phase_settings = dict.fromkeys(("allocation_attr_name", "allocation_attr_value", "allocation_type"))
    es_storage.reallocate_index(mark_only=True)
    allocation.assert_not_called()
    deleted = ESIndexOperation.objects.filter(operation="DELETE").values_list("index_name", flat=True)
    assert set(deleted) == unready_ahead_index


@pytest.mark.django_db(databases="__all__")
def test_rotation_marks_replaced_empty_index(es_storage, rotation, settings):
    from metadata.models import ESIndexOperation

    es_storage.storage_cluster_id = 1
    from metadata.models import ESIndexMaintenancePolicy

    ESIndexMaintenancePolicy.objects.create(cluster_id=1, enabled=True)
    rotation.aliases[EXPECTED_CURRENT_ALIAS] = {LATEST_INDEX}
    _manage_es_storage(es_storage)
    rotation.delete.assert_not_called()
    task = ESIndexOperation.objects.get()
    assert task.reason == "EMPTY"
    assert task.index_name == OLD_INDEX


@pytest.mark.django_db(databases="__all__")
def test_gray_scan_reuses_rotation_aliases_and_stats(es_storage, rotation, mocker):
    from metadata.models import ESIndexMaintenancePolicy, ESIndexOperation

    es_storage.storage_cluster_id = 1
    ESIndexMaintenancePolicy.objects.create(cluster_id=1, enabled=True)
    rotation.aliases[EXPECTED_CURRENT_ALIAS] = {LATEST_INDEX}
    del es_storage.current_index_info
    mocker.stop(es_storage.reallocate_index)
    es_storage.warm_phase_days = 7
    es_storage.warm_phase_settings = {
        "allocation_attr_name": "tier",
        "allocation_attr_value": "cold",
        "allocation_type": "include",
    }
    alias = mocker.spy(rotation, "get_alias")
    _manage_es_storage(es_storage)
    assert ESIndexOperation.objects.get().reason == "EMPTY"
    assert sum(c.kwargs.get("index") == es_storage.search_format_v2() for c in alias.call_args_list) == 1
    rotation.stats.assert_called_once_with(index=es_storage.search_format_v2())
    rotation.delete.assert_not_called()


@pytest.mark.parametrize("partial", [False, True])
def test_reuse_partial_or_missing_stats(es_storage, rotation, partial):
    stats = {"_shards": {"successful": 0 if partial else 1, "total": 1}, "indices": {}}
    names = es_storage._get_empty_indices([OLD_INDEX], index_stats=stats)
    assert names == ([] if partial else [OLD_INDEX])
    assert rotation.stats.call_count == int(not partial)


@pytest.mark.django_db(databases="__all__")
def test_plan_tomorrow_reuses_stats_without_es_mutation(es_storage, rotation):
    from metadata.models import ESIndexOperation
    from metadata.models.storage import ES_ALIAS_EXPIRED_DELAY_DAYS

    es_storage.storage_cluster_id = 1
    es_storage.retention = 2
    stamp = (es_storage.now.replace(day=16) - timedelta(days=2 + ES_ALIAS_EXPIRED_DELAY_DAYS)).strftime("%Y%m%d")
    name = f"v2_2_bklog_test_rotation_{stamp}_0"
    aliases = {name: {"aliases": {f"2_bklog_test_rotation_{stamp}_read": {}}}}
    stats = {"indices": {name: {"total": {"store": {"size_in_bytes": 123}}}}}
    es_storage.clean_index_v2(mark_only=True, alias_list=aliases, index_stats=stats, plan_ahead_days=1)
    task = ESIndexOperation.objects.get()
    assert task.index_size_bytes == 123
    assert task.reason == "EXPIRED"
    assert ESIndexOperation.take_next(1, {}) is None
    rotation.delete.assert_not_called()


@pytest.mark.django_db(databases="__all__")
def test_gray_alias_cleanup_is_only_marked(es_storage, rotation):
    from metadata.models import ESIndexOperation

    es_storage.storage_cluster_id = 1
    es_storage.retention = 7
    old = "v2_2_bklog_test_rotation_20240901_0"
    aliases = {old: {"aliases": {READ_ALIAS: {}, "2_bklog_test_rotation_20240901_read": {}}}}
    with mock.patch.object(rotation, "delete_alias", create=True) as remove:
        es_storage.clean_index_v2(mark_only=True, alias_list=aliases)
        remove.assert_not_called()
    assert ESIndexOperation.objects.get().operation == ESIndexOperation.DELETE_ALIAS
    rotation.delete.assert_not_called()


@pytest.mark.django_db(databases="__all__")
def test_plan_warm_tomorrow_does_not_submit(es_storage, rotation, mocker):
    from metadata.models import ESIndexOperation

    es_storage.storage_cluster_id = 1
    mocker.stop(es_storage.reallocate_index)
    es_storage.warm_phase_days = 1
    es_storage.warm_phase_settings = {
        "allocation_attr_name": "tier",
        "allocation_attr_value": "cold",
        "allocation_type": "include",
    }
    aliases = {OLD_INDEX: {"aliases": {READ_ALIAS: {}}}}
    index_list = mocker.patch("metadata.models.storage.IndexList").return_value
    index_list.indices = [OLD_INDEX]
    index_list.index_info = {OLD_INDEX: {"number_of_shards": "2", "number_of_replicas": "1"}}
    submit = mocker.patch("metadata.models.storage.curator.Allocation")
    es_storage.reallocate_index(mark_only=True, alias_list=aliases, plan_ahead_days=1)
    assert ESIndexOperation.objects.get().operation == ESIndexOperation.REALLOCATE
    assert ESIndexOperation.objects.get().shard_count == 4
    assert ESIndexOperation.take_next(1, {}) is None
    submit.assert_not_called()


def enable_warm(es_storage, mocker):
    mocker.stop(es_storage.reallocate_index)
    es_storage.warm_phase_days = 7
    es_storage.warm_phase_settings = {
        "allocation_attr_name": "tier",
        "allocation_attr_value": "cold",
        "allocation_type": "include",
    }
    curator = mocker.patch("metadata.models.storage.IndexList")
    curator.return_value.indices = []
    return curator


@pytest.mark.django_db(databases="__all__")
@pytest.mark.parametrize("mark_only", [False, True])
@pytest.mark.parametrize("hourly", [False, True])
def test_latest_survives_until_ready(es_storage, rotation, rotate_index, mocker, mark_only, hourly):
    from metadata.models import ESIndexMaintenancePolicy, ESIndexOperation

    es_storage.storage_cluster_id = 1
    if mark_only:
        ESIndexMaintenancePolicy.objects.create(cluster_id=1, enabled=True)
    mocker.patch.object(ESStorage, "have_snapshot_conf", new_callable=mock.PropertyMock, return_value=False)
    curator = enable_warm(es_storage, mocker)
    es_storage.warm_phase_days = 1 if hourly else 7
    es_storage.slice_gap = 0
    if hourly:
        es_storage.date_format = "%Y%m%d%H"
    start = es_storage.now.replace(hour=23)
    stamp = start.strftime(es_storage.date_format)
    old, latest = [f"v2_2_bklog_test_rotation_{stamp}_{i}" for i in (9, 10)]
    rotation.docs = {old: 1}
    rotation.aliases = {f"write_{stamp}_2_bklog_test_rotation": {old}}

    def create(name):
        rotation.docs[name] = 0
        return {"acknowledged": True}

    es_storage._create_index_with_retry.side_effect = create
    es_storage.is_index_ready.return_value = False
    es_storage.slice_size = 0
    with mock.patch.object(ESStorage, "now", start):
        _manage_es_storage(es_storage)
    assert latest in rotation.docs
    es_storage.slice_size = 10
    step = timedelta(hours=1) if hourly else timedelta(days=1)
    for n in range(1, 4):
        now = start + n * step
        alias = f"write_{now.strftime(es_storage.date_format)}_2_bklog_test_rotation"
        es_storage.is_index_ready.return_value = n == 3
        with mock.patch.object(ESStorage, "now", now):
            _manage_es_storage(es_storage)
        assert all(c.kwargs["index"] != latest for c in rotation.delete.call_args_list)
        assert not ESIndexOperation.objects.filter(index_name=latest).exists()
        assert all(latest not in c.kwargs["index_names"] for c in curator.call_args_list)
        assert (latest in rotation.aliases.get(alias, set())) == (n == 3)
    es_storage._create_index_with_retry.assert_called_once_with(latest)


@pytest.mark.django_db(databases="__all__")
@pytest.mark.parametrize("change", ["visible", "unrefreshed", "rebound"])
def test_direct_rechecks_after_snapshot(es_storage, rotation, change):
    del es_storage.current_index_info
    rotation.aliases[EXPECTED_CURRENT_ALIAS] = {LATEST_INDEX}

    def change_during_snapshot():
        if change == "rebound":
            rotation.aliases[EXPECTED_CURRENT_ALIAS] = {OLD_INDEX}
        else:
            rotation.docs[OLD_INDEX] = int(change == "visible")
            rotation.indexing[OLD_INDEX] = {"index_total": 1, "index_current": 0}

    es_storage.create_snapshot.side_effect = change_during_snapshot
    _manage_es_storage(es_storage)
    rotation.get_alias.assert_called_with(index=OLD_INDEX, ignore_unavailable=True, allow_no_indices=True)
    assert rotation.stats.call_count == (1 if change == "rebound" else 2)
    rotation.delete.assert_not_called()


@pytest.mark.django_db(databases="__all__")
def test_direct_cleanup_updates_shared_aliases(es_storage, rotation, mocker):
    mocker.patch.object(ESStorage, "have_snapshot_conf", new_callable=mock.PropertyMock, return_value=False)
    curator = enable_warm(es_storage, mocker)
    old, mixed = ["v2_2_bklog_test_rotation_20240101_" + str(i) for i in range(2)]
    expired = "2_bklog_test_rotation_20240101_read"
    rotation.docs = {old: 1, mixed: 1, LATEST_INDEX: 0}
    rotation.aliases = {expired: {old, mixed}, READ_ALIAS: {mixed}}
    rotation.delete_alias = mock.Mock()
    aliases = rotation.get_alias(index=es_storage.search_format_v2())
    es_storage.clean_index_v2(alias_list=aliases, latest_index_name=LATEST_INDEX)
    rotation.delete.assert_called_once_with(index=old)
    rotation.delete_alias.assert_called_once_with(index=mixed, name=expired)
    assert old not in aliases
    assert set(aliases[mixed]["aliases"]) == {READ_ALIAS}
    es_storage.reallocate_index(alias_list=aliases, latest_index_name=LATEST_INDEX)
    curator.assert_not_called()


@pytest.mark.django_db(databases="__all__")
def test_standalone_cleanup_can_delete_last_index(es_storage, rotation, mocker):
    mocker.patch.object(ESStorage, "have_snapshot_conf", new_callable=mock.PropertyMock, return_value=False)
    name = "v2_2_bklog_test_rotation_20240101_0"
    rotation.docs = {name: 1}
    es_storage.clean_index_v2()
    rotation.delete.assert_called_once_with(index=name)


def test_explicit_empty_results_are_reused(es_storage, rotation):
    assert es_storage.get_rotation_state(alias_list={}) == (False, set())
    assert es_storage._get_empty_indices([OLD_INDEX], index_stats={}) == []
    rotation.stats.assert_not_called()
    rotation.get_alias.assert_not_called()


@pytest.mark.django_db(databases="__all__")
@pytest.mark.parametrize("stage", ["get_alias", "stats"])
def test_direct_cleanup_skips_disappeared_index(es_storage, rotation, stage):
    missing = "v2_2_bklog_test_rotation_20241015_8"
    rotation.docs[missing] = 0
    rotation.aliases[READ_ALIAS].add(missing)
    rotation.aliases[EXPECTED_CURRENT_ALIAS] = {LATEST_INDEX}
    aliases = rotation.get_alias(index=es_storage.search_format_v2())
    stats = rotation.stats(index=es_storage.search_format_v2())
    request = getattr(rotation, stage)
    original = request.side_effect

    def disappear(index, **kwargs):
        if stage == "get_alias":
            assert kwargs == {"ignore_unavailable": True, "allow_no_indices": True}
        else:
            assert kwargs == {"metric": "docs,indexing"}
        assert set(index.split(",")) == {OLD_INDEX, missing}
        rotation.docs.pop(missing)
        return original(index=index, **kwargs)

    request.side_effect = disappear
    es_storage.clean_index_v2(
        {OLD_INDEX, missing}, alias_list=aliases, index_stats=stats, latest_index_name=LATEST_INDEX
    )
    rotation.delete.assert_called_once_with(index=OLD_INDEX)


@pytest.mark.parametrize("es", [elasticsearch5, elasticsearch6, elasticsearch])
def test_stats_retries_missing_index_with_real_client(es_storage, es, mocker):
    client = es.Elasticsearch()
    es_storage.es_client = client
    missing = "v2_2_bklog_test_rotation_20241015_8"
    primary = {"docs": {"count": 0}, "indexing": {"index_total": 0, "index_current": 0}}
    stats = {
        "_shards": {"successful": 2, "total": 2},
        "indices": {name: {"primaries": primary} for name in (OLD_INDEX, LATEST_INDEX)},
    }
    request = mocker.patch.object(
        client.transport, "perform_request", side_effect=[es.NotFoundError(404, "missing", {}), stats]
    )
    names = [OLD_INDEX, missing]
    scope = ",".join(names)
    assert es_storage._get_empty_indices(names, index=scope, allow_missing=True) == [OLD_INDEX]
    assert [call.args[1] for call in request.call_args_list] == [
        f"/{scope}/_stats/docs,indexing",
        f"/{es_storage.search_format_v2()}/_stats/docs,indexing",
    ]


@pytest.mark.django_db(databases="__all__")
@pytest.mark.parametrize("rebound", [False, True])
def test_direct_rotation_rechecks_warm_candidates_without_planning(es_storage, rotation, mocker, rebound):
    from metadata.models import ESIndexOperation

    old = "v2_2_bklog_test_rotation_20241001_0"
    rotation.docs[old] = 1
    rotation.aliases["2_bklog_test_rotation_20241001_read"] = {old}
    del es_storage.current_index_info
    index_list = enable_warm(es_storage, mocker)
    index_list.return_value.indices = [old]
    allocate = mocker.patch("metadata.models.storage.curator.Allocation")
    planner = mocker.patch("metadata.service.es_index_maintenance._maintenance_times")
    if rebound:
        es_storage.clean_snapshot.side_effect = lambda: rotation.aliases.update({EXPECTED_CURRENT_ALIAS: {old}})
    _manage_es_storage(es_storage)
    planner.assert_not_called()
    assert not ESIndexOperation.objects.exists()
    rotation.get_alias.assert_called_with(index=old, ignore_unavailable=True, allow_no_indices=True)
    if rebound:
        index_list.assert_not_called()
        allocate.assert_not_called()
    else:
        index_list.assert_called_once_with(rotation, index_names=[old])
        index_list.return_value.filter_allocated.assert_called_once()
        allocate.return_value.do_action.assert_called_once()


@pytest.mark.django_db(databases="__all__")
def test_direct_cleanup_skips_only_incomplete_stats(es_storage, rotation):
    incomplete = "v2_2_bklog_test_rotation_20241015_8"
    rotation.aliases[EXPECTED_CURRENT_ALIAS] = {LATEST_INDEX}
    rotation.aliases[READ_ALIAS].add(incomplete)
    rotation.docs[incomplete] = 0
    rotation.indexing[incomplete] = {"index_total": 0}
    del es_storage.current_index_info
    _manage_es_storage(es_storage)
    rotation.delete.assert_called_once_with(index=OLD_INDEX)


@pytest.mark.django_db(databases="__all__")
def test_policy_lookup_failure_does_not_block_rotation_or_snapshot(es_storage, rotation, mocker):
    policy = mocker.patch("metadata.task.tasks.ESIndexMaintenancePolicy.resolve", side_effect=RuntimeError())
    _manage_es_storage(es_storage)
    policy.assert_called_once()
    assert rotation.aliases[EXPECTED_CURRENT_ALIAS] == {LATEST_INDEX}
    es_storage.create_snapshot.assert_called_once()
    rotation.delete.assert_not_called()
    es_storage.reallocate_index.assert_not_called()
