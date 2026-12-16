"""指标采集管理 MCP 资源：强制用户态鉴权、业务归属与读写分权。"""

from __future__ import annotations

import json
from typing import Any

from django.conf import settings
from django.db.models import Count, Q
from rest_framework import serializers

from bkmonitor.iam import ActionEnum, Permission
from bkmonitor.utils.request import get_request
from bkmonitor.utils.time_tools import utc2biz_str
from constants.cmdb import TargetNodeType, TargetObjectType
from core.errors.collecting import CollectConfigDeployError, CollectConfigParamsError
from kernel_api.metric_collector_errors import ConfigMapDeploymentError, ConfigMapValidationError
from kernel_api.resource.mcp_response import MCPResource, check_json_size, get_max_response_bytes
from kernel_api.unified_mcp.permissions import _principal
from monitor_web.collecting.resources.backend import (
    BatchRetryConfigResource,
    CloneCollectConfigResource,
    CollectConfigDetailResource,
    CollectConfigListResource,
    DeleteCollectConfigResource,
    GetCollectLogDetailResource,
    RetryTargetNodesResource,
    SaveCollectConfigResource,
    ToggleCollectConfigStatusResource,
)
from monitor_web.collecting.resources.status import CollectTargetStatusResource
from monitor_web.collecting.resources.tencent_cloud import validate_configmap_params
from monitor_web.collecting.tencent_cloud import (
    is_qcloud_plugin,
    new_form_definition,
    qcloud_plugin_config_error,
    qcloud_plugin_display_name,
)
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


def _qcloud_plugin_candidates(*, bk_tenant_id: str, bk_biz_id: int, plugin_id: str):
    plugins = CollectorPluginMeta.objects.filter(bk_tenant_id=bk_tenant_id, plugin_id=plugin_id)
    if plugin_id == settings.TENCENT_CLOUD_METRIC_PLUGIN_ID:
        return plugins.filter(bk_biz_id__in=[0, bk_biz_id]).exclude(plugin_type__in=EXCLUDED_COLLECT_TYPES)
    # 业务后缀 ID 受租户内唯一约束，查询时需保留被其他业务占用的记录。
    return plugins


def _qcloud_related_conf_count(*, bk_tenant_id: str, bk_biz_id: int) -> int:
    plugin_id = settings.TENCENT_CLOUD_METRIC_PLUGIN_ID
    return CollectConfigMeta.objects.filter(
        bk_tenant_id=bk_tenant_id,
        bk_biz_id=bk_biz_id,
        collect_type=CollectConfigMeta.CollectType.K8S,
        plugin_id__in=[plugin_id, f"{plugin_id}_{bk_biz_id}"],
    ).count()


def _qcloud_plugin_entry(
    *,
    bk_tenant_id: str,
    bk_biz_id: int,
    plugin_type: str | None = None,
    labels: list[str] | tuple[str, ...] = (),
    status: str = PluginVersionHistory.Stage.RELEASE,
    search_key: str = "",
) -> dict[str, Any] | None:
    """腾讯云采集是虚拟插件，仅在环境配置后作为发现入口注入。"""
    config = settings.TENCENT_CLOUD_METRIC_PLUGIN_CONFIG
    if qcloud_plugin_config_error(config):
        return None
    plugin_id = settings.TENCENT_CLOUD_METRIC_PLUGIN_ID
    plugin_display_name = qcloud_plugin_display_name(config)
    plugin_update_user = "system"
    search_key_lower = search_key.lower()
    if (
        (plugin_type and plugin_type != PluginType.K8S)
        or (labels and config.get("label", "os") not in labels)
        or status != PluginVersionHistory.Stage.RELEASE
        or (
            search_key_lower
            and search_key_lower not in plugin_id.lower()
            and search_key_lower not in plugin_display_name.lower()
            and search_key_lower not in plugin_update_user
        )
    ):
        return None
    if (
        _qcloud_plugin_candidates(bk_tenant_id=bk_tenant_id, bk_biz_id=bk_biz_id, plugin_id=plugin_id)
        .exclude(plugin_type=PluginType.K8S)
        .exists()
    ):
        return None
    return {
        "plugin_id": plugin_id,
        "plugin_display_name": plugin_display_name,
        "plugin_type": PluginType.K8S,
        "bk_biz_id": 0,
        "label": config.get("label", "os"),
        "tag": config.get("tag", ""),
        "status": "normal",
        "config_version": 1,
        "info_version": 1,
        "is_support_remote": False,
        "related_conf_count": _qcloud_related_conf_count(bk_tenant_id=bk_tenant_id, bk_biz_id=bk_biz_id),
        "update_user": plugin_update_user,
        "update_time": None,
    }


