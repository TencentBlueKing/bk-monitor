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
import logging
from copy import deepcopy
from types import SimpleNamespace
from unittest import mock

import pytest
import xxhash
import yaml
from schema import SchemaError

from api.cmdb.define import TopoTree
from bkmonitor.as_code.parse import apply_latest_target, convert_rules, save_rule_records
from bkmonitor.as_code.parse_yaml import StrategyConfigParser
from bkmonitor.as_code.schema import StrategySchema
from bkmonitor.models.strategy import ItemModel
from bkmonitor.strategy.new_strategy import Item, Strategy

pytestmark = pytest.mark.django_db(databases="__all__")

DATA_PATH = "bkmonitor/as_code/tests/data/"


def load_rule_config(filename: str) -> dict:
    with open(f"{DATA_PATH}rule/{filename}") as f:
        return yaml.safe_load(f.read())


def make_parser(notice_group_ids=None, action_ids=None):
    return StrategyConfigParser(
        2,
        notice_group_ids or {},
        action_ids or {},
        {},
        {},
        {},
        {},
    )


_CMDB_TOPO_TREE = TopoTree(
    {
        "bk_inst_id": 2,
        "bk_inst_name": "blueking",
        "bk_obj_id": "biz",
        "bk_obj_name": "business",
        "child": [
            {
                "bk_inst_id": 3,
                "bk_inst_name": "job",
                "bk_obj_id": "set",
                "bk_obj_name": "set",
                "child": [
                    {
                        "bk_inst_id": 5,
                        "bk_inst_name": "job",
                        "bk_obj_id": "module",
                        "bk_obj_name": "module",
                        "child": [],
                    }
                ],
            }
        ],
    }
)


@pytest.fixture
def cmdb_apis():
    """隔离 CMDB 远程调用，用例结束自动清理 patch。"""
    with (
        mock.patch("bkmonitor.as_code.parse.api.cmdb.get_topo_tree") as get_topo_tree,
        mock.patch("bkmonitor.as_code.parse.api.cmdb.get_dynamic_query") as get_dynamic_query,
        mock.patch("bkmonitor.as_code.parse.api.cmdb.search_dynamic_group") as search_dynamic_group,
    ):
        get_topo_tree.side_effect = lambda *args, **kwargs: _CMDB_TOPO_TREE
        get_dynamic_query.side_effect = lambda *args, **kwargs: {"children": []}
        search_dynamic_group.side_effect = lambda *args, **kwargs: []
        yield get_topo_tree, get_dynamic_query, search_dynamic_group


def _config_hash(config: dict) -> str:
    return xxhash.xxh3_128_hexdigest(json.dumps(config))


def _mock_strategies(strategies: list | None = None):
    """mock StrategyModel 查询，避免 convert_rules 前置查库受多库限制影响。"""
    strategies = strategies or []
    strategies_qs = mock.MagicMock()
    strategies_qs.filter.return_value = strategies
    strategies_qs.__iter__.side_effect = lambda: iter(strategies)
    filter_qs = mock.MagicMock()
    filter_qs.only.return_value = strategies_qs
    return mock.patch("bkmonitor.as_code.parse.StrategyModel.objects.filter", return_value=filter_qs)


def _assert_cmdb_loaded(get_topo_tree, get_dynamic_query, search_dynamic_group, bk_biz_id=2):
    get_topo_tree.assert_called_once_with(bk_biz_id=bk_biz_id)
    assert get_dynamic_query.call_count == 2
    search_dynamic_group.assert_called_once_with(bk_biz_id=bk_biz_id, bk_obj_id="host")


def _assert_cmdb_skipped(get_topo_tree, get_dynamic_query, search_dynamic_group):
    get_topo_tree.assert_not_called()
    get_dynamic_query.assert_not_called()
    search_dynamic_group.assert_not_called()


def _mock_query_types(mapping: dict[int, tuple[str, str]]):
    rows = [
        {"strategy_id": strategy_id, "data_source_label": data_source, "data_type_label": data_type}
        for strategy_id, (data_source, data_type) in mapping.items()
    ]
    query_configs_qs = mock.MagicMock()
    query_configs_qs.values.return_value = rows
    return mock.patch("bkmonitor.as_code.parse.QueryConfigModel.objects.filter", return_value=query_configs_qs)


def _mock_item_targets(rows: list[tuple[int, list]]):
    items_qs = mock.MagicMock()
    items_qs.values_list.return_value = rows
    return mock.patch("bkmonitor.as_code.parse.ItemModel.objects.filter", return_value=items_qs)


def _mock_strategy_item_targets(targets: list):
    items_qs = mock.MagicMock()
    items_qs.values_list.return_value = targets
    return mock.patch("bkmonitor.as_code.parse.ItemModel.objects.filter", return_value=items_qs)


_OLD_TARGET = [[{"field": "host_topo_node", "method": "eq", "value": [{"bk_obj_id": "module", "bk_inst_id": 5}]}]]


def _promql_config(name: str = "promql rule") -> dict:
    return {
        "name": name,
        "query": {
            "data_source": "prometheus",
            "data_type": "time_series",
            "expression": "a",
            "query_configs": [{"metric": "up", "alias": "a", "interval": 60}],
        },
        "detect": {
            "algorithm": {"fatal": [{"type": "Threshold", "config": ">1"}]},
            "trigger": "1/5/5",
        },
        "notice": {"user_groups": ["ops.yaml"]},
    }


