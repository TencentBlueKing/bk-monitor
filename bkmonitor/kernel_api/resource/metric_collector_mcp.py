"""指标采集管理 MCP 资源：强制用户态鉴权、业务归属与读写分权。"""

from __future__ import annotations

from typing import Any

from django.db.models import Count, Q
from rest_framework import serializers

from bkmonitor.iam import ActionEnum, Permission
from bkmonitor.utils.request import get_request
from bkmonitor.utils.time_tools import utc2biz_str
from core.drf_resource import resource
from kernel_api.resource.mcp_response import MCPResource
from kernel_api.unified_mcp.permissions import _principal
from monitor_web.collecting.resources.backend import (
    BatchRetryConfigResource,
    CloneCollectConfigResource,
    CollectConfigDetailResource,
    DeleteCollectConfigResource,
    GetCollectLogDetailResource,
    RetryTargetNodesResource,
    SaveCollectConfigResource,
    ToggleCollectConfigStatusResource,
)
from monitor_web.collecting.resources.status import CollectTargetStatusResource
from monitor_web.models.collecting import CollectConfigMeta, DeploymentConfigVersion
from monitor_web.models.plugin import CollectorPluginMeta, PluginVersionHistory
from monitor_web.plugin.constant import PluginType

MAX_PAGE_SIZE = 100
EXCLUDED_COLLECT_TYPES = frozenset({PluginType.LOG, PluginType.SNMP_TRAP})
SUPPORTED_COLLECT_TYPES = tuple(
    choice[0] for choice in CollectConfigMeta.COLLECT_TYPE_CHOICES if choice[0] not in EXCLUDED_COLLECT_TYPES
)
SUPPORTED_TARGET_OBJECT_TYPES = tuple(choice[0] for choice in CollectConfigMeta.TARGET_OBJECT_TYPE_CHOICES)
SUPPORTED_TARGET_NODE_TYPES = tuple(choice[0] for choice in DeploymentConfigVersion.TARGET_NODE_TYPE_CHOICES)
COLLECTOR_ORDER_FIELDS = frozenset({"id", "name", "collect_type", "plugin_id", "create_time", "update_time"})


def _get_owned_collect_config(*, bk_tenant_id: str, bk_biz_id: int, config_id: int) -> CollectConfigMeta:
    config = (
        CollectConfigMeta.objects.select_related(
            "deployment_config",
            "deployment_config__plugin_version",
            "deployment_config__plugin_version__info",
        )
        .filter(bk_tenant_id=bk_tenant_id, bk_biz_id=bk_biz_id, id=config_id)
        .first()
    )
    if config is None:
        raise serializers.ValidationError({"id": f"采集配置 {config_id} 不存在或不属于业务 {bk_biz_id}"})
    if config.collect_type in EXCLUDED_COLLECT_TYPES:
        raise serializers.ValidationError(
            {"id": f"采集配置 {config_id} 类型为 {config.collect_type}，不在指标采集 MCP 支持范围内"}
        )
    return config


def _get_visible_plugin(*, bk_tenant_id: str, bk_biz_id: int, plugin_id: str) -> CollectorPluginMeta:
    plugin = (
        CollectorPluginMeta.objects.filter(
            bk_tenant_id=bk_tenant_id,
            bk_biz_id__in=[0, bk_biz_id],
            plugin_id=plugin_id,
        )
        .exclude(plugin_type__in=EXCLUDED_COLLECT_TYPES)
        .first()
    )
    if plugin is None:
        raise serializers.ValidationError({"plugin_id": f"采集插件 {plugin_id} 不存在或当前业务无权使用"})
    return plugin


def _normalize_order(order: str) -> str:
    normalized = (order or "-update_time").strip()
    field = normalized[1:] if normalized.startswith("-") else normalized
    if field not in COLLECTOR_ORDER_FIELDS:
        raise serializers.ValidationError({"order": f"不支持按 {field} 排序"})
    return normalized


