"""拨测配置 MCP 资源：强制用户态鉴权、业务归属与读写分权。"""

from __future__ import annotations

import logging
import re
from typing import Any, cast
from urllib.parse import urlsplit, urlunsplit

from bk_dataview.redaction import REDACTED_VALUE, redact_config
from bk_monitor_base.uptime_check import (
    BEAT_STATUS,
    UptimeCheckNode,
    UptimeCheckTask,
    UptimeCheckTaskModel,
    UptimeCheckTaskProtocol,
    UptimeCheckTaskStatus,
    control_task,
    delete_task,
    get_task,
    list_collector_logs,
    list_groups,
    list_nodes,
    list_tasks,
    refresh_task_status,
    save_task,
)
from django.conf import settings
from django.utils.translation import gettext as _
from rest_framework import serializers
from rest_framework.exceptions import NotFound

from bkmonitor.iam import ActionEnum, Permission
from bkmonitor.utils.common_utils import host_key
from bkmonitor.utils.nodeman import host_queries
from bkmonitor.utils.request import get_request
from core.drf_resource import api, resource
from core.drf_resource.exceptions import CustomException
from kernel_api.resource.mcp_response import MCPResource
from kernel_api.unified_mcp.permissions import (
    _principal,
    authenticated_session_user,
    is_attested_inline_session_request,
)
from monitor_web.uptime_check.resources import (
    TestTaskResource,
    UptimeCheckTaskMetricsResource,
    UptimeCheckTaskQueryResource,
)
from monitor_web.uptime_check.serializers import UptimeCheckTaskSerializer

logger = logging.getLogger(__name__)

MAX_PAGE_SIZE = 100
TASK_PROTOCOLS = tuple(protocol.value for protocol in UptimeCheckTaskProtocol)
TASK_STATUSES = tuple(status.value for status in UptimeCheckTaskStatus)
REQUEST_CONTENT_FIELDS = {"auth_config", "authorize", "headers", "query_params", "body"}
DIAGNOSTIC_URL_PATTERN = re.compile(r"https?://[^\s\"'<>]+", re.IGNORECASE)
DIAGNOSTIC_REQUEST_PATTERN = re.compile(
    r"\b(?:config|auth_config|authorize|headers|query_params|body)[\"']?\s*[:=]", re.IGNORECASE
)


def _is_node_visible(node: UptimeCheckNode, bk_biz_id: int) -> bool:
    if not node.is_common:
        return node.bk_biz_id == bk_biz_id
    return not node.biz_scope or bk_biz_id in node.biz_scope


def _check_nodes_visible_and_public_permission(
    *,
    bk_tenant_id: str,
    bk_biz_id: int,
    node_ids: list[int],
    username: str,
) -> None:
    if not node_ids:
        return

    unique_ids = list(dict.fromkeys(node_ids))
    nodes = list_nodes(
        bk_tenant_id=bk_tenant_id,
        bk_biz_id=bk_biz_id,
        query={"node_ids": unique_ids, "include_common": True},
    )
    visible_nodes = {node.id: node for node in nodes if _is_node_visible(node, bk_biz_id)}
    missing_ids = [node_id for node_id in unique_ids if node_id not in visible_nodes]
    if missing_ids:
        raise serializers.ValidationError({"node_id_list": f"拨测节点不存在或当前业务无权使用: {missing_ids}"})

    if any(node.is_common for node in visible_nodes.values()) and settings.ENABLE_PUBLIC_SYNTHETIC_LOCATION_AUTH:
        permission = Permission(username, bk_tenant_id=bk_tenant_id)
        permission.skip_check = False
        permission.is_allowed(ActionEnum.USE_PUBLIC_SYNTHETIC_LOCATION, raise_exception=True)


def _check_groups_belong_to_biz(*, bk_tenant_id: str, bk_biz_id: int, group_ids: list[int]) -> None:
    if not group_ids:
        return

    unique_ids = list(dict.fromkeys(group_ids))
    groups = list_groups(bk_tenant_id=bk_tenant_id, bk_biz_id=bk_biz_id, query={"group_ids": unique_ids})
    found_ids = {group.id for group in groups if group.bk_biz_id == bk_biz_id}
    missing_ids = [group_id for group_id in unique_ids if group_id not in found_ids]
    if missing_ids:
        raise serializers.ValidationError({"group_id_list": f"拨测任务组不存在或不属于当前业务: {missing_ids}"})


def _check_task_name_conflict(
    *,
    bk_tenant_id: str,
    bk_biz_id: int,
    task_name: str,
    exclude_task_id: int | None = None,
) -> None:
    existing_tasks = list_tasks(bk_tenant_id=bk_tenant_id, bk_biz_id=bk_biz_id, query={"name": task_name})
    if any(task.name == task_name and task.id != exclude_task_id for task in existing_tasks):
        raise CustomException(_("已存在相同名称的拨测任务"))