def test_convert_rules_preserves_scenario_for_promql_update(cmdb_apis):
    """纯 PromQL 更新已有策略时，保留旧 scenario。"""
    config = _promql_config()
    old_strategy = SimpleNamespace(
        id=1,
        path="promql.yaml",
        hash="outdated-hash",
        name=config["name"],
        app="app1",
        scenario="os",
    )

    with _mock_strategies([old_strategy]), _mock_query_types({1: ("prometheus", "time_series")}):
        records = convert_rules(
            bk_biz_id=2,
            app="app1",
            configs={"promql.yaml": deepcopy(config)},
            snippets={},
            notice_group_ids={"ops.yaml": 1},
            action_ids={},
        )

    assert len(records) == 1
    assert records[0]["obj"] is not None
    assert records[0]["obj"].scenario == "os"


def test_convert_rules_new_promql_rule_keeps_other_rt(cmdb_apis):
    """新建旧格式 PromQL 规则仍使用 other_rt。"""
    config = _promql_config()

    with _mock_strategies([]):
        records = convert_rules(
            bk_biz_id=2,
            app="app1",
            configs={"promql.yaml": deepcopy(config)},
            snippets={},
            notice_group_ids={"ops.yaml": 1},
            action_ids={},
        )

    assert len(records) == 1
    assert records[0]["obj"].scenario == "other_rt"


def test_convert_rules_overwrite_by_name_preserves_scenario(cmdb_apis):
    """overwrite 按名匹配时同样保留旧 scenario。"""
    config = _promql_config()
    old_strategy = SimpleNamespace(
        id=9,
        path="legacy.yaml",
        hash="outdated-hash",
        name=config["name"],
        app="app1",
        scenario="host_process",
    )

    with _mock_strategies([old_strategy]), _mock_query_types({9: ("prometheus", "time_series")}):
        records = convert_rules(
            bk_biz_id=2,
            app="app1",
            configs={"promql.yaml": deepcopy(config)},
            snippets={},
            notice_group_ids={"ops.yaml": 1},
            action_ids={},
            overwrite=True,
        )

    assert len(records) == 1
    assert records[0]["obj"].scenario == "host_process"


def test_convert_rules_changed_query_type_does_not_use_old_scenario(cmdb_apis):
    """数据源类型变化时，不复用旧 scenario。"""
    config = _promql_config()
    config["query"]["data_source"] = "bk_monitor"
    config["query"]["query_configs"] = [
        {"metric": "system.cpu_detail.usage", "alias": "a", "method": "avg", "interval": 60}
    ]
    old_strategy = SimpleNamespace(
        id=1,
        path="promql.yaml",
        hash="outdated-hash",
        name=config["name"],
        app="app1",
        scenario="os",
    )

    with (
        _mock_strategies([old_strategy]),
        _mock_query_types({1: ("prometheus", "time_series")}),
        _mock_item_targets([(1, _OLD_TARGET)]),
    ):
        records = convert_rules(
            bk_biz_id=2,
            app="app1",
            configs={"promql.yaml": deepcopy(config)},
            snippets={},
            notice_group_ids={"ops.yaml": 1},
            action_ids={},
        )

    assert len(records) == 1
    assert records[0]["obj"] is not None, records[0]["validate_error"] or records[0]["schema_error"]
    assert records[0]["obj"].scenario == "other_rt"
    assert records[0]["obj"].items[0].target == [[]]
    assert records[0]["target_fallback_allowed"] is False


def _old_strategy_for(config: dict) -> SimpleNamespace:
    return SimpleNamespace(
        id=1,
        path="promql.yaml",
        hash="outdated-hash",
        name=config["name"],
        app="app1",
        scenario="os",
    )


def test_convert_rules_preserves_target_when_yaml_omits_target(cmdb_apis):
    """YAML 未声明 target 时，保留旧策略中 UI 设置的监控目标。"""
    config = _promql_config()
    old_strategy = _old_strategy_for(config)

    with (
        _mock_strategies([old_strategy]),
        _mock_query_types({1: ("prometheus", "time_series")}),
        _mock_item_targets([(1, _OLD_TARGET)]),
    ):
        records = convert_rules(
            bk_biz_id=2,
            app="app1",
            configs={"promql.yaml": deepcopy(config)},
            snippets={},
            notice_group_ids={"ops.yaml": 1},
            action_ids={},
        )

    assert records[0]["obj"] is not None, records[0]["validate_error"] or records[0]["schema_error"]
    assert records[0]["obj"].items[0].target == _OLD_TARGET
    assert records[0]["target_managed_by_yaml"] is False
    assert records[0]["target_fallback_allowed"] is True


def test_convert_rules_overwrite_without_target_restores_default(cmdb_apis):
    """覆盖导入以 YAML 为完整定义，未声明 target 时恢复默认全部。"""
    config = _promql_config()
    old_strategy = _old_strategy_for(config)

    with (
        _mock_strategies([old_strategy]),
        _mock_query_types({1: ("prometheus", "time_series")}),
        _mock_item_targets([(1, _OLD_TARGET)]),
    ):
        records = convert_rules(
            bk_biz_id=2,
            app="app1",
            configs={"promql.yaml": deepcopy(config)},
            snippets={},
            notice_group_ids={"ops.yaml": 1},
            action_ids={},
            overwrite=True,
        )

    assert records[0]["obj"] is not None, records[0]["validate_error"] or records[0]["schema_error"]
    assert records[0]["obj"].items[0].target == [[]]
    assert records[0]["target_fallback_allowed"] is False


