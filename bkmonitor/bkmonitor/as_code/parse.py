"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicabl：qe law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

import json
import logging
from collections import defaultdict, deque
from itertools import chain

import xxhash
import yaml
from rest_framework.exceptions import ValidationError
from schema import SchemaError

from bk_dataview.api import get_or_create_org, get_or_create_user, sync_user_role
from bkmonitor.action.serializers import (
    ActionConfigDetailSlz,
    BatchSaveAssignRulesSlz,
    DutyRuleDetailSlz,
    UserGroupDetailSlz,
)
from bkmonitor.action.serializers.assign import split_dispatch_actions
from bkmonitor.action.utils import (
    get_action_config_rules,
    get_action_config_strategy_dict,
    get_user_group_assign_rules,
    get_user_group_strategies,
)
from bkmonitor.as_code import bcs, recording_rule
from bkmonitor.as_code.dashboard import split_dashboard_path
from bkmonitor.as_code.parse_yaml import (
    ActionConfigParser,
    AssignGroupRuleParser,
    DutyRuleParser,
    NoticeGroupConfigParser,
    StrategyConfigParser,
    is_reusable_target,
)
from bkmonitor.models import (
    ActionConfig,
    ActionPlugin,
    AlertAssignGroup,
    AlertAssignRule,
    DutyRule,
    ItemModel,
    QueryConfigModel,
    StrategyModel,
    UserGroup,
)
from bkmonitor.strategy.new_strategy import Strategy
from bkmonitor.utils.dict import nested_update
from bkmonitor.utils.user import get_user_display_name
from constants.action import ActionPluginType
from core.drf_resource import api

logger = logging.getLogger(__name__)


def convert_notices(
    bk_biz_id: int,
    app: str,
    configs: dict[str, dict],
    snippets: dict[str, dict],
    duty_rules: dict[str, dict],
    overwrite: bool = False,
) -> list[dict]:
    """
    1. 渲染snippet配置, sort_keys，计算xxhash (path, snippet, md5, config)
    2. db查询，对应path的md5差异比对
    3. 配置检查 check
    4. 配置转换 convert
    5. 配置写入 save
    """

    user_groups = UserGroup.objects.filter(bk_biz_id=bk_biz_id).only("id", "path", "hash", "name", "app")
    path_user_groups = {user_group.path: user_group for user_group in user_groups.filter(app=app)}
    name_user_groups = {user_group.name.lower(): user_group for user_group in user_groups} if overwrite else {}

    parser = NoticeGroupConfigParser(bk_biz_id=bk_biz_id, duty_rules=duty_rules, overwrite=overwrite)
    records = []
    duties = []
    for path, config in configs.items():
        snippet = snippets.get(config.pop("snippet", ""), "")
        if snippet:
            config = nested_update(config, snippet)
        hash_str = xxhash.xxh3_128_hexdigest(json.dumps(config))

        old_user_group = path_user_groups.pop(path, None)
        if old_user_group and hash_str == old_user_group.hash:
            continue

        schema_error = parse_error = validate_error = slz = None
        try:
            config = parser.check(config)
        except SchemaError as e:
            schema_error = e

        if not schema_error:
            try:
                config = parser.parse(config)
            except Exception as e:
                logger.exception(e)
                parse_error = e

            if overwrite and config["name"].lower() in name_user_groups:
                old_user_group = name_user_groups[config["name"].lower()]

            if not parse_error:
                if "duties" in config:
                    duties.append(config["duties"])
                instance = None
                if old_user_group:
                    config["id"] = old_user_group.id
                    instance = old_user_group
                slz = UserGroupDetailSlz(data=config, instance=instance)

                try:
                    slz.is_valid(raise_exception=True)
                except ValidationError as e:
                    validate_error = e

        records.append(
            {
                "path": path,
                "obj": slz,
                "hash": hash_str,
                "snippet": snippet,
                "schema_error": schema_error,
                "parse_error": parse_error,
                "validate_error": validate_error,
            }
        )

    return records