def _get_owned_task(*, bk_tenant_id: str, bk_biz_id: int, task_id: int) -> UptimeCheckTask:
    detail = _("拨测任务 %(task_id)s 在当前业务下不存在") % {"task_id": task_id}
    try:
        task = get_task(bk_tenant_id=bk_tenant_id, bk_biz_id=bk_biz_id, task_id=task_id)
    except UptimeCheckTaskModel.DoesNotExist as exc:
        raise NotFound(detail) from exc
    if task.bk_biz_id != bk_biz_id:
        raise NotFound(detail)
    return task


def _paginate(items: list[Any], *, page: int, page_size: int) -> tuple[list[Any], int]:
    total = len(items)
    offset = (page - 1) * page_size
    return items[offset : offset + page_size], total


def _redact_probe_url(value: str) -> str:
    try:
        parts = urlsplit(value)
    except ValueError:
        return REDACTED_VALUE
    if parts.scheme not in {"http", "https"} or not parts.netloc:
        return REDACTED_VALUE
    return urlunsplit((parts.scheme, parts.netloc.rsplit("@", 1)[-1], parts.path, "", ""))


def _strip_diagnostic_request_content(value: Any) -> Any:
    """移除日志中整块附带的请求配置，并清理文本中的拨测 URL。"""
    if isinstance(value, dict):
        return {
            key: _strip_diagnostic_request_content(item)
            for key, item in value.items()
            if key.lower() not in REQUEST_CONTENT_FIELDS and key.lower() != "config"
        }
    if isinstance(value, list):
        return [_strip_diagnostic_request_content(item) for item in value]
    if isinstance(value, str):
        if DIAGNOSTIC_REQUEST_PATTERN.search(value):
            return REDACTED_VALUE
        return DIAGNOSTIC_URL_PATTERN.sub(lambda match: _redact_probe_url(match.group(0)), value)
    return value


def _redact_task_response(data: dict[str, Any]) -> dict[str, Any]:
    """只清理 MCP 响应中的探测请求内容，保留存储和运行使用的配置。"""
    result = data.copy()
    if (config := data.get("config")) is not None:
        # 请求头、参数和请求体允许自定义字段名，不能靠字段名判断是否携带凭据。
        safe_config = {key: value for key, value in config.items() if key.lower() not in REQUEST_CONTENT_FIELDS}
        if data["protocol"] == UptimeCheckTaskProtocol.HTTP.value:
            for key in ("urls", "url_list"):
                urls = safe_config.get(key)
                if isinstance(urls, str):
                    safe_config[key] = _redact_probe_url(urls)
                elif isinstance(urls, list):
                    safe_config[key] = [_redact_probe_url(url) for url in urls if isinstance(url, str)]
        result["config"] = redact_config(safe_config, "", [])
    if (target := data.get("target")) and target["type"] == "url":
        preview = [_redact_probe_url(url) for url in target["preview"] if isinstance(url, str)]
        result["target"] = {**target, "preview": redact_config(preview, "", [])}
    return result


def _serialize_task_detail(task: UptimeCheckTask, *, bk_tenant_id: str, bk_biz_id: int) -> dict[str, Any]:
    data: dict[str, Any] = task.model_dump(exclude={"bk_tenant_id"})
    data["status"] = task.status.value
    data["indepentent_dataid"] = data.pop("independent_dataid", False)

    node_ids = data.pop("node_ids", [])
    if node_ids:
        nodes = list_nodes(bk_tenant_id=bk_tenant_id, query={"node_ids": node_ids})
        data["nodes"] = [
            {
                "id": node.id,
                "bk_biz_id": node.bk_biz_id,
                "name": node.name,
                "ip": node.ip,
                "bk_host_id": node.bk_host_id,
                "plat_id": node.plat_id,
                "ip_type": node.ip_type.value,
                "location": node.location or {},
                "carrieroperator": node.carrieroperator,
                "is_common": node.is_common,
            }
            for node in nodes
        ]
    else:
        data["nodes"] = []
    data["node_ids"] = node_ids

    group_ids = data.pop("group_ids", [])
    if group_ids:
        groups = list_groups(bk_tenant_id=bk_tenant_id, bk_biz_id=bk_biz_id, query={"group_ids": group_ids})
        data["groups"] = [{"id": group.id, "bk_biz_id": group.bk_biz_id, "name": group.name} for group in groups]
    else:
        data["groups"] = []
    data["group_ids"] = group_ids

    config = dict(data.get("config") or {})
    if config.get("urls") and data["protocol"] == UptimeCheckTaskProtocol.HTTP.value:
        urls = config.pop("urls")
        config["url_list"] = [urls] if isinstance(urls, str) else urls
    if config.get("hosts"):
        config["url_list"] = []
        hosts = config.pop("hosts", [])
        if hosts and hosts[0].get("bk_inst_id"):
            config["node_list"] = hosts
            config["ip_list"] = []
        elif hosts and hosts[0].get("ip"):
            ips = [host["ip"] for host in hosts if host.get("ip")]
            host_instances = api.cmdb.get_host_without_biz(bk_tenant_id=bk_tenant_id, ips=ips)["hosts"]
            config["node_list"] = [{"bk_host_id": host.bk_host_id} for host in host_instances]
            host_instance_ips = {host.ip for host in host_instances}
            config["ip_list"] = [host["ip"] for host in hosts if host["ip"] not in host_instance_ips]
    data["config"] = config
    return _redact_task_response(data)


