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
import os
import shutil
import tarfile
import tempfile
from collections import defaultdict
from collections.abc import Iterable
from copy import deepcopy
from pathlib import Path
from typing import Any
from urllib.parse import urljoin

import arrow
import yaml
from bk_monitor_base.strategy import FilterCondition, list_strategy
from django.conf import settings
from django.core.files import File
from django.core.files.storage import default_storage
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy as _lazy

from api.grafana.exporter import DashboardExporter
from bk_dataview.models import Dashboard, DataSource
from bkmonitor.action.serializers import (
    ActionConfigDetailSlz,
    AssignRuleSlz,
    DutyRuleDetailSlz,
)
from bkmonitor.action.utils import get_assign_rule_related_resource_dict
from bkmonitor.as_code.bcs import BCS_APP
from bkmonitor.as_code.parse import import_code_config
from bkmonitor.as_code.recording_rule import export_recording_rules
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
    DutyArrange,
    DutyRule,
    DutyRuleRelation,
    StrategyActionConfigRelation,
    StrategyModel,
    UserGroup,
)
from bkmonitor.models.as_code import AsCodeImportTask
from bkmonitor.utils.archive import ArchiveLimitError, iter_archive_files
from bkmonitor.utils.request import get_request
from bkmonitor.utils.serializers import BkBizIdSerializer
from bkmonitor.views import serializers
from constants.action import NoticeChannel
from constants.strategy import DATALINK_SOURCE
from core.drf_resource import Resource, api
from core.drf_resource.tasks import step
from monitor_web.commons.report.resources import send_frontend_report_event

logger = logging.getLogger("monitor_web")


class _PlatformImportMixin:
    # 旧 Web 已投递的实例反序列化时不执行 __init__，不能推定其有平台权限。
    can_manage_bcs_rules = False
    async_version = 2

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # 异步导入仅序列化 Resource 实例，worker 中无法重新获取 Web 请求。
        request = get_request(peaceful=True)
        self.can_manage_bcs_rules = getattr(request, "can_manage_bcs_rules", False) is True

    def _check_platform_permission(self, app):
        if app == BCS_APP and not self.can_manage_bcs_rules:
            raise serializers.ValidationError(_("BCS 内置策略仅允许平台导入"))

    def apply_async(self, request_data, **kwargs):
        # 与同步入口使用相同的 app 字段校验。旧 worker 不接受新任务参数，避免按旧逻辑覆盖业务策略。
        field = self.RequestSerializer().fields["app"]
        app = field.run_validation(field.get_value(request_data))
        if app == BCS_APP:
            self._check_platform_permission(app)
            kwargs["kwargs"] = {**(kwargs.get("kwargs") or {}), "required_resource_version": 2}
        return super().apply_async(request_data, **kwargs)

    def validate_request_data(self, request_data):
        params = super().validate_request_data(request_data)
        self._check_platform_permission(params["app"])
        return params


class ImportConfigResource(_PlatformImportMixin, Resource):
    """
    导入Code配置
    """

    class RequestSerializer(BkBizIdSerializer):
        configs = serializers.DictField(required=True, label="文件内容")
        app = serializers.CharField(default="as_code")
        overwrite = serializers.BooleanField(default=False)
        incremental = serializers.BooleanField(default=False)

    def perform_request(self, params):
        errors = import_code_config(
            bk_biz_id=params["bk_biz_id"],
            app=params["app"],
            configs=params["configs"],
            overwrite=params["overwrite"],
            incremental=params["incremental"],
            dashboard_overwrite=params.get("dashboard_overwrite", True),
            dashboard_operator=params.get("dashboard_operator"),
        )

        try:
            username = get_request().user.username if get_request(peaceful=True) else "system"

            # 统计configs里配置的数量
            config_stats_info = defaultdict(int)
            for path in params["configs"].keys():
                config_type = ""
                if path.startswith("rule/") and not path[len("rule/") :].startswith("snippets/"):
                    config_type = "rule"
                elif path.startswith("recording_rule/"):
                    config_type = "recording_rule"
                elif path.startswith("action/") and not path[len("action/") :].startswith("snippets/"):
                    config_type = "action"
                elif path.startswith("notice/") and not path[len("notice/") :].startswith("snippets/"):
                    config_type = "notice"
                elif path.startswith("assign_group/") and not path[len("assign_group/") :].startswith("snippets/"):
                    config_type = "assign_group"
                elif path.startswith("grafana/") and not path[len("grafana") :].startswith("snippets/"):
                    config_type = "grafana"

                if config_type:
                    config_stats_info[config_type] += 1
            event_content = "导入" + ",".join([f"{count}条{key}" for key, count in config_stats_info.items()])

            send_frontend_report_event(self, params["bk_biz_id"], username, event_content)
        except Exception as e:
            logger.exception(f"send frontend report event failed: {e}")

        if errors:
            return {"result": False, "data": None, "errors": errors, "message": f"{len(errors)} configs import failed"}
        else:
            return {"result": True, "data": {}, "errors": {}, "message": ""}