def convert_actions(
    bk_biz_id: int,
    app: str,
    configs: dict[str, dict],
    snippets: dict[str, dict],
    overwrite: bool = False,
) -> list[dict]:
    """
    动作配置转换导入
    """

    actions = ActionConfig.objects.filter(bk_biz_id=bk_biz_id).only("id", "path", "hash", "name", "app")
    path_actions = {action.path: action for action in actions.filter(app=app)}
    name_actions = {action.name.lower(): action for action in actions} if overwrite else {}

    parser = ActionConfigParser(bk_biz_id=bk_biz_id, action_plugins=ActionPlugin.objects.all())

    records = []
    for path, config in configs.items():
        snippet = snippets.get(config.pop("snippet", ""), "")
        if snippet:
            config = nested_update(config, snippet)

        hash_str = xxhash.xxh3_128_hexdigest(json.dumps(config))

        old_action = path_actions.get(path)

        if old_action and hash_str == old_action.hash:
            continue

        schema_error = parse_error = validate_error = slz = None
        try:
            config = parser.check(config)
        except SchemaError as e:
            schema_error = e

        if not schema_error:
            try:
                config = parser.parse(config)
            except Exception as e:
                logger.exception(e)
                parse_error = e

            if overwrite and config["name"].lower() in name_actions:
                old_action = name_actions[config["name"].lower()]

            if not parse_error:
                if old_action:
                    config["id"] = old_action.id
                slz = ActionConfigDetailSlz(data=config, instance=old_action)

                try:
                    slz.is_valid(raise_exception=True)
                except ValidationError as e:
                    validate_error = e

        records.append(
            {
                "path": f"{path}",
                "obj": slz,
                "hash": hash_str,
                "snippet": snippet,
                "schema_error": schema_error,
                "parse_error": parse_error,
                "validate_error": validate_error,
            }
        )

    return records


def _load_cmdb_target_mappings(
    bk_biz_id: int,
) -> tuple[dict[str, dict], dict[str, dict], dict[str, dict], dict[str, dict]]:
    """
    拉取策略 target 解析所需的 CMDB 映射。

    包含拓扑节点、服务模板、集群模板、动态分组，均为远程调用，应仅在确有变更配置时执行。
    """
    topo_nodes: dict[str, dict] = {}
    for topo_link in api.cmdb.get_topo_tree(bk_biz_id=bk_biz_id).convert_to_topo_link().values():
        topo_link = list(reversed(topo_link[:-1]))
        for index, topo_node in enumerate(topo_link):
            path = "/".join(node.bk_inst_name for node in topo_link[: index + 1])
            topo_nodes[path] = {"bk_obj_id": topo_node.bk_obj_id, "bk_inst_id": topo_node.bk_inst_id}

    service_templates: dict[str, dict] = {
        service_template["name"]: {"bk_obj_id": "SERVICE_TEMPLATE", "bk_inst_id": service_template["id"]}
        for service_template in api.cmdb.get_dynamic_query(bk_biz_id=bk_biz_id, dynamic_type="SERVICE_TEMPLATE")[
            "children"
        ]
    }
    set_templates: dict[str, dict] = {
        set_template["name"]: {"bk_obj_id": "SET_TEMPLATE", "bk_inst_id": set_template["id"]}
        for set_template in api.cmdb.get_dynamic_query(bk_biz_id=bk_biz_id, dynamic_type="SET_TEMPLATE")["children"]
    }
    dynamic_groups: dict[str, dict] = {
        dynamic_group["name"]: {"dynamic_group_id": dynamic_group["id"]}
        for dynamic_group in api.cmdb.search_dynamic_group(bk_biz_id=bk_biz_id, bk_obj_id="host")
    }
    return topo_nodes, service_templates, set_templates, dynamic_groups