class UptimeCheckMCPMixin:
    mcp_action_id: str = ActionEnum.USING_UPTIME_CHECK_MCP.id
    requires_confirmation: bool = False

    def _current_user(self, bk_biz_id: int):
        request = get_request()
        if not self.requires_confirmation and is_attested_inline_session_request(request):
            return authenticated_session_user(request, bk_biz_id)
        return _principal(request, bk_biz_id)

    def validate_request_data(self, request_data):
        bk_biz_id = serializers.IntegerField().run_validation(request_data.get("bk_biz_id"))
        if not bk_biz_id:
            raise serializers.ValidationError({"bk_biz_id": "A concrete business is required."})
        request = get_request()
        user = self._current_user(bk_biz_id)
        if getattr(request, "mcp_permission_source", "none") not in {"legacy", "native"}:
            permission = Permission(user.username, bk_tenant_id=user.tenant_id)
            permission.skip_check = False
            permission.is_allowed_by_biz(bk_biz_id, self.mcp_action_id, raise_exception=True)
        if self.requires_confirmation and request_data.get("confirm") is not True:
            raise serializers.ValidationError({"confirm": "用户确认后必须传 true"})
        return super().validate_request_data(request_data)


class UptimeCheckEditMCPMixin(UptimeCheckMCPMixin):
    mcp_action_id: str = ActionEnum.USING_UPTIME_CHECK_EDIT_MCP.id
    requires_confirmation: bool = True