class MetricCollectorMCPMixin:
    mcp_action_id: str = ActionEnum.USING_METRIC_COLLECTION_MCP.id
    requires_confirmation: bool = False

    def _current_user(self, bk_biz_id: int):
        return _principal(get_request(), bk_biz_id)

    def validate_request_data(self, request_data):
        bk_biz_id = serializers.IntegerField().run_validation(request_data.get("bk_biz_id"))
        if not bk_biz_id:
            raise serializers.ValidationError({"bk_biz_id": "A concrete business is required."})
        request = get_request()
        user = _principal(request, bk_biz_id)
        if getattr(request, "mcp_permission_source", "none") not in {"legacy", "native"}:
            permission = Permission(user.username, bk_tenant_id=user.tenant_id)
            permission.skip_check = False
            permission.is_allowed_by_biz(bk_biz_id, self.mcp_action_id, raise_exception=True)
        if self.requires_confirmation and request_data.get("confirm") is not True:
            raise serializers.ValidationError({"confirm": "用户确认后必须传 true"})
        return super().validate_request_data(request_data)


class MetricCollectorEditMCPMixin(MetricCollectorMCPMixin):
    mcp_action_id: str = ActionEnum.USING_METRIC_COLLECTION_EDIT_MCP.id
    requires_confirmation: bool = True


class ListMetricCollectorPluginsResource(MetricCollectorMCPMixin, MCPResource):
    class RequestSerializer(serializers.Serializer):
        bk_biz_id = serializers.IntegerField(required=True)
        search_key = serializers.CharField(required=False, allow_blank=True, default="")
        plugin_type = serializers.ChoiceField(required=False, choices=SUPPORTED_COLLECT_TYPES)
        labels = serializers.CharField(required=False, allow_blank=True, default="")
        status = serializers.ChoiceField(
            required=False,
            choices=(PluginVersionHistory.Stage.RELEASE, PluginVersionHistory.Stage.DEBUG),
            default=PluginVersionHistory.Stage.RELEASE,
        )
        page = serializers.IntegerField(required=False, default=1, min_value=1)
        page_size = serializers.IntegerField(required=False, default=20, min_value=1, max_value=MAX_PAGE_SIZE)

    def perform_request(self, validated_request_data: dict[str, Any]) -> dict[str, Any]:
        bk_biz_id = validated_request_data["bk_biz_id"]
        user = self._current_user(bk_biz_id)
        bk_tenant_id = user.tenant_id

        plugins = CollectorPluginMeta.objects.filter(
            bk_tenant_id=bk_tenant_id,
            bk_biz_id__in=[0, bk_biz_id],
        ).exclude(plugin_type__in=CollectorPluginMeta.VIRTUAL_PLUGIN_TYPE)

        if validated_request_data.get("plugin_type"):
            plugins = plugins.filter(plugin_type=validated_request_data["plugin_type"])
        labels = [label.strip() for label in validated_request_data["labels"].split(",") if label.strip()]
        if labels:
            plugins = plugins.filter(label__in=labels)

        plugin_ids = list(plugins.values_list("plugin_id", flat=True))
        if not plugin_ids:
            return {
                "count": 0,
                "page": validated_request_data["page"],
                "page_size": validated_request_data["page_size"],
                "results": [],
            }

        versions = (
            PluginVersionHistory.objects.filter(
                bk_tenant_id=bk_tenant_id,
                plugin_id__in=plugin_ids,
                stage=validated_request_data["status"],
            )
            .select_related("config", "info")
            .defer("info__metric_json", "info__description_md")
        )
        search_key = validated_request_data["search_key"].strip()
        if search_key:
            matched_meta_ids = list(
                plugins.filter(
                    Q(plugin_id__icontains=search_key)
                    | Q(create_user__icontains=search_key)
                    | Q(update_user__icontains=search_key)
                ).values_list("plugin_id", flat=True)
            )
            versions = versions.filter(
                Q(plugin_id__in=matched_meta_ids) | Q(info__plugin_display_name__icontains=search_key)
            )

        latest_versions: dict[str, PluginVersionHistory] = {}
        for version in versions.order_by("plugin_id", "config_version", "info_version", "id"):
            latest_versions[version.plugin_id] = version

        ordered_versions = sorted(latest_versions.values(), key=lambda item: item.update_time, reverse=True)
        total = len(ordered_versions)
        page = validated_request_data["page"]
        page_size = validated_request_data["page_size"]
        page_versions = ordered_versions[(page - 1) * page_size : page * page_size]

        page_plugin_ids = [version.plugin_id for version in page_versions]
        plugin_map = {
            plugin.plugin_id: plugin
            for plugin in CollectorPluginMeta.objects.filter(
                bk_tenant_id=bk_tenant_id,
                plugin_id__in=page_plugin_ids,
            )
        }
        related_counts = {
            item["plugin_id"]: item["count"]
            for item in CollectConfigMeta.objects.filter(
                bk_tenant_id=bk_tenant_id,
                bk_biz_id=bk_biz_id,
                plugin_id__in=page_plugin_ids,
            )
            .values("plugin_id")
            .annotate(count=Count("plugin_id"))
        }

        results = []
        for version in page_versions:
            plugin = plugin_map.get(version.plugin_id)
            if plugin is None:
                continue
            results.append(
                {
                    "plugin_id": plugin.plugin_id,
                    "plugin_display_name": version.info.plugin_display_name,
                    "plugin_type": plugin.plugin_type,
                    "bk_biz_id": plugin.bk_biz_id,
                    "label": plugin.label,
                    "tag": plugin.tag,
                    "status": "normal" if version.is_release else "draft",
                    "config_version": version.config_version,
                    "info_version": version.info_version,
                    "is_support_remote": version.config.is_support_remote,
                    "related_conf_count": related_counts.get(plugin.plugin_id, 0),
                    "update_user": version.update_user,
                    "update_time": utc2biz_str(version.update_time),
                }
            )
        return {"count": total, "page": page, "page_size": page_size, "results": results}


