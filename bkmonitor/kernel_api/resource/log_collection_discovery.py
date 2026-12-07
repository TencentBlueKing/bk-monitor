"""日志采集 MCP 使用的发现类资源：存储集群列表、结果表/索引列表。"""

from rest_framework import serializers
from rest_framework.exceptions import PermissionDenied

from core.drf_resource import api
from kernel_api.resource.log_collection_common import fetch_visible_storage_clusters, normalize_json_object
from kernel_api.resource.mcp_response import MCPResource as Resource


def ensure_storage_clusters_visible(bk_biz_id: int, storage_cluster_ids: set[int]) -> None:
    """确保请求中所有第三方 ES 集群对当前业务可见。"""
    visible_cluster_ids = {
        cluster["storage_cluster_id"] for cluster in api.log_search.list_log_cluster(bk_biz_id=bk_biz_id)
    }
    invisible_cluster_ids = storage_cluster_ids - visible_cluster_ids
    if invisible_cluster_ids:
        raise PermissionDenied(
            f"Storage clusters are not visible to business {bk_biz_id}: "
            f"{', '.join(str(cluster_id) for cluster_id in sorted(invisible_cluster_ids))}."
        )


class ListLogStorageClustersResource(Resource):
    """查询当前业务可用于日志采集的 ES / Doris 集群。"""

    class RequestSerializer(serializers.Serializer):
        bk_biz_id = serializers.IntegerField(required=True, label="业务ID")
        cluster_type = serializers.ChoiceField(
            required=False, default="all", choices=["all", "elasticsearch", "doris"], label="集群类型"
        )

    def perform_request(self, validated_request_data):
        cluster_type = validated_request_data.get("cluster_type", "all")
        clusters = fetch_visible_storage_clusters(validated_request_data["bk_biz_id"], cluster_type=cluster_type)
        return [
            {
                "storage_cluster_id": cluster.get("storage_cluster_id"),
                "storage_cluster_name": cluster.get("storage_cluster_name") or "",
                "storage_display_name": cluster.get("storage_display_name")
                or cluster.get("storage_cluster_name")
                or "",
                "storage_type": cluster.get("storage_type") or "",
                "storage_version": cluster.get("storage_version") or "",
                "is_platform": bool(cluster.get("is_platform")),
                "enable_hot_warm": bool(cluster.get("enable_hot_warm")),
                "setup_config": normalize_json_object(cluster.get("setup_config")),
                "description": cluster.get("description") or "",
            }
            for cluster in clusters
            if cluster_type == "all" or cluster.get("storage_type") == cluster_type
        ]


class ListThirdPartyESClustersResource(Resource):
    """查询当前业务可用的第三方 ES 存储集群列表。"""

    class RequestSerializer(serializers.Serializer):
        bk_biz_id = serializers.IntegerField(required=True, label="业务ID")

    def perform_request(self, validated_request_data):
        return api.log_search.list_log_cluster(bk_biz_id=validated_request_data["bk_biz_id"])


class ListResultTablesResource(Resource):
    """查询可接入的结果表/索引列表，用于创建 bkdata 或第三方 ES 索引集。"""

    class RequestSerializer(serializers.Serializer):
        bk_biz_id = serializers.IntegerField(required=True, label="业务ID")
        scenario_id = serializers.ChoiceField(required=True, choices=["bkdata", "es"], label="接入场景")
        storage_cluster_id = serializers.IntegerField(required=False, min_value=1, label="存储集群ID")
        result_table_id = serializers.CharField(required=False, allow_blank=True, label="索引名")

        def validate(self, attrs):
            if attrs["scenario_id"] == "es" and not attrs.get("storage_cluster_id"):
                raise serializers.ValidationError({"storage_cluster_id": "第三方 ES 场景必须指定存储集群ID。"})
            return attrs

    def perform_request(self, validated_request_data):
        if validated_request_data["scenario_id"] == "es":
            ensure_storage_clusters_visible(
                validated_request_data["bk_biz_id"], {validated_request_data["storage_cluster_id"]}
            )
        tables = api.log_search.list_result_tables(**validated_request_data)
        keyword = validated_request_data.get("result_table_id", "").lower()
        # BkData 忽略过滤参数；ES 已按索引表达式匹配，不能再按字面子串过滤通配符或别名。
        if validated_request_data["scenario_id"] == "bkdata" and keyword:
            return [table for table in tables if keyword in table["result_table_id"].lower()]
        return tables