def _auto_default_target() -> dict:
    return {"type": "topo", "nodes": [], "mode": "auto"}


def test_convert_rules_auto_default_target_keeps_ui_target_on_sync(cmdb_apis):
    """auto 标记的默认全部在普通同步中不接管 target，保留 UI 修改。"""
    config = _promql_config()
    config["query"]["target"] = _auto_default_target()
    old_strategy = _old_strategy_for(config)

    with (
        _mock_strategies([old_strategy]),
        _mock_query_types({1: ("prometheus", "time_series")}),
        _mock_item_targets([(1, _OLD_TARGET)]),
    ):
        records = convert_rules(
            bk_biz_id=2,
            app="app1",
            configs={"promql.yaml": deepcopy(config)},
            snippets={},
            notice_group_ids={"ops.yaml": 1},
            action_ids={},
        )

    assert records[0]["obj"].items[0].target == _OLD_TARGET
    assert records[0]["target_managed_by_yaml"] is False
    assert records[0]["target_fallback_allowed"] is True


def test_convert_rules_auto_default_target_restores_default_on_overwrite(cmdb_apis):
    """auto 标记的默认全部在覆盖导入时还原默认全部。"""
    config = _promql_config()
    config["query"]["target"] = _auto_default_target()
    old_strategy = _old_strategy_for(config)

    with (
        _mock_strategies([old_strategy]),
        _mock_query_types({1: ("prometheus", "time_series")}),
        _mock_item_targets([(1, _OLD_TARGET)]),
    ):
        records = convert_rules(
            bk_biz_id=2,
            app="app1",
            configs={"promql.yaml": deepcopy(config)},
            snippets={},
            notice_group_ids={"ops.yaml": 1},
            action_ids={},
            overwrite=True,
        )

    assert records[0]["obj"].items[0].target == [[]]
    assert records[0]["target_managed_by_yaml"] is True
    assert records[0]["target_fallback_allowed"] is False


def test_convert_rules_auto_target_dedup_distinguishes_sync_and_overwrite(cmdb_apis):
    """同一 auto 默认全部文件：普通同步保留 UI 目标，随后覆盖导入不能被哈希去重跳过。"""
    config = _promql_config()
    config["query"]["target"] = _auto_default_target()
    old_strategy = _old_strategy_for(config)

    # 第一次：普通同步，保留 UI 目标，记录实际生效哈希（已移除 auto target）
    with (
        _mock_strategies([old_strategy]),
        _mock_query_types({1: ("prometheus", "time_series")}),
        _mock_item_targets([(1, _OLD_TARGET)]),
    ):
        sync_records = convert_rules(
            bk_biz_id=2,
            app="app1",
            configs={"promql.yaml": deepcopy(config)},
            snippets={},
            notice_group_ids={"ops.yaml": 1},
            action_ids={},
        )

    assert sync_records[0]["obj"].items[0].target == _OLD_TARGET
    sync_hash = sync_records[0]["hash"]
    old_strategy.hash = sync_hash

    # 同一文件再次普通同步：哈希一致，跳过
    with (
        _mock_strategies([old_strategy]),
        _mock_query_types({1: ("prometheus", "time_series")}),
        _mock_item_targets([(1, _OLD_TARGET)]),
    ):
        skipped = convert_rules(
            bk_biz_id=2,
            app="app1",
            configs={"promql.yaml": deepcopy(config)},
            snippets={},
            notice_group_ids={"ops.yaml": 1},
            action_ids={},
        )
    assert skipped == []

    # 同一文件改为覆盖导入：哈希需包含显式 target 语义，不能被跳过，结果恢复默认全部
    with (
        _mock_strategies([old_strategy]),
        _mock_query_types({1: ("prometheus", "time_series")}),
        _mock_item_targets([(1, _OLD_TARGET)]),
    ):
        overwrite_records = convert_rules(
            bk_biz_id=2,
            app="app1",
            configs={"promql.yaml": deepcopy(config)},
            snippets={},
            notice_group_ids={"ops.yaml": 1},
            action_ids={},
            overwrite=True,
        )

    assert len(overwrite_records) == 1
    assert overwrite_records[0]["hash"] != sync_hash
    assert overwrite_records[0]["obj"].items[0].target == [[]]


def test_convert_rules_undeclared_target_dedup_distinguishes_sync_and_overwrite(cmdb_apis):
    """同一未声明 target 文件从普通同步切到覆盖导入时，不能被哈希去重跳过。"""
    config = _promql_config()
    old_strategy = _old_strategy_for(config)

    with (
        _mock_strategies([old_strategy]),
        _mock_query_types({1: ("prometheus", "time_series")}),
        _mock_item_targets([(1, _OLD_TARGET)]),
    ):
        sync_records = convert_rules(
            bk_biz_id=2,
            app="app1",
            configs={"promql.yaml": deepcopy(config)},
            snippets={},
            notice_group_ids={"ops.yaml": 1},
            action_ids={},
        )

    assert sync_records[0]["obj"].items[0].target == _OLD_TARGET
    sync_hash = sync_records[0]["hash"]
    old_strategy.hash = sync_hash

    with (
        _mock_strategies([old_strategy]),
        _mock_query_types({1: ("prometheus", "time_series")}),
        _mock_item_targets([(1, _OLD_TARGET)]),
    ):
        overwrite_records = convert_rules(
            bk_biz_id=2,
            app="app1",
            configs={"promql.yaml": deepcopy(config)},
            snippets={},
            notice_group_ids={"ops.yaml": 1},
            action_ids={},
            overwrite=True,
        )

    assert len(overwrite_records) == 1
    assert overwrite_records[0]["hash"] != sync_hash
    assert overwrite_records[0]["obj"].items[0].target == [[]]