def convert_rules(
    bk_biz_id: int,
    app: str,
    configs: dict[str, dict],
    snippets: dict[str, dict],
    notice_group_ids: dict[str, int],
    action_ids: dict[str, int],
    overwrite: bool = False,
    incremental: bool = False,
) -> list[dict]:
    """
    1. 渲染snippet配置, sort_keys，计算xxhash (path, snippet, md5, config)
    2. db查询，对应path的md5差异比对
    3. 配置检查 check
    4. 配置转换 convert
    5. 配置写入 save
    """
    strategies = StrategyModel.objects.filter(bk_biz_id=bk_biz_id).only(
        "id", "path", "hash", "name", "app", "scenario", "bcs_rule_key"
    )
    if app == bcs.BCS_APP:
        # 平台只按绑定或明确的历史来源匹配，绝不以同名策略覆盖业务版本。
        overwrite = False
        path_strategies = bcs.match_rules(bk_biz_id, configs, strategies, incremental=incremental)
    else:
        path_strategies = {strategy.path: strategy for strategy in strategies.filter(app=app)}
    name_strategies = {strategy.name.lower(): strategy for strategy in strategies} if overwrite else {}

    # 先完成 snippet 渲染与 hash 比对；全部未变更时跳过 CMDB 远程调用
    pending: list[tuple[str, dict, str, str, StrategyModel | None]] = []
    for path, config in configs.items():
        snippet = snippets.get(config.pop("snippet", ""), "")
        if snippet:
            config = nested_update(config, snippet)

        hash_str = xxhash.xxh3_128_hexdigest(json.dumps(config))

        old_strategy = path_strategies.get(path)
        if (
            old_strategy
            and hash_str == old_strategy.hash
            and (app != bcs.BCS_APP or old_strategy.bcs_rule_key == bcs.rule_key(path))
        ):
            continue

        pending.append((path, config, snippet, hash_str, old_strategy))

    if not pending:
        return []

    # 仅当 YAML 与旧策略的数据源类型一致时，才允许用旧 scenario 兜底，
    # 避免规则改了数据源后仍复用不兼容的旧场景。
    pending_paths = {path for path, _, _, _, _ in pending}
    old_strategy_ids = {path_strategies[path].id for path in pending_paths if path in path_strategies}
    if overwrite:
        pending_names = {str(config.get("name") or "").lower() for _, config, _, _, _ in pending}
        old_strategy_ids.update(name_strategies[name].id for name in pending_names if name in name_strategies)
    old_query_types: dict[int, set[tuple[str, str]]] = defaultdict(set)
    if old_strategy_ids:
        for row in QueryConfigModel.objects.filter(strategy_id__in=old_strategy_ids).values(
            "strategy_id", "data_source_label", "data_type_label"
        ):
            old_query_types[row["strategy_id"]].add((row["data_source_label"], row["data_type_label"]))

    # YAML 未声明 target 时用旧策略目标兜底，避免 AsCode 同步覆盖 UI 修改。
    # 仅单监控项策略可确定复用值；默认全部([[]])无复用意义，不纳入兜底。
    old_targets: dict[int, list] = {}
    if old_strategy_ids:
        item_targets: dict[int, list] = defaultdict(list)
        for strategy_id, target in ItemModel.objects.filter(strategy_id__in=old_strategy_ids).values_list(
            "strategy_id", "target"
        ):
            item_targets[strategy_id].append(target)
        old_targets = {
            strategy_id: targets[0]
            for strategy_id, targets in item_targets.items()
            if len(targets) == 1 and is_reusable_target(targets[0])
        }

    topo_nodes, service_templates, set_templates, dynamic_groups = _load_cmdb_target_mappings(bk_biz_id)
    parser = StrategyConfigParser(
        bk_biz_id=bk_biz_id,
        notice_group_ids=notice_group_ids,
        action_ids=action_ids,
        topo_nodes=topo_nodes,
        service_templates=service_templates,
        set_templates=set_templates,
        dynamic_groups=dynamic_groups,
    )

    records = []
    for path, config, snippet, hash_str, old_strategy in pending:
        path_old_strategy = old_strategy
        schema_error = parse_error = validate_error = obj = None
        try:
            config = parser.check(config)
        except SchemaError as e:
            schema_error = e

        if not schema_error:
            if overwrite:
                old_strategy = name_strategies.get(config["name"].lower(), old_strategy)

            fallback_scenario = None
            fallback_target = None
            if old_strategy:
                new_query_type = (config["query"]["data_source"], config["query"]["data_type"])
                if new_query_type in old_query_types.get(old_strategy.id, set()):
                    fallback_scenario = getattr(old_strategy, "scenario", None)
                    # 仅同分组同路径命中同一条旧策略时，才允许沿用其页面已选目标；
                    # overwrite 按名匹配到其他 path 的策略时不复用 target。
                    if path_old_strategy and old_strategy.id == path_old_strategy.id:
                        fallback_target = old_targets.get(path_old_strategy.id)

            try:
                config = parser.parse(config, fallback_scenario=fallback_scenario, fallback_target=fallback_target)
            except Exception as e:
                logger.exception(e)
                parse_error = e

            if not parse_error:
                if old_strategy:
                    config["id"] = old_strategy.id

                serializer = Strategy.Serializer(data=config)
                try:
                    serializer.is_valid(raise_exception=True)
                    obj = Strategy(**config)
                except ValidationError as e:
                    validate_error = e

        records.append(
            {
                "path": f"{path}",
                "obj": obj,
                "hash": hash_str,
                "snippet": snippet,
                "previous_bcs_rule_key": old_strategy.bcs_rule_key if app == bcs.BCS_APP and old_strategy else None,
                "schema_error": schema_error,
                "parse_error": parse_error,
                "validate_error": validate_error,
            }
        )

    return records


