"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicabl：qe law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

import copy
import json
import logging
from collections import defaultdict
from contextlib import ExitStack, contextmanager
from itertools import chain

import xxhash
import yaml
from django.db import router, transaction
from rest_framework.exceptions import ValidationError
from schema import SchemaError

from bk_dataview import api as bk_dataview_api
from bk_dataview.api import get_or_create_org, get_org_by_name
from bk_dataview.models import BuiltinRole, Org, OrgUser, Preferences, Role, UserRole
from bk_dataview.models import Permission as GrafanaPermissionModel
from bkmonitor.action.serializers import (
    ActionConfigDetailSlz,
    BatchSaveAssignRulesSlz,
    DutyRuleDetailSlz,
    UserGroupDetailSlz,
)
from bkmonitor.action.utils import (
    get_action_config_rules,
    get_action_config_strategy_dict,
    get_user_group_assign_rules,
    get_user_group_strategies,
)
from bkmonitor.as_code import recording_rule
from bkmonitor.as_code.parse_yaml import (
    ActionConfigParser,
    AssignGroupRuleParser,
    DutyRuleParser,
    NoticeGroupConfigParser,
    StrategyConfigParser,
)
from bkmonitor.models import (
    ActionConfig,
    ActionPlugin,
    AlertAssignGroup,
    AlertAssignRule,
    DutyRule,
    QueryConfigModel,
    StrategyModel,
    UserGroup,
)
from bkmonitor.strategy.convert import validate_strategy_convert
from bkmonitor.strategy.new_strategy import Strategy
from bkmonitor.utils.dict import nested_update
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

        schema_error = parse_error = validate_error = slz = pending_duty_rule_slz = None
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
                if overwrite and config["name"].lower() in name_user_groups:
                    old_user_group = name_user_groups[config["name"].lower()]
                if "duties" in config:
                    duties.append(config["duties"])
                pending_duty_rule_slz = config.pop("_pending_duty_rule_slz", None)
                pending_duty_rule_ids = {duty_id for duty_id in config.get("duty_rules", []) if duty_id < 0}
                instance = None
                if old_user_group:
                    config["id"] = old_user_group.id
                    instance = old_user_group
                slz = UserGroupDetailSlz(data=config, instance=instance, pending_duty_rule_ids=pending_duty_rule_ids)

                try:
                    slz.is_valid(raise_exception=True)
                except ValidationError as e:
                    validate_error = e

        records.append(
            {
                "path": path,
                "obj": slz,
                "pending_duty_rule_slz": pending_duty_rule_slz,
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
) -> list[dict]:
    """
    1. 渲染snippet配置, sort_keys，计算xxhash (path, snippet, md5, config)
    2. db查询，对应path的md5差异比对
    3. 配置检查 check
    4. 配置转换 convert
    5. 配置写入 save
    """
    strategies = StrategyModel.objects.filter(bk_biz_id=bk_biz_id).only("id", "path", "hash", "name", "app", "scenario")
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
        if old_strategy and hash_str == old_strategy.hash:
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
        schema_error = parse_error = validate_error = obj = None
        try:
            config = parser.check(config)
        except SchemaError as e:
            schema_error = e

        if not schema_error:
            if overwrite:
                old_strategy = name_strategies.get(config["name"].lower(), old_strategy)

            fallback_scenario = None
            if old_strategy:
                new_query_type = (config["query"]["data_source"], config["query"]["data_type"])
                if new_query_type in old_query_types.get(old_strategy.id, set()):
                    fallback_scenario = getattr(old_strategy, "scenario", None)

            try:
                config = parser.parse(config, fallback_scenario=fallback_scenario)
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
                    validate_strategy_convert(obj)
                except Exception as e:  # pylint: disable=broad-except
                    logger.exception(e)
                    obj = None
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


def _validate_grafana_dashboards_shape(
    dashboards: dict[str, dict],
) -> tuple[dict[str, str], dict[str, dict], dict[str, str]]:
    """纯本地校验 Grafana datasources.yaml 与各仪表盘 JSON 顶层及 __inputs 形状，不触发外部调用。"""
    errors: dict[str, str] = {}
    dashboard_map = dict(dashboards)
    if "datasources.yaml" in dashboard_map:
        datasource_mapping = dashboard_map.pop("datasources.yaml")
        if not isinstance(datasource_mapping, dict):
            errors["grafana/datasources.yaml"] = "datasources.yaml must be an object"
            return {}, {}, errors
    else:
        datasource_mapping = {}
    for name, uid in datasource_mapping.items():
        if not isinstance(name, str) or not isinstance(uid, str):
            errors["grafana/datasources.yaml"] = "datasources.yaml must map datasource names to string uids"
            return {}, {}, errors

    for orig_path, dashboard in dashboard_map.items():
        full_path = f"grafana/{orig_path}"
        if not isinstance(dashboard, dict):
            errors[full_path] = "dashboard config must be an object"
            continue
        if "__inputs" in dashboard:
            raw_inputs = dashboard["__inputs"]
            if not isinstance(raw_inputs, list):
                errors[full_path] = f"dashboard({dashboard.get('title', orig_path)}) __inputs must be a list"
                continue
        else:
            raw_inputs = []
        for input_field in raw_inputs:
            if not isinstance(input_field, dict):
                errors[full_path] = f"dashboard({dashboard.get('title', orig_path)}) __inputs item must be an object"
                break
            input_type = input_field.get("type")
            input_name = input_field.get("name")
            if input_type != "datasource":
                errors[full_path] = (
                    f"dashboard({dashboard.get('title', orig_path)}) input type({input_type}) is unknown"
                )
                break
            if not isinstance(input_name, str) or not input_name:
                errors[full_path] = f"dashboard({dashboard.get('title', orig_path)}) input name is required"
                break
            plugin_id = input_field.get("pluginId")
            if not datasource_mapping.get(input_name) and not isinstance(plugin_id, str):
                errors[full_path] = (
                    f"dashboard({dashboard.get('title', orig_path)}) input datasource({plugin_id}) is unknown"
                )
                break

    return datasource_mapping, dashboard_map, errors


def prepare_grafana_dashboards(bk_biz_id: int, dashboards: dict[str, dict]) -> tuple[dict | None, dict[str, str]]:
    """
    只读预检 Grafana 配置形状、数据源映射及前置目录/数据源查询，绝不在此阶段创建 Grafana 组织或写入数据。
    """
    datasource_mapping, dashboard_map, shape_errors = _validate_grafana_dashboards_shape(dashboards)
    if shape_errors:
        return None, shape_errors

    affected_paths = [f"grafana/{orig_path}" for orig_path in dashboards.keys()]

    def fail_all(message: str) -> tuple[None, dict[str, str]]:
        if not affected_paths:
            return None, {"grafana": message}
        return None, dict.fromkeys(affected_paths, message)

    try:
        org = get_org_by_name(bk_biz_id)
    except Exception as exc:  # pylint: disable=broad-except
        logger.exception("get grafana org failed, bk_biz_id: %s", bk_biz_id)
        return fail_all(str(exc))
    if org is not None and (not isinstance(org, dict) or not org.get("id")):
        return fail_all("get grafana org failed")

    org_id = org["id"] if isinstance(org, dict) else None
    folder_names_to_ids: dict[str, int] = {}
    datasource_types: dict[str, dict] = {}
    datasource_uids: dict[str, dict] = {}

    if org_id is not None:
        try:
            folders_result = api.grafana.search_folder_or_dashboard(type="dash-folder", org_id=org_id)
        except Exception as exc:  # pylint: disable=broad-except
            logger.exception("search grafana folders failed, org_id: %s", org_id)
            return fail_all(str(exc))
        if (
            not isinstance(folders_result, dict)
            or folders_result.get("result") is False
            or not isinstance(folders_result.get("data"), list)
        ):
            message = (
                (folders_result.get("message") or "search grafana folders failed")
                if isinstance(folders_result, dict)
                else str(folders_result)
            )
            return fail_all(str(message))
        folders = folders_result["data"]
        folder_names_to_ids = {folder["title"].replace("/", "-"): folder["id"] for folder in folders}

        try:
            datasources_result = api.grafana.get_all_data_source(org_id=org_id)
        except Exception as exc:  # pylint: disable=broad-except
            logger.exception("list grafana datasources failed, org_id: %s", org_id)
            return fail_all(str(exc))
        if (
            not isinstance(datasources_result, dict)
            or datasources_result.get("result") is False
            or not isinstance(datasources_result.get("data"), list)
        ):
            message = (
                (datasources_result.get("message") or "list grafana datasources failed")
                if isinstance(datasources_result, dict)
                else str(datasources_result)
            )
            return fail_all(str(message))
        datasources: list = datasources_result["data"]

        # 获取数据源信息
        for data_source in datasources:
            record = {
                "type": "datasource",
                "pluginId": data_source["type"],
                "value": data_source["uid"],
            }
            datasource_types[data_source["type"]] = record
            datasource_uids[data_source["uid"]] = record

    errors: dict[str, str] = {}
    for uid in datasource_mapping.values():
        if uid not in datasource_uids:
            errors["grafana/datasources.yaml"] = f"datasource({uid}) is not exist"
            return None, errors

    prepared_dashboards: list[dict] = []
    for orig_path, dashboard in dashboard_map.items():
        full_path = f"grafana/{orig_path}"
        raw_inputs = dashboard.get("__inputs") or []
        inputs = []
        input_error = ""
        for input_field in raw_inputs:
            input_name = input_field["name"]
            plugin_id = input_field.get("pluginId")
            uid = datasource_mapping.get(input_name)
            if uid:
                datasource = datasource_uids[uid]
            else:
                if not isinstance(plugin_id, str) or plugin_id not in datasource_types:
                    input_error = (
                        f"dashboard({dashboard.get('title', orig_path)}) input datasource({plugin_id}) is unknown"
                    )
                    break
                datasource = datasource_types[plugin_id]
            inputs.append({"name": input_name, **datasource})

        if input_error:
            errors[full_path] = input_error
            continue

        folder = orig_path.split("/", 1)[0] if "/" in orig_path else ""
        dashboard_payload = dict(dashboard)
        dashboard_payload.pop("id", None)
        prepared_dashboards.append(
            {
                "full_path": full_path,
                "folder": folder,
                "dashboard": dashboard_payload,
                "inputs": inputs,
            }
        )

    if errors:
        return None, errors

    return {
        "bk_biz_id": bk_biz_id,
        "org_id": org_id,
        "folder_names_to_ids": folder_names_to_ids,
        "dashboards": prepared_dashboards,
    }, {}


def _compensate_grafana_changes(journal: dict | None) -> None:
    """补偿回滚已执行的 Grafana 仪表盘、目录及新建 bk_dataview 组织/角色/成员，避免部分失败留存脏数据。"""
    if not journal:
        return
    org_id = journal.get("org_id")
    if org_id is not None:
        # 1. 按逆序恢复被覆盖的既有仪表盘或删除本批新建的仪表盘
        for action in reversed(journal.get("dashboard_actions", [])):
            kind = action[0]
            try:
                if kind == "restore_dashboard":
                    _, _, prev_dashboard, prev_folder_id = action
                    api.grafana.create_or_update_dashboard_by_uid(
                        org_id=org_id,
                        dashboard=prev_dashboard,
                        overwrite=True,
                        folderId=prev_folder_id,
                    )
                elif kind == "delete_dashboard":
                    _, uid = action
                    api.grafana.delete_dashboard_by_uid(org_id=org_id, uid=uid)
            except Exception:  # pylint: disable=broad-except
                logger.exception("compensate grafana dashboard failed, org_id: %s, action: %s", org_id, kind)

        # 2. 按逆序删除本批新建的目录
        for folder_uid in reversed(journal.get("created_folder_uids", [])):
            try:
                api.grafana.delete_folder(org_id=org_id, uid=folder_uid)
            except Exception:  # pylint: disable=broad-except
                logger.exception("compensate grafana folder failed, org_id: %s, folder_uid: %s", org_id, folder_uid)

    # 3. 若本批首次新建了 Grafana 组织，在 bk_dataview 事务内清理全部关联角色、成员、偏好与组织记录并清缓存
    created_org_id = journal.get("created_org_id")
    if created_org_id is not None:
        try:
            with transaction.atomic(using=router.db_for_write(Org)):
                role_ids = list(Role.objects.filter(org_id=created_org_id).values_list("id", flat=True))
                if role_ids:
                    GrafanaPermissionModel.objects.filter(role_id__in=role_ids).delete()
                UserRole.objects.filter(org_id=created_org_id).delete()
                OrgUser.objects.filter(org_id=created_org_id).delete()
                BuiltinRole.objects.filter(org_id=created_org_id).delete()
                Role.objects.filter(org_id=created_org_id).delete()
                Preferences.objects.filter(org_id=created_org_id).delete()
                Org.objects.filter(id=created_org_id).delete()
        except Exception:  # pylint: disable=broad-except
            logger.exception("compensate bk_dataview org failed, org_id: %s", created_org_id)
        bk_dataview_api._ORG_CACHE.pop(str(journal.get("bk_biz_id", "")), None)
        bk_dataview_api._ORG_CACHE.pop(created_org_id, None)


def _apply_grafana_dashboards(plan: dict) -> tuple[dict, dict[str, str]]:
    """执行已通过预检的 Grafana 目录创建与仪表盘导入，记录补偿日志并在失败时立即补偿回滚。"""
    errors: dict[str, str] = {}
    journal: dict = {
        "bk_biz_id": plan["bk_biz_id"],
        "org_id": plan["org_id"],
        "created_org_id": None,
        "created_folder_uids": [],
        "dashboard_actions": [],
    }
    org_id = plan["org_id"]
    if org_id is None:
        affected_paths = [item["full_path"] for item in plan["dashboards"]]
        try:
            org = get_or_create_org(plan["bk_biz_id"])
        except Exception as exc:  # pylint: disable=broad-except
            logger.exception("get or create grafana org failed, bk_biz_id: %s", plan["bk_biz_id"])
            return journal, dict.fromkeys(affected_paths, str(exc)) if affected_paths else {"grafana": str(exc)}
        if not isinstance(org, dict) or not org.get("id"):
            msg = "get or create grafana org failed"
            return journal, dict.fromkeys(affected_paths, msg) if affected_paths else {"grafana": msg}
        org_id = org["id"]
        journal["org_id"] = org_id
        journal["created_org_id"] = org_id

    folder_names_to_ids = dict(plan["folder_names_to_ids"])

    for item in plan["dashboards"]:
        full_path = item["full_path"]
        folder = item["folder"]

        if not folder:
            folder_id = 0
        elif folder in folder_names_to_ids:
            folder_id = folder_names_to_ids[folder]
        else:
            try:
                result = api.grafana.create_folder(org_id=org_id, title=folder)
            except Exception as exc:  # pylint: disable=broad-except
                logger.exception("create grafana folder failed, path: %s, folder: %s", full_path, folder)
                errors[full_path] = f"create folder({folder}) failed: {exc}"
                break
            if (
                not isinstance(result, dict)
                or not result.get("result")
                or not isinstance(result.get("data"), dict)
                or "id" not in result["data"]
            ):
                message = result.get("message", "unknown error") if isinstance(result, dict) else str(result)
                errors[full_path] = f"create folder({folder}) failed: {message}"
                break
            folder_id = result["data"]["id"]
            folder_names_to_ids[folder] = folder_id
            folder_uid = result["data"].get("uid")
            if isinstance(folder_uid, str) and folder_uid:
                journal["created_folder_uids"].append(folder_uid)

        # 覆盖导入已有仪表盘前记录快照，用于后续任一步失败时恢复原状
        prev_snapshot = None
        target_uid = item["dashboard"].get("uid")
        if journal["created_org_id"] is None and isinstance(target_uid, str) and target_uid:
            try:
                prev_res = api.grafana.get_dashboard_by_uid(org_id=org_id, uid=target_uid)
                if (
                    isinstance(prev_res, dict)
                    and prev_res.get("result")
                    and isinstance(prev_res.get("data"), dict)
                    and isinstance(prev_res["data"].get("dashboard"), dict)
                ):
                    prev_meta = prev_res["data"].get("meta")
                    prev_folder_id = prev_meta.get("folderId", 0) if isinstance(prev_meta, dict) else 0
                    prev_snapshot = (target_uid, prev_res["data"]["dashboard"], prev_folder_id)
            except Exception:  # pylint: disable=broad-except
                logger.warning("snapshot grafana dashboard before overwrite failed, uid: %s", target_uid)

        try:
            result = api.grafana.import_dashboard(
                dashboard=item["dashboard"],
                org_id=org_id,
                inputs=item["inputs"],
                overwrite=True,
                folderId=folder_id,
            )
        except Exception as exc:  # pylint: disable=broad-except
            logger.exception("import grafana dashboard failed, path: %s", full_path)
            errors[full_path] = str(exc)
            break

        if not isinstance(result, dict) or not result.get("result"):
            message = (
                (result.get("message") or result.get("data") or "import dashboard failed")
                if isinstance(result, dict)
                else str(result)
            )
            errors[full_path] = str(message)
            break

        if prev_snapshot is not None:
            journal["dashboard_actions"].append(("restore_dashboard", *prev_snapshot))
        else:
            res_data = result.get("data")
            imported_uid = (res_data.get("uid") if isinstance(res_data, dict) else None) or (
                target_uid if isinstance(target_uid, str) and target_uid else None
            )
            if isinstance(imported_uid, str) and imported_uid:
                journal["dashboard_actions"].append(("delete_dashboard", imported_uid))

    if errors:
        _compensate_grafana_changes(journal)
        return {}, errors

    return journal, {}


def sync_grafana_dashboards(bk_biz_id: int, dashboards: dict[str, dict]) -> dict[str, str]:
    """
    同步Grafana仪表盘配置，返回按完整文件路径聚合的导入错误。
    """
    plan, errors = prepare_grafana_dashboards(bk_biz_id, dashboards)
    if errors or plan is None:
        return errors
    _, apply_errors = _apply_grafana_dashboards(plan)
    return apply_errors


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


class _ImportRollbackError(Exception):
    """用于触发整批导入事务回滚并透传文件级错误的内部异常。"""

    def __init__(self, errors: dict[str, str]):
        super().__init__("as_code import rollback")
        self.errors = errors


@contextmanager
def _atomic_import_databases(*, include_recording: bool):
    """为本批涉及的全部写库路由开启单一原子事务，确保任一步失败时整批 DB 写入与清理同步回滚。"""
    db_aliases: list[str] = []
    for model in (DutyRule, UserGroup, ActionConfig, AlertAssignGroup, AlertAssignRule, StrategyModel):
        alias = router.db_for_write(model)
        if alias not in db_aliases:
            db_aliases.append(alias)
    if include_recording:
        recording_alias = recording_rule.metadata_config.DATABASE_CONNECTION_NAME
        if recording_alias not in db_aliases:
            db_aliases.append(recording_alias)
    with ExitStack() as stack:
        for alias in db_aliases:
            stack.enter_context(transaction.atomic(using=alias))
        yield


def save_notice_and_action_records(records, app: str) -> None:
    """保存通知组/套餐，并用 update 补写 as_code 元数据。

    序列化器在 save 时会强制清空 hash/snippet（兼容 UI 编辑路径），因此业务字段与
    as_code 元数据需分两步写入。业务 save 已通过 auto_now 刷新修改时间，元数据
    update 不再二次刷新时间戳。
    """
    for record in records:
        slz = record["obj"]
        pending_duty_rule_slz = record.get("pending_duty_rule_slz")
        if pending_duty_rule_slz is not None:
            duty_instance = pending_duty_rule_slz.save()
            slz.validated_data["duty_rules"] = [duty_instance.id]
        slz.save()
        type(slz.instance).objects.filter(pk=slz.instance.pk).update(
            path=record["path"],
            app=app,
            hash=record["hash"],
            snippet=record["snippet"],
        )


def _prevalidate_notices_with_pending_duties(
    bk_biz_id: int,
    app: str,
    configs: dict[str, dict],
    snippets: dict[str, dict],
    preview_duty_rules: dict[str, int],
    overwrite: bool = False,
) -> dict[str, str]:
    """当同批次存在待写入轮值规则时，在写库前对通知组做只读 schema/引用/序列化预检。"""
    if not configs:
        return {}
    user_groups = UserGroup.objects.filter(bk_biz_id=bk_biz_id).only("id", "path", "hash", "name", "app")
    path_user_groups = {user_group.path: user_group for user_group in user_groups.filter(app=app)}
    name_user_groups = {user_group.name.lower(): user_group for user_group in user_groups} if overwrite else {}
    parser = NoticeGroupConfigParser(bk_biz_id=bk_biz_id, duty_rules=preview_duty_rules, overwrite=overwrite)
    errors: dict[str, str] = {}

    for path, raw_config in configs.items():
        config = copy.deepcopy(raw_config)
        snippet = snippets.get(config.pop("snippet", ""), "")
        if snippet:
            config = nested_update(config, snippet)
        hash_str = xxhash.xxh3_128_hexdigest(json.dumps(config))

        old_user_group = path_user_groups.pop(path, None)
        if old_user_group and hash_str == old_user_group.hash:
            continue

        try:
            config = parser.check(config)
        except SchemaError as exc:
            errors[path] = f"schema error: {exc}"
            continue

        try:
            config = parser.parse(config)
        except Exception as exc:  # pylint: disable=broad-except
            logger.exception(exc)
            errors[path] = f"parse error: {exc}"
            continue

        if overwrite and config["name"].lower() in name_user_groups:
            old_user_group = name_user_groups[config["name"].lower()]

        instance = None
        if old_user_group:
            config["id"] = old_user_group.id
            instance = old_user_group

        # 保留 need_duty 与 duty_rules，完整执行轮值渠道约束校验，仅跳过负占位 ID 的 DB 存在性查询。
        config.pop("_pending_duty_rule_slz", None)
        pending_duty_rule_ids = {duty_id for duty_id in config.get("duty_rules", []) if duty_id < 0}
        slz = UserGroupDetailSlz(data=config, instance=instance, pending_duty_rule_ids=pending_duty_rule_ids)
        try:
            slz.is_valid(raise_exception=True)
        except ValidationError as exc:
            errors[path] = f"validate error: {exc}"

    return errors


def _build_preview_upstream_mappings(
    *,
    notice_group_ids: dict[str, int],
    action_ids: dict[str, int],
    itsm_action_ids: dict[str, int],
    itsm_plugin_id: str | int,
    notice_configs: dict[str, dict],
    notice_snippets: dict[str, dict],
    notice_records: list[dict] | None,
    action_records: list[dict],
) -> tuple[dict[str, int], dict[str, int], dict[str, int]]:
    """合并既有 DB 映射与本批次待写入通知组/套餐的占位 ID，供写前预检 rule 与 assign_group 引用。"""
    preview_notice_ids = dict(notice_group_ids)
    next_notice_id = max(preview_notice_ids.values(), default=0) + 1
    if notice_records is not None:
        for record in notice_records:
            preview_notice_ids[record["path"]] = next_notice_id
            validated = getattr(record["obj"], "validated_data", None)
            if isinstance(validated, dict) and isinstance(validated.get("name"), str) and validated["name"]:
                preview_notice_ids[validated["name"]] = next_notice_id
            next_notice_id += 1
    else:
        for path, raw_config in notice_configs.items():
            config = copy.deepcopy(raw_config)
            snippet = notice_snippets.get(config.pop("snippet", ""), "")
            if snippet:
                config = nested_update(config, snippet)
            preview_notice_ids[path] = next_notice_id
            if isinstance(config.get("name"), str) and config["name"]:
                preview_notice_ids[config["name"]] = next_notice_id
            next_notice_id += 1

    preview_action_ids = dict(action_ids)
    preview_itsm_action_ids = dict(itsm_action_ids)
    next_action_id = max(preview_action_ids.values(), default=0) + 1
    for record in action_records:
        preview_action_ids[record["path"]] = next_action_id
        validated = getattr(record["obj"], "validated_data", None)
        is_itsm = False
        if isinstance(validated, dict):
            if isinstance(validated.get("name"), str) and validated["name"]:
                preview_action_ids[validated["name"]] = next_action_id
            if itsm_plugin_id and str(validated.get("plugin_id", "")) == str(itsm_plugin_id):
                is_itsm = True
                if isinstance(validated.get("name"), str) and validated["name"]:
                    preview_itsm_action_ids[validated["name"]] = next_action_id
        if is_itsm:
            preview_itsm_action_ids[record["path"]] = next_action_id
        next_action_id += 1

    return preview_notice_ids, preview_action_ids, preview_itsm_action_ids


def import_code_config(bk_biz_id: int, app: str, configs: dict[str, str], overwrite: bool = False, incremental=False):
    # 1. 解析全部配置文件并做基础对象形状校验（无写库、无外部调用）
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

        if path.startswith("grafana/"):
            dashboards[path[len("grafana/") :]] = config
            continue

        if path.startswith(("rule/", "duty/", "notice/", "action/", "assign_group/", "recording_rule/")):
            if not isinstance(config, dict):
                return {path: f"config({path}) must be an object"}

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
        elif path.startswith("action/snippets/"):
            action_snippets[path[len("action/snippets/") :]] = config
        elif path.startswith("action/"):
            action_configs[path[len("action/") :]] = config
        elif path.startswith("assign_group/snippets/"):
            assign_snippets[path[len("assign_group/snippets/") :]] = config
        elif path.startswith("assign_group/"):
            assign_configs[path[len("assign_group/") :]] = config
        elif path.startswith("recording_rule/"):
            recording_rule_configs[path[len("recording_rule/") :]] = config

    # 2. 纯本地校验 Grafana 形状（零外部调用）并预检 recording_rule
    if dashboards:
        _, _, grafana_shape_errors = _validate_grafana_dashboards_shape(dashboards)
        if grafana_shape_errors:
            return grafana_shape_errors

    recording_import = None
    if recording_rule_configs:
        try:
            space, records, errors = recording_rule.prepare_import(bk_biz_id, app, recording_rule_configs, overwrite)
        except ValidationError as error:
            return {"recording_rule": str(error)}
        if errors:
            return errors
        recording_import = (space, records)

    # 3. 在任何写库与外部 Grafana 调用之前完成 duty、action、notice、rule、assign_group 全量转换与引用校验
    duty_records = convert_duty_rules(
        bk_biz_id=bk_biz_id, app=app, snippets=duty_snippets, configs=duty_configs, overwrite=overwrite
    )
    action_records = convert_actions(
        bk_biz_id=bk_biz_id, app=app, snippets=action_snippets, configs=action_configs, overwrite=overwrite
    )
    errors: dict[str, str] = get_errors(chain(duty_records, action_records))
    if errors:
        return errors

    duty_rules = {}
    for duty_rule in DutyRule.objects.filter(bk_biz_id=bk_biz_id).only("name", "id", "path", "app"):
        if duty_rule.path and duty_rule.app == app:
            duty_rules[duty_rule.path] = duty_rule.id
        duty_rules[duty_rule.name] = duty_rule.id

    if duty_records:
        preview_duty_rules = dict(duty_rules)
        for idx, record in enumerate(duty_records, start=1):
            placeholder_id = -idx
            preview_duty_rules[record["path"]] = placeholder_id
            validated = getattr(record["obj"], "validated_data", None)
            if isinstance(validated, dict) and isinstance(validated.get("name"), str) and validated["name"]:
                preview_duty_rules[validated["name"]] = placeholder_id
        notice_preview_errors = _prevalidate_notices_with_pending_duties(
            bk_biz_id=bk_biz_id,
            app=app,
            configs=notice_configs,
            snippets=notice_snippets,
            preview_duty_rules=preview_duty_rules,
            overwrite=overwrite,
        )
        if notice_preview_errors:
            return notice_preview_errors
        notice_records = None
    else:
        notice_records = convert_notices(
            bk_biz_id=bk_biz_id,
            app=app,
            snippets=notice_snippets,
            configs=notice_configs,
            duty_rules=duty_rules,
            overwrite=overwrite,
        )
        errors = get_errors(notice_records)
        if errors:
            return errors

    # 读取现有通知组与动作映射（保留 .only(...) 字段约束）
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

    has_pending_upstream = bool(duty_records or notice_records or action_records)
    if not has_pending_upstream:
        rule_records = convert_rules(
            bk_biz_id=bk_biz_id,
            app=app,
            snippets=rule_snippets,
            configs=rule_configs,
            notice_group_ids=notice_group_ids,
            action_ids=action_ids,
            overwrite=overwrite,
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
        errors = get_errors(chain(rule_records, assign_group_records))
        if errors:
            return errors
    else:
        preview_notice_ids, preview_action_ids, preview_itsm_action_ids = _build_preview_upstream_mappings(
            notice_group_ids=notice_group_ids,
            action_ids=action_ids,
            itsm_action_ids=itsm_action_ids,
            itsm_plugin_id=itsm_plugin_id,
            notice_configs=notice_configs,
            notice_snippets=notice_snippets,
            notice_records=notice_records,
            action_records=action_records,
        )
        preview_rule_records = (
            convert_rules(
                bk_biz_id=bk_biz_id,
                app=app,
                snippets=rule_snippets,
                configs=copy.deepcopy(rule_configs),
                notice_group_ids=preview_notice_ids,
                action_ids=preview_action_ids,
                overwrite=overwrite,
            )
            if rule_configs
            else []
        )
        preview_assign_records = (
            convert_assign_groups(
                bk_biz_id=bk_biz_id,
                app=app,
                configs=copy.deepcopy(assign_configs),
                snippets=assign_snippets,
                notice_group_ids=preview_notice_ids,
                action_ids=preview_itsm_action_ids,
                overwrite=overwrite,
            )
            if assign_configs
            else []
        )
        errors = get_errors(chain(preview_rule_records, preview_assign_records))
        if errors:
            return errors
        rule_records = None
        assign_group_records = None

    # 4. 全部业务配置通过只读校验后再做 Grafana 预检与外部同步（位于 DB 事务外，避免长持行锁等待 HTTP）；
    #    Grafana 同步本身携带补偿日志，若本阶段或后续 DB 事务失败均补偿清理 Grafana 与 bk_dataview 变更。
    grafana_journal: dict | None = None
    if dashboards:
        grafana_plan, grafana_errors = prepare_grafana_dashboards(bk_biz_id, dashboards)
        if grafana_errors:
            return grafana_errors
        if grafana_plan is not None:
            grafana_journal, grafana_errors = _apply_grafana_dashboards(grafana_plan)
            if grafana_errors:
                return grafana_errors

    # 5. 在统一原子事务内完成全部 DB 写入与全量清理（不含外部 Grafana HTTP）；
    #    任一步失败均回滚整批 DB 变更并补偿 Grafana 变更；提交后如实回传 RecordingRule 异步投递错误。
    post_commit_errors: dict[str, str] = {}
    try:
        with _atomic_import_databases(include_recording=recording_import is not None):
            for record in duty_records:
                record["obj"].save()

            if notice_records is None:
                duty_rules = {}
                for duty_rule in DutyRule.objects.filter(bk_biz_id=bk_biz_id).only("name", "id", "path", "app"):
                    if duty_rule.path and duty_rule.app == app:
                        duty_rules[duty_rule.path] = duty_rule.id
                    duty_rules[duty_rule.name] = duty_rule.id
                notice_records = convert_notices(
                    bk_biz_id=bk_biz_id,
                    app=app,
                    snippets=notice_snippets,
                    configs=notice_configs,
                    duty_rules=duty_rules,
                    overwrite=overwrite,
                )
                errors = get_errors(notice_records)
                if errors:
                    raise _ImportRollbackError(errors)

            save_notice_and_action_records(chain(notice_records, action_records), app)

            if rule_records is None or assign_group_records is None:
                notice_group_ids = {}
                all_user_groups = UserGroup.objects.filter(bk_biz_id__in=[bk_biz_id, 0]).only(
                    "id", "path", "name", "app"
                )
                for user_group in all_user_groups:
                    if user_group.path and user_group.app == app:
                        notice_group_ids[user_group.path] = user_group.id
                    notice_group_ids[user_group.name] = user_group.id

                action_ids = {}
                itsm_action_ids = {}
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
                errors = get_errors(chain(rule_records, assign_group_records))
                if errors:
                    raise _ImportRollbackError(errors)

            # 按既有分派组主键升序确定性加锁，避免并发批量导入产生 AB-BA 死锁
            def _assign_lock_order(record: dict) -> tuple[int, int, str]:
                obj = record.get("obj")
                validated = getattr(obj, "validated_data", None) if isinstance(obj, BatchSaveAssignRulesSlz) else None
                group_id = validated.get("assign_group_id") if isinstance(validated, dict) else None
                if isinstance(group_id, int) and group_id > 0:
                    return (0, group_id, record["path"])
                return (1, 0, record["path"])

            saved_assign_group_ids = set()
            assign_save_errors: dict[str, str] = {}
            for record in sorted(assign_group_records, key=_assign_lock_order):
                if not isinstance(record["obj"], BatchSaveAssignRulesSlz):
                    continue
                try:
                    data = record["obj"].save(record["obj"].validated_data)
                except ValidationError as exc:
                    assign_save_errors[record["path"]] = str(exc)
                    continue
                AlertAssignGroup.objects.filter(bk_biz_id=bk_biz_id, id=data["assign_group_id"]).update(
                    app=app, snippet=record["snippet"], hash=record["hash"], path=record["path"]
                )
                saved_assign_group_ids.add(data["assign_group_id"])
            if assign_save_errors:
                raise _ImportRollbackError(assign_save_errors)

            # 有副作用的 Strategy.convert()（如 CMDB 拓扑结果表拆分）只在唯一写入事务内执行一次
            for record in rule_records:
                try:
                    record["obj"].convert()
                    record["obj"].save()
                    StrategyModel.objects.filter(bk_biz_id=bk_biz_id, id=record["obj"].id).update(
                        app=app, snippet=record["snippet"], hash=record["hash"], path=record["path"]
                    )
                except Exception as exc:  # pylint: disable=broad-except
                    logger.exception("save strategy failed, path: %s", record["path"])
                    raise _ImportRollbackError({record["path"]: str(exc)}) from exc

            if recording_import is not None:
                space, records = recording_import
                errors = recording_rule.import_recording_rules(
                    space, app, records, incremental=incremental, enqueue_errors=post_commit_errors
                )
                if errors:
                    raise _ImportRollbackError(errors)

            # 删除多余策略
            if not incremental:
                # path 可能被数据库截断，本次成功保存的资源还需通过 ID 排除，避免误清理。
                saved_strategy_ids = {record["obj"].id for record in rule_records}
                saved_notice_ids = {record["obj"].instance.pk for record in notice_records}
                saved_action_ids = {record["obj"].instance.pk for record in action_records}
                # 不是增量更新，需要删除多余无用的资源
                old_strategy_ids = list(
                    StrategyModel.objects.filter(bk_biz_id=bk_biz_id, app=app)
                    .exclude(path__in=list(rule_configs.keys()))
                    .exclude(id__in=saved_strategy_ids)
                    .values_list("id", flat=True)
                )
                Strategy.delete_by_strategy_ids(old_strategy_ids)

                # 删除旧的告警分派组和规则
                old_rule_group_ids = list(
                    AlertAssignGroup.objects.filter(bk_biz_id=bk_biz_id, app=app)
                    .exclude(path__in=list(assign_configs.keys()))
                    .exclude(id__in=saved_assign_group_ids)
                    .values_list("id", flat=True)
                )
                if old_rule_group_ids:
                    AlertAssignGroup.objects.filter(bk_biz_id=bk_biz_id, id__in=old_rule_group_ids).delete()
                    AlertAssignRule.objects.filter(bk_biz_id=bk_biz_id, assign_group_id__in=old_rule_group_ids).delete()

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
    except _ImportRollbackError as exc:
        _compensate_grafana_changes(grafana_journal)
        return exc.errors
    except Exception:
        _compensate_grafana_changes(grafana_journal)
        raise

    if post_commit_errors:
        return post_commit_errors