def test_convert_rules_marks_target_managed_by_yaml(cmdb_apis):
    """YAML 显式声明 target 时标记为 YAML 托管，保存前无需重新读取 DB 目标。"""
    config = _promql_config()
    config["query"]["target"] = {"type": "host", "nodes": ["127.0.0.1|0"]}

    with _mock_strategies([]):
        records = convert_rules(
            bk_biz_id=2,
            app="app1",
            configs={"promql.yaml": deepcopy(config)},
            snippets={},
            notice_group_ids={"ops.yaml": 1},
            action_ids={},
        )

    assert records[0]["obj"] is not None, records[0]["validate_error"] or records[0]["schema_error"]
    assert records[0]["target_managed_by_yaml"] is True
    assert records[0]["target_fallback_allowed"] is False
    assert records[0]["obj"].items[0].target == [
        [{"field": "ip", "method": "eq", "value": [{"ip": "127.0.0.1", "bk_cloud_id": 0}]}]
    ]


def test_convert_rules_multi_item_strategy_does_not_reuse_old_target(cmdb_apis):
    """多监控项策略无法确定沿用哪个 target，保持默认全部。"""
    config = _promql_config()
    old_strategy = _old_strategy_for(config)

    with (
        _mock_strategies([old_strategy]),
        _mock_query_types({1: ("prometheus", "time_series")}),
        _mock_item_targets([(1, _OLD_TARGET), (1, _OLD_TARGET)]),
    ):
        records = convert_rules(
            bk_biz_id=2,
            app="app1",
            configs={"promql.yaml": deepcopy(config)},
            snippets={},
            notice_group_ids={"ops.yaml": 1},
            action_ids={},
        )

    assert records[0]["obj"].items[0].target == [[]]


def test_convert_rules_changed_object_type_does_not_reuse_old_target(cmdb_apis):
    """数据源类型未变但 scenario 切换为服务实例时，不复用主机目标。"""
    config = _promql_config()
    config["scenario"] = "component"
    old_strategy = _old_strategy_for(config)

    with (
        _mock_strategies([old_strategy]),
        _mock_query_types({1: ("prometheus", "time_series")}),
        _mock_item_targets([(1, _OLD_TARGET)]),
    ):
        records = convert_rules(
            bk_biz_id=2,
            app="app1",
            configs={"promql.yaml": deepcopy(config)},
            snippets={},
            notice_group_ids={"ops.yaml": 1},
            action_ids={},
        )

    assert records[0]["obj"].items[0].target == [[]]


def test_convert_rules_invalid_old_target_does_not_break_import(cmdb_apis):
    """旧 target 结构异常时不影响导入，保持默认全部。"""
    config = _promql_config()
    old_strategy = _old_strategy_for(config)

    with (
        _mock_strategies([old_strategy]),
        _mock_query_types({1: ("prometheus", "time_series")}),
        _mock_item_targets([(1, {"field": "host_topo_node"})]),
    ):
        records = convert_rules(
            bk_biz_id=2,
            app="app1",
            configs={"promql.yaml": deepcopy(config)},
            snippets={},
            notice_group_ids={"ops.yaml": 1},
            action_ids={},
        )

    assert records[0]["obj"].items[0].target == [[]]


def test_convert_rules_empty_value_old_target_does_not_break_import(cmdb_apis):
    """旧 target 的 value 为空时不用它兜底，避免序列化失败阻断整批导入。"""
    config = _promql_config()
    old_strategy = _old_strategy_for(config)
    empty_target = [[{"field": "host_topo_node", "method": "eq", "value": []}]]

    with (
        _mock_strategies([old_strategy]),
        _mock_query_types({1: ("prometheus", "time_series")}),
        _mock_item_targets([(1, empty_target)]),
    ):
        records = convert_rules(
            bk_biz_id=2,
            app="app1",
            configs={"promql.yaml": deepcopy(config)},
            snippets={},
            notice_group_ids={"ops.yaml": 1},
            action_ids={},
        )

    assert records[0]["obj"].items[0].target == [[]]


def _make_strategy_with_target(target: list) -> SimpleNamespace:
    return SimpleNamespace(
        id=1,
        bk_biz_id=2,
        scenario="os",
        items=[SimpleNamespace(target=deepcopy(target))],
    )


def test_apply_latest_target_honors_cleared_target():
    """用户在读取后被清空目标时，保存前以最新 DB 的空目标为准。"""
    strategy = _make_strategy_with_target(_OLD_TARGET)

    with _mock_strategy_item_targets([[]]):
        apply_latest_target(strategy)

    assert strategy.items[0].target == [[]]