def sync_grafana_dashboards(
    bk_biz_id: int,
    dashboards: dict[str, dict],
    dashboard_operator: tuple[str, str] | None = None,
    *,
    overwrite: bool = True,
):
    """
    同步Grafana仪表盘配置
    """
    # 先检查整批路径，避免已经导入部分仪表盘后才发现目录不合法。
    entries = [
        (split_dashboard_path(name), dashboard) for name, dashboard in dashboards.items() if name != "datasources.yaml"
    ]
    org_id = get_or_create_org(bk_biz_id)["id"]
    # 用户可能从未打开过 Grafana，先按已授权的业务角色同步组织成员。
    username = "admin"
    if dashboard_operator:
        username, role = dashboard_operator
        user = get_or_create_user(username, display_name=get_user_display_name(username))
        sync_user_role(org_id, user["id"], role)

    folders = api.grafana.search_folder_or_dashboard(type="dash-folder", org_id=org_id)["data"]
    folder_names_to_ids = {folder["title"].replace("/", "-"): folder["id"] for folder in folders}

    datasources: list = api.grafana.get_all_data_source(org_id=org_id)["data"]

    # 获取数据源信息
    datasource_types = {}
    datasource_uids = {}
    for data_source in datasources:
        record = {
            "type": "datasource",
            "pluginId": data_source["type"],
            "value": data_source["uid"],
        }
        datasource_types[data_source["type"]] = record
        datasource_uids[data_source["uid"]] = record

    # 获取数据源映射，并检查uid是否存在
    datasource_mapping = dashboards.get("datasources.yaml", {})
    for uid in datasource_mapping.values():
        if uid not in datasource_uids:
            raise ValueError(f"datasource({uid}) is not exist")

    for (folder, path), dashboard in entries:
        if not folder:
            folder_id = 0
        elif folder in folder_names_to_ids:
            folder_id = folder_names_to_ids[folder]
        else:
            result = api.grafana.create_folder(org_id=org_id, title=folder, username=username)
            if not result["result"]:
                raise ValueError(f"create folder{folder} failed, {result['message']}")
            folder_id = result["data"]["id"]
            folder_names_to_ids[folder] = folder_id

        inputs = []
        for input_field in dashboard.get("__inputs", []):
            if input_field["type"] != "datasource":
                raise ValueError(f"dashboard({dashboard['title']}) input type({input_field['type']}) is unknown")

            uid = datasource_mapping.get(input_field["name"])
            if uid:
                datasource = datasource_uids[uid]
            else:
                if input_field["pluginId"] not in datasource_types:
                    raise ValueError(
                        f"dashboard({dashboard['title']}) input datasource({input_field['pluginId']}) is unknown"
                    )
                datasource = datasource_types[input_field["pluginId"]]
            inputs.append({"name": input_field["name"], **datasource})

        dashboard.pop("id", None)
        result = api.grafana.import_dashboard(
            dashboard=dashboard,
            org_id=org_id,
            inputs=inputs,
            overwrite=overwrite,
            folderId=folder_id,
            username=username,
        )
        if not result["result"]:
            raise ValueError(f"import dashboard {path} failed, {result['message']}")