class ListUptimeCheckNodesResource(UptimeCheckMCPMixin, MCPResource):
    class RequestSerializer(serializers.Serializer):
        bk_biz_id = serializers.IntegerField(required=True)
        name = serializers.CharField(required=False, allow_blank=True)
        country = serializers.CharField(required=False, allow_blank=True)
        city = serializers.CharField(required=False, allow_blank=True)
        carrieroperator = serializers.CharField(required=False, allow_blank=True)
        is_common = serializers.BooleanField(required=False)
        include_runtime = serializers.BooleanField(required=False, default=False)
        page = serializers.IntegerField(required=False, default=1, min_value=1)
        page_size = serializers.IntegerField(required=False, default=20, min_value=1, max_value=MAX_PAGE_SIZE)

    @staticmethod
    def _load_runtime(
        *, bk_tenant_id: str, bk_biz_id: int, nodes: list[UptimeCheckNode]
    ) -> tuple[dict[Any, Any], dict[Any, dict[str, Any]], dict[Any, str]]:
        if not nodes:
            return {}, {}, {}
        try:
            node_to_host = resource.uptime_check.get_node_host_dict(bk_tenant_id=bk_tenant_id, nodes=nodes)
        except Exception as err:  # noqa: BLE001
            logger.warning("Failed to resolve uptime check node hosts: %s", err)
            return {}, {}, {}

        hosts_by_id = {host.bk_host_id: host for host in node_to_host.values() if getattr(host, "bk_host_id", None)}
        hosts = list(hosts_by_id.values())
        beat_versions: dict[Any, str] = {}
        if hosts:
            try:
                plugins = host_queries.beat_plugin_status(
                    bk_biz_ids=[host.bk_biz_id for host in hosts],
                    bk_host_ids=list(hosts_by_id),
                    bk_tenant_id=bk_tenant_id,
                )
                for plugin in plugins:
                    beat_plugins = [
                        item for item in plugin.get("plugin_status", []) if item.get("name") == "bkmonitorbeat"
                    ]
                    if not beat_plugins:
                        continue
                    version = beat_plugins[0].get("version", "")
                    if plugin.get("inner_ip"):
                        beat_versions[host_key(ip=plugin["inner_ip"], bk_cloud_id=plugin["bk_cloud_id"])] = version
                    if plugin.get("bk_host_id"):
                        beat_versions[plugin["bk_host_id"]] = version
            except Exception as err:  # noqa: BLE001
                logger.warning("Failed to query bkmonitorbeat version: %s", err)

        node_status: dict[Any, dict[str, Any]] = {}
        if hosts:
            try:
                node_status = resource.uptime_check.uptime_check_beat.return_with_dict(bk_biz_id=bk_biz_id, hosts=hosts)
            except Exception as err:  # noqa: BLE001
                logger.warning("Failed to query uptime check node status: %s", err)
        return node_to_host, node_status, beat_versions

    def perform_request(self, validated_request_data: dict[str, Any]) -> dict[str, Any]:
        bk_biz_id = validated_request_data["bk_biz_id"]
        user = self._current_user(bk_biz_id)
        bk_tenant_id = user.tenant_id

        nodes = [
            node
            for node in list_nodes(bk_tenant_id=bk_tenant_id, bk_biz_id=bk_biz_id, query={"include_common": True})
            if _is_node_visible(node, bk_biz_id)
        ]

        name_filter = (validated_request_data.get("name") or "").strip().lower()
        country_filter = (validated_request_data.get("country") or "").strip().lower()
        city_filter = (validated_request_data.get("city") or "").strip().lower()
        carrier_filter = (validated_request_data.get("carrieroperator") or "").strip().lower()
        is_common_filter = validated_request_data.get("is_common")

        filtered: list[UptimeCheckNode] = []
        for node in nodes:
            location = node.location or {}
            if name_filter and name_filter not in (node.name or "").lower():
                continue
            if country_filter and country_filter not in str(location.get("country") or "").lower():
                continue
            if city_filter and city_filter not in str(location.get("city") or "").lower():
                continue
            if carrier_filter and carrier_filter not in (node.carrieroperator or "").lower():
                continue
            if is_common_filter is not None and bool(node.is_common) != is_common_filter:
                continue
            filtered.append(node)

        page_nodes, total = _paginate(
            filtered,
            page=validated_request_data["page"],
            page_size=validated_request_data["page_size"],
        )
        node_ids = [cast(int, node.id) for node in page_nodes if node.id is not None]
        task_counts = {node_id: 0 for node_id in node_ids}
        if node_ids:
            related_tasks = list_tasks(
                bk_tenant_id=bk_tenant_id,
                bk_biz_id=bk_biz_id,
                query={"node_ids": node_ids},
                fields=["id", "node_ids"],
            )
            for task in related_tasks:
                for node_id in task.node_ids:
                    if node_id in task_counts:
                        task_counts[node_id] += 1

        include_runtime = validated_request_data["include_runtime"]
        node_to_host, node_status_map, beat_versions = (
            self._load_runtime(bk_tenant_id=bk_tenant_id, bk_biz_id=bk_biz_id, nodes=page_nodes)
            if include_runtime
            else ({}, {}, {})
        )

        items = []
        for node in page_nodes:
            lookup_key = node.bk_host_id or host_key(ip=node.ip, bk_cloud_id=node.plat_id)
            item: dict[str, Any] = {
                "id": node.id,
                "bk_biz_id": node.bk_biz_id,
                "name": node.name,
                "ip": node.ip,
                "bk_host_id": node.bk_host_id,
                "plat_id": node.plat_id,
                "ip_type": node.ip_type.value,
                "country": (node.location or {}).get("country"),
                "province": (node.location or {}).get("city"),
                "location": node.location or {},
                "carrieroperator": node.carrieroperator,
                "is_common": node.is_common,
                "task_num": task_counts.get(cast(int, node.id), 0),
            }
            if include_runtime:
                host_instance = node_to_host.get(lookup_key)
                if not host_instance:
                    status = {"gse_status": BEAT_STATUS["DOWN"], "status": BEAT_STATUS["INVALID"]}
                    version = ""
                else:
                    status = node_status_map.get(
                        lookup_key,
                        {"gse_status": BEAT_STATUS["DOWN"], "status": BEAT_STATUS["DOWN"]},
                    )
                    version = status.get("version") or beat_versions.get(lookup_key, "")
                item["gse_status"] = status.get("gse_status", BEAT_STATUS["DOWN"])
                item["status"] = (
                    BEAT_STATUS["RUNNING"] if settings.ENABLE_MULTI_TENANT_MODE else status.get("status", "0")
                )
                item["version"] = version
            items.append(item)

        return {
            "count": total,
            "page": validated_request_data["page"],
            "page_size": validated_request_data["page_size"],
            "results": items,
        }