class GetMetricCollectorPluginResource(MetricCollectorMCPMixin, MCPResource):
    class RequestSerializer(serializers.Serializer):
        bk_biz_id = serializers.IntegerField(required=True)
        plugin_id = serializers.CharField(required=True, max_length=64)

    def perform_request(self, validated_request_data: dict[str, Any]) -> dict[str, Any]:
        bk_biz_id = validated_request_data["bk_biz_id"]
        user = self._current_user(bk_biz_id)
        plugin = _get_visible_plugin(
            bk_tenant_id=user.tenant_id,
            bk_biz_id=bk_biz_id,
            plugin_id=validated_request_data["plugin_id"],
        )
        plugin.refresh_metric_json()
        return plugin.get_plugin_detail()


class ListMetricCollectorsResource(MetricCollectorMCPMixin, MCPResource):
    class RequestSerializer(serializers.Serializer):
        bk_biz_id = serializers.IntegerField(required=True)
        search = serializers.CharField(required=False, allow_blank=True, default="")
        collect_type = serializers.ChoiceField(required=False, choices=SUPPORTED_COLLECT_TYPES)
        plugin_id = serializers.CharField(required=False, allow_blank=True, default="")
        status = serializers.CharField(required=False, allow_blank=True, default="")
        order = serializers.CharField(required=False, default="-update_time")
        refresh_status = serializers.BooleanField(required=False, default=False)
        page = serializers.IntegerField(required=False, default=1, min_value=1)
        page_size = serializers.IntegerField(required=False, default=20, min_value=1, max_value=MAX_PAGE_SIZE)

    def perform_request(self, validated_request_data: dict[str, Any]) -> dict[str, Any]:
        bk_biz_id = validated_request_data["bk_biz_id"]
        user = self._current_user(bk_biz_id)
        order = _normalize_order(validated_request_data["order"])

        if validated_request_data["refresh_status"]:
            search_dict: dict[str, Any] = {}
            if validated_request_data["search"].strip():
                search_dict["fuzzy"] = validated_request_data["search"].strip()
            if validated_request_data.get("collect_type"):
                search_dict["collect_type"] = validated_request_data["collect_type"]
            if validated_request_data["plugin_id"].strip():
                search_dict["plugin_id"] = validated_request_data["plugin_id"].strip()
            if validated_request_data["status"].strip():
                search_dict["status"] = validated_request_data["status"].strip()
            result = resource.collecting.collect_config_list(
                bk_biz_id=bk_biz_id,
                refresh_status=True,
                search=search_dict or None,
                order=order,
                page=validated_request_data["page"],
                limit=validated_request_data["page_size"],
            )
            config_list = [
                item for item in result.get("config_list", []) if item.get("collect_type") not in EXCLUDED_COLLECT_TYPES
            ]
            return {
                "count": result.get("total", len(config_list)),
                "page": validated_request_data["page"],
                "page_size": validated_request_data["page_size"],
                "results": config_list,
            }

        queryset = (
            CollectConfigMeta.objects.select_related(
                "deployment_config",
                "deployment_config__plugin_version",
                "deployment_config__plugin_version__info",
            )
            .filter(bk_tenant_id=user.tenant_id, bk_biz_id=bk_biz_id)
            .exclude(collect_type__in=EXCLUDED_COLLECT_TYPES)
        )
        search = validated_request_data["search"].strip()
        if search:
            query = Q(name__icontains=search) | Q(plugin_id__icontains=search)
            if search.isdigit():
                query |= Q(id=int(search))
            queryset = queryset.filter(query)
        if validated_request_data.get("collect_type"):
            queryset = queryset.filter(collect_type=validated_request_data["collect_type"])
        if validated_request_data["plugin_id"].strip():
            queryset = queryset.filter(plugin_id__icontains=validated_request_data["plugin_id"].strip())
        if validated_request_data["status"].strip():
            queryset = queryset.filter(operation_result=validated_request_data["status"].strip())

        ordered = queryset.order_by(order, "-id")
        total = ordered.count()
        page = validated_request_data["page"]
        page_size = validated_request_data["page_size"]
        page_configs = list(ordered[(page - 1) * page_size : page * page_size])

        results = []
        for config in page_configs:
            deployment = config.deployment_config
            cache_data = config.cache_data if isinstance(config.cache_data, dict) else {}
            target_nodes = deployment.target_nodes if isinstance(deployment.target_nodes, list) else []
            results.append(
                {
                    "id": config.id,
                    "bk_biz_id": config.bk_biz_id,
                    "name": config.name,
                    "collect_type": config.collect_type,
                    "plugin_id": config.plugin_id,
                    "plugin_display_name": getattr(deployment.plugin_version.info, "plugin_display_name", ""),
                    "label": config.label,
                    "target_object_type": config.target_object_type,
                    "target_node_type": deployment.target_node_type,
                    "target_nodes_count": len(target_nodes),
                    "subscription_id": deployment.subscription_id or None,
                    "config_version": deployment.plugin_version.config_version,
                    "info_version": deployment.plugin_version.info_version,
                    "last_operation": config.last_operation,
                    "operation_result": config.operation_result,
                    "total_instance_count": int(cache_data.get("total_instance_count") or len(target_nodes)),
                    "error_instance_count": int(cache_data.get("error_instance_count") or 0),
                    "update_user": getattr(config, "update_user", ""),
                    "update_time": utc2biz_str(config.update_time) if getattr(config, "update_time", None) else None,
                }
            )
        return {"count": total, "page": page, "page_size": page_size, "results": results}