def _restore_legacy_ai_rule_ids(config: dict) -> None:
    """AsCode 导出不带行 ID。仅在原组内复用匹配旧 AI 配置的行，仍走保存时的持锁校验。"""
    group_id = config.get("assign_group_id")
    if not group_id:
        return

    def legacy_key(rule, dispatch):
        ai = dispatch.get("ai_analysis")
        if ai is None or "alert_chat_ids" in ai:
            return None
        conditions = tuple(
            (c["field"], c.get("method", "eq"), tuple(map(str, c["value"])), c.get("condition") or "and")
            for c in rule["conditions"]
        )
        # 同条件、同 AI 组可能有不同通知和升级路径。升级进度按行 ID 继承，不能按 YAML 顺序配对。
        notice = next((a for a in rule["actions"] if a["action_type"] == "notice"), {"is_enabled": False})
        upgrade = notice.get("upgrade_config") or {}
        return (
            conditions,
            tuple(rule["user_groups"]),
            tuple(ai["user_groups"]) if "user_groups" in ai else None,  # {} 继承告警组，区别于显式空组。
            notice.get("is_enabled", True),
            upgrade.get("is_enabled", False),
            tuple(upgrade.get("user_groups", [])),
            upgrade.get("upgrade_interval", 1440),
            tuple(
                (a.get("action_id"), a.get("is_enabled", True)) for a in rule["actions"] if a["action_type"] == "itsm"
            ),
        )

    pending = defaultdict(deque)
    reserved_ids = set()
    for rule in config["rules"]:
        if rule.get("id"):
            reserved_ids.add(rule["id"])
        elif key := legacy_key(rule, rule.get("dispatch_config", {})):
            pending[key].append(rule)
    if not pending:
        return

    existing = AlertAssignRule.objects.filter(bk_biz_id=config["bk_biz_id"], assign_group_id=group_id)
    existing = existing.exclude(id__in=reserved_ids).order_by("id")
    for row in existing.values("id", "conditions", "user_groups", "actions"):
        _, dispatch = split_dispatch_actions(row["actions"])
        candidates = pending.get(legacy_key(row, dispatch))
        if candidates:
            candidates.popleft()["id"] = row["id"]


def convert_assign_groups(
    bk_biz_id: int,
    app: str,
    configs: dict[str, dict],
    snippets: dict[str, dict],
    notice_group_ids: dict[str, int],
    action_ids: dict[str, int],
    overwrite: bool = False,
):
    """
    1. 渲染snippet配置, sort_keys，计算xxhash (path, snippet, md5, config)
    2. db查询，对应path的md5差异比对
    3. 配置检查 check
    4. 配置转换 convert
    5. 配置写入 save
    """
    rule_groups = AlertAssignGroup.objects.filter(bk_biz_id=bk_biz_id).only("id", "path", "hash", "name", "app")
    path_rule_groups = {rule_group.path: rule_group for rule_group in rule_groups.filter(app=app)}
    name_rule_groups = {rule_group.name.lower(): rule_group for rule_group in rule_groups} if overwrite else {}

    parser = AssignGroupRuleParser(bk_biz_id=bk_biz_id, notice_group_ids=notice_group_ids, action_ids=action_ids)

    records = []
    for path, config in configs.items():
        snippet = snippets.get(config.pop("snippet", ""), "")
        if snippet:
            config = nested_update(config, snippet)

        hash_str = xxhash.xxh3_128_hexdigest(json.dumps(config))

        old_rule_group = path_rule_groups.get(path)
        if old_rule_group and hash_str == old_rule_group.hash:
            continue

        schema_error = parse_error = validate_error = obj = None
        try:
            config = parser.check(config)
        except SchemaError as e:
            schema_error = e

        if not schema_error:
            try:
                config = parser.parse(config)
            except Exception as e:
                logger.exception(e)
                parse_error = e

            if not parse_error:
                if overwrite and config["name"].lower() in name_rule_groups:
                    old_rule_group = name_rule_groups[config["name"].lower()]

                if old_rule_group:
                    config["assign_group_id"] = old_rule_group.id

                _restore_legacy_ai_rule_ids(config)
                serializer = BatchSaveAssignRulesSlz(data=config)
                try:
                    serializer.is_valid(raise_exception=True)
                    obj = serializer
                except ValidationError as e:
                    validate_error = e

        records.append(
            {
                "path": f"{path}",
                "obj": obj,
                "hash": hash_str,
                "snippet": snippet,
                "schema_error": schema_error,
                "parse_error": parse_error,
                "validate_error": validate_error,
            }
        )

    return records