class ListUptimeCheckTasksResource(UptimeCheckMCPMixin, MCPResource):
    class RequestSerializer(serializers.Serializer):
        bk_biz_id = serializers.IntegerField(required=True)
        page = serializers.IntegerField(required=False, default=1, min_value=1)
        page_size = serializers.IntegerField(required=False, default=20, min_value=1, max_value=MAX_PAGE_SIZE)
        group_id = serializers.IntegerField(required=False, min_value=1)
        node_id = serializers.IntegerField(required=False, min_value=1)
        name = serializers.CharField(required=False, allow_blank=True)
        protocol = serializers.ChoiceField(required=False, choices=TASK_PROTOCOLS)
        status = serializers.ChoiceField(required=False, choices=TASK_STATUSES)
        ordering = serializers.CharField(required=False, default="-id")
        with_target = serializers.BooleanField(required=False, default=True)
        with_config = serializers.BooleanField(required=False, default=False)

    def perform_request(self, validated_request_data: dict[str, Any]) -> dict[str, Any]:
        result = UptimeCheckTaskQueryResource().request(**validated_request_data)
        return {**result, "results": [_redact_task_response(item) for item in result["results"]]}


class GetUptimeCheckTaskResource(UptimeCheckMCPMixin, MCPResource):
    class RequestSerializer(serializers.Serializer):
        bk_biz_id = serializers.IntegerField(required=True)
        task_id = serializers.IntegerField(required=True, min_value=1)

    def perform_request(self, validated_request_data: dict[str, Any]) -> dict[str, Any]:
        bk_biz_id = validated_request_data["bk_biz_id"]
        user = self._current_user(bk_biz_id)
        task = _get_owned_task(
            bk_tenant_id=user.tenant_id,
            bk_biz_id=bk_biz_id,
            task_id=validated_request_data["task_id"],
        )
        return _serialize_task_detail(task, bk_tenant_id=user.tenant_id, bk_biz_id=bk_biz_id)


class GetUptimeCheckTaskMetricsResource(UptimeCheckMCPMixin, MCPResource):
    class RequestSerializer(serializers.Serializer):
        bk_biz_id = serializers.IntegerField(required=True)
        task_ids = serializers.ListField(
            required=True,
            child=serializers.IntegerField(min_value=1),
            allow_empty=False,
            max_length=MAX_PAGE_SIZE,
        )

    def perform_request(self, validated_request_data: dict[str, Any]) -> dict[str, Any]:
        return UptimeCheckTaskMetricsResource().request(**validated_request_data)


class GetUptimeCheckTaskStatusResource(UptimeCheckMCPMixin, MCPResource):
    class RequestSerializer(serializers.Serializer):
        bk_biz_id = serializers.IntegerField(required=True)
        task_id = serializers.IntegerField(required=True, min_value=1)

    def perform_request(self, validated_request_data: dict[str, Any]) -> dict[str, Any]:
        bk_biz_id = validated_request_data["bk_biz_id"]
        task_id = validated_request_data["task_id"]
        user = self._current_user(bk_biz_id)
        task = _get_owned_task(bk_tenant_id=user.tenant_id, bk_biz_id=bk_biz_id, task_id=task_id)
        task_status = task.status.value
        refreshed = refresh_task_status(bk_tenant_id=user.tenant_id, bk_biz_id=bk_biz_id, task_ids=[task_id])
        status = refreshed.get(task_id, task_status)
        if status == UptimeCheckTaskStatus.START_FAILED.value:
            error_log = _strip_diagnostic_request_content(list_collector_logs(task_id))
            return {"task_id": task_id, "status": status, "error_log": redact_config(error_log, "", [])}
        return {"task_id": task_id, "status": status}


class ListUptimeCheckGroupsResource(UptimeCheckMCPMixin, MCPResource):
    class RequestSerializer(serializers.Serializer):
        bk_biz_id = serializers.IntegerField(required=True)
        name = serializers.CharField(required=False, allow_blank=True)
        page = serializers.IntegerField(required=False, default=1, min_value=1)
        page_size = serializers.IntegerField(required=False, default=20, min_value=1, max_value=MAX_PAGE_SIZE)

    def perform_request(self, validated_request_data: dict[str, Any]) -> dict[str, Any]:
        bk_biz_id = validated_request_data["bk_biz_id"]
        user = self._current_user(bk_biz_id)
        groups = list_groups(bk_tenant_id=user.tenant_id, bk_biz_id=bk_biz_id)
        name_filter = (validated_request_data.get("name") or "").strip().lower()
        if name_filter:
            groups = [group for group in groups if name_filter in (group.name or "").lower()]
        page_groups, total = _paginate(
            groups,
            page=validated_request_data["page"],
            page_size=validated_request_data["page_size"],
        )
        return {
            "count": total,
            "page": validated_request_data["page"],
            "page_size": validated_request_data["page_size"],
            "results": [
                {
                    "id": group.id,
                    "bk_biz_id": group.bk_biz_id,
                    "name": group.name,
                    "task_ids": group.task_ids,
                }
                for group in page_groups
            ],
        }