class GetMetricCollectorResource(MetricCollectorMCPMixin, MCPResource):
    class RequestSerializer(serializers.Serializer):
        bk_biz_id = serializers.IntegerField(required=True)
        id = serializers.IntegerField(required=True, min_value=1)
        resolve_target = serializers.BooleanField(required=False, default=False)
        with_agent_status = serializers.BooleanField(required=False, default=False)

    def perform_request(self, validated_request_data: dict[str, Any]) -> dict[str, Any]:
        bk_biz_id = validated_request_data["bk_biz_id"]
        user = self._current_user(bk_biz_id)
        _get_owned_collect_config(
            bk_tenant_id=user.tenant_id,
            bk_biz_id=bk_biz_id,
            config_id=validated_request_data["id"],
        )
        return CollectConfigDetailResource().request(**validated_request_data)


class GetMetricCollectorStatusResource(MetricCollectorMCPMixin, MCPResource):
    class RequestSerializer(serializers.Serializer):
        bk_biz_id = serializers.IntegerField(required=True)
        id = serializers.IntegerField(required=True, min_value=1)
        diff = serializers.BooleanField(required=False, default=False)

    def perform_request(self, validated_request_data: dict[str, Any]) -> dict[str, Any]:
        bk_biz_id = validated_request_data["bk_biz_id"]
        user = self._current_user(bk_biz_id)
        _get_owned_collect_config(
            bk_tenant_id=user.tenant_id,
            bk_biz_id=bk_biz_id,
            config_id=validated_request_data["id"],
        )
        return CollectTargetStatusResource().request(**validated_request_data)