def _qcloud_virtual_detail(plugin_id: str, *, bk_biz_id: int = 0) -> dict[str, Any]:
    """腾讯云插件在首次创建前没有 DB 行，按插件配置构造只读详情。"""
    config = settings.TENCENT_CLOUD_METRIC_PLUGIN_CONFIG
    return {
        "plugin_id": plugin_id,
        "plugin_display_name": qcloud_plugin_display_name(config),
        "plugin_type": PluginType.K8S,
        "tag": config.get("tag", ""),
        "label": config.get("label", "os"),
        "bk_biz_id": 0 if plugin_id == settings.TENCENT_CLOUD_METRIC_PLUGIN_ID else bk_biz_id,
        "status": "normal",
        "stage": PluginVersionHistory.Stage.RELEASE,
        "config_version": 1,
        "info_version": 1,
        "metric_json": [],
        "enable_field_blacklist": True,
        "is_support_remote": False,
        "is_official": True,
        "is_safety": True,
        "is_split_measurement": True,
        "os_type_list": [],
        "edit_allowed": False,
        "delete_allowed": False,
        "export_allowed": False,
        "related_conf_count": 0,
        "create_user": "system",
        "create_time": None,
        "update_user": "system",
        "update_time": None,
    }


def _qcloud_mcp_description(base_description: str, plugin_id: str, label: str = "os") -> str:
    """仅在 MCP 插件详情中补充精简的创建、凭据与验收指引，不污染 Web 页面说明。"""
    plugin_id_json = json.dumps(plugin_id, ensure_ascii=False)
    label_json = json.dumps(label or "os", ensure_ascii=False)
    mcp_guide = f"""### MCP 创建与验证指引

- 平台集群目标固定传 `target_object_type="CLUSTER"`、`target_node_type="CLUSTER"`、`target_nodes=[]`。
- 可先使用 `bk-tencentcloud-configmap` Skill 按地域、产品、实例和指标生成 `ConfigMap` YAML，再调用 `create_metric_collector`：

```json
{{
  "bk_biz_id": "<业务ID>",
  "name": "qcloud-cvm",
  "collect_type": "K8S",
  "plugin_id": {plugin_id_json},
  "target_object_type": "CLUSTER",
  "target_node_type": "CLUSTER",
  "target_nodes": [],
  "label": {label_json},
  "params": {{
    "collector": {{"period": 60, "timeout": 60}},
    "plugin": {{
      "config_mode": "configmap",
      "access_key": "<SecretId>",
      "secret_key": "<SecretKey>",
      "configmaps": [{{"uid": "<UUID>", "filename": "qcloud.yaml", "content": "<ConfigMap YAML>"}}]
    }}
  }},
  "confirm": true
}}
```

- 凭据传递：支持本地脚本/CLI 时优先从环境变量 `TENCENTCLOUD_SECRET_ID` / `TENCENTCLOUD_SECRET_KEY` 或本地 CSV 读取后填入 `params.plugin`；普通 MCP 客户端不支持自动注入时，经用户确认后再传实际密钥字符串（勿写入 YAML，也勿回显密钥）。`get_metric_collector` 返回的 `true` 仅表示已配置凭据，只能用于更新复用，新建时不可原样回填。
- 创建后验收：1) 用响应中的 `id`（非 `deployment_id`）调用 `get_metric_collector_status` 确认部署状态；2) 用 `find_metrics` 获取对应云产品指标的 PromQL；3) 用 `execute_range_query` 限定 `bk_collect_config_id="<新配置id>"` 查询，确认连续两个采集周期有数据。
- 删除配置前需先 `toggle_metric_collector(action="disable")`，并用 `list_metric_collectors(refresh_status=true)` 确认 `last_operation=STOP` 且 `operation_result=SUCCESS` 后再调用 `delete_metric_collector`（直接删除运行中配置会返回 `3311007`）。"""
    return f"{base_description}\n\n{mcp_guide}" if base_description else mcp_guide