def convert_duty_rules(
    bk_biz_id: int, app: str, configs: dict[str, dict], snippets: dict[str, dict], overwrite: bool = False
):
    """
    转换轮值规则
    """
    duty_rules = DutyRule.objects.filter(bk_biz_id=bk_biz_id).only("id", "path", "code_hash", "name", "app")
    path_duty_rules = {rule.path: rule for rule in duty_rules.filter(app=app)}
    name_rules = {duty_rule.name.lower(): duty_rule for duty_rule in duty_rules} if overwrite else {}
    parser = DutyRuleParser(bk_biz_id)
    records = []
    for path, config in configs.items():
        snippet = snippets.get(config.get("snippet", ""), "")
        if snippet:
            config = nested_update(config, snippet)
            config["snippet"] = snippet
        hash_str = xxhash.xxh3_128_hexdigest(json.dumps(config))
        old_rule = path_duty_rules.get(path)
        if old_rule and hash_str == old_rule.code_hash:
            continue
        schema_error = parse_error = validate_error = obj = None
        try:
            config = parser.check(config)
        except SchemaError as e:
            schema_error = e

        if not schema_error:
            try:
                config = parser.parse(config)
            except Exception as e:
                logger.exception(e)
                parse_error = e

            if not parse_error:
                config["app"] = app
                config["code_hash"] = hash_str
                config["path"] = path
                if overwrite and config["name"].lower() in name_rules:
                    old_rule = name_rules[config["name"].lower()]
                serializer = DutyRuleDetailSlz(data=config, instance=old_rule)
                try:
                    serializer.is_valid(raise_exception=True)
                    obj = serializer
                except ValidationError as e:
                    validate_error = e

        records.append(
            {
                "path": path,
                "obj": obj,
                "hash": hash_str,
                "snippet": snippet,
                "schema_error": schema_error,
                "parse_error": parse_error,
                "validate_error": validate_error,
            }
        )
    return records


def get_errors(records) -> dict[str, str]:
    errors = {}
    for record in records:
        if not record["schema_error"] and not record["parse_error"] and not record["validate_error"]:
            continue

        errors[record["path"]] = str(record["schema_error"] or record["parse_error"] or record["validate_error"])
    return errors


def save_notice_and_action_records(records, app: str) -> None:
    """保存通知组/套餐，并用 update 补写 as_code 元数据。

    序列化器在 save 时会强制清空 hash/snippet（兼容 UI 编辑路径），因此业务字段与
    as_code 元数据需分两步写入。业务 save 已通过 auto_now 刷新修改时间，元数据
    update 不再二次刷新时间戳。
    """
    for record in records:
        slz = record["obj"]
        slz.save()
        type(slz.instance).objects.filter(pk=slz.instance.pk).update(
            path=record["path"],
            app=app,
            hash=record["hash"],
            snippet=record["snippet"],
        )