class GetMetricCollectorLogResource(MetricCollectorMCPMixin, MCPResource):
    class RequestSerializer(serializers.Serializer):
        bk_biz_id = serializers.IntegerField(required=True)
        id = serializers.IntegerField(required=True, min_value=1)
        instance_id = serializers.CharField(required=True)
        task_id = serializers.IntegerField(required=True, min_value=1)

    def perform_request(self, validated_request_data: dict[str, Any]) -> Any:
        bk_biz_id = validated_request_data["bk_biz_id"]
        user = self._current_user(bk_biz_id)
        _get_owned_collect_config(
            bk_tenant_id=user.tenant_id,
            bk_biz_id=bk_biz_id,
            config_id=validated_request_data["id"],
        )
        return GetCollectLogDetailResource().request(**validated_request_data)


class CreateMetricCollectorResource(MetricCollectorEditMCPMixin, MCPResource):
    class RequestSerializer(serializers.Serializer):
        bk_biz_id = serializers.IntegerField(required=True)
        name = serializers.CharField(required=True, max_length=128)
        collect_type = serializers.ChoiceField(required=True, choices=SUPPORTED_COLLECT_TYPES)
        plugin_id = serializers.CharField(required=True, max_length=64)
        target_object_type = serializers.ChoiceField(required=True, choices=SUPPORTED_TARGET_OBJECT_TYPES)
        target_node_type = serializers.ChoiceField(required=True, choices=SUPPORTED_TARGET_NODE_TYPES)
        target_nodes = serializers.ListField(required=True, child=serializers.DictField(), allow_empty=True)
        params = serializers.DictField(required=True)
        label = serializers.CharField(required=True, max_length=64)
        remote_collecting_host = serializers.DictField(required=False, allow_null=True, default=None)
        metric_relabel_configs = serializers.ListField(
            required=False,
            child=serializers.DictField(),
            default=list,
        )
        confirm = serializers.BooleanField(required=True)

    def perform_request(self, validated_request_data: dict[str, Any]) -> Any:
        bk_biz_id = validated_request_data["bk_biz_id"]
        user = self._current_user(bk_biz_id)
        plugin = _get_visible_plugin(
            bk_tenant_id=user.tenant_id,
            bk_biz_id=bk_biz_id,
            plugin_id=validated_request_data["plugin_id"],
        )
        if plugin.plugin_type != validated_request_data["collect_type"]:
            raise serializers.ValidationError(
                {"collect_type": f"插件 {plugin.plugin_id} 类型为 {plugin.plugin_type}，与 collect_type 不一致"}
            )
        payload = dict(validated_request_data)
        payload.pop("confirm", None)
        return SaveCollectConfigResource().request(**payload)


class UpdateMetricCollectorResource(MetricCollectorEditMCPMixin, MCPResource):
    class RequestSerializer(serializers.Serializer):
        bk_biz_id = serializers.IntegerField(required=True)
        id = serializers.IntegerField(required=True, min_value=1)
        name = serializers.CharField(required=True, max_length=128)
        collect_type = serializers.ChoiceField(required=True, choices=SUPPORTED_COLLECT_TYPES)
        plugin_id = serializers.CharField(required=True, max_length=64)
        target_object_type = serializers.ChoiceField(required=True, choices=SUPPORTED_TARGET_OBJECT_TYPES)
        target_node_type = serializers.ChoiceField(required=True, choices=SUPPORTED_TARGET_NODE_TYPES)
        target_nodes = serializers.ListField(required=True, child=serializers.DictField(), allow_empty=True)
        params = serializers.DictField(required=True)
        label = serializers.CharField(required=True, max_length=64)
        operation = serializers.ChoiceField(required=False, default="EDIT", choices=("EDIT", "ADD_DEL"))
        deployment_id = serializers.IntegerField(required=False, min_value=1)
        remote_collecting_host = serializers.DictField(required=False, allow_null=True, default=None)
        metric_relabel_configs = serializers.ListField(
            required=False,
            child=serializers.DictField(),
            default=list,
        )
        confirm = serializers.BooleanField(required=True)

    def perform_request(self, validated_request_data: dict[str, Any]) -> Any:
        bk_biz_id = validated_request_data["bk_biz_id"]
        user = self._current_user(bk_biz_id)
        existing = _get_owned_collect_config(
            bk_tenant_id=user.tenant_id,
            bk_biz_id=bk_biz_id,
            config_id=validated_request_data["id"],
        )
        if existing.collect_type != validated_request_data["collect_type"]:
            raise serializers.ValidationError({"collect_type": "更新已有采集配置时不允许变更 collect_type"})
        if existing.plugin_id != validated_request_data["plugin_id"]:
            raise serializers.ValidationError({"plugin_id": "更新已有采集配置时不允许变更 plugin_id"})
        payload = dict(validated_request_data)
        payload.pop("confirm", None)
        return SaveCollectConfigResource().request(**payload)