class RunUptimeCheckTestResource(UptimeCheckEditMCPMixin, MCPResource):
    class RequestSerializer(serializers.Serializer):
        bk_biz_id = serializers.IntegerField(required=True)
        confirm = serializers.BooleanField(required=True)
        protocol = serializers.ChoiceField(required=True, choices=TASK_PROTOCOLS)
        config = serializers.DictField(required=True)
        node_id_list = serializers.ListField(
            required=True,
            child=serializers.IntegerField(min_value=1),
            allow_empty=False,
        )

    def perform_request(self, validated_request_data: dict[str, Any]) -> Any:
        bk_biz_id = validated_request_data["bk_biz_id"]
        user = self._current_user(bk_biz_id)
        _check_nodes_visible_and_public_permission(
            bk_tenant_id=user.tenant_id,
            bk_biz_id=bk_biz_id,
            node_ids=validated_request_data["node_id_list"],
            username=user.username,
        )
        if not settings.ENABLE_UPTIMECHECK_TEST:
            return {"enabled": False, "message": _("未开启拨测联通性测试")}
        try:
            return TestTaskResource().request(
                bk_biz_id=bk_biz_id,
                protocol=validated_request_data["protocol"],
                config=validated_request_data["config"],
                node_id_list=validated_request_data["node_id_list"],
            )
        except CustomException as exc:
            message = redact_config(_strip_diagnostic_request_content(str(exc)), "", [])
            if message == str(exc):
                raise
            raise CustomException(message, code=exc.code) from None


class AddUptimeCheckTaskResource(UptimeCheckEditMCPMixin, MCPResource):
    class RequestSerializer(serializers.Serializer):
        bk_biz_id = serializers.IntegerField(required=True)
        name = serializers.CharField(required=True, max_length=128)
        protocol = serializers.ChoiceField(required=True, choices=TASK_PROTOCOLS)
        config = serializers.DictField(required=True)
        node_id_list = serializers.ListField(
            required=True,
            child=serializers.IntegerField(min_value=1),
            allow_empty=False,
        )
        group_id_list = serializers.ListField(
            required=False,
            child=serializers.IntegerField(min_value=1),
            default=list,
        )
        location = serializers.DictField(required=False, default=dict)
        labels = serializers.DictField(required=False, default=dict)
        independent_dataid = serializers.BooleanField(required=False, default=False)
        confirm = serializers.BooleanField(required=True)

    def perform_request(self, validated_request_data: dict[str, Any]) -> dict[str, Any]:
        bk_biz_id = validated_request_data["bk_biz_id"]
        user = self._current_user(bk_biz_id)
        bk_tenant_id = user.tenant_id
        node_ids = validated_request_data["node_id_list"]
        group_ids = validated_request_data["group_id_list"]

        serializer = UptimeCheckTaskSerializer(
            data={
                "bk_biz_id": bk_biz_id,
                "name": validated_request_data["name"],
                "protocol": validated_request_data["protocol"],
                "config": validated_request_data["config"],
                "location": validated_request_data["location"],
                "labels": validated_request_data["labels"],
                "indepentent_dataid": validated_request_data["independent_dataid"],
            }
        )
        serializer.is_valid(raise_exception=True)
        task_data = cast(dict[str, Any], serializer.validated_data)

        _check_nodes_visible_and_public_permission(
            bk_tenant_id=bk_tenant_id,
            bk_biz_id=bk_biz_id,
            node_ids=node_ids,
            username=user.username,
        )
        _check_groups_belong_to_biz(bk_tenant_id=bk_tenant_id, bk_biz_id=bk_biz_id, group_ids=group_ids)
        _check_task_name_conflict(bk_tenant_id=bk_tenant_id, bk_biz_id=bk_biz_id, task_name=task_data["name"])

        independent_dataid = (
            True
            if settings.ENABLE_MULTI_TENANT_MODE or settings.ENABLE_UPTIMECHECK_BKDATA
            else bool(task_data.get("indepentent_dataid", False))
        )
        task_define = UptimeCheckTask(
            bk_tenant_id=bk_tenant_id,
            bk_biz_id=bk_biz_id,
            name=task_data["name"],
            protocol=UptimeCheckTaskProtocol(task_data["protocol"]),
            config=task_data["config"],
            labels=task_data.get("labels", {}),
            check_interval=task_data["config"].get("period", 5),
            location=task_data.get("location", {}),
            node_ids=node_ids,
            group_ids=group_ids,
            independent_dataid=independent_dataid,
        )
        task_id = save_task(task=task_define, operator=user.username)
        created = get_task(bk_tenant_id=bk_tenant_id, bk_biz_id=bk_biz_id, task_id=task_id)
        return _redact_task_response(created.model_dump(exclude={"bk_tenant_id"}))