def _validate_qcloud_configmap_params(params: dict[str, Any]) -> None:
    """复用 ConfigMap 参数序列化器，把字段级错误带回 MCP 调用方。"""
    try:
        validate_configmap_params(params)
    except serializers.ValidationError as exc:
        raise serializers.ValidationError({"params": exc.detail}) from None


def _validate_qcloud_target_fields(data: dict[str, Any]) -> None:
    errors = {}
    if data["target_object_type"] != TargetObjectType.CLUSTER:
        errors["target_object_type"] = "腾讯云 ConfigMap 采集对象类型必须为 CLUSTER"
    if data["target_node_type"] != TargetNodeType.CLUSTER:
        errors["target_node_type"] = "腾讯云 ConfigMap 采集目标类型必须为 CLUSTER"
    if data["target_nodes"]:
        errors["target_nodes"] = "腾讯云 ConfigMap 采集使用平台集群，target_nodes 必须为空数组"
    if errors:
        raise serializers.ValidationError(errors)


def _save_collect_config(save_resource: Any, payload: dict[str, Any], *, qcloud_configmap: bool) -> Any:
    if not qcloud_configmap:
        return save_resource.request(**payload)
    try:
        return save_resource.request(**payload)
    except CollectConfigParamsError as exc:
        error = ConfigMapValidationError.from_error(exc)
        if error is None:
            raise
        raise error from None
    except CollectConfigDeployError as exc:
        error = ConfigMapDeploymentError.from_error(exc)
        if error is None:
            raise
        raise error from None


def _validate_qcloud_configmaps_size(configmaps: Any) -> None:
    """入口粗筛：文件列表本身超过 MCP 响应上限时直接拒绝。"""
    max_bytes = get_max_response_bytes()
    try:
        check_json_size(configmaps or [], max_bytes)
    except serializers.ValidationError:
        raise serializers.ValidationError(
            {
                "params": {
                    "plugin": {
                        "configmaps": f"文件列表超过 MCP 回读上限（{max_bytes} 字节），请减小文件体积或拆分采集配置"
                    }
                }
            },
            code="result_too_large",
        ) from None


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
        page = validated_request_data["page"]
        page_size = validated_request_data["page_size"]
        search_key = validated_request_data["search_key"].strip()
        labels = [label.strip() for label in validated_request_data["labels"].split(",") if label.strip()]

        virtual = _qcloud_plugin_entry(
            bk_tenant_id=bk_tenant_id,
            bk_biz_id=bk_biz_id,
            plugin_type=validated_request_data.get("plugin_type"),
            labels=labels,
            status=validated_request_data["status"],
            search_key=search_key,
        )

        plugins = CollectorPluginMeta.objects.filter(
            bk_tenant_id=bk_tenant_id,
            bk_biz_id__in=[0, bk_biz_id],
        ).exclude(plugin_type__in=CollectorPluginMeta.VIRTUAL_PLUGIN_TYPE)

        if validated_request_data.get("plugin_type"):
            plugins = plugins.filter(plugin_type=validated_request_data["plugin_type"])
        if labels:
            plugins = plugins.filter(label__in=labels)

        plugin_ids = list(plugins.values_list("plugin_id", flat=True))
        if not plugin_ids and virtual is None:
            return {
                "count": 0,
                "page": page,
                "page_size": page_size,
                "results": [],
            }

        ordered_versions: list[PluginVersionHistory] = []
        if plugin_ids:
            versions = (
                PluginVersionHistory.objects.filter(
                    bk_tenant_id=bk_tenant_id,
                    plugin_id__in=plugin_ids,
                    stage=validated_request_data["status"],
                )
                .select_related("config", "info")
                .defer("info__metric_json", "info__description_md")
            )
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
        head = [virtual] if virtual else []
        offset = (page - 1) * page_size
        page_head = head[offset:]
        start = max(offset - len(head), 0)
        page_versions = ordered_versions[start : start + page_size - len(page_head)]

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

        results = [*page_head]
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
        return {"count": len(head) + total, "page": page, "page_size": page_size, "results": results}