def test_apply_latest_target_honors_newer_target():
    """用户在读取后改成新的有效目标时，保存前以最新 DB 值为准。"""
    strategy = _make_strategy_with_target(_OLD_TARGET)
    newer_target = [[{"field": "host_topo_node", "method": "eq", "value": [{"bk_obj_id": "set", "bk_inst_id": 3}]}]]

    with _mock_strategy_item_targets([newer_target]):
        apply_latest_target(strategy)

    assert strategy.items[0].target == newer_target


def test_apply_latest_target_skips_multi_item_strategy():
    """多监控项策略无法确定对应关系，保持解析结果不变。"""
    strategy = _make_strategy_with_target(_OLD_TARGET)

    with _mock_strategy_item_targets([_OLD_TARGET, _OLD_TARGET]):
        apply_latest_target(strategy)

    assert strategy.items[0].target == _OLD_TARGET


def test_apply_latest_target_resets_incompatible_target(caplog):
    """最新目标与新场景对象类型不兼容时，降级为默认全部并告警。"""
    strategy = _make_strategy_with_target(_OLD_TARGET)
    service_target = [
        [{"field": "service_topo_node", "method": "eq", "value": [{"bk_obj_id": "module", "bk_inst_id": 5}]}]
    ]

    with (
        caplog.at_level(logging.WARNING, logger="bkmonitor.as_code.parse"),
        _mock_strategy_item_targets([service_target]),
    ):
        apply_latest_target(strategy)

    assert strategy.items[0].target == [[]]
    assert "latest target incompatible" in caplog.text


def _make_parsed_item() -> Item:
    return Item(strategy_id=1, name="cpu", no_data_config={}, target=deepcopy(_OLD_TARGET), id=10)


def _mock_locked_item(target: list):
    fake_item = SimpleNamespace(id=10, meta={}, target=deepcopy(target), save=mock.MagicMock())
    qs = mock.MagicMock()
    qs.get.return_value = fake_item
    return fake_item, qs


def test_item_save_uses_locked_target_committed_after_reread():
    """重读后 UI 清空目标并落库，AsCode 实际写入时必须保留清空结果。"""
    item = _make_parsed_item()
    item._preserve_undeclared_target = True
    item._undeclared_target_scenario = "os"
    fake_item, qs = _mock_locked_item([[]])

    with (
        mock.patch.object(ItemModel.objects, "select_for_update", return_value=qs) as select_mock,
        mock.patch.object(Item, "save_algorithms"),
        mock.patch.object(Item, "save_query_configs"),
    ):
        item.save()

    select_mock.assert_called_once()
    assert fake_item.target == [[]]
    assert item.target == [[]]


def test_item_save_uses_locked_target_changed_after_reread():
    """重读后 UI 改选新目标并落库，AsCode 实际写入时必须保留新目标。"""
    item = _make_parsed_item()
    item._preserve_undeclared_target = True
    item._undeclared_target_scenario = "os"
    newer_target = [[{"field": "host_topo_node", "method": "eq", "value": [{"bk_obj_id": "set", "bk_inst_id": 3}]}]]
    fake_item, qs = _mock_locked_item(newer_target)

    with (
        mock.patch.object(ItemModel.objects, "select_for_update", return_value=qs),
        mock.patch.object(Item, "save_algorithms"),
        mock.patch.object(Item, "save_query_configs"),
    ):
        item.save()

    assert fake_item.target == newer_target
    assert item.target == newer_target


def _record(obj, managed: bool, allowed: bool) -> dict:
    return {
        "obj": obj,
        "target_managed_by_yaml": managed,
        "target_fallback_allowed": allowed,
        "hash": "hash",
        "snippet": "",
        "path": "rule.yaml",
    }


def test_save_rule_records_rechecks_target_only_when_unmanaged():
    """只有 YAML 未托管且允许兜底的策略，保存前才重读并启用落库时目标保护。"""
    managed_obj = mock.MagicMock(id=1)
    unmanaged_item = SimpleNamespace()
    unmanaged_obj = mock.MagicMock(id=2)
    unmanaged_obj.scenario = "os"
    unmanaged_obj.items = [unmanaged_item]
    disallowed_obj = mock.MagicMock(id=3)

    with (
        mock.patch("bkmonitor.as_code.parse.apply_latest_target", return_value=True) as apply_mock,
        mock.patch("bkmonitor.as_code.parse.StrategyModel.objects.filter"),
    ):
        save_rule_records(
            [
                _record(managed_obj, True, True),
                _record(unmanaged_obj, False, True),
                _record(disallowed_obj, False, False),
            ],
            2,
            "app1",
        )

    assert apply_mock.call_count == 2
    assert all(call.args == (unmanaged_obj,) for call in apply_mock.call_args_list)
    assert getattr(unmanaged_item, "_preserve_undeclared_target", False) is True
    assert unmanaged_item._undeclared_target_scenario == "os"


def test_strategy_parse_uses_fallback_target_when_yaml_omits_target():
    """YAML 未声明 target 时使用 fallback_target。"""
    parser = make_parser(notice_group_ids={"ops.yaml": 1})
    config = parser.parse(parser.check(load_rule_config("cpu_simple.yaml")), fallback_target=_OLD_TARGET)

    assert config["items"][0]["target"] == _OLD_TARGET