class ToggleMetricCollectorResource(MetricCollectorEditMCPMixin, MCPResource):
    class RequestSerializer(serializers.Serializer):
        bk_biz_id = serializers.IntegerField(required=True)
        id = serializers.IntegerField(required=True, min_value=1)
        action = serializers.ChoiceField(required=True, choices=("enable", "disable"))
        confirm = serializers.BooleanField(required=True)

    def perform_request(self, validated_request_data: dict[str, Any]) -> Any:
        bk_biz_id = validated_request_data["bk_biz_id"]
        user = self._current_user(bk_biz_id)
        _get_owned_collect_config(
            bk_tenant_id=user.tenant_id,
            bk_biz_id=bk_biz_id,
            config_id=validated_request_data["id"],
        )
        return ToggleCollectConfigStatusResource().request(
            bk_biz_id=bk_biz_id,
            id=validated_request_data["id"],
            action=validated_request_data["action"],
        )


class RetryMetricCollectorResource(MetricCollectorEditMCPMixin, MCPResource):
    class RequestSerializer(serializers.Serializer):
        bk_biz_id = serializers.IntegerField(required=True)
        id = serializers.IntegerField(required=True, min_value=1)
        instance_id = serializers.CharField(required=False, allow_blank=True, default="")
        confirm = serializers.BooleanField(required=True)

    def perform_request(self, validated_request_data: dict[str, Any]) -> Any:
        bk_biz_id = validated_request_data["bk_biz_id"]
        config_id = validated_request_data["id"]
        user = self._current_user(bk_biz_id)
        _get_owned_collect_config(bk_tenant_id=user.tenant_id, bk_biz_id=bk_biz_id, config_id=config_id)
        instance_id = validated_request_data["instance_id"].strip()
        if instance_id:
            return RetryTargetNodesResource().request(bk_biz_id=bk_biz_id, id=config_id, instance_id=instance_id)
        return BatchRetryConfigResource().request(bk_biz_id=bk_biz_id, id=config_id)


class CloneMetricCollectorResource(MetricCollectorEditMCPMixin, MCPResource):
    class RequestSerializer(serializers.Serializer):
        bk_biz_id = serializers.IntegerField(required=True)
        id = serializers.IntegerField(required=True, min_value=1)
        confirm = serializers.BooleanField(required=True)

    def perform_request(self, validated_request_data: dict[str, Any]) -> Any:
        bk_biz_id = validated_request_data["bk_biz_id"]
        config_id = validated_request_data["id"]
        user = self._current_user(bk_biz_id)
        _get_owned_collect_config(bk_tenant_id=user.tenant_id, bk_biz_id=bk_biz_id, config_id=config_id)
        return CloneCollectConfigResource().request(bk_biz_id=bk_biz_id, id=config_id)


class DeleteMetricCollectorResource(MetricCollectorEditMCPMixin, MCPResource):
    class RequestSerializer(serializers.Serializer):
        bk_biz_id = serializers.IntegerField(required=True)
        id = serializers.IntegerField(required=True, min_value=1)
        confirm = serializers.BooleanField(required=True)

    def perform_request(self, validated_request_data: dict[str, Any]) -> Any:
        bk_biz_id = validated_request_data["bk_biz_id"]
        config_id = validated_request_data["id"]
        user = self._current_user(bk_biz_id)
        _get_owned_collect_config(bk_tenant_id=user.tenant_id, bk_biz_id=bk_biz_id, config_id=config_id)
        return DeleteCollectConfigResource().request(bk_biz_id=bk_biz_id, id=config_id)