class UpdateUptimeCheckTaskResource(UptimeCheckEditMCPMixin, MCPResource):
    class RequestSerializer(serializers.Serializer):
        bk_biz_id = serializers.IntegerField(required=True)
        task_id = serializers.IntegerField(required=True, min_value=1)
        name = serializers.CharField(required=False, max_length=128)
        protocol = serializers.ChoiceField(required=False, choices=TASK_PROTOCOLS)
        config = serializers.DictField(required=False)
        node_id_list = serializers.ListField(
            required=False,
            child=serializers.IntegerField(min_value=1),
            allow_empty=False,
        )
        group_id_list = serializers.ListField(
            required=False,
            child=serializers.IntegerField(min_value=1),
        )
        location = serializers.DictField(required=False)
        labels = serializers.DictField(required=False)
        confirm = serializers.BooleanField(required=True)

    def perform_request(self, validated_request_data: dict[str, Any]) -> dict[str, Any]:
        bk_biz_id = validated_request_data["bk_biz_id"]
        task_id = validated_request_data["task_id"]
        user = self._current_user(bk_biz_id)
        bk_tenant_id = user.tenant_id

        existing = _get_owned_task(bk_tenant_id=bk_tenant_id, bk_biz_id=bk_biz_id, task_id=task_id)
        existing_protocol = (
            existing.protocol.value if isinstance(existing.protocol, UptimeCheckTaskProtocol) else existing.protocol
        )
        serializer = UptimeCheckTaskSerializer(
            data={
                "bk_biz_id": bk_biz_id,
                "name": validated_request_data.get("name", existing.name),
                "protocol": validated_request_data.get("protocol", existing_protocol),
                "config": validated_request_data.get("config", existing.config),
                "location": validated_request_data.get("location", existing.location or {}),
                "labels": validated_request_data.get("labels", existing.labels or {}),
            }
        )
        serializer.is_valid(raise_exception=True)
        task_data = cast(dict[str, Any], serializer.validated_data)

        node_ids = validated_request_data.get("node_id_list", list(existing.node_ids))
        group_ids = validated_request_data.get("group_id_list", list(existing.group_ids))
        _check_nodes_visible_and_public_permission(
            bk_tenant_id=bk_tenant_id,
            bk_biz_id=bk_biz_id,
            node_ids=node_ids,
            username=user.username,
        )
        _check_groups_belong_to_biz(bk_tenant_id=bk_tenant_id, bk_biz_id=bk_biz_id, group_ids=group_ids)
        _check_task_name_conflict(
            bk_tenant_id=bk_tenant_id,
            bk_biz_id=bk_biz_id,
            task_name=task_data["name"],
            exclude_task_id=task_id,
        )

        task_define = UptimeCheckTask(
            bk_tenant_id=bk_tenant_id,
            id=task_id,
            bk_biz_id=bk_biz_id,
            name=task_data["name"],
            protocol=UptimeCheckTaskProtocol(task_data["protocol"]),
            config=task_data["config"],
            labels=task_data.get("labels", existing.labels or {}),
            check_interval=task_data["config"].get("period", existing.check_interval),
            location=task_data.get("location", existing.location or {}),
            node_ids=node_ids,
            group_ids=group_ids,
            status=UptimeCheckTaskStatus(existing.status),
            independent_dataid=existing.independent_dataid,
        )
        updated_id = save_task(task=task_define, operator=user.username)
        updated = get_task(bk_tenant_id=bk_tenant_id, bk_biz_id=bk_biz_id, task_id=updated_id)
        return _redact_task_response(updated.model_dump(exclude={"bk_tenant_id"}))


class ApplyUptimeCheckTaskResource(UptimeCheckEditMCPMixin, MCPResource):
    class RequestSerializer(serializers.Serializer):
        bk_biz_id = serializers.IntegerField(required=True)
        task_id = serializers.IntegerField(required=True, min_value=1)
        confirm = serializers.BooleanField(required=True)

    def perform_request(self, validated_request_data: dict[str, Any]) -> Any:
        bk_biz_id = validated_request_data["bk_biz_id"]
        task_id = validated_request_data["task_id"]
        user = self._current_user(bk_biz_id)
        _get_owned_task(bk_tenant_id=user.tenant_id, bk_biz_id=bk_biz_id, task_id=task_id)
        return control_task(
            bk_tenant_id=user.tenant_id,
            bk_biz_id=bk_biz_id,
            task_id=task_id,
            action="deploy",
            operator=user.username,
        )