def test_strategy_parse_explicit_target_wins_over_fallback():
    """YAML 显式声明 target 时优先使用 YAML，不受 fallback_target 影响。"""
    parser = StrategyConfigParser(
        2,
        {"ops.yaml": 1},
        {},
        {"空闲机池/空闲机": {"bk_obj_id": "module", "bk_inst_id": 5}},
        {},
        {},
        {},
    )
    code_config = load_rule_config("cpu_simple.yaml")
    code_config["query"]["target"] = {"type": "topo", "nodes": ["空闲机池/空闲机"]}

    config = parser.parse(parser.check(code_config), fallback_target=_OLD_TARGET)

    assert config["items"][0]["target"] == [
        [{"field": "host_topo_node", "method": "eq", "value": [{"bk_obj_id": "module", "bk_inst_id": 5}]}]
    ]


def test_strategy_parse_explicit_empty_target_keeps_default():
    """显式声明空 nodes 表示默认全部，不沿用 fallback_target。"""
    parser = make_parser(notice_group_ids={"ops.yaml": 1})
    code_config = load_rule_config("cpu_simple.yaml")
    code_config["query"]["target"] = {"type": "topo", "nodes": []}

    config = parser.parse(parser.check(code_config), fallback_target=_OLD_TARGET)

    assert config["items"][0]["target"] == [[]]


def test_strategy_parse_unresolved_target_keeps_default():
    """显式声明的节点全部无法解析时，沿用修改前逻辑降级为默认全部，不使用 fallback_target。"""
    parser = make_parser(notice_group_ids={"ops.yaml": 1})
    code_config = load_rule_config("cpu_simple.yaml")
    code_config["query"]["target"] = {"type": "topo", "nodes": ["已删除的节点"]}

    config = parser.parse(parser.check(code_config), fallback_target=_OLD_TARGET)

    assert config["items"][0]["target"] == [[]]


def test_strategy_parse_incompatible_fallback_target_ignored(caplog):
    """主机目标不能兜底到服务实例场景，避免目标字段与对象类型错配。"""
    parser = make_parser(notice_group_ids={"ops.yaml": 1})
    code_config = load_rule_config("cpu_simple.yaml")
    code_config["scenario"] = "component"

    with caplog.at_level(logging.WARNING, logger="bkmonitor.as_code.parse_yaml"):
        config = parser.parse(parser.check(code_config), fallback_target=_OLD_TARGET)

    assert config["items"][0]["target"] == [[]]
    assert "fallback target incompatible" in caplog.text


def test_strategy_parse_invalid_fallback_target_ignored():
    """非法 fallback_target 结构不应影响解析，保持默认全部。"""
    parser = make_parser(notice_group_ids={"ops.yaml": 1})

    config = parser.parse(
        parser.check(load_rule_config("cpu_simple.yaml")), fallback_target={"field": "host_topo_node"}
    )

    assert config["items"][0]["target"] == [[]]


def test_strategy_parse_issue_config():
    parser = make_parser(notice_group_ids={"ops.yaml": 1})
    code_config = parser.check(load_rule_config("issue_config.yaml"))
    config = parser.parse(code_config)

    assert config["issue_config"] == {
        "is_enabled": True,
        "aggregate_dimensions": ["bk_target_ip"],
        "conditions": [
            {"key": "bk_target_ip", "method": "eq", "value": ["127.0.0.1"]},
            {"key": "bk_target_cloud_id", "method": "neq", "value": ["0"], "condition": "and"},
        ],
        "alert_levels": [1, 2],
    }


def test_strategy_parse_issue_config_absent_and_null():
    parser = make_parser(notice_group_ids={"ops.yaml": 1})

    config_without_issue = parser.parse(parser.check(load_rule_config("cpu_simple.yaml")))
    assert config_without_issue["issue_config"] is None

    null_issue_config = load_rule_config("issue_config.yaml")
    null_issue_config["issue_config"] = None
    config_with_null_issue = parser.parse(parser.check(null_issue_config))
    assert config_with_null_issue["issue_config"] is None


def test_convert_rules_loads_cmdb_when_config_changed(cmdb_apis):
    """存在待处理配置时拉取 CMDB，并完成 issue_config 转换。"""
    get_topo_tree, get_dynamic_query, search_dynamic_group = cmdb_apis
    code_config = load_rule_config("issue_config.yaml")

    with _mock_strategies():
        records = convert_rules(
            bk_biz_id=2,
            app="app1",
            configs={"issue_config.yaml": code_config},
            snippets={},
            notice_group_ids={"ops.yaml": 1},
            action_ids={},
        )

    assert len(records) == 1
    assert records[0]["validate_error"] is None
    assert records[0]["obj"] is not None
    assert records[0]["obj"].issue_config is not None
    assert records[0]["obj"].issue_config.to_dict() == {
        "is_enabled": True,
        "aggregate_dimensions": ["bk_target_ip"],
        "conditions": [
            {"key": "bk_target_ip", "method": "eq", "value": ["127.0.0.1"]},
            {"key": "bk_target_cloud_id", "method": "neq", "value": ["0"], "condition": "and"},
        ],
        "alert_levels": [1, 2],
    }
    _assert_cmdb_loaded(get_topo_tree, get_dynamic_query, search_dynamic_group)