def import_code_config(
    bk_biz_id: int,
    app: str,
    configs: dict[str, str],
    overwrite: bool = False,
    incremental=False,
    dashboard_operator: tuple[str, str] | None = None,
    *,
    dashboard_overwrite: bool = True,
):
    # overwrite 控制跨分组覆盖；普通 AsCode 重复导入仪表盘仍按 UID 更新。
    # 配置分类
    rule_configs = {}
    rule_snippets = {}

    notice_configs = {}
    notice_snippets = {}

    action_configs = {}
    action_snippets = {}

    dashboards = {}

    assign_configs = {}
    assign_snippets = {}
    duty_snippets = {}
    duty_configs = {}
    recording_rule_configs = {}

    for path, data in configs.items():
        try:
            if path.endswith(".yaml") or path.endswith(".yml"):
                config = yaml.safe_load(data)
            elif path.endswith(".json"):
                config = json.loads(data)
            else:
                raise ValueError(f"parse {path} error, only allow yaml or json files")
        except (ValueError, yaml.YAMLError) as error:
            return {path: str(error)}

        if path.startswith("rule/snippets/"):
            rule_snippets[path[len("rule/snippets/") :]] = config
        elif path.startswith("rule/"):
            rule_configs[path[len("rule/") :]] = config
        elif path.startswith("duty/snippets/"):
            duty_snippets[path[len("duty/snippets/") :]] = config
        elif path.startswith("duty/"):
            duty_configs[path[len("duty/") :]] = config
        elif path.startswith("notice/snippets/"):
            notice_snippets[path[len("notice/snippets/") :]] = config
        elif path.startswith("notice/"):
            notice_configs[path[len("notice/") :]] = config
        elif path.startswith("action/snippets"):
            action_snippets[path[len("action/snippets") :]] = config
        elif path.startswith("action/"):
            action_configs[path[len("action/") :]] = config
        elif path.startswith("grafana/"):
            dashboards[path[len("grafana/") :]] = config
        elif path.startswith("assign_group/"):
            assign_configs[path[len("assign_group/") :]] = config
        elif path.startswith("assign_group/snippets"):
            assign_snippets[path[len("assign_group/snippets") :]] = config
        elif path.startswith("recording_rule/"):
            recording_rule_configs[path[len("recording_rule/") :]] = config

    recording_import = None
    if recording_rule_configs:
        try:
            space, records, errors = recording_rule.prepare_import(bk_biz_id, app, recording_rule_configs, overwrite)
        except ValidationError as error:
            return {"recording_rule": str(error)}
        if errors:
            return errors
        recording_import = (space, records)

    # 配置转换及检查
    # 轮值规则
    duty_records = convert_duty_rules(
        bk_biz_id=bk_biz_id, app=app, snippets=duty_snippets, configs=duty_configs, overwrite=overwrite
    )
    errors: dict[str, str] = get_errors(duty_records)
    if errors:
        return errors

    for record in duty_records:
        record["obj"].save()

    duty_rules = {}
    for duty_rule in DutyRule.objects.filter(bk_biz_id=bk_biz_id).only("name", "id", "path", "app"):
        if duty_rule.path and duty_rule.app == app:
            duty_rules[duty_rule.path] = duty_rule.id
        duty_rules[duty_rule.name] = duty_rule.id

    # 通知组
    notice_records = convert_notices(
        bk_biz_id=bk_biz_id,
        app=app,
        snippets=notice_snippets,
        configs=notice_configs,
        duty_rules=duty_rules,
        overwrite=overwrite,
    )

    # 处理套餐
    action_records = convert_actions(
        bk_biz_id=bk_biz_id, app=app, snippets=action_snippets, configs=action_configs, overwrite=overwrite
    )

    errors: dict[str, str] = get_errors(chain(notice_records, action_records))
    if errors:
        return errors

    save_notice_and_action_records(chain(notice_records, action_records), app)

    # 策略关联通知组及动作配置
    notice_group_ids = {}
    all_user_groups = UserGroup.objects.filter(bk_biz_id__in=[bk_biz_id, 0]).only("id", "path", "name", "app")
    for user_group in all_user_groups:
        if user_group.path and user_group.app == app:
            notice_group_ids[user_group.path] = user_group.id
        notice_group_ids[user_group.name] = user_group.id

    action_ids = {}
    # 告警分派只需要流程服务的action就行
    itsm_action_ids = {}
    try:
        itsm_plugin_id = str(ActionPlugin.objects.get(plugin_key=ActionPluginType.ITSM).id)
    except ActionPlugin.DoesNotExist:
        # 如果不存在直接忽略
        itsm_plugin_id = 0
    all_actions = ActionConfig.objects.filter(bk_biz_id__in=[bk_biz_id, 0]).only(
        "id", "path", "name", "plugin_id", "app"
    )
    for action in all_actions:
        if action.path and action.app == app:
            action_ids[action.path] = action.id
            if action.plugin_id == itsm_plugin_id:
                itsm_action_ids[action.path] = action.id
        action_ids[action.name] = action.id
        if action.plugin_id == itsm_plugin_id:
            itsm_action_ids[action.name] = action.id

    rule_records = convert_rules(
        bk_biz_id=bk_biz_id,
        app=app,
        snippets=rule_snippets,
        configs=rule_configs,
        notice_group_ids=notice_group_ids,
        action_ids=action_ids,
        overwrite=overwrite,
        incremental=incremental,
    )

    errors: dict[str, str] = get_errors(rule_records)
    if app != bcs.BCS_APP:
        # 内置策略不能被其他分组覆盖，overwrite 也不例外。写第一条策略之前就要找全冲突的文件。
        errors.update(bcs.get_name_conflicts(bk_biz_id, rule_records))
    if errors:
        return errors

    if app == bcs.BCS_APP:
        bcs.save_rules(bk_biz_id, rule_records)
    else:
        for record in rule_records:
            record["obj"].convert()
            record["obj"].save()
            StrategyModel.objects.filter(bk_biz_id=bk_biz_id, id=record["obj"].id).update(
                app=app, snippet=record["snippet"], hash=record["hash"], path=record["path"]
            )

    assign_group_records = convert_assign_groups(
        bk_biz_id=bk_biz_id,
        app=app,
        configs=assign_configs,
        snippets=assign_snippets,
        notice_group_ids=notice_group_ids,
        action_ids=itsm_action_ids,
        overwrite=overwrite,
    )

    errors: dict[str, str] = get_errors(assign_group_records)
    if errors:
        return errors

    # 保存
    saved_assign_group_ids = set()
    for record in assign_group_records:
        if not isinstance(record["obj"], BatchSaveAssignRulesSlz):
            continue
        data = record["obj"].save(record["obj"].validated_data)
        AlertAssignGroup.objects.filter(bk_biz_id=bk_biz_id, id=data["assign_group_id"]).update(
            app=app, snippet=record["snippet"], hash=record["hash"], path=record["path"]
        )
        saved_assign_group_ids.add(data["assign_group_id"])

    if recording_import is not None:
        space, records = recording_import
        errors = recording_rule.import_recording_rules(space, app, records, incremental=incremental)
        if errors:
            return errors

    # 删除多余策略
    if not incremental:
        # path 可能被数据库截断，本次成功保存的资源还需通过 ID 排除，避免误清理。
        saved_strategy_ids = {record["obj"].id for record in rule_records}
        saved_notice_ids = {record["obj"].instance.pk for record in notice_records}
        saved_action_ids = {record["obj"].instance.pk for record in action_records}
        # 不是增量更新，需要删除多余无用的资源
        old_strategies = StrategyModel.objects.filter(bk_biz_id=bk_biz_id, app=app)
        if app == bcs.BCS_APP:
            # 旧策略即使仍带有相同的 app/path，也归业务所有。
            removed = old_strategies.filter(bcs_rule_key__isnull=False).exclude(
                bcs_rule_key__in=[bcs.rule_key(path) for path in rule_configs]
            )
            Strategy.delete_by_strategy_ids(list(removed.values_list("id", flat=True)), bcs_cleanup=True)
        else:
            removed = old_strategies.exclude(path__in=list(rule_configs.keys())).exclude(id__in=saved_strategy_ids)
            Strategy.delete_by_strategy_ids(list(removed.values_list("id", flat=True)))

        # 删除旧的告警分派组和规则
        old_rule_group_ids = list(
            AlertAssignGroup.objects.filter(bk_biz_id=bk_biz_id, app=app)
            .exclude(path__in=list(assign_configs.keys()))
            .exclude(id__in=saved_assign_group_ids)
            .values_list("id", flat=True)
        )
        if old_rule_group_ids:
            AlertAssignGroup.objects.filter(id__in=old_rule_group_ids).delete()
            AlertAssignRule.objects.filter(assign_group_id__in=old_rule_group_ids).delete()

        # 删除多余的通知组和套餐
        all_user_group_ids = UserGroup.objects.filter(bk_biz_id=bk_biz_id, app=app).values_list("id", flat=True)
        app_user_group_ids = list(get_user_group_strategies(all_user_group_ids).keys())
        app_user_group_ids.extend(list(get_user_group_assign_rules(all_user_group_ids).keys()))
        empty_user_group_ids = {
            user_group_id for user_group_id in all_user_group_ids if user_group_id not in app_user_group_ids
        }
        no_empty_user_group_ids = set(all_user_group_ids) - empty_user_group_ids
        all_action_ids = ActionConfig.objects.filter(bk_biz_id=bk_biz_id, app=app).values_list("id", flat=True)
        app_action_ids = list(get_action_config_strategy_dict(all_action_ids).keys())
        app_assign_action_ids = list(get_action_config_rules(all_action_ids, bk_biz_id).keys())
        app_action_ids.extend(app_assign_action_ids)
        empty_action_ids = {action_id for action_id in all_action_ids if action_id not in app_action_ids}
        no_empty_action_ids = set(all_action_ids) - empty_action_ids

        # 删除空用户组
        UserGroup.objects.filter(bk_biz_id=bk_biz_id, app=app, id__in=empty_user_group_ids).exclude(
            path__in=list(notice_configs.keys())
        ).exclude(id__in=saved_notice_ids).delete()
        UserGroup.objects.filter(bk_biz_id=bk_biz_id, app=app, id__in=no_empty_user_group_ids).exclude(
            path__in=list(notice_configs.keys())
        ).exclude(id__in=saved_notice_ids).update(app="", snippet="", hash="", path="")
        ActionConfig.objects.filter(bk_biz_id=bk_biz_id, app=app, id__in=empty_action_ids).exclude(
            path__in=list(action_configs.keys())
        ).exclude(id__in=saved_action_ids).delete()
        ActionConfig.objects.filter(bk_biz_id=bk_biz_id, app=app, id__in=no_empty_action_ids).exclude(
            path__in=list(action_configs.keys())
        ).exclude(id__in=saved_action_ids).update(app="", snippet="", hash="", path="")

    if dashboards:
        sync_grafana_dashboards(bk_biz_id, dashboards, dashboard_operator, overwrite=dashboard_overwrite)