class ToggleUptimeCheckTaskResource(UptimeCheckEditMCPMixin, MCPResource):
    class RequestSerializer(serializers.Serializer):
        bk_biz_id = serializers.IntegerField(required=True)
        task_id = serializers.IntegerField(required=True, min_value=1)
        status = serializers.ChoiceField(
            required=True,
            choices=(UptimeCheckTaskStatus.RUNNING.value, UptimeCheckTaskStatus.STOPED.value),
        )
        confirm = serializers.BooleanField(required=True)

    def perform_request(self, validated_request_data: dict[str, Any]) -> dict[str, Any]:
        bk_biz_id = validated_request_data["bk_biz_id"]
        task_id = validated_request_data["task_id"]
        user = self._current_user(bk_biz_id)
        _get_owned_task(bk_tenant_id=user.tenant_id, bk_biz_id=bk_biz_id, task_id=task_id)
        action = "start" if validated_request_data["status"] == UptimeCheckTaskStatus.RUNNING.value else "stop"
        control_task(
            bk_tenant_id=user.tenant_id,
            bk_biz_id=bk_biz_id,
            task_id=task_id,
            action=action,
            operator=user.username,
        )
        updated = get_task(bk_tenant_id=user.tenant_id, bk_biz_id=bk_biz_id, task_id=task_id)
        return {"id": task_id, "status": updated.status.value}


class CloneUptimeCheckTaskResource(UptimeCheckEditMCPMixin, MCPResource):
    class RequestSerializer(serializers.Serializer):
        bk_biz_id = serializers.IntegerField(required=True)
        task_id = serializers.IntegerField(required=True, min_value=1)
        name = serializers.CharField(required=False, max_length=128)
        confirm = serializers.BooleanField(required=True)

    def perform_request(self, validated_request_data: dict[str, Any]) -> dict[str, Any]:
        bk_biz_id = validated_request_data["bk_biz_id"]
        task_id = validated_request_data["task_id"]
        user = self._current_user(bk_biz_id)
        bk_tenant_id = user.tenant_id

        source_task = _get_owned_task(bk_tenant_id=bk_tenant_id, bk_biz_id=bk_biz_id, task_id=task_id)
        _check_nodes_visible_and_public_permission(
            bk_tenant_id=bk_tenant_id,
            bk_biz_id=bk_biz_id,
            node_ids=list(source_task.node_ids),
            username=user.username,
        )

        requested_name = validated_request_data.get("name")
        if requested_name:
            _check_task_name_conflict(bk_tenant_id=bk_tenant_id, bk_biz_id=bk_biz_id, task_name=requested_name)
            new_name = requested_name
        else:
            base_name = f"{source_task.name}_copy"
            new_name = base_name
            index = 1
            while list_tasks(bk_tenant_id=bk_tenant_id, bk_biz_id=bk_biz_id, query={"name": new_name}):
                new_name = f"{base_name}({index})"
                index += 1

        new_task = UptimeCheckTask(
            bk_tenant_id=bk_tenant_id,
            bk_biz_id=bk_biz_id,
            name=new_name,
            protocol=source_task.protocol,
            config=source_task.config,
            labels=source_task.labels or {},
            check_interval=source_task.check_interval,
            location=source_task.location or {},
            node_ids=list(source_task.node_ids),
            group_ids=list(source_task.group_ids),
            independent_dataid=source_task.independent_dataid,
        )
        new_task_id = save_task(task=new_task, operator=user.username)
        return {"id": new_task_id, "name": new_name}


class RemoveUptimeCheckTaskResource(UptimeCheckEditMCPMixin, MCPResource):
    class RequestSerializer(serializers.Serializer):
        bk_biz_id = serializers.IntegerField(required=True)
        task_id = serializers.IntegerField(required=True, min_value=1)
        confirm = serializers.BooleanField(required=True)

    def perform_request(self, validated_request_data: dict[str, Any]) -> dict[str, Any]:
        bk_biz_id = validated_request_data["bk_biz_id"]
        task_id = validated_request_data["task_id"]
        user = self._current_user(bk_biz_id)
        bk_tenant_id = user.tenant_id

        task = _get_owned_task(bk_tenant_id=bk_tenant_id, bk_biz_id=bk_biz_id, task_id=task_id)
        if task.status in (UptimeCheckTaskStatus.RUNNING, UptimeCheckTaskStatus.STARTING):
            try:
                control_task(
                    bk_tenant_id=bk_tenant_id,
                    bk_biz_id=bk_biz_id,
                    task_id=task_id,
                    action="stop",
                    operator=user.username,
                )
            except Exception as err:  # noqa: BLE001
                logger.error("拨测任务 %s 停止失败: %s", task_id, err)

        delete_task(
            bk_tenant_id=bk_tenant_id,
            bk_biz_id=bk_biz_id,
            task_id=task_id,
            operator=user.username,
        )
        return {"id": task_id, "result": _("删除成功")}