def test_convert_rules_skips_cmdb_when_hash_unchanged(cmdb_apis):
    """全部策略 hash 未变更时，不应发起 CMDB 远程调用。"""
    get_topo_tree, get_dynamic_query, search_dynamic_group = cmdb_apis
    code_config = load_rule_config("cpu_simple.yaml")
    old_strategy = SimpleNamespace(
        id=1,
        path="cpu_simple.yaml",
        hash=_config_hash(code_config),
        name="CPU单核使用率",
        app="app1",
    )

    with _mock_strategies([old_strategy]):
        records = convert_rules(
            bk_biz_id=2,
            app="app1",
            configs={"cpu_simple.yaml": deepcopy(code_config)},
            snippets={},
            notice_group_ids={"ops.yaml": 1},
            action_ids={},
        )

    assert records == []
    _assert_cmdb_skipped(get_topo_tree, get_dynamic_query, search_dynamic_group)


def test_convert_rules_loads_cmdb_once_on_partial_change(cmdb_apis):
    """部分策略变更时仍拉取一次 CMDB，且仅返回变更项。"""
    get_topo_tree, get_dynamic_query, search_dynamic_group = cmdb_apis
    unchanged_config = load_rule_config("cpu_simple.yaml")
    changed_config = load_rule_config("issue_config.yaml")
    old_strategies = [
        SimpleNamespace(
            id=1,
            path="cpu_simple.yaml",
            hash=_config_hash(unchanged_config),
            name="CPU单核使用率",
            app="app1",
        ),
        SimpleNamespace(
            id=2,
            path="issue_config.yaml",
            hash="outdated-hash",
            name="issue_config",
            app="app1",
        ),
    ]

    with _mock_strategies(old_strategies):
        records = convert_rules(
            bk_biz_id=2,
            app="app1",
            configs={
                "cpu_simple.yaml": deepcopy(unchanged_config),
                "issue_config.yaml": deepcopy(changed_config),
            },
            snippets={},
            notice_group_ids={"ops.yaml": 1},
            action_ids={},
        )

    assert len(records) == 1
    assert records[0]["path"] == "issue_config.yaml"
    assert records[0]["validate_error"] is None
    assert records[0]["obj"] is not None
    assert records[0]["obj"].id == 2
    _assert_cmdb_loaded(get_topo_tree, get_dynamic_query, search_dynamic_group)


def test_strategy_unparse_issue_config_round_trip():
    parser = make_parser(notice_group_ids={"ops.yaml": 1})
    parsed = parser.parse(parser.check(load_rule_config("issue_config.yaml")))
    strategy = Strategy(**parsed)

    unparsed = parser.unparse(strategy.to_dict())

    # is_enabled=True 为默认值，不应出现在导出的 YAML 中
    assert unparsed["issue_config"] == {
        "dimensions": ["bk_target_ip"],
        "levels": ["fatal", "warning"],
        "conditions": 'bk_target_ip="127.0.0.1" and bk_target_cloud_id!="0"',
    }


def test_strategy_unparse_issue_config_disabled_emits_enabled_false():
    parser = make_parser(notice_group_ids={"ops.yaml": 1})
    code_config = deepcopy(load_rule_config("issue_config.yaml"))
    code_config["issue_config"]["enabled"] = False

    parsed = parser.parse(parser.check(code_config))
    strategy = Strategy(**parsed)
    unparsed = parser.unparse(strategy.to_dict())

    assert unparsed["issue_config"]["enabled"] is False


def test_strategy_unparse_without_issue_config():
    parser = make_parser(notice_group_ids={"ops.yaml": 1})
    parsed = parser.parse(parser.check(load_rule_config("cpu_simple.yaml")))
    strategy = Strategy(**parsed)

    unparsed = parser.unparse(strategy.to_dict())

    assert "issue_config" not in unparsed


def test_strategy_unparse_default_target_marks_auto():
    """默认全部导出为显式空 nodes + auto 标记，供覆盖导入还原、普通同步不接管。"""
    parser = make_parser(notice_group_ids={"ops.yaml": 1})
    parsed = parser.parse(parser.check(load_rule_config("cpu_simple.yaml")))
    strategy = Strategy(**parsed)

    unparsed = parser.unparse(strategy.to_dict())

    assert unparsed["query"]["target"] == {"type": "topo", "nodes": [], "mode": "auto"}


def test_strategy_unparse_issue_config_null():
    parser = make_parser(notice_group_ids={"ops.yaml": 1})
    parsed = parser.parse(parser.check(load_rule_config("issue_config.yaml")))
    parsed["issue_config"] = None
    strategy = Strategy(**parsed)

    unparsed = parser.unparse(strategy.to_dict())

    assert "issue_config" not in unparsed


def test_strategy_issue_config_levels_round_trip():
    parser = make_parser(notice_group_ids={"ops.yaml": 1})
    code_config = deepcopy(load_rule_config("issue_config.yaml"))
    code_config["issue_config"]["levels"] = ["remind"]

    parsed = parser.parse(parser.check(code_config))
    strategy = Strategy(**parsed)
    unparsed = parser.unparse(strategy.to_dict())

    assert parsed["issue_config"]["alert_levels"] == [3]
    assert unparsed["issue_config"]["levels"] == ["remind"]


def test_rule_json_schema_contains_issue_config():
    with open("bkmonitor/as_code/json_schema/rule.json") as f:
        schema = json.load(f)

    issue_config_schema = schema["properties"]["issue_config"]["anyOf"][1]
    assert issue_config_schema["properties"]["levels"]["items"]["enum"] == ["fatal", "warning", "remind"]
    assert issue_config_schema["properties"]["conditions"]["type"] == "string"