class ExportConfigResource(Resource):
    """
    导出Code配置
    """

    # 旧 Web 投递的异步任务没有导出范围，沿用旧版全量导出行为。
    exclude_managed = False

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # worker 无法获取 Web 请求，投递前记录导出范围。
        self.exclude_managed = getattr(get_request(peaceful=True), "can_manage_bcs_rules", False) is not True

    class RequestSerializer(BkBizIdSerializer):
        app = serializers.CharField(default=None, allow_blank=True, allow_null=True)
        action_ids = serializers.ListField(child=serializers.IntegerField(), allow_null=True, default=None)
        rule_ids = serializers.ListField(child=serializers.IntegerField(), allow_null=True, default=None)
        recording_rule_ids = serializers.ListField(
            child=serializers.IntegerField(min_value=1), allow_null=True, default=None
        )
        notice_group_ids = serializers.ListField(child=serializers.IntegerField(), allow_null=True, default=None)
        assign_group_ids = serializers.ListField(child=serializers.IntegerField(), default=None, allow_null=True)
        dashboard_uids = serializers.ListField(child=serializers.CharField(), allow_null=True, default=None)

        dashboard_for_external = serializers.BooleanField(label="仪表盘导出", default=False)
        lock_filename = serializers.BooleanField(label="锁定文件名", default=False)
        with_id = serializers.BooleanField(label="带上ID", default=False)

    @staticmethod
    def _export_path(config: dict, lock_filename: bool) -> tuple[str, str]:
        folder, filename = os.path.split(config["path"] or "")
        if lock_filename or not config["path"]:
            filename = config["name"].replace("/", "-") + ".yaml"
        return folder, filename

    @staticmethod
    def _dump_config(parser, config: dict, with_id: bool) -> str:
        transformed = parser.unparse(config)
        if with_id:
            transformed["id"] = config["id"]
        return yaml.dump(transformed, allow_unicode=True)

    @classmethod
    def transform_configs(cls, parser, configs: list[dict[str, Any]], with_id: bool, lock_filename: bool):
        for config in configs:
            folder, filename = cls._export_path(config, lock_filename)
            yield folder, filename, cls._dump_config(parser, config, with_id)

    @staticmethod
    def _rule_json_key(folder: str, name: str) -> str:
        return f"{folder}|{name}" if folder else name

    @classmethod
    def _rule_export_paths(cls, configs: list[dict], lock_filename: bool, flatten_folders: bool):
        """按最终输出路径分组。内置策略优先保留原路径，其他策略只在导出时改名。"""
        # 无目录的策略名也可能包含 |，原名和备用名都要按实际写出的键判重。
        output_key = os.path.join if flatten_folders else cls._rule_json_key
        groups = defaultdict(list)
        for config in configs:
            folder, name = cls._export_path(config, lock_filename)
            if flatten_folders:
                folder = folder.replace("/", "-")
            groups[output_key(folder, name)].append((folder, name, config))

        # list_strategy 不返回托管标记，仅在发生冲突时批量查询。
        conflicts = [config["id"] for group in groups.values() if len(group) > 1 for _, _, config in group]
        managed = set()
        if conflicts:
            managed = set(
                StrategyModel.objects.filter(id__in=conflicts, bcs_rule_key__isnull=False).values_list("id", flat=True)
            )
        occupied = set(groups)
        for group in groups.values():
            if len(group) > 1:
                group.sort(key=lambda entry: (entry[2]["id"] not in managed, entry[2]["id"]))
            yield group[0]
            index = 2
            for folder, name, config in group[1:]:
                stem, ext = os.path.splitext(name)
                while output_key(folder, f"{stem}-{index}{ext}") in occupied:
                    index += 1
                filename = f"{stem}-{index}{ext}"
                occupied.add(output_key(folder, filename))
                yield folder, filename, config

    @classmethod
    def export_rules(
        cls,
        bk_biz_id: int,
        rule_ids: list[int] | None,
        app: str | None = None,
        with_id: bool = False,
        lock_filename: bool = False,
        flatten_folders: bool = False,
        exclude_managed: bool = False,
    ) -> Iterable[tuple[str, str, str]]:
        """
        导出策略配置
        """
        # 配置生成
        # 所有的策略需要非告警状态采集内置策略才可以导出
        filters: list[FilterCondition] = [{"key": "source", "operator": "neq", "values": [DATALINK_SOURCE]}]
        if rule_ids is not None:
            # 如果rule_ids为空，则返回空
            if not rule_ids:
                return
            filters.append({"key": "id", "operator": "eq", "values": rule_ids})
        if app is not None:
            filters.append({"key": "app", "operator": "eq", "values": [app]})
        strategy_configs = list_strategy(bk_biz_id=bk_biz_id, conditions=filters)["data"]
        # 同一分组中可能保留业务手改的旧策略。仅在普通全量导出时按托管标识排除内置策略。
        if rule_ids is None and exclude_managed and strategy_configs:
            managed_ids = set(
                StrategyModel.objects.filter(bk_biz_id=bk_biz_id, bcs_rule_key__isnull=False).values_list(
                    "id", flat=True
                )
            )
            strategy_configs = [config for config in strategy_configs if config["id"] not in managed_ids]
        if not strategy_configs:
            return

        # 查询关联拓扑信息
        topo_nodes = {}
        for topo_link in api.cmdb.get_topo_tree(bk_biz_id=bk_biz_id).convert_to_topo_link().values():
            topo_link = list(reversed(topo_link[:-1]))
            for index, topo_node in enumerate(topo_link):
                path = "/".join(node.bk_inst_name for node in topo_link[: index + 1])
                topo_nodes[path] = {"bk_obj_id": topo_node.bk_obj_id, "bk_inst_id": topo_node.bk_inst_id}

        service_templates = {
            service_template["name"]: {"bk_obj_id": "SERVICE_TEMPLATE", "bk_inst_id": service_template["id"]}
            for service_template in api.cmdb.get_dynamic_query(bk_biz_id=bk_biz_id, dynamic_type="SERVICE_TEMPLATE")[
                "children"
            ]
        }
        set_templates = {
            set_template["name"]: {"bk_obj_id": "SET_TEMPLATE", "bk_inst_id": set_template["id"]}
            for set_template in api.cmdb.get_dynamic_query(bk_biz_id=bk_biz_id, dynamic_type="SET_TEMPLATE")["children"]
        }
        dynamic_groups: dict[str, dict] = {
            dynamic_group["name"]: {"dynamic_group_id": dynamic_group["id"]}
            for dynamic_group in api.cmdb.search_dynamic_group(bk_biz_id=bk_biz_id, bk_obj_id="host")
        }

        # 查询关联通知及告警事件
        notice_group_ids = {}
        all_user_groups = UserGroup.objects.filter(bk_biz_id__in=[bk_biz_id, 0]).only("id", "path", "name")
        for user_group in all_user_groups:
            notice_group_ids[user_group.name] = user_group.pk

        action_ids = cls._build_action_ids_by_config_ids(
            bk_biz_id,
            cls._get_strategy_action_config_ids(strategy_configs),
        )

        # 转换为AsCode配置
        parser = StrategyConfigParser(
            bk_biz_id=bk_biz_id,
            notice_group_ids=notice_group_ids,
            action_ids=action_ids,
            topo_nodes=topo_nodes,
            service_templates=service_templates,
            set_templates=set_templates,
            dynamic_groups=dynamic_groups,
        )
        for folder, filename, config in cls._rule_export_paths(strategy_configs, lock_filename, flatten_folders):
            yield folder, filename, cls._dump_config(parser, config, with_id)

    @classmethod
    def export_notice_groups(
        cls,
        bk_biz_id: int,
        notice_group_ids: list[int] | None,
        app: str | None = None,
        with_id: bool = False,
        lock_filename: bool = False,
    ):
        """
        导出告警组配置
        """
        # 如果action_ids是None就查询全量数据，如果是空就不查询，否则按列表过滤
        user_groups = UserGroup.objects.filter(bk_biz_id=bk_biz_id)
        if notice_group_ids is not None:
            if not notice_group_ids:
                return
            user_groups = user_groups.filter(id__in=notice_group_ids)

        # 如果app不为None，则过滤app字段
        if app is not None:
            user_groups = user_groups.filter(app=app)

        # 配置生成
        user_group_configs = cls.build_notice_group_export_configs(
            user_groups.only(
                "id",
                "name",
                "bk_biz_id",
                "desc",
                "path",
                "channels",
                "mention_list",
                "mention_type",
                "action_notice",
                "alert_notice",
                "need_duty",
                "duty_rules",
            )
        )

        # 查询关联告警组相关的轮值规则
        duty_rules_ids = {}
        duty_rules = DutyRule.objects.filter(bk_biz_id__in=[bk_biz_id, 0]).only("id", "path", "name")
        for duty_rule in duty_rules:
            duty_rules_ids[duty_rule.name] = duty_rule.pk

        # 转换为AsCode配置
        parser = NoticeGroupConfigParser(bk_biz_id=bk_biz_id, duty_rules=duty_rules_ids)
        yield from cls.transform_configs(parser, user_group_configs, with_id, lock_filename)

    @classmethod
    def build_notice_group_export_configs(cls, user_groups: Iterable[UserGroup]) -> list[dict[str, Any]]:
        """
        构造 AsCode 告警组导出配置。

        UserGroupDetailSlz 面向详情页，会额外查询排班、策略数、分派规则数并翻译用户展示名。
        导出 YAML 只依赖告警组基础字段、通知配置和非轮值场景的用户列表，这里按导出所需字段批量读取。
        批量构造时仍需保留详情序列化器里与 YAML 输出相关的历史兼容逻辑，避免优化查询后改变导出内容。
        """
        user_groups = list(user_groups)
        user_group_ids = [user_group.id for user_group in user_groups]
        duty_arranges_mapping: dict[int, list[dict[str, Any]]] = defaultdict(list)
        if user_group_ids:
            duty_arranges = DutyArrange.objects.filter(user_group_id__in=user_group_ids).only(
                "id", "user_group_id", "users", "order"
            )
            for duty_arrange in duty_arranges.order_by("order"):
                # 非轮值导出只读取 duty_arranges[0].users；这里保留旧序列化器的成员去重行为。
                duty_arranges_mapping[duty_arrange.user_group_id].append(
                    {"users": cls._dedupe_notice_users(duty_arrange.users)}
                )

        user_group_configs = []
        for user_group in user_groups:
            channels = user_group.channels or NoticeChannel.DEFAULT_CHANNELS
            # 详情序列化器会把 mention_list 翻译成展示结构并按 type/id 去重；
            # AsCode 导出只需要 type/id，因此这里只复刻去重，不触发额外用户信息查询。
            mention_list = cls._dedupe_notice_users(user_group.mention_list)
            if user_group.mention_type == 0 and not mention_list and NoticeChannel.WX_BOT in channels:
                mention_list = [{"type": "group", "id": "all"}]

            user_group_configs.append(
                {
                    "id": user_group.id,
                    "name": user_group.name,
                    "bk_biz_id": user_group.bk_biz_id,
                    "desc": user_group.desc or "",
                    "path": user_group.path or "",
                    "channels": channels,
                    "mention_list": mention_list,
                    "action_notice": cls._build_notice_export_configs(user_group.action_notice),
                    "alert_notice": cls._build_notice_export_configs(user_group.alert_notice),
                    "need_duty": user_group.need_duty,
                    "duty_arranges": duty_arranges_mapping.get(user_group.id, []),
                    "duty_rules": user_group.duty_rules or [],
                }
            )
        return user_group_configs

    @staticmethod
    def _build_notice_export_configs(notices: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
        """
        构造通知配置导出数据，并复刻 BaseNotifyConfigSerializer.to_representation 的老数据兼容逻辑。

        历史 DB 数据可能只有 type/chatid，没有 notice_ways；旧详情序列化路径会在导出前补齐 notice_ways。
        这里直接读取模型 JSON 字段，所以需要显式转换，尤其要保留 WX_BOT receivers 来自 chatid 的行为。
        """
        # translate_notice_ways 会原地修改 notify_config；deepcopy 避免导出过程污染模型实例上的原始 JSON。
        notices = deepcopy(notices or [])
        for notice in notices:
            for notify_config in notice.get("notify_config") or []:
                # DRF 字段在旧路径中会提供默认值。批量导出绕过序列化器后，需要先补齐默认结构，
                # 否则极老数据缺少 type 时会在后续 unparse 中触发 KeyError。
                notify_config.setdefault("type", [])
                notify_config.setdefault("notice_ways", [])
                UserGroup.translate_notice_ways(notify_config)
        return notices

    @staticmethod
    def _dedupe_notice_users(users: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
        """
        按旧详情序列化器的 type--id 规则对成员去重，保留原有顺序。
        """
        deduped_users = []
        seen_user_ids = set()
        for user in users or []:
            user_type_id = f"{user['type']}--{user['id']}"
            if user_type_id in seen_user_ids:
                continue
            seen_user_ids.add(user_type_id)
            deduped_users.append(user)
        return deduped_users

    @staticmethod
    def _build_action_ids_by_config_ids(bk_biz_id: int, action_config_ids: Iterable[int]) -> dict[str, int]:
        """
        根据实际引用的处理套餐 ID 构造 AsCode 名称映射，避免导出策略时扫描业务下所有处理套餐。
        """
        action_config_ids = set(action_config_ids)
        if not action_config_ids:
            return {}

        return {
            name: action_id
            for name, action_id in ActionConfig.objects.filter(
                bk_biz_id__in=[bk_biz_id, 0],
                id__in=action_config_ids,
            ).values_list("name", "id")
        }

    @staticmethod
    def _get_strategy_action_config_ids(strategy_configs: Iterable[dict[str, Any]]) -> set[int]:
        """
        从策略导出数据中提取实际引用的处理套餐 ID。
        """
        action_config_ids = set()
        for config in strategy_configs:
            for action_config in config.get("actions") or []:
                if action_config.get("config_id"):
                    action_config_ids.add(action_config["config_id"])
        return action_config_ids

    @staticmethod
    def _get_assign_rule_action_config_ids(assign_group_configs: Iterable[dict[str, Any]]) -> set[int]:
        """
        从分派规则导出数据中提取实际引用的处理套餐 ID。
        """
        action_config_ids = set()
        for config in assign_group_configs:
            for rule in config.get("rules") or []:
                for action in rule.get("actions") or []:
                    if action.get("action_type") != "notice" and action.get("action_id"):
                        action_config_ids.add(action["action_id"])
        return action_config_ids

    @classmethod
    def export_duties(
        cls,
        bk_biz_id: int,
        duty_rules: list[int] | None,
        app: str | None = None,
        with_id: bool = False,
        lock_filename: bool = False,
    ):
        """
        导出告警组配置
        """
        # 如果action_ids是None就查询全量数据，如果是空就不查询，否则按列表过滤
        duty_rule_queryset = DutyRule.objects.filter(bk_biz_id=bk_biz_id)
        if duty_rules == []:
            # 如果duty rule为一个空列表，表示没有需要导出的
            return
        if duty_rules:
            duty_rule_queryset = duty_rule_queryset.filter(id__in=duty_rules)

        # 如果app不为None，则过滤app字段
        if app is not None:
            duty_rule_queryset = duty_rule_queryset.filter(app=app)

        # 配置生成
        duty_configs = []
        for duty_rule in duty_rule_queryset:
            duty_configs.append(DutyRuleDetailSlz(duty_rule).data)

        # 转换为AsCode配置
        parser = DutyRuleParser(bk_biz_id=bk_biz_id)
        yield from cls.transform_configs(parser, duty_configs, with_id, lock_filename)

    @classmethod
    def export_actions(
        cls,
        bk_biz_id: int,
        action_ids: list[int] | None,
        app: str | None = None,
        with_id: bool = False,
        lock_filename: bool = False,
    ):
        """
        导出自愈套餐配置
        """
        # 如果action_ids是None就查询全量数据，如果是空就不查询，否则按列表过滤
        actions = ActionConfig.objects.filter(bk_biz_id=bk_biz_id).exclude(plugin_id=ActionConfig.NOTICE_PLUGIN_ID)
        if action_ids is not None:
            if not action_ids:
                return
            actions = actions.filter(id__in=action_ids)

        # 如果app不为None，则过滤app字段
        if app is not None:
            actions = actions.filter(app=app)

        # 配置生成
        action_configs = []
        for action in actions:
            action_configs.append(ActionConfigDetailSlz(action).data)

        # 转换为AsCode配置
        parser = ActionConfigParser(bk_biz_id=bk_biz_id, action_plugins=list(ActionPlugin.objects.all()))
        yield from cls.transform_configs(parser, action_configs, with_id, lock_filename)

    @classmethod
    def export_dashboard(cls, bk_biz_id: int, dashboard_uids: list[str] | None, external: bool = False):
        """
        导出grafana仪表盘配置
        """
        from monitor_web.grafana.utils import get_org_id

        if dashboard_uids is not None and not dashboard_uids:
            return

        # 查询业务关联组织ID
        org_id = get_org_id(bk_biz_id)
        if not org_id:
            return

        # 查询数据源实例
        data_sources = None
        if external:
            data_sources = DataSource.objects.filter(org_id=org_id).values("name", "type", "uid")

        # 查询文件夹
        folder_id_to_title = {
            folder["id"]: folder["title"]
            for folder in Dashboard.objects.filter(org_id=org_id, is_folder=True).values("id", "title")
        }

        datasource_mapping = {}
        dashboards = Dashboard.objects.filter(org_id=org_id, is_folder=False)
        if dashboard_uids:
            dashboards = dashboards.filter(uid__in=dashboard_uids)

        for dashboard in dashboards:
            dashboard_config = json.loads(dashboard.data)

            # 是否按外部使用导出
            if external:
                DashboardExporter(data_sources).make_exportable(dashboard_config, datasource_mapping)

            # 将仪表盘目录设置为导出文件夹目录
            if dashboard.folder_id in folder_id_to_title:
                folder = folder_id_to_title[dashboard.folder_id].replace("/", "-")
            else:
                folder = ""

            name = dashboard.slug.replace("/", "-")
            yield folder, f"{name}.json", json.dumps(dashboard_config, ensure_ascii=False, indent=2)

        if datasource_mapping:
            yield "", "datasource_mapping.json", json.dumps(datasource_mapping, ensure_ascii=False, indent=2)

    @classmethod
    def export_assign_groups(
        cls,
        bk_biz_id: int,
        assign_group_ids: list[int] | None,
        app: str | None = None,
        with_id: bool = False,
        lock_filename: bool = False,
    ) -> Iterable[tuple[str, str, str]]:
        """
        导出策略配置
        """
        # 如果rule_ids是None就查询全量数据，如果是空就不查询，否则按列表过滤
        assign_groups = AlertAssignGroup.objects.filter(bk_biz_id=bk_biz_id).only(
            "id", "path", "name", "priority", "source"
        )
        if assign_group_ids is not None:
            if not assign_group_ids:
                return
            assign_groups = assign_groups.filter(id__in=assign_group_ids)

        # 如果app不为None，则过滤app字段
        if app is not None:
            assign_groups = assign_groups.filter(app=app)

        groups_dict = {}
        for group in assign_groups:
            if group.source == DATALINK_SOURCE:
                # 内置的，不允许导出
                continue
            groups_dict[group.id] = {
                "id": group.id,
                "priority": group.priority,
                "name": group.name,
                "path": group.path,
                "rules": [],
            }

        assign_rules = AlertAssignRule.objects.filter(bk_biz_id=bk_biz_id, assign_group_id__in=list(groups_dict.keys()))
        assign_rules_data = AssignRuleSlz(instance=assign_rules, many=True).data

        for assign_rule in assign_rules_data:
            groups_dict[assign_rule["assign_group_id"]]["rules"].append(json.loads(json.dumps(assign_rule)))

        # 查询关联通知及告警事件
        notice_group_ids = {}
        all_user_groups = UserGroup.objects.filter(bk_biz_id__in=[bk_biz_id, 0]).only("id", "path", "name")
        for user_group in all_user_groups:
            notice_group_ids[user_group.name] = user_group.pk

        action_ids = cls._build_action_ids_by_config_ids(
            bk_biz_id,
            cls._get_assign_rule_action_config_ids(groups_dict.values()),
        )

        # 转换为AsCode配置
        parser = AssignGroupRuleParser(bk_biz_id=bk_biz_id, notice_group_ids=notice_group_ids, action_ids=action_ids)
        yield from cls.transform_configs(parser, list(groups_dict.values()), with_id, lock_filename)

    def perform_request(self, params: dict):
        bk_biz_id = params["bk_biz_id"]
        configs = {
            "recording_rule": {
                (f"{folder}|{name}" if folder else name): content
                for folder, name, content in export_recording_rules(
                    bk_biz_id=bk_biz_id,
                    recording_rule_ids=params.get("recording_rule_ids"),
                    app=params["app"],
                    lock_filename=params["lock_filename"],
                )
            },
            "rule": {
                self._rule_json_key(folder, name): content
                for folder, name, content in self.export_rules(
                    bk_biz_id=bk_biz_id,
                    app=params["app"],
                    rule_ids=params["rule_ids"],
                    exclude_managed=self.exclude_managed,
                    with_id=params["with_id"],
                    lock_filename=params["lock_filename"],
                )
            },
            "notice": {
                (f"{x[0]}|{x[1]}" if x[0] else x[1]): x[2]
                for x in self.export_notice_groups(
                    bk_biz_id=bk_biz_id,
                    notice_group_ids=params["notice_group_ids"],
                    app=params["app"],
                    with_id=params["with_id"],
                    lock_filename=params["lock_filename"],
                )
            },
            "action": {
                (f"{x[0]}|{x[1]}" if x[0] else x[1]): x[2]
                for x in self.export_actions(
                    bk_biz_id=bk_biz_id,
                    action_ids=params["action_ids"],
                    app=params["app"],
                    with_id=params["with_id"],
                    lock_filename=params["lock_filename"],
                )
            },
            "grafana": {
                (f"{x[0]}|{x[1]}" if x[0] else x[1]): x[2]
                for x in self.export_dashboard(
                    bk_biz_id=bk_biz_id,
                    dashboard_uids=params["dashboard_uids"],
                    external=params["dashboard_for_external"],
                )
            },
            "assign_group": {
                (f"{x[0]}|{x[1]}" if x[0] else x[1]): x[2]
                for x in self.export_assign_groups(
                    bk_biz_id=bk_biz_id,
                    assign_group_ids=params["assign_group_ids"],
                    app=params["app"],
                    with_id=params["with_id"],
                    lock_filename=params["lock_filename"],
                )
            },
        }
        return configs


class ExportConfigFileResource(ExportConfigResource):
    """
    导出配置（压缩包）
    """

    class RequestSerializer(BkBizIdSerializer):
        app = serializers.CharField(default=None, allow_blank=True, allow_null=True)
        dashboard_for_external = serializers.BooleanField(label="仪表盘导出", default=False)
        rule_ids = serializers.ListField(child=serializers.IntegerField(), default=None, allow_null=True)
        recording_rule_ids = serializers.ListField(
            child=serializers.IntegerField(min_value=1), default=None, allow_null=True
        )
        with_related_config = serializers.BooleanField(label="是否导出关联", default=False)
        lock_filename = serializers.BooleanField(label="锁定文件名", default=False)
        with_id = serializers.BooleanField(label="带上ID", default=False)

    @classmethod
    def create_tarfile(
        cls, configs: dict[str, Iterable[tuple[str, str, str]]], config_stats_info: dict[str, int]
    ) -> str:
        """
        生成配置压缩包

        同时统计不同配置的数量
        """
        temp_path = tempfile.mkdtemp()
        configs_path = os.path.join(temp_path, "configs")
        for config_type, files in configs.items():
            config_path = os.path.join(configs_path, config_type)
            for folder, name, file in files:
                config_stats_info[config_type] += 1

                # 文件名不支持/，需要替换为-
                folder = folder.replace("/", "-")
                name = name.replace("/", "-")
                # 创建配置文件夹
                Path(os.path.join(config_path, folder)).mkdir(parents=True, exist_ok=True)
                # 如果是仪表盘需要保存为json格式
                with open(os.path.join(config_path, folder, name), "w+") as f:
                    f.write(file)

        if not os.path.isdir(configs_path):
            os.rmdir(temp_path)
            raise serializers.ValidationError(_("没有可导出的配置"))

        tarfile_path = os.path.join(temp_path, "configs.tar.gz")
        with tarfile.open(tarfile_path, "w:gz") as tar:
            tar.add(configs_path, arcname=os.path.basename(configs_path))

        shutil.rmtree(configs_path)
        return tarfile_path

    def perform_request(self, params: dict[str, Any]):
        bk_biz_id = params["bk_biz_id"]
        app: str | None = params["app"]

        # 默认导出全部配置，除非传入策略ID列表
        rule_ids = params.get("rule_ids")
        recording_rule_ids = params.get("recording_rule_ids")
        notice_group_ids = None
        action_ids = None
        dashboard_uids = None
        assign_group_ids = None
        duty_rules = None

        if rule_ids or recording_rule_ids:
            notice_group_ids = []
            action_ids = []
            dashboard_uids = []
            assign_group_ids = []
            duty_rules = []
            if rule_ids and recording_rule_ids is None:
                recording_rule_ids = []
            if recording_rule_ids and rule_ids is None:
                rule_ids = []

        # 查询关联配置
        if all([rule_ids, assign_group_ids, params.get("with_related_config")]):
            # 当既有rule_ids, 又有分派ID的时候, 才获取部分actions和user_groups
            notice_group_ids = []
            relations = StrategyActionConfigRelation.objects.filter(strategy_id__in=rule_ids)
            for relation in relations:
                if relation.relate_type == StrategyActionConfigRelation.RelateType.ACTION:
                    action_ids.append(relation.config_id)
                else:
                    notice_group_ids.extend(relation.validated_user_groups)
            assign_relations = get_assign_rule_related_resource_dict(assign_group_ids)
            notice_group_ids.extend(assign_relations["user_groups"])
            action_ids.extend(assign_relations["action_ids"])

            notice_group_ids = list(set(notice_group_ids))
            action_ids = list(set(action_ids))
            if notice_group_ids:
                duty_rules = list(
                    DutyRuleRelation.objects.filter(user_group_id__in=notice_group_ids).values_list(
                        "duty_rule_id", flat=True
                    )
                )

        configs = {
            "recording_rule": export_recording_rules(
                bk_biz_id=bk_biz_id,
                recording_rule_ids=recording_rule_ids,
                app=app,
                lock_filename=params["lock_filename"],
                flatten_folders=True,
            ),
            "rule": self.export_rules(
                bk_biz_id=bk_biz_id,
                rule_ids=rule_ids,
                exclude_managed=self.exclude_managed,
                app=app,
                with_id=params["with_id"],
                lock_filename=params["lock_filename"],
                flatten_folders=True,
            ),
            "notice": self.export_notice_groups(
                bk_biz_id=bk_biz_id,
                notice_group_ids=notice_group_ids,
                app=app,
                with_id=params["with_id"],
                lock_filename=params["lock_filename"],
            ),
            "action": self.export_actions(
                bk_biz_id=bk_biz_id,
                action_ids=action_ids,
                app=app,
                with_id=params["with_id"],
                lock_filename=params["lock_filename"],
            ),
            "grafana": self.export_dashboard(
                bk_biz_id=bk_biz_id,
                dashboard_uids=dashboard_uids,
                external=params["dashboard_for_external"],
            ),
            "assign_group": self.export_assign_groups(
                bk_biz_id=bk_biz_id,
                assign_group_ids=assign_group_ids,
                app=app,
                with_id=params["with_id"],
                lock_filename=params["lock_filename"],
            ),
            "duty": self.export_duties(
                bk_biz_id=bk_biz_id,
                duty_rules=duty_rules,
                app=app,
                with_id=params["with_id"],
                lock_filename=params["lock_filename"],
            ),
        }

        # 压缩包制作
        config_stats_info = defaultdict(int)
        tarfile_path = self.create_tarfile(
            configs, config_stats_info
        )  # 传入config_stats_info 在里面的生成器中统计不同config的数量
        path = f"as_code/export/{bk_biz_id}-{arrow.get().strftime('%Y%m%d%H%M%S')}.tar.gz"
        with open(tarfile_path, "rb") as f:
            default_storage.save(path, f)

        download_url = default_storage.url(path)
        if settings.BK_MONITOR_HOST.startswith("https://"):
            download_url = download_url.replace("http://", "https://")

        # 非http链接需要补全监控地址
        if not download_url.startswith("http"):
            download_url = urljoin(settings.BK_MONITOR_HOST, download_url)

        try:
            username = get_request().user.username if get_request(peaceful=True) else "system"
            event_content = "导出" + ",".join(
                [f"{count}条{config_type}" for config_type, count in config_stats_info.items()]
            )

            send_frontend_report_event(self, bk_biz_id, username, event_content)
        except Exception as e:
            logger.exception(f"send frontend report event failed: {e}")

        return {"download_url": download_url}


class ExportAllConfigFileResource(ExportConfigFileResource):
    class RequestSerializer(BkBizIdSerializer):
        app = serializers.CharField(default=None, allow_blank=True, allow_null=True)
        dashboard_for_external = serializers.BooleanField(label="仪表盘导出", default=False)
        lock_filename = serializers.BooleanField(label="锁定文件名", default=False)
        with_id = serializers.BooleanField(label="带上ID", default=False)


class ImportConfigFileResource(_PlatformImportMixin, Resource):
    """
    导入配置（压缩包）
    """

    class RequestSerializer(BkBizIdSerializer):
        app = serializers.CharField(default="as_code", label="配置分组")
        overwrite = serializers.BooleanField(default=False, label="是否覆盖其他分组配置")
        file = serializers.FileField(label="配置文件")
        incremental = serializers.BooleanField(default=False)

        def validate(self, attrs):
            # 校验文件格式
            if not attrs["file"].name.endswith((".tar.gz", ".tgz", ".zip")):
                raise serializers.ValidationError(_("文件格式错误，仅支持tar.gz、tgz、zip格式"))

            # 文件大小限制
            if attrs["file"].size > 1024 * 1024 * 20:
                raise serializers.ValidationError(_("文件大小超过20M"))
            return attrs

    @step(state="MAKE_TASK_RECORD", message=_lazy("创建导入记录..."))
    def create_task_record(self, bk_biz_id: int, app: str, overwrite: bool, file: File):
        return AsCodeImportTask.objects.create(
            bk_biz_id=bk_biz_id,
            file=file,
            params={"app": app, "overwrite": overwrite},
        )

    @staticmethod
    def parse_config_file_name(file_name: str) -> str | None:
        """
        解析配置文件名
        """
        # 判断路径前缀
        if file_name.startswith("./configs/"):
            file_name = file_name[len("./configs/") :]
        elif file_name.startswith("configs/"):
            file_name = file_name[len("configs/") :]
        else:
            return None

        # 判断文件后缀
        if file_name.endswith((".yaml", ".yml", ".json")):
            return file_name

    @step(state="DECOMPRESSION", message=_lazy("解压中..."))
    def decompression_and_read(self, file: File):
        """
        直接读取压缩包中的文件内容而不解压
        """
        if not file.name:
            raise serializers.ValidationError(_("文件名不能为空"))

        if not file.name.endswith((".zip", ".tar.gz", ".tgz")):
            raise serializers.ValidationError(_("文件格式错误，仅支持zip、tar.gz、tgz格式"))
        try:
            return {
                name: contents.decode("utf-8")
                for name, contents in iter_archive_files(
                    file.file, is_zip=file.name.endswith(".zip"), select_name=self.parse_config_file_name
                )
            }
        except ArchiveLimitError as error:
            raise serializers.ValidationError(str(error)) from error

    @step(state="IMPORT", message=_lazy("配置导入中..."))
    def import_config(self, bk_biz_id: int, app: str, overwrite: bool, configs: dict, incremental: bool = False):
        importer = ImportConfigResource()
        importer.can_manage_bcs_rules = self.can_manage_bcs_rules
        return importer.request(
            bk_biz_id=bk_biz_id,
            app=app,
            overwrite=overwrite,
            configs=configs,
            incremental=incremental,
        )

    def perform_request(self, params):
        task = self.create_task_record(
            bk_biz_id=params["bk_biz_id"],
            app=params["app"],
            overwrite=params["overwrite"],
            file=params["file"],
        )
        configs = self.decompression_and_read(task.file)
        result = self.import_config(
            bk_biz_id=params["bk_biz_id"],
            app=params["app"],
            overwrite=params["overwrite"],
            configs=configs,
            incremental=params["incremental"],
        )
        task.result = result
        task.save()

        return result