class GetMetricCollectorPluginResource(MetricCollectorMCPMixin, MCPResource):
    class RequestSerializer(serializers.Serializer):
        bk_biz_id = serializers.IntegerField(required=True)
        plugin_id = serializers.CharField(required=True, max_length=64)

    def perform_request(self, validated_request_data: dict[str, Any]) -> dict[str, Any]:
        bk_biz_id = validated_request_data["bk_biz_id"]
        user = self._current_user(bk_biz_id)
        plugin_id = validated_request_data["plugin_id"]

        if is_qcloud_plugin(plugin_id, bk_biz_id):
            existing = _qcloud_plugin_candidates(
                bk_tenant_id=user.tenant_id,
                bk_biz_id=bk_biz_id,
                plugin_id=plugin_id,
            ).first()
            if existing is not None and existing.bk_biz_id not in (0, bk_biz_id):
                raise serializers.ValidationError({"plugin_id": f"采集插件 {plugin_id} 不存在或当前业务无权使用"})
            if existing is None or existing.plugin_type == PluginType.K8S:
                config = settings.TENCENT_CLOUD_METRIC_PLUGIN_CONFIG
                if existing is None:
                    config_error = qcloud_plugin_config_error(config)
                    if config_error:
                        raise serializers.ValidationError({"plugin_id": config_error})
                    detail = _qcloud_virtual_detail(plugin_id, bk_biz_id=bk_biz_id)
                    if plugin_id == settings.TENCENT_CLOUD_METRIC_PLUGIN_ID:
                        detail["related_conf_count"] = _qcloud_related_conf_count(
                            bk_tenant_id=user.tenant_id,
                            bk_biz_id=bk_biz_id,
                        )
                else:
                    if not isinstance(config, dict) or not config:
                        raise serializers.ValidationError({"plugin_id": "当前环境未启用腾讯云指标采集插件"})
                    detail = existing.get_plugin_detail()
                detail.pop("logo", None)
                detail.pop("signature", None)
                new_form_definition(detail)
                detail["description_md"] = _qcloud_mcp_description(
                    detail.get("description_md", ""),
                    plugin_id,
                    detail.get("label") or "os",
                )
                return detail

        plugin = _get_visible_plugin(
            bk_tenant_id=user.tenant_id,
            bk_biz_id=bk_biz_id,
            plugin_id=plugin_id,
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
        if validated_request_data["refresh_status"] and page_configs:
            CollectConfigListResource().get_realtime_data(page_configs, user.tenant_id)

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
        config = _get_owned_collect_config(
            bk_tenant_id=user.tenant_id,
            bk_biz_id=bk_biz_id,
            config_id=validated_request_data["id"],
        )
        return self.get_detail(config, validated_request_data)

    @staticmethod
    def get_detail(config: CollectConfigMeta, validated_request_data: dict[str, Any]) -> dict[str, Any]:
        result = CollectConfigDetailResource().request(**validated_request_data)
        result["plugin_id"] = config.plugin_id

        if config.collect_type == CollectConfigMeta.CollectType.K8S and is_qcloud_plugin(
            config.plugin_id, config.bk_biz_id
        ):
            plugin_params = (result.get("params") or {}).get("plugin") or {}
            if isinstance(plugin_params, dict) and plugin_params.get("config_mode") == "configmap":
                # 仅裁剪 ConfigMap 投影；legacy 详情保持原样，不在本期范围内。
                info = result.get("plugin_info")
                if isinstance(info, dict):
                    info.pop("logo", None)
                    info.pop("signature", None)
                    collector_json = info.get("collector_json")
                    if isinstance(collector_json, dict) and "template" in collector_json:
                        # 重建 dict 避免原地 pop 污染模型字段引用
                        info["collector_json"] = {k: v for k, v in collector_json.items() if k != "template"}
                for row in plugin_params.get("configmaps") or []:
                    if isinstance(row, dict):
                        row.pop("preview", None)
                collector = (result.get("params") or {}).get("collector")
                if isinstance(collector, dict):
                    # 写入口仅接受 period/timeout，其余内部字段由底层从历史快照保留
                    result["params"]["collector"] = {k: v for k, v in collector.items() if k in ("period", "timeout")}
        return result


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
        plugin_id = validated_request_data["plugin_id"]
        collect_type = validated_request_data["collect_type"]
        plugin_params = validated_request_data["params"].get("plugin")
        is_configmap = isinstance(plugin_params, dict) and plugin_params.get("config_mode") == "configmap"
        is_qcloud = is_qcloud_plugin(plugin_id, bk_biz_id)
        has_non_k8s_same_name = (
            _qcloud_plugin_candidates(bk_tenant_id=user.tenant_id, bk_biz_id=bk_biz_id, plugin_id=plugin_id)
            .exclude(plugin_type=PluginType.K8S)
            .exists()
            if is_qcloud
            else False
        )

        expected_bk_biz_id = None
        if (
            is_qcloud
            and not has_non_k8s_same_name
            and collect_type == CollectConfigMeta.CollectType.K8S
            and is_configmap
        ):
            config_error = qcloud_plugin_config_error(settings.TENCENT_CLOUD_METRIC_PLUGIN_CONFIG)
            if config_error:
                raise serializers.ValidationError({"plugin_id": config_error})
            _validate_qcloud_target_fields(validated_request_data)
            _validate_qcloud_configmap_params(validated_request_data["params"])
            _validate_qcloud_configmaps_size(plugin_params.get("configmaps"))
            expected_bk_biz_id = bk_biz_id
        elif is_qcloud and not has_non_k8s_same_name and plugin_id == settings.TENCENT_CLOUD_METRIC_PLUGIN_ID:
            config_error = qcloud_plugin_config_error(settings.TENCENT_CLOUD_METRIC_PLUGIN_CONFIG)
            if config_error:
                raise serializers.ValidationError({"plugin_id": config_error})
            if collect_type != CollectConfigMeta.CollectType.K8S:
                raise serializers.ValidationError({"collect_type": "腾讯云指标采集必须使用 K8S 采集方式"})
            raise serializers.ValidationError(
                {"params": "腾讯云指标采集新建必须提交 params.plugin.config_mode=configmap 及 configmaps 文件列表"}
            )
        else:
            plugin = _get_visible_plugin(
                bk_tenant_id=user.tenant_id,
                bk_biz_id=bk_biz_id,
                plugin_id=plugin_id,
            )
            if plugin.plugin_type != collect_type:
                raise serializers.ValidationError(
                    {"collect_type": f"插件 {plugin.plugin_id} 类型为 {plugin.plugin_type}，与 collect_type 不一致"}
                )

        payload = dict(validated_request_data)
        payload.pop("confirm", None)
        return _save_collect_config(
            SaveCollectConfigResource(
                expected_plugin_type=PluginType.K8S if expected_bk_biz_id is not None else None,
                expected_bk_biz_id=expected_bk_biz_id,
            ),
            payload,
            qcloud_configmap=expected_bk_biz_id is not None,
        )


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
        plugin_params = (validated_request_data.get("params") or {}).get("plugin") or {}
        qcloud_configmap = (
            existing.collect_type == CollectConfigMeta.CollectType.K8S
            and is_qcloud_plugin(existing.plugin_id, existing.bk_biz_id)
            and isinstance(plugin_params, dict)
            and plugin_params.get("config_mode") == "configmap"
        )
        if qcloud_configmap:
            _validate_qcloud_target_fields(validated_request_data)
            _validate_qcloud_configmap_params(validated_request_data["params"])
            _validate_qcloud_configmaps_size(plugin_params.get("configmaps"))
        payload = dict(validated_request_data)
        payload.pop("confirm", None)
        return _save_collect_config(SaveCollectConfigResource(), payload, qcloud_configmap=qcloud_configmap)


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