def _make_notice_db_dict(voice_notice=None):
    """构造 DB 形态的 notice 子树，仅保留 unparse 路径需要的字段。"""
    config = {
        "notify_interval": 7200,
        "interval_notify_mode": "standard",
        "template": [],
    }
    if voice_notice is not None:
        config["voice_notice"] = voice_notice
    return {
        "user_groups": [1],
        "signal": ["abnormal"],
        "options": {
            "exclude_notice_ways": {},
            "converge_config": {"need_biz_converge": True},
            "assign_mode": ["only_notice", "by_rule"],
            "chart_image_enabled": True,
        },
        "config": config,
    }


def test_strategy_parse_voice_notice_serial():
    """YAML 显式写 voice_notice=serial → parsed notice.config 透传字段。"""
    parser = make_parser(notice_group_ids={"ops.yaml": 1})
    code_config = deepcopy(load_rule_config("cpu_simple.yaml"))
    code_config["notice"]["voice_notice"] = "serial"

    parsed = parser.parse(parser.check(code_config))
    assert parsed["notice"]["config"]["voice_notice"] == "serial"


def test_strategy_parse_voice_notice_omitted():
    """YAML 未写 voice_notice → parsed notice.config 不写入字段，由后端 serializer 落到 default。"""
    parser = make_parser(notice_group_ids={"ops.yaml": 1})
    parsed = parser.parse(parser.check(load_rule_config("cpu_simple.yaml")))
    assert "voice_notice" not in parsed["notice"]["config"]


def test_strategy_unparse_voice_notice_serial_emits():
    """DB 中 voice_notice=serial → unparse YAML 写出 serial。"""
    parser = make_parser(notice_group_ids={"ops.yaml": 1})
    code_config: dict = {}
    parser.update_notice_config({"notice": _make_notice_db_dict("serial")}, code_config)

    assert code_config["notice"]["voice_notice"] == "serial"


def test_strategy_unparse_voice_notice_parallel_omitted():
    """DB 中 voice_notice=parallel（默认）→ unparse YAML 省略字段，保持 YAML 简洁。"""
    parser = make_parser(notice_group_ids={"ops.yaml": 1})
    code_config: dict = {}
    parser.update_notice_config({"notice": _make_notice_db_dict("parallel")}, code_config)

    assert "voice_notice" not in code_config["notice"]


def test_strategy_unparse_voice_notice_absent_omitted():
    """DB 中 voice_notice 字段缺失（历史数据）→ unparse YAML 省略字段，不报错。"""
    parser = make_parser(notice_group_ids={"ops.yaml": 1})
    code_config: dict = {}
    parser.update_notice_config({"notice": _make_notice_db_dict(None)}, code_config)

    assert "voice_notice" not in code_config["notice"]


def test_rule_json_schema_declares_voice_notice():
    with open("bkmonitor/as_code/json_schema/rule.json") as f:
        schema = json.load(f)

    notice_props = schema["properties"]["notice"]["properties"]
    assert "voice_notice" in notice_props
    assert notice_props["voice_notice"]["enum"] == ["parallel", "serial"]
    assert notice_props["voice_notice"]["default"] == "parallel"


def _make_schema_input(voice_notice=None):
    """构造能通过 StrategySchema 校验的最小 YAML 配置。"""
    notice: dict = {"user_groups": ["ops.yaml"]}
    if voice_notice is not None:
        notice["voice_notice"] = voice_notice
    return {
        "name": "voice_notice_schema_test",
        "query": {
            "data_source": "bk_monitor",
            "data_type": "time_series",
            "expression": "",
            "query_configs": [{"metric": "system.cpu_detail.usage", "method": "avg", "interval": 60}],
        },
        "detect": {
            "algorithm": {"fatal": [{"type": "Threshold", "config": ">1"}]},
            "trigger": "1/5/5",
        },
        "notice": notice,
    }


def test_strategy_schema_passes_voice_notice_serial():
    """YAML 显式写 voice_notice=serial → StrategySchema.validate 透传保留。

    回归保护：若该字段被加入 ignore_extra_keys 静默丢弃，parse_yaml 端的
    透传分支会变成死代码（line 472），用户配置永久失效。
    """
    validated = StrategySchema.validate(_make_schema_input("serial"))
    assert validated["notice"]["voice_notice"] == "serial"


def test_strategy_schema_passes_voice_notice_parallel():
    """YAML 显式写 voice_notice=parallel → StrategySchema.validate 透传保留。"""
    validated = StrategySchema.validate(_make_schema_input("parallel"))
    assert validated["notice"]["voice_notice"] == "parallel"


def test_strategy_schema_omits_voice_notice_when_absent():
    """YAML 未声明 voice_notice → StrategySchema.validate 不写入字段（不设 default）。

    回归保护：保留"未声明 → dict 不含 key"的语义，让 parse_yaml.py 的
    `if "voice_notice" in config["notice"]` 判定有意义；避免 DB.template_detail
    落入冗余字段，由 fta_action 运行时 .get 兜底默认 parallel。
    """
    validated = StrategySchema.validate(_make_schema_input(None))
    assert "voice_notice" not in validated["notice"]


def test_strategy_schema_rejects_invalid_voice_notice():
    """YAML 写非法值 → StrategySchema 拒绝（区别于 additionalProperties:true 静默丢字段）。"""
    with pytest.raises(SchemaError):
        StrategySchema.validate(_make_schema_input("invalid_mode"))
