"""
Tencent is pleased to support the open source community by making BK-LOG 蓝鲸日志平台 available.
Copyright (C) 2021 THL A29 Limited, a Tencent company.  All rights reserved.
BK-LOG 蓝鲸日志平台 is licensed under the MIT License.
License for BK-LOG 蓝鲸日志平台:
--------------------------------------------------------------------
Permission is hereby granted, free of charge, to any person obtaining a copy of this software and associated
documentation files (the "Software"), to deal in the Software without restriction, including without limitation
the rights to use, copy, modify, merge, publish, distribute, sublicense, and/or sell copies of the Software,
and to permit persons to whom the Software is furnished to do so, subject to the following conditions:
The above copyright notice and this permission notice shall be included in all copies or substantial
portions of the Software.
THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED, INCLUDING BUT NOT
LIMITED TO THE WARRANTIES OF MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN
NO EVENT SHALL THE AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY,
WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM, OUT OF OR IN CONNECTION WITH THE
SOFTWARE OR THE USE OR OTHER DEALINGS IN THE SOFTWARE.
We undertake not to change the open source license (MIT license) applicable to the current version of
the project delivered to anyone in the future.
"""

import base64
import re

from django.conf import settings
from django.db.models import Q
from django.shortcuts import get_object_or_404
from django.utils.translation import gettext as _
from rest_framework import serializers
from rest_framework.exceptions import MethodNotAllowed, PermissionDenied
from rest_framework.response import Response

from apps.api import NodeApi
from apps.exceptions import ValidationError
from apps.feature_toggle.handlers.toggle import FeatureToggleObject
from apps.generic import ModelViewSet
from apps.iam import ActionEnum, ResourceEnum
from apps.iam.handlers.drf import (
    BusinessActionPermission,
    InstanceActionPermission,
    ViewBusinessPermission,
    insert_permission_field,
)
from apps.log_databus.constants import EtlConfig, OTLPProxyHostConfig, Environment
from apps.log_databus.handlers.archive import ArchiveHandler
from apps.log_databus.handlers.collector import CollectorHandler
from apps.log_databus.handlers.collector import HostCollectorHandler
from apps.log_databus.handlers.collector import K8sCollectorHandler
from apps.log_databus.handlers.collector_batch_operation import CollectorBatchHandler
from apps.log_databus.handlers.etl import EtlHandler
from apps.log_databus.handlers.link import DataLinkHandler
from apps.log_databus.models import BcsRule, CollectorConfig
from apps.log_databus.nodeman_v3.mode import is_nodeman_v3_admitted
from apps.log_databus.nodeman_v3.proxies import get_host_biz_proxies
from apps.log_databus.serializers import (
    BatchSubscriptionStatusSerializer,
    BCSCollectorSerializer,
    CleanStashSerializer,
    CollectorArchivePutSerializer,
    CollectorBatchOperationSerializer,
    CollectorCreateSerializer,
    CollectorDataLinkListSerializer,
    CollectorEtlSerializer,
    CollectorEtlStorageSerializer,
    CollectorEtlTimeSerializer,
    CollectorListSerializer,
    CollectorNamespaceSerializer,
    CollectorRegexDebugSerializer,
    CollectorUpdateSerializer,
    ContainerCollectorConfigToYamlSerializer,
    CustomCreateSerializer,
    CustomUpdateSerializer,
    GetBCSCollectorStorageSerializer,
    ListBCSCollectorSerializer,
    ListBCSCollectorWithoutRuleSerializer,
    ListCollectorsByHostSerializer,
    ListCollectorSerlalizer,
    PreCheckSerializer,
    PreviewContainersSerializer,
    ProxyHostSerializer,
    RetrySerializer,
    RunSubscriptionSerializer,
    RunSubscriptionTaskSerializer,
    SwitchBCSCollectorStorageSerializer,
    TaskDetailSerializer,
    TaskStatusSerializer,
    SubscriptionStatusSerializer,
    ValidateContainerCollectorYamlSerializer,
    CollectorStopSerializer,
)
from apps.log_search.constants import (
    BKDATA_OPEN,
    HAVE_DATA_ID,
    HAVE_TABLE_ID,
    IGNORE_DISPLAY_CONFIG,
    NOT_CUSTOM,
    CollectorScenarioEnum,
)
from apps.log_search.exceptions import BkJwtVerifyException
from apps.log_search.permission import Permission
from apps.utils.custom_report import BK_CUSTOM_REPORT
from apps.utils.drf import detail_route, list_route
from apps.utils.function import ignored
from bkm_space.api import SpaceApi
from bkm_space.define import SpaceTypeEnum
from bkm_space.utils import space_uid_to_bk_biz_id


class CollectorViewSet(ModelViewSet):
    """
    采集项
    """

    lookup_field = "collector_config_id"
    filter_fields_exclude = ["collector_config_overlay", "extra_labels"]
    model = CollectorConfig
    search_fields = ("collector_config_name", "table_id", "bk_biz_id")
    ordering_fields = ("updated_at", "updated_by", "collector_config_id")

    def check_permissions(self, request):
        if self.action == "add_trpc_tag":
            # 实例鉴权会用路径参数查采集项，须先校验 AutoField 主键。
            collector_id = str(self.kwargs[self.lookup_field])
            if not re.fullmatch(r"[1-9][0-9]{0,9}", collector_id) or int(collector_id) > 2**31 - 1:
                raise ValidationError(_("采集项 ID 必须为有效的正整数"))
        return super().check_permissions(request)

    def get_permissions(self):
        # 这些写操作必须检查采集项管理权限，不允许通过查询白名单跳过。
        if self.action in ("update_or_create_clean_config", "authorized_namespaces", "add_trpc_tag"):
            return [InstanceActionPermission([ActionEnum.MANAGE_COLLECTION], ResourceEnum.COLLECTION)]

        with ignored(Exception, log_exception=True):
            auth_info = Permission.get_auth_info(self.request)
            # ESQUERY白名单不需要鉴权
            query_params = getattr(self.request, "query_params", {})
            request_data = getattr(self.request, "data", {})
            enforce_permission = str(
                query_params.get("enforce_permission") or request_data.get("enforce_permission") or ""
            ).lower() in {"1", "true", "yes"}
            if auth_info["bk_app_code"] in settings.ESQUERY_WHITE_LIST and not enforce_permission:
                return []

        if self.action in ["list_scenarios", "batch_subscription_status", "search_object_attribute"]:
            return []
        if self.action in ["create", "only_create", "custom_create", "fast_create"]:
            return [BusinessActionPermission([ActionEnum.CREATE_COLLECTION])]
        if self.action == "task_status":
            read_only = str(self.request.query_params.get("read_only", "true")).lower() in {"1", "true", "yes"}
            action = ActionEnum.VIEW_COLLECTION if read_only else ActionEnum.MANAGE_COLLECTION
            return [InstanceActionPermission([action], ResourceEnum.COLLECTION)]
        if self.action in [
            "indices_info",
            "retrieve",
            "task_detail",
            "subscription_status",
            "get_data_link_list",
        ]:
            return [InstanceActionPermission([ActionEnum.VIEW_COLLECTION], ResourceEnum.COLLECTION)]
        if self.action in [
            "update",
            "only_update",
            "destroy",
            "retry",
            "tail",
            "start",
            "stop",
            "etl_preview",
            "update_or_create_clean_config",
            "custom_update",
            "fast_update",
            "archive",
            "update_context",
            "report_token",
        ]:
            return [InstanceActionPermission([ActionEnum.MANAGE_COLLECTION], ResourceEnum.COLLECTION)]
        return [ViewBusinessPermission()]

    def get_queryset(self):
        qs = self.model.objects
        if self.request.query_params.get("collector_id_list", None):
            collector_id_list = self.request.query_params.get("collector_id_list").split(",")
            qs = qs.filter(collector_config_id__in=collector_id_list)
        if self.request.query_params.get("bk_data_id"):
            qs = qs.filter(bk_data_id=self.request.query_params.get("bk_data_id"))
        if self.request.query_params.get(HAVE_DATA_ID):
            qs = qs.filter(bk_data_id__isnull=False)
        if self.request.query_params.get(BKDATA_OPEN) and settings.FEATURE_TOGGLE["scenario_bkdata"] == "off":
            qs = qs.filter(Q(etl_config=EtlConfig.BK_LOG_TEXT) | Q(etl_config__isnull=True))
        if self.request.query_params.get(NOT_CUSTOM):
            qs = qs.exclude(
                collector_scenario_id__in=[CollectorScenarioEnum.CUSTOM.value, CollectorScenarioEnum.CLIENT.value]
            )
        if self.request.query_params.get(HAVE_TABLE_ID):
            qs = qs.filter(table_id__isnull=False)
        if self.request.query_params.get(IGNORE_DISPLAY_CONFIG):
            return qs.all()
        return qs.filter(is_display=True)

    def get_serializer_class(self, *args, **kwargs):
        action_serializer_map = {
            "subscription_run": RunSubscriptionSerializer,
            "batch_subscription_status": BatchSubscriptionStatusSerializer,
            "task_status": TaskStatusSerializer,
            "subscription_status": SubscriptionStatusSerializer,
            "task_detail": TaskDetailSerializer,
            "list": CollectorListSerializer,
            "retry": RetrySerializer,
            "list_collectors": CollectorListSerializer,
            "run": RunSubscriptionTaskSerializer,
        }
        return action_serializer_map.get(self.action, serializers.Serializer)

    @list_route(methods=["GET"], url_path="scenarios")
    def list_scenarios(self, request, *args, **kwargs):
        """
        @api {get} /databus/collector/scenarios/ 01_采集类型
        @apiName list_collector_scenarios
        @apiGroup 10_Collector
        @apiDescription 显示采集类型及支持的个定义配置
        @apiSuccess {Int} collector_scenario_id 采集类型ID
        @apiSuccess {String} collector_scenario_name 采集类型名称
        @apiSuccess {Bool} is_active 是否可用（如果不可用，则在前端只可以显示，但不能选择）
        @apiSuccess {Json} config 采集类型配置（与创建采集项的params对应）
        @apiSuccess {String} config.field_type 字段类型
        @apiSuccess {String} config.field_name 字段名称
        @apiSuccess {String} config.field_alias 别名
        @apiSuccess {Bool} config.required 是否必填
        @apiSuccess {Json} config.option 字段特殊配置
        @apiSuccess {List} config.conditions.option.choices 支持的选项
        @apiSuccessExample {json} 成功返回:
        {
            "message": "",
            "code": 0,
            "data": [
                {
                    "collector_scenario_id": "row",
                    "collector_scenario_name": "行日志",
                    "is_active": true,
                    "config": {
                        "paths": {
                            "field_type": "list",
                            "field_name": "paths",
                            "field_alias": "日志路径",
                            "required": true,
                            "option": {}
                        },
                        "conditions": {
                            "field_type": "dict",
                            "field_name": "conditions",
                            "field_alias": "过滤方式",
                            "required": false,
                            "option": {
                                "choices": ["match", "separator"]
                            }
                        }
                    }
                }
            ],
            "result": true
        }
        """
        scenarios = [
            {
                "collector_scenario_id": "row",
                "collector_scenario_name": _("行日志"),
                "is_active": True,
                "config": {
                    "paths": {
                        "field_type": "list",
                        "field_name": "paths",
                        "field_alias": _("日志路径"),
                        "required": True,
                        "option": {},
                    },
                    "conditions": {
                        "field_type": "dict",
                        "field_name": "conditions",
                        "field_alias": _("过滤方式"),
                        "required": False,
                        "option": {"choices": ["match", "separator"]},
                    },
                },
            },
            {
                "collector_scenario_id": "section",
                "collector_scenario_name": _("段日志"),
                "is_active": False,
                "config": {
                    "paths": {
                        "field_type": "list",
                        "field_name": "paths",
                        "field_alias": _("日志路径"),
                        "required": True,
                        "option": {},
                    },
                    "conditions": {
                        "field_type": "dict",
                        "field_name": "conditions",
                        "field_alias": _("过滤方式"),
                        "required": False,
                        "option": {"choices": ["match"]},
                    },
                },
            },
        ]
        return Response(scenarios)

    @insert_permission_field(
        id_field=lambda d: d["collector_config_id"],
        data_field=lambda d: d["list"],
        actions=[ActionEnum.VIEW_COLLECTION, ActionEnum.MANAGE_COLLECTION],
        resource_meta=ResourceEnum.COLLECTION,
    )
    @insert_permission_field(
        id_field=lambda d: d["index_set_id"],
        data_field=lambda d: d["list"],
        actions=[ActionEnum.SEARCH_LOG],
        resource_meta=ResourceEnum.INDICES,
    )
    def list(self, request, *args, **kwargs):
        """
        @api {get} /databus/collectors/?page=$page&pagesize=$pagesize&keyword=$keyword&bk_biz_id=$bk_biz_id 11_采集项-列表
        @apiName list_collector
        @apiGroup 10_Collector
        @apiDescription 采集项列表，运行状态通过异步接口获取，
        @apiParam {Int} bk_biz_id 业务ID
        @apiParam {Int} page 页数
        @apiParam {Int} pagesize 每页数量
        @apiParam {String} keyword 搜索关键字
        @apiParam {String} collector_id_list 采集项ID过滤【collector_id_list=1,2,3】
        @apiSuccess {Int} count 总数
        @apiSuccess {Int} total_page 总共页数
        @apiSuccess {Array} results 返回结果
        @apiSuccess {Int} results.collector_config_id 采集项ID
        @apiSuccess {Int} results.collector_config_name 采集项名称
        @apiSuccess {String} results.collector_scenario_id 类型id
        @apiSuccess {String} results.collector_scenario_name 类型名称
        @apiSuccess {String} results.category_id 分类ID
        @apiSuccess {String} results.category_name 分类名称
        @apiSuccess {Bool} results.is_active 是否可用
        @apiSuccess {String} results.description 描述
        @apiSuccess {String} results.created_by 创建人
        @apiSuccess {String} results.created_at 创建时间
        @apiSuccessExample {json} 成功返回:
        {
            "message": "",
            "code": 0,
            "data": {
                "count": 10,
                "total_page": 1,
                "results": [{
                    "collector_config_id": 1,
                    "collector_config_name": "采集项名称",
                    "collector_scenario_id": "line",
                    "collector_scenario_name": "行日志",
                    "category_id": "host_os",
                    "category_name": "主机-操作系统",
                    "is_active": true,
                    "created_by": "小星星"
                    "created_at": "2019-06-12 12:00:00"
                }]
            },
            "result": true
        }
        """
        # 强制前端必须传分页参数

        if not request.GET.get("page") or not request.GET.get("pagesize"):
            raise ValidationError(_("分页参数不能为空"))
        if request.GET.get("space_uid", ""):
            request.GET["bk_biz_id"] = space_uid_to_bk_biz_id(request.GET["space_uid"])

        response = super().list(request, *args, **kwargs)
        response.data["list"] = CollectorHandler.add_cluster_info(response.data["list"])
        response.data["list"] = CollectorHandler.add_tags_info(response.data["list"])

        return response

    @insert_permission_field(
        id_field=lambda d: d["collector_config_id"],
        data_field=lambda d: d["list"],
        actions=[ActionEnum.MANAGE_COLLECTION],
        resource_meta=ResourceEnum.COLLECTION,
    )
    @list_route(methods=["GET"])
    def list_collector(self, request):
        """
        @api {get} /databus/collectors/list_collector?bk_biz_id=$bk_biz_id 采集项-下拉列表
        @apiName list_collector_switch
        @apiGroup 10_Collector
        @apiDescription 采集项下拉列表
        @apiParam {Int} bk_biz_id 业务ID
        @apiSuccessExample {json} 成功返回:
        {
            "message": "",
            "code": 0,
            "data": {
                "collector_config_id": 1,
                "collector_config_name": "采集项名称",
            },
            "result": true
        }
        """

        data = self.params_valid(ListCollectorSerlalizer)
        return Response(CollectorHandler().list_collector(data["bk_biz_id"]))

    def retrieve(self, request, *args, collector_config_id=None, **kwargs):
        """
        @api {get} /databus/collectors/$collector_config_id/ 12_采集项-详情
        @apiName retrieve_collector
        @apiGroup 10_Collector
        @apiParam {Int} collector_config_id 采集项ID
        @apiSuccess {String} collector_scenario_id 日志类型 可选字段`row, section, win_event`
        @apiSuccess {String} collector_scenario_name 日志类型名称
        @apiSuccess {String} log_access_type 日志接入类型
        @apiSuccess {String} collector_config_name 采集项名称
        @apiSuccess {String} category_id 数据分类
        @apiSuccess {String} category_name 数据分类显示名称
        @apiSuccess {Array[Dict]} target 已选目标
        @apiSuccess {Array(json)}  target_nodes 采集目标
        @apiSuccess {Int} target_nodes.id 服务实例id
        @apiSuccess {Int} target_nodes.bk_inst_id 节点实例id
        @apiSuccess {String} target_nodes.bk_obj_id 节点对象id
        @apiSuccess {String} target_nodes.ip 主机实例ip
        @apiSuccess {Int} target_nodes.bk_cloud_id 蓝鲸云主机id
        @apiSuccess {Int} target_nodes.bk_supplier_id 支撑id
        @apiParam {Int} target_nodes.bk_host_id 主机ID （静态）
        @apiSuccess {String} data_encoding 日志字符集
        @apiSuccess {String} bk_data_id META-采集项ID
        @apiSuccess {String} bk_data_name META-采集项名称
        @apiSuccess {String} description 备注说明
        @apiSuccess {json} params 日志信息
        @apiSuccess {Array} params.paths 日志路径
        @apiSuccess {json} params.conditions 过滤方式
        @apiSuccess {String} params.conditions.type 过滤方式类型 可选字段 `match, separator`
        @apiSuccess {String} params.conditions.match_type 过滤方式 可选字段 `include, exclude`
        @apiSuccess {String} params.conditions.match_content 过滤内容
        @apiSuccess {String} params.conditions.separator 分隔符
        @apiSuccess {Json} params.conditions.separator_filters 分隔符过滤条件
        @apiSuccess {String} etl_config 字段提取方式
        @apiSuccess {Object} etl_params 字段提取参数
        @apiSuccess {String} etl_params.separator 分隔符
        @apiSuccess {String} etl_params.separator_regexp 正则-字段提取正则
        @apiSuccess {Bool} etl_params.retain_original_text 是否保留原文
        @apiSuccess {list} fields 字段列表
        @apiSuccess {Int} fields.field_index 字段顺序（分隔符显示）
        @apiSuccess {String} fields.field_name 字段名称
        @apiSuccess {String} [fields.alias_name] 别名
        @apiSuccess {String} fields.field_type 字段类型
        @apiSuccess {String} fields.description 字段说明
        @apiSuccess {Bool} fields.is_analyzed 是否分词
        @apiSuccess {Bool} fields.is_dimension 是否维度
        @apiSuccess {Bool} fields.is_time 是否时间字段
        @apiSuccess {Bool} fields.is_built_in 是否标准字段
        @apiSuccess {Bool} fields.is_delete 是否删除
        @apiSuccess {Json} [fields.option] 字段配置
        @apiSuccess {Int} fields.option.time_zone 时间
        @apiSuccess {String} fields.option.time_format 时间格式
        @apiSuccess {Int} storage_cluster_id 存储集群ID
        @apiSuccess {String} storage_cluster_name 存储集群名称
        @apiSuccess {Int} retention 过期天数
        @apiSuccess {String} table_id_prefix 存储索引名前辍
        @apiSuccess {String} table_id 存储索引名
        @apiSuccess {String} created_at 创建时间
        @apiSuccess {String} created_by 创建人
        @apiSuccess {String} updated_at 更新时间
        @apiSuccess {String} updated_by 更新人
        @apiSuccess {String} itsm_ticket_status 采集ITSM状态
        @apiSuccess {String} itsm_ticket_status_display 采集ITSM状态显示名称
        @apiSuccess {String} ticket_url 采集ITSM流程地址
        @apiSuccess {String} index_split_rule 分裂规则
        @apiSuccessExample {json} 成功返回:
        {
            "collector_scenario_id": "row",
            "collector_scenario_name": "行日志",
            "collector_config_name": "我叫access的",
            "category_id": "os",
            "category_name": "主机-操作系统",
            "target_nodes": [
                {
                   "id": 12
                },
                {
                    "bk_inst_id": 33,
                    "bk_obj_id": "module",
                },
                {
                    "ip": "127.0.0.1",
                    "bk_cloud_id": 0,
                    "bk_supplier_id": 0,
                }
            ],
            "data_encoding": "utf-8",
            "bk_data_name": "存储索引名",
            "description": "这是一个描述",
            "params": {
                "paths": ["/tmp/health_check.log"],
                "conditions": {
                    "type": "match",
                    "match_type": "include",
                    "match_content": "delete",
                    "separator": "|",
                    "separator_filters": [
                        {
                            "fieldindex": 2,
                            "word": "32",
                            "op": "="
                        }
                    ]
                }
            },
            "etl_config": "bk_log_text",
            "etl_params": {
                "separator_regexp": "[a-z][0-9]",
                "separator": "|",
                "retain_original_text": true
            },
            "fields": [
              {
                "field_index": 1,
                "field_name": "user",
                "alias_name": "",
                "field_type": "string",
                "description": "字段描述",
                "is_analyzed": true,
                "is_dimension": false,
                "is_time": false,
                "is_built_in": false,
                "is_delete": false,
              },
              {
                "field_index": 2,
                "field_name": "",
                "alias_name": "",
                "field_type": "string",
                "description": "",
                "is_analyzed": true,
                "is_dimension": false,
                "is_time": false,
                "is_built_in": false,
                "is_delete": true,
              },
              {
                "field_index": 3,
                "field_name": "report_time",
                "alias_name": "",
                "field_type": "string",
                "description": "字段描述",
                "is_analyzed": false,
                "is_dimension": true,
                "is_time": true,
                "is_built_in": false,
                "is_delete": false,
                "option": {
                  "time_zone": 8,
                  "time_format": "yyyy-MM-dd HH:mm:ss"
                }
            ],
            "table_id_prefix": "2_bklog_",
            "table_id": "search",
            "storage_cluster_id": 3,
            "storage_cluster_name": "存储集群名称",
            "retention": 1,
            "itsm_ticket_status": "success_apply",
            "itsm_ticket_status_display": "采集接入完成",
            "ticket_url": "",
            "index_split_rule": ""
        }
        """
        return Response(CollectorHandler.get_instance(collector_config_id).retrieve())

    def create(self, request, *args, **kwargs):
        """
        @api {post} /databus/collectors/ 13_采集项-创建
        @apiName create_collector
        @apiDescription 创建采集项
        @apiGroup 10_Collector
        @apiParam {Int} bk_biz_id 所属业务
        @apiParam {String} collector_scenario_id 日志类型 可选字段`row, section, win_event, syslog, kafka`
        @apiParam {String} collector_config_name 采集项名称
        @apiParam {Int} data_link_id 数据链路id
        @apiParam {String} category_id 数据分类 GlobalsConfig.category读取
        @apiParam {String}  target_object_type 对象类型，目前固定为 HOST
        @apiParam {String}  target_node_type 节点类型 动态：TOPO  静态：INSTANCE
        @apiParam {Array[Dict]} target 已选目标
        @apiParam {Array(json)}  target_nodes 采集目标
        @apiParam {Int} target_nodes.id 服务实例id （暂时没用到）
        @apiParam {Int} target_nodes.bk_inst_id 节点实例id (动态)
        @apiParam {String} target_nodes.bk_obj_id 节点对象id （动态）
        @apiParam {String} target_nodes.ip 主机实例ip （静态）
        @apiParam {Int} target_nodes.bk_cloud_id 蓝鲸云区域id （静态）
        @apiParam {Int} target_nodes.bk_supplier_id 供应商id （静态）
        @apiParam {Int} target_nodes.bk_host_id 主机ID （静态）
        @apiParam {String} data_encoding 日志字符集 可选字段`UTF-8, GBK`
        @apiParam {String} bk_data_name 存储索引名
        @apiParam {String} description 备注说明
        @apiParam {json} params 插件参数（日志路径、过滤方式等）
        @apiParam {Array} params.paths 日志路径
        @apiParam {json} params.conditions 过滤方式
        @apiParam {String} params.conditions.type 过滤方式类型 可选字段 `match, separator, none`
        @apiParam {String} params.conditions.match_type 过滤方式 可选字段 `include, exclude`
        @apiParam {String} params.conditions.match_content 过滤内容
        @apiParam {String} params.conditions.separator 分隔符
        @apiParam {String} params.conditions.separator_filters 分隔符过滤条件
        @apiParam {Array} params.winlog_name windows事件名称
        @apiParam {Array} params.winlog_level windows事件等级
        @apiParam {Array} params.winlog_event_id windows事件id
        @apiParam {Array} params.winlog_content windows事件内容
        @apiParam {Array} params.winlog_source windows事件来源
        @apiParam {Array} params.syslog_protocol syslog 协议类型
        @apiParam {Array} params.syslog_port syslog 监听端口
        @apiParamExample {json} 请求样例:
        {
            "bk_biz_id": 706,
            "collector_config_name": "采集项名称",
            "collector_config_name_en": "采集项英文名",
            "data_link_id": 1
            "collector_scenario_id": "line",
            "category_id": "application",
            "target_object_type": "HOST",
            "target_node_type": "TOPO",
            "target_nodes": [
                {
                   "id": 12
                },
                {
                    "bk_inst_id": 33,   // 节点实例ID
                    "bk_obj_id": "module",  // 节点对象ID
                },
                {
                    "ip": "127.0.0.1",
                    "bk_cloud_id": 0,
                    "bk_supplier_id": 0,
                }
            ],
            "data_encoding": "UTF-8",
            "description": "这是一个描述",
            "params": {
                "paths": ["/log/abc"],
                "conditions": {
                    "type": "match",
                    "match_type": "include",
                    "match_content": "delete",
                    "separator": "|",
                    "separator_filters": [
                        {
                            "fieldindex": 1,
                            "word": "",
                            "op": "=",
                            "logic_op": "and"
                        }
                    ]
                },
                "multiline_pattern": "",
                "multiline_max_lines": 10,
                "multiline_timeout": 60,
                "winlog_name": ["Application", "Security"],
                "winlog_level": ["info", "error"],
                "winlog_event_id": ["-200", "123-1234", "123"],
                "winlog_source": ["Microsoft-Windows-Security-Auditing"],
                "winlog_content": ["aaa", "bbb", "ccc"],
                "syslog_protocol": "tcp",
                "syslog_port": 514,
                "kafka_hosts": ['127.0.0.1: 9092', '127.0.0.2: 9092'],
                "kafka_username": "admin",
                "kafka_password": "xxxxx",
                "kafka_topics": ['topic_1', 'topic_2'],
                "kafka_group_id": 'group_1',
                "kafka_initial_offset": 'newest'
            },
        }
        @apiSuccess {Int} collector_config_id 采集配置ID
        @apiSuccess {Int} collector_config_name 采集配置名称
        @apiSuccess {Int} bk_data_id 采集链路data_id
        @apiSuccess {Int} subscription_id 节点管理订阅ID
        @apiSuccess {List} task_id_list 最后部署ID
        @apiSuccessExample {json} 成功返回:
        {

            "message": "",
            "code": 0,
            "data": {
                "collector_config_id": 1,
                "collector_config_name": "采集项名称",
                "bk_data_id": 2001,
                "subscription_id": "订阅ID",
                "task_id_list": [1]
            },
            "result": true
        }
        """
        handler = CollectorHandler.get_instance(env=request.data.get("environment"))
        data = self.params_valid(handler.CREATE_SERIALIZER)
        return Response(handler.update_or_create(data))

    def update(self, request, *args, collector_config_id=None, **kwargs):
        """
        @api {put} /databus/collectors/$collector_config_id/ 14_采集项-更新
        @apiName update_collector
        @apiGroup 10_Collector
        @apiDescription 更新采集项
        @apiParam {Int} collector_config_id 采集项ID
        @apiParam {String} collector_config_name 采集项名称
        @apiParam {String}  target_node_type 节点类型 动态：TOPO  静态：INSTANCE
        @apiParam {Array(json)}  target_nodes 采集目标
        @apiParam {Int} target_nodes.id 服务实例id
        @apiParam {Int} target_nodes.bk_inst_id 节点实例id
        @apiParam {String} target_nodes.bk_obj_id 节点对象id
        @apiParam {String} target_nodes.ip 主机实例ip
        @apiParam {Int} target_nodes.bk_cloud_id 蓝鲸云主机id
        @apiParam {Int} target_nodes.bk_supplier_id 支撑id
        @apiParam {Int} target_nodes.bk_host_id 主机ID （静态）
        @apiParam {String} data_encoding 日志字符集 可选字段`UTF-8, GBK`
        @apiParam {String} description 备注说明
        @apiParam {json} params 日志信息
        @apiParam {Array} params.paths 日志路径
        @apiParam {json} params.conditions 过滤方式
        @apiParam {String} params.conditions.type 过滤方式类型 可选字段 `match, separator, none`
        @apiParam {String} params.conditions.match_type 过滤方式 可选字段 `include, exclude`
        @apiParam {String} params.conditions.match_content 过滤内容
        @apiParam {String} params.conditions.separator 分隔符
        @apiParam {String} params.conditions.separator_filters 分隔符过滤条件
        @apiParamExample {json} 请求样例:
        {
            "collector_config_name": "采集项名称",
            "collector_config_name_en": "采集项英文名",
            "data_link_id": 1
            "category_id": "application",
            "target_object_type": "HOST",
            "target_node_type": "TOPO",
            "target_nodes": [
                {
                   "id": 12
                },
                {
                    "bk_inst_id": 33,   // 节点实例ID
                    "bk_obj_id": "module",  // 节点对象ID
                },
                {
                    "ip": "127.0.0.1",
                    "bk_cloud_id": 0,
                    "bk_supplier_id": 0,
                }
            ],
            "data_encoding": "UTF-8",
            "description": "这是一个描述",
            "params": {
                "paths": ["/log/abc"],
                "conditions": {
                    "type": "match",
                    "match_type": "include",
                    "match_content": "delete",
                    "separator": "|",
                    "separator_filters": [
                        {
                            "fieldindex": 1,
                            "word": "",
                            "op": "="
                        }
                    ]
                }
            },
        }
        @apiParamExample {json} 容器日志更新样例:
        {
            "collector_config_name": "测试采集项",
            "collector_config_name_en": "test_collector",
            "data_link_id": 1,
            "category_id": "application",
            "description": "test",
            "environment": "container_log_config",
            "bcs_cluster_id": "",
            "add_pod_label": false,
            "extra_labels":[
                {
                    "key": "test",
                    "value": "haha"
                }
            ],
            "yaml": "这是一个yaml",
            "container_config":[
                {
                    "namespaces":[],
                    "container": {
                        "workload_type": "",
                        "workload_name": "",
                        "container_name": ""
                    },
                    "label_selector": {
                        "match_labels": [
                            {
                                "key": "test",
                                "operator": "=",
                                "value": ""
                            }
                        ],
                        "match_expressions":[
                            {
                                "key": "test",
                                "operator": "=",
                                "value": ""
                            }
                        ]
                    },
                    "params":{
                        "paths": ["/log/abc"],
                        "conditions": {
                            "type": "match",
                            "match_type": "include",
                            "match_content": "delete",
                            "separator": "|",
                            "separator_filters": [
                                {
                                    "fieldindex": 1,
                                    "word": "",
                                    "op": "=",
                                    "logic_op": "and"
                                }
                            ]
                        },
                        "multiline_pattern": "",
                        "multiline_max_lines": 10,
                        "multiline_timeout": 60,
                        "winlog_name": ["Application", "Security"],
                        "winlog_level": ["info", "error"],
                        "winlog_event_id": ["-200", "123-1234", "123"]
                    },
                    "data_encoding": ""
                }
            ]
        }
        @apiSuccess {Int} collector_config_id 采集配置ID
        @apiSuccess {Int} collector_config_name 采集配置名称
        @apiSuccess {Int} bk_data_id 采集链路data_id
        @apiSuccess {Int} subscription_id 节点管理订阅ID
        @apiSuccess {String} task_id_list 最后部署任务
        @apiSuccessExample {json} 成功返回:
        {

            "message": "",
            "code": 0,
            "data": {
                "collector_config_id": 1,
                "collector_config_name": "采集项名称",
                "bk_data_id": 2001,
                "subscription_id": "订阅ID",
                "task_id_list": "1,2,3"
            },
            "result": true
        }
        """
        handler = CollectorHandler.get_instance(collector_config_id=collector_config_id)
        data = self.params_valid(handler.UPDATE_SERIALIZER)
        return Response(handler.update_or_create(data))

    def destroy(self, request, *args, collector_config_id=None, **kwargs):
        """
        @api {delete} /databus/collectors/$collector_config_id/ 23_采集项-删除
        @apiName delete_collector
        @apiGroup 10_Collector
        @apiDescription 删除采集项
        @apiParam {Int} collector_config_id 采集项ID
        @apiSuccessExample {json} 成功返回:
        {
            "message": "",
            "code": 0,
            "data": "success",
            "result": true
        }
        """
        return Response(CollectorHandler.get_instance(collector_config_id).destroy())

    @list_route(methods=["GET"], url_path="batch_subscription_status")
    def batch_subscription_status(self, request):
        """
        @api {get} /databus/collectors/batch_subscription_status/ 15_采集项-批量获取采集项订阅状态
        @apiName collector_batch_subscription_status
        @apiGroup 10_Collector
        @apiParam {String} collector_id_list 采集项ID列表（用半角,分隔）
        @apiSuccess {Int} collector_id 采集项ID
        @apiSuccess {Int} subscription_id 订阅ID
        @apiSuccess {String} status 订阅状态
        @apiSuccess {String} status_name 订阅状态名称
        @apiSuccess {String} total 主机总数
        @apiSuccess {String} success 成功数
        @apiSuccess {String} failed 失败数
        @apiSuccess {String} pending 执行中
        @apiSuccessExample {json} 成功返回:
        {
            "message":"",
            "code":0,
            "data":[
                {
                    "collector_id": 1,
                    "subscription_id": 1,
                    "status": "FAILED",
                    "status_name": "部分失败",
                    "total": 11,
                    "success": 11,
                    "failed": 0,
                    "pending": 0
                }
            ]
        }
        """
        data = self.validated_data
        collector_id_list = data.get("collector_id_list").split(",")
        return Response(CollectorHandler().get_subscription_status_by_list(collector_id_list))

    @detail_route(methods=["GET"], url_path="task_status")
    def task_status(self, request, collector_config_id=None):
        """
        @api {get} /databus/collectors/$collector_id/task_status/?task_id_list=$task_id_list 16_任务执行情况
        @apiName collector_task_status
        @apiGroup 10_Collector
        @apiParam {String} task_id_list 最后部署任务的ID，用半角,分隔（重试时获取的task_id）
        @apiParam {Boolean} [read_only=true] 是否仅查询状态；默认不会隐式创建订阅
        @apiSuccess {Json} contents 订阅内容
        @apiSuccess {String} contents.is_label 是否显示标签
        @apiSuccess {String} contents.label_name 标签内容
        @apiSuccess {String} contents.bk_obj_name 集群名称
        @apiSuccess {List} contents.child 主机实例列表
        @apiSuccess {String} contents.child.status 实例订阅状态 (FAILED:失败； SUCCESS：成功； PENDING：执行中)
        @apiSuccess {String} contents.child.bk_host_id 主机ID
        @apiSuccess {String} contents.child.ip 实例IP
        @apiSuccess {String} contents.child.bk_cloud_id 云区域ID
        @apiSuccess {String} contents.child.instance_name 实例名称
        @apiSuccess {String} contents.child.instance_id 实例ID
        @apiSuccess {String} contents.child.bk_supplier_id 供应商ID
        @apiSuccess {String} contents.child.create_time 最新更新时间
        @apiSuccessExample {json} 成功返回:
        {
            "message":"",
            "code":0,
            "data":{
                "contents":[
                    {
                        "is_label":false,
                        "label_name":"",
                        "bk_obj_name":"集群",
                        "node_path":"蓝鲸/test1/PaaS平台",
                        "bk_obj_id":"set",
                        "child":[
                            {
                                "bk_host_id": 1,
                                "status":"FAILED",
                                "ip":"127.0.0.1",
                                "bk_cloud_id":0,
                                "log":"[bkmonitorbeat] 下发插件配置-重载插件进程",
                                "instance_name":"127.0.0.1",
                                "task_id":24456,
                                "instance_id":"host|instance|host|127.0.0.1-0-0",
                                "steps":{
                                    "bkmonitorbeat":"INSTALL",
                                    "sunzhiyu_label4":"INSTALL"
                                },
                                "bk_supplier_id":0,
                                "create_time": "2019-08-24T18:47:27",
                            },
                            {
                                "bk_host_id": 2,
                                "status":"FAILED",
                                "ip":"127.0.0.1",
                                "bk_cloud_id":0,
                                "log":"[bkmonitorbeat] 下发插件配置-重载插件进程",
                                "instance_name":"127.0.0.1",
                                "task_id":24456,
                                "instance_id":"host|instance|host|127.0.0.1-0-0",
                                "steps":{
                                    "bkmonitorbeat":"INSTALL",
                                    "sunzhiyu_label4":"INSTALL"
                                },
                                "bk_supplier_id":0,
                                "create_time": "2019-08-24T18:47:27",
                            }
                        ],
                        "bk_inst_id":6,
                        "bk_inst_name":"PaaS平台"
                    }
                ]
            },
            "result":true
        }
        """
        data = self.validated_data
        task_id_list = [task_id for task_id in data.get("task_id_list", "").split(",") if task_id]
        return Response(
            CollectorHandler.get_instance(collector_config_id).get_task_status(
                task_id_list, read_only=data["read_only"]
            )
        )

    @detail_route(methods=["GET"], url_path="task_detail")
    def task_detail(self, request, collector_config_id=None):
        """
        @api {get} /databus/collectors/$collector_id/task_detail/?xx 17_任务执行详情【前端在失败时点击"更多"调用】
        @apiName collector_task_detail
        @apiGroup 10_Collector
        @apiParam {String} collector_id 采集项ID
        @apiParam {String} instance_id 实例ID
        @apiParam {String} [task_id] 任务id, 如果不传task_id，则取最近一次任务的执行情况
        @apiSuccess {String} log_detail 内容详情，用于前端展示
        @apiSuccess {Json} log_result 原始日志, 仅用于调试
        @apiSuccessExample {json} 成功返回:
        {
            "message":"",
            "code":0,
            "data":{
                "log_detail": "错误的详细内容，根据log_result拼装而成",
                "log_result": {
                    "instance_id": "service|instance|service|1",
                    "pipeline_id": "f89825d5fa8c324bb1da5cd80e6c8704",
                    "create_time": "2019-08-24T18:47:27.848888",
                    "status": "FINISHED",
                    "task_id": 2827,
                    "finish_time": "2019-08-24 18:47:58",
                    "steps": []
                }
            },
            "result":true
        }
        """
        data = self.validated_data
        return Response(
            HostCollectorHandler(collector_config_id).get_subscription_task_detail(
                data["instance_id"], task_id=data.get("task_id")
            )
        )

    @detail_route(methods=["POST"], url_path="retry")
    def retry(self, request, collector_config_id=None):
        """
        @api {post} /databus/collectors/$collector_config_id/retry/ 18_任务重试
        @apiName collector_subscription_run
        @apiGroup 10_Collector
        @apiDescription 重试任务
        @apiParam {Array(string)} instance_id_list 实例ID列表
        @apiSuccess {int} task_id 任务ID（在采集下发界面，需要将task_id合并到）
        @apiParamExample {json} 请求样例:
        {
            "instance_id_list": [
                "host|instance|host|3",
                "host|instance|host|4"
            ],
            "container_collector_config_id_list": ["24484", "24702"]
        }
        @apiSuccessExample {json} 成功返回:
        {
            "message": "",
            "code": 0,
            "data": [ "24484", "24702"],
            "result": true
        }
        """
        data = self.validated_data
        return Response(
            CollectorHandler.get_instance(collector_config_id=collector_config_id).retry_instances(
                data["instance_id_list"]
            )
        )

    @detail_route(methods=["GET"], url_path="subscription_status")
    def subscription_status(self, request, collector_config_id=None):
        """
        @api {get} /databus/collectors/$collector_config_id/subscription_status/ 19_采集详情-订阅状态
        @apiName collector_subscription_status
        @apiGroup 10_Collector
        @apiParam {Int} collector_id 采集项ID
        @apiSuccess {Json} contents 订阅内容
        @apiSuccess {String} contents.is_label 是否显示标签
        @apiSuccess {String} contents.label_name 标签内容
        @apiSuccess {String} contents.bk_obj_name 集群名称
        @apiSuccess {List} contents.child 主机实例列表
        @apiSuccess {String} contents.child.status 实例订阅状态 (FAILED:失败； SUCCESS：成功； PENDING：执行中)
        @apiSuccess {String} contents.child.ip 实例IP
        @apiSuccess {String} contents.child.bk_cloud_id 云区域ID
        @apiSuccess {String} contents.child.instance_name 实例名称
        @apiSuccess {String} contents.child.instance_id 实例ID
        @apiSuccess {String} contents.child.bk_supplier_id 供应商ID
        @apiSuccess {String} contents.child.create_time 最新更新时间
        @apiSuccessExample {json} 成功返回:
        {
            "message":"",
            "code":0,
            "data":{
                "contents":[
                    {
                        "is_label":false,
                        "label_name":"",
                        "bk_obj_name":"集群",
                        "node_path":"蓝鲸/test1/PaaS平台",
                        "bk_obj_id":"set",
                        "child":[
                            {
                                "status":"FAILED",
                                "ip":"127.0.0.1",
                                "bk_cloud_id":0,
                                "instance_name":"127.0.0.1",
                                "plugin_version":"1.1",
                                "instance_id":"host|instance|host|127.0.0.1-0-0",
                                "bk_supplier_id":0,
                                "create_time": "2019-08-24T18:47:27",
                            },
                            {
                                "status":"FAILED",
                                "ip":"127.0.0.1",
                                "bk_cloud_id":0,
                                "instance_name":"127.0.0.1",
                                "plugin_version":"1.1",
                                "instance_id":"host|instance|host|127.0.0.1-0-0",
                                "bk_supplier_id":0,
                                "create_time": "2019-08-24T18:47:27",
                            }
                        ],
                        "bk_inst_id":6,
                        "bk_inst_name":"PaaS平台"
                    }
                ]
            },
            "result":true
        }
        """
        return Response(
            CollectorHandler.get_instance(collector_config_id).get_subscription_status(
                include_plugin_status=self.validated_data["include_plugin_status"]
            )
        )

    @detail_route(methods=["GET"], url_path="tail")
    def tail(self, request, collector_config_id=None):
        """
        @api {get} /databus/collectors/$collector_config_id/tail/ 20_采集项-数据采样
        @apiName Collector_tail
        @apiGroup 10_Collector
        @apiSuccess {String} data 采集器上报原始日志内容（批量上报显示最新采集的内容）
        @apiSuccessExample {json} 成功返回:
        {
            "message": "",
            "code": 0,
            "data": [
                 {
                    "_bizid_": 0,
                    "_cloudid_": 0,
                    "_dstdataid_": 2012,
                    "_errorcode_": 0,
                    "_gseindex_": 2069,
                    "_path_": "/tmp/bkc.log",
                    "_private_": {},
                    "_server_": "127.0.0.1",
                    "_srcdataid_": 2012,
                    "_time_": "2019-08-07 10:15:03",
                    "_type_": 0,
                    "_utctime_": "2019-08-07 02:15:03",
                    "_value_": [
                        "[127.0.0.1]20190807-101502 INFO|14|log-main /data/bkee/bin/process_watch",
                        "这是mock数据这是mock数据这是mock数据这是mock数据这是mock数据这是mock数据这是mock数据这是mock数据"
                    ],
                    "data": "127.0.0.1]20190807-101502 INFO|14|log-main /data/bkee/bin/process_watch",
                    "_worldid_": -1
                },
                {
                    "_bizid_": 0,
                    "_cloudid_": 0,
                    "_dstdataid_": 2012,
                    "_errorcode_": 0,
                    "_gseindex_": 2069,
                    "_path_": "/tmp/bkc.log",
                    "_private_": {},
                    "_server_": "127.0.0.1",
                    "_srcdataid_": 2012,
                    "_time_": "2019-08-07 10:15:03",
                    "_type_": 0,
                    "_utctime_": "2019-08-07 02:15:03",
                    "_value_": [
                        "[127.0.0.1]20190807-101502 INFO|38|ok-_watch-watch_tsdbproxy-main tsdbproxy is running",
                        "这是测试数据这是测试数据这是测试数据这是测试数据这是测试数据这是测试数据这是测试数据这是测试数据"
                    ],
                    "data": "127.0.0.1]20190807-101502 INFO|14|log-main /data/bkee/bin/process_watch",
                    "_worldid_": -1
               }
            ],
            "result": true
        }
        """
        return Response(CollectorHandler(collector_config_id=collector_config_id).tail())

    @detail_route(methods=["POST"], url_path="run")
    def run(self, request, collector_config_id=None):
        """
        @api {post} /databus/collectors/$collector_config_id/run/ 订阅按ip下发
        @apiName run_collector
        @apiGroup 10_Collector
        @apiDescription 订阅按ip下发
        @apiParam {Int} collector_config_id 采集项ID
        @apiParam {Int} scope 事件订阅监听的范围
        @apiParam {Int} bk_biz_id 业务ID
        @apiParam {Int} action 操作
        @apiSuccessExample {json} 成功返回:
        {
            "result": true,
            "data": [
                "3978321",
                "3978431"
            ],
            "code": 0,
            "message": ""
        }
        """
        data = self.validated_data
        result = HostCollectorHandler(collector_config_id).run(action=data.get("action"), scope=data.get("scope"))
        return Response(result)

    @detail_route(methods=["GET", "POST"], url_path="authorized_namespaces")
    def authorized_namespaces(self, request, collector_config_id=None):
        handler = CollectorHandler(collector_config_id)
        if request.method == "POST":
            params = self.params_valid(CollectorNamespaceSerializer)
            return Response(handler.authorize_namespace(params["name"]))

        return Response(handler.list_authorized_namespaces())

    @detail_route(methods=["POST"], url_path="start")
    def start(self, request, collector_config_id=None):
        """
        @api {post} /databus/collectors/$collector_config_id/start/ 21_采集项-启动
        @apiName start_collector
        @apiGroup 10_Collector
        @apiDescription 启动采集项
        @apiParam {Int} collector_config_id 采集项ID
        @apiSuccessExample {json} 成功返回:
        {
            "message": "",
            "code": 0,
            "data": "",
            "result": true
        }
        """
        return Response(CollectorHandler.get_instance(collector_config_id).start())

    @detail_route(methods=["POST"], url_path="stop")
    def stop(self, request, collector_config_id=None):
        """
        @api {post} /databus/collectors/$collector_config_id/stop/ 22_采集项-停止
        @apiName stop_collector
        @apiGroup 10_Collector
        @apiDescription 停止采集项
        @apiParam {Int} collector_config_id 采集项 ID
        @apiParamExample {json} 请求样例:
        {
            "is_stop_index_set": True
        }
        @apiSuccessExample {json} 成功返回:
        {
            "message": "",
            "code": 0,
            "data": "",
            "result": true
        }
        """
        data = self.params_valid(CollectorStopSerializer)
        return Response(
            CollectorHandler.get_instance(collector_config_id).stop(
                is_stop_index_set=data.get("is_stop_index_set", True)
            )
        )

    @detail_route(methods=["POST"])
    def etl_preview(self, request, collector_config_id=None):
        """
        @api {post} /databus/collectors/${collector_config_id}/etl_preview/ 31_字段提取-预览提取结果
        @apiName collector_etl_preview
        @apiDescription 字段提取-预览提取结果
        @apiGroup 10_Collector
        @apiParam {String} etl_config 清洗类型（格式化方式）
        @apiParam {Object} etl_params 清洗配置，不同的清洗类型的参数有所不同
        @apiParam {String} etl_params.separator 分隔符，当etl_config=="bk_log_delimiter"时需要传递
        @apiParam {String} etl_params.separator_regexp 正则表达式，当etl_config=="bk_log_regexp"时需要传递
        @apiParam {String} data 日志内容

        @apiSuccess {list} fields 字段列表
        @apiSuccess {Int} fields.field_index 字段顺序
        @apiSuccess {String} fields.field_name 字段名称 (分隔符默认为空)
        @apiSuccess {String} fields.value 值
        @apiParamExample {json} 请求样例:
        {
            "etl_config": "bk_log_text | bk_log_json | bk_log_regexp | bk_log_delimiter",
            "etl_params": {
                "separator": "|"
            },
            "data": "a|b|c"
        }
        @apiSuccessExample {json} 成功返回:
        {

            "message": "",
            "code": 0,
            "data": {
                "fields": [
                    {
                        "field_index": 1,
                        "field_name": "",
                        "value": "a"
                    },
                    {
                        "field_index": 2,
                        "field_name": "",
                        "value": "b"
                    },
                    {
                        "field_index": 3,
                        "field_name": "",
                        "value": "c"
                    }
                ]
            },
            "result": true
        }
        """
        data = self.params_valid(CollectorEtlSerializer)
        collector = CollectorHandler(collector_config_id=collector_config_id).data
        return Response(EtlHandler.etl_preview(**data, collector=collector))

    @detail_route(methods=["POST"])
    def etl_time(self, request, collector_config_id=None):
        """
        @api {post} /databus/collectors/${collector_config_id}/etl_time/ 32_字段提取-时间格式解析
        @apiName collector_etl_time
        @apiDescription 字段提取-时间格式解析
        @apiGroup 10_Collector
        @apiParam {String} time_format 时间格式
        @apiParam {String} data 用户时间字段

        @apiSuccess {String} epoch_millis 转换成ES存储格式
        @apiParamExample {json} 请求样例:
        {
            "time_format": "yyyy-MM-dd HH:mm:ss",
            "time_zone": 8,
            "data": "2006-01-0 15:04:05"
        }
        @apiSuccessExample {json} 成功返回:
        {

            "message": "",
            "code": 0,
            "data": {
                "epoch_millis": 1136185445000,
            },
            "result": true
        }
        """
        data = self.params_valid(CollectorEtlTimeSerializer)
        return Response(EtlHandler.etl_time(**data))

    @detail_route(methods=["POST"])
    def update_or_create_clean_config(self, request, collector_config_id=None):
        """
        @api {post} /databus/collectors/${collector_config_id}/update_or_create_clean_config/ 33_字段提取-更新或创建清洗配置
        @apiName create_collector_clean_config
        @apiDescription 更新或创建清洗配置
        @apiGroup 10_Collector
        @apiParam {String} etl_config 清洗类型（格式化方式）
        @apiParam {String} table_id 结果表名（不需要传前辍）
        @apiParam {Object} etl_params 清洗配置，不同的清洗类型的参数有所不同
        @apiParam {String} etl_params.separator 分隔符，当etl_config=="bk_log_delimiter"时需要传递
        @apiParam {String} etl_params.separator_regexp 正则表达式，当etl_config=="bk_log_regexp"时需要传递
        @apiParam {Bool} etl_params.retain_original_text 是否保留原文
        @apiParam {list} fields 字段列表
        @apiParam {String} fields.field_name 字段名称
        @apiParam {String} [fields.alias_name] 别名
        @apiParam {String} fields.field_type 字段类型
        @apiParam {String} fields.description 字段说明
        @apiParam {Bool} fields.is_analyzed 是否分词
        @apiParam {Bool} fields.is_dimension 是否维度
        @apiParam {Bool} fields.is_time 是否时间字段
        @apiParam {Bool} fields.is_delete 是否删除
        @apiParam {Json} [fields.option] 字段配置
        @apiParam {Int} fields.option.time_zone 时间
        @apiParam {String} fields.option.time_format 时间格式
        @apiParam {Int} storage_cluster_id 存储集群ID
        @apiParam {Int} retention 保留时间
        @apiParam {Int} [clean_template_id] 清洗模板ID；传入ID则应用模板，显式传null则解除关联，不传则继续应用当前关联模板
        @apiParam {Int} [storage_replies] 副本数量
        @apiParam {Int} es_shards es分片数量
        @apiParam {list} view_roles 查看权限
        @apiParam {Boolean} need_assessment 需要评估
        @apiParam {Object} assessment_config 评估配置
        @apiParam {String} assessment_config.log_assessment 单机日志量
        @apiParam {Boolean} assessment_config.need_approval 需要审批
        @apiParam {List} assessment_config.approvals 审批人
        @apiParamExample {json} 请求样例:
        {
            "table_id": "xxx",
            "etl_config": "bk_log_text | bk_log_json | bk_log_regexp | bk_log_delimiter",
            "etl_params": {
                "separator_regexp": "[a-z][0-9]",
                "separator": "|",
                "retain_original_text": true
            },
            "fields": [
              {
                "field_name": "user",
                "alias_name": "",
                "field_type": "long",
                "description": "字段描述",
                "is_analyzed": true,
                "is_dimension": false,
                "is_time": false,
                "is_delete": false,
              },
              {
                "field_name": "report_time",
                "alias_name": "",
                "field_type": "string",
                "description": "字段描述",
                "tag": "metric",
                "is_analyzed": false,
                "is_dimension": false,
                "is_time": true,
                "is_delete": false,
                "option": {
                  "time_zone": 8,
                  "time_format": "yyyy-MM-dd HH:mm:ss"
                }
            ],
            "storage_cluster_id": 3,
            "retention": 1,
            "view_roles": [1,2],
            "need_assessment": true,
            "assessment_config": {
                "log_assessment": "10M",
                "need_approval": true,
                "approvals": ["admin"]
            }
        }
        @apiSuccessExample {json} 成功返回:
        {

            "message": "",
            "code": 0,
            "data": {
            },
            "result": true
        }
        """
        data = self.params_valid(CollectorEtlStorageSerializer)
        etl_handler = EtlHandler.get_instance(collector_config_id)
        collector_handler = CollectorHandler.get_instance(collector_config_id)
        labels = collector_handler.build_scene_labels()
        data["labels"] = labels
        data, can_apply = etl_handler.itsm_pre_hook(data, collector_config_id)
        if not can_apply:
            return Response(data)
        for key in ["need_assessment", "assessment_config"]:
            data.pop(key, None)
        storage_only = data.pop("storage_only", False)
        if storage_only:
            if not hasattr(etl_handler, "patch_update"):
                raise ValidationError(_("当前数据处理引擎不支持仅更新存储配置"))
            result = etl_handler.patch_update(
                storage_cluster_id=data["storage_cluster_id"],
                retention=data["retention"],
                allocation_min_days=data["allocation_min_days"],
                storage_replies=data["storage_replies"],
                es_shards=data["es_shards"],
                sync_result_table=data.get("sync_result_table", False),
                labels=labels,
            )
        else:
            result = etl_handler.update_or_create(**data)
        index_set_id = result.get("index_set_id") or collector_handler.data.index_set_id
        CollectorHandler.sync_scene_tags_to_index_set(index_set_id, labels)
        return Response(result)

    @detail_route(methods=["GET"], url_path="get_data_link_list")
    def get_data_link_list(self, request):
        """
        @api {get} /databus/collectors/get_data_link_list/ 获取数据链路列表
        @apiName get_data_link_list
        @apiGroup 10_Collector
        @apiSuccess {Int} data.data_link_id 数据链路id
        @apiSuccess {Int} data.link_group_name 链路集群名称
        @apiSuccess {Int} data.bk_biz_id 链路允许的业务id
        @apiSuccess {Int} data.kafka_cluster_id kafka集群id
        @apiSuccess {Int} data.transfer_cluster_id transfer集群id
        @apiSuccess {list} data.es_cluster_ids es集群id
        @apiSuccess {Bool} data.is_active 是否启用
        @apiSuccess {String} data.description 描述
        @apiSuccessExample {json} 成功返回:
        {
            "message": "",
            "code": 0,
            "data": [{
                "data_link_id": 1,
                "link_group_name": "默认",
                "bk_biz_id": 0,
                "kafka_cluster_id": "kafka_01",
                "transfer_cluster_id": "transfer_01",
                "es_cluster_id": ["es_01", "es_02"],
                "is_active": true,
                "description": ""
            }],
            "result": true
        }
        """
        data = self.params_valid(CollectorDataLinkListSerializer)
        return Response(DataLinkHandler().list(data))

    @detail_route(methods=["POST"], url_path="regex_debug")
    def regex_debug(self, request, collector_config_id=None):
        """
        @api {get} /databus/collectors/${collector_config_id}/regex_debug/ 采集配置-行首正则调试
        @apiName collector_regex_debug
        @apiDescription 采集配置-行首正则调试
        @apiGroup 10_Collector
        @apiParam {String} log_sample 日志样例
        @apiParam {String} multiline_pattern 行首正则表达式
        @apiParamExample {json} 请求样例:
        {
            "log_sample": "xxx",
            "multiline_pattern": "xxx"
        }
        @apiSuccessExample {json} 成功返回:
        {

            "message": "",
            "code": 0,
            "data": {
                "log_sample": "xxx",
                "multiline_pattern": "xxx",
                "match_lines": 3
            },
            "result": true
        }
        """
        data = self.params_valid(CollectorRegexDebugSerializer)
        return Response(CollectorHandler().regex_debug(data))

    @list_route(methods=["post"])
    def only_create(self, request):
        """
        @api {post} /databus/collectors/only_create 采集项-只创建配置
        @apiName only_create_collector_model
        @apiDescription 创建采集项
        @apiGroup 10_Collector
        @apiParam {Int} bk_biz_id 所属业务
        @apiParam {String} collector_scenario_id 日志类型 可选字段`row, section, win_event`
        @apiParam {String} collector_config_name 采集项名称
        @apiParam {Int} data_link_id 数据链路id
        @apiParam {String} category_id 数据分类 GlobalsConfig.category读取
        @apiParam {String}  target_object_type 对象类型，目前固定为 HOST
        @apiParam {String}  target_node_type 节点类型 动态：TOPO  静态：INSTANCE
        @apiParam {Array[Dict]} target 已选目标
        @apiParam {Array(json)}  target_nodes 采集目标
        @apiParam {Int} target_nodes.id 服务实例id （暂时没用到）
        @apiParam {Int} target_nodes.bk_inst_id 节点实例id (动态)
        @apiParam {String} target_nodes.bk_obj_id 节点对象id （动态）
        @apiParam {String} target_nodes.ip 主机实例ip （静态）
        @apiParam {String} target_nodes.bk_host_id 主机ID （静态）
        @apiParam {Int} target_nodes.bk_cloud_id 蓝鲸云区域id （静态）
        @apiParam {Int} target_nodes.bk_supplier_id 供应商id （静态）
        @apiParam {String} data_encoding 日志字符集 可选字段`UTF-8, GBK`
        @apiParam {String} bk_data_name 存储索引名
        @apiParam {String} description 备注说明
        @apiParam {json} params 插件参数（日志路径、过滤方式等）
        @apiParam {Array} params.paths 日志路径
        @apiParam {json} params.conditions 过滤方式
        @apiParam {String} params.conditions.type 过滤方式类型 可选字段 `match, separator`
        @apiParam {String} params.conditions.match_type 过滤方式 可选字段 `include, exclude`
        @apiParam {String} params.conditions.match_content 过滤内容
        @apiParam {String} params.conditions.separator 分隔符
        @apiParam {String} params.conditions.separator_filters 分隔符过滤条件
        @apiParamExample {json} 请求样例:
        {
            "bk_biz_id": 706,
            "collector_config_name": "采集项名称",
            "collector_config_name_en": "采集项英文名",
            "data_link_id": 1
            "collector_scenario_id": "line",
            "category_id": "application",
            "target_object_type": "HOST",
            "target_node_type": "TOPO",
            "target_nodes": [
                {
                   "id": 12
                },
                {
                    "bk_inst_id": 33,   // 节点实例ID
                    "bk_obj_id": "module",  // 节点对象ID
                },
                    "bk_supplier_id": 0,
                }
            ],
            "data_encoding": "UTF-8",
            "description": "这是一个描述",
            "params": {
                "paths": ["/log/abc"],
                "conditions": {
                    "type": "match",
                    "match_type": "include",
                    "match_content": "delete",
                    "separator": "|",
                    "separator_filters": [
                        {
                            "fieldindex": 1,
                            "word": "",
                            "op": "=",
                            "logic_op": "and"
                        }
                    ]
                },
                multiline_pattern: ""
                multiline_max_lines: 10
                multiline_timeout: 60
            },
        }
        @apiSuccess {Int} collector_config_id 采集配置ID
        @apiSuccess {Int} collector_config_name 采集配置名称
        @apiSuccessExample {json} 成功返回:
        {

            "message": "",
            "code": 0,
            "data": {
                "collector_config_id": 1,
                "collector_config_name": "采集项名称",
            },
            "result": true
        }
        """
        data = self.params_valid(CollectorCreateSerializer)
        return Response(HostCollectorHandler().only_create_or_update_model(data))

    @detail_route(methods=["post"])
    def only_update(self, request, *args, collector_config_id=None, **kwargs):
        """
        @api {post} /databus/collectors/$collector_config_id/only_update 采集项-只更新配置
        @apiName only_update_collector_model
        @apiDescription 更新采集项
        @apiGroup 10_Collector
        @apiParam {Int} bk_biz_id 所属业务
        @apiParam {String} collector_scenario_id 日志类型 可选字段`row, section, win_event`
        @apiParam {String} collector_config_name 采集项名称
        @apiParam {Int} data_link_id 数据链路id
        @apiParam {String} category_id 数据分类 GlobalsConfig.category读取
        @apiParam {String}  target_object_type 对象类型，目前固定为 HOST
        @apiParam {String}  target_node_type 节点类型 动态：TOPO  静态：INSTANCE
        @apiParam {Array[Dict]} target 已选目标
        @apiParam {Array(json)}  target_nodes 采集目标
        @apiParam {Int} target_nodes.id 服务实例id （暂时没用到）
        @apiParam {Int} target_nodes.bk_inst_id 节点实例id (动态)
        @apiParam {String} target_nodes.bk_obj_id 节点对象id （动态）
        @apiParam {String} target_nodes.ip 主机实例ip （静态）
        @apiParam {Int} target_nodes.bk_cloud_id 蓝鲸云区域id （静态）
        @apiParam {Int} target_nodes.bk_supplier_id 供应商id （静态）
        @apiParam {String} target_nodes.bk_host_id 主机ID （静态）
        @apiParam {String} data_encoding 日志字符集 可选字段`UTF-8, GBK`
        @apiParam {String} bk_data_name 存储索引名
        @apiParam {String} description 备注说明
        @apiParam {json} params 插件参数（日志路径、过滤方式等）
        @apiParam {Array} params.paths 日志路径
        @apiParam {json} params.conditions 过滤方式
        @apiParam {String} params.conditions.type 过滤方式类型 可选字段 `match, separator`
        @apiParam {String} params.conditions.match_type 过滤方式 可选字段 `include, exclude`
        @apiParam {String} params.conditions.match_content 过滤内容
        @apiParam {String} params.conditions.separator 分隔符
        @apiParam {String} params.conditions.separator_filters 分隔符过滤条件
        @apiParamExample {json} 请求样例:
        {
            "bk_biz_id": 706,
            "collector_config_name": "采集项名称",
            "collector_config_name_en": "采集项英文名",
            "data_link_id": 1
            "collector_scenario_id": "line",
            "category_id": "application",
            "target_object_type": "HOST",
            "target_node_type": "TOPO",
            "target_nodes": [
                {
                   "id": 12
                },
                {
                    "bk_inst_id": 33,   // 节点实例ID
                    "bk_obj_id": "module",  // 节点对象ID
                },
                    "bk_supplier_id": 0,
                }
            ],
            "data_encoding": "UTF-8",
            "description": "这是一个描述",
            "params": {
                "paths": ["/log/abc"],
                "conditions": {
                    "type": "match",
                    "match_type": "include",
                    "match_content": "delete",
                    "separator": "|",
                    "separator_filters": [
                        {
                            "fieldindex": 1,
                            "word": "",
                            "op": "=",
                            "logic_op": "and"
                        }
                    ]
                },
                multiline_pattern: ""
                multiline_max_lines: 10
                multiline_timeout: 60
            },
        }
        @apiSuccess {Int} collector_config_id 采集配置ID
        @apiSuccess {Int} collector_config_name 采集配置名称
        @apiSuccessExample {json} 成功返回:
        {

            "message": "",
            "code": 0,
            "data": {
                "collector_config_id": 1,
                "collector_config_name": "采集项名称",
            },
            "result": true
        }
        """
        data = self.params_valid(CollectorUpdateSerializer)
        return Response(HostCollectorHandler(collector_config_id=collector_config_id).only_create_or_update_model(data))

    @detail_route(methods=["GET"], url_path="indices_info")
    def indices_info(self, request, *args, collector_config_id, **kwargs):
        """
        @api {post} /databus/collectors/$collector_config_id/indices_info 采集项-物理索引
        @apiName indices_info
        @apiDescription 采集项物理存储信息。行结构与存储类型无关：ES 返回物理索引，
        Doris 返回物理表分区（无分区时返回一条物理表记录），调用方无需区分 storage_type。
        @apiGroup 10_Collector
        @apiSuccess {String} index 物理存储单元名称，ES 为索引名，Doris 为分区名或物理表名
        @apiSuccess {String} health 健康状态 red green yellow --
        @apiSuccess {String} status 状态 open unavailable unknown
        @apiSuccess {String} pri 主分片数量，Doris 无等价字段返回 --
        @apiSuccess {String} rep 副本数量，Doris 无等价字段返回 --
        @apiSuccess {String} docs.count 文档数量，Doris 为分区行数
        @apiSuccess {String} docs.deleted 删除文档数量，Doris 无等价字段返回 --
        @apiSuccess {String} store.size 储存大小 Byte
        @apiSuccess {String} pri.store.size 主分片储存大小 Byte，Doris 无等价字段返回 --
        @apiSuccessExample {json} 成功返回:
        {
            "result": true,
            "data": [
                {
                "health": "green",
                "status": "open",
                "index": "215_bklog_local_test_2020",
                "uuid": "MdsmaswLQeOfo_ql1LLQdg",
                "pri": "5",
                "rep": "1",
                "docs.count": "0",
                "docs.deleted": "0",
                "store.size": "2610",
                "pri.store.size": "1305"
            }
            ],
            "code": 0,
            "message": ""
        }
        """
        return Response(CollectorHandler(collector_config_id).indices_info())

    @list_route(methods=["GET"])
    def list_collectors_by_host(self, request):
        """
        @api {GET} /databus/collectors/list_collectors_by_host/ 获取主机采集项列表
        @apiName databus_collectors_list_collectors_by_host
        @apiGroup 10_Collector
        @apiParam {String} [bk_host_innerip] 内网IP
        @apiParam {Number} [bk_cloud_id] 云区域ID
        @apiParam {Number} [bk_host_id] CMDB主机ID
        @apiParam {Number} [bk_biz_id] 业务ID
        @apiSuccessExample {json} 成功返回:
        [
            {
                collector_config_id: 817,
                collector_config_name: "采集项名称",
                collector_scenario_id: 接入场景，
                index_set_id: 索引集ID，
                description： 描述
            }
        ]
        """
        data = self.params_valid(ListCollectorsByHostSerializer)
        return Response(HostCollectorHandler().list_collectors_by_host(data))

    @detail_route(methods=["GET"])
    def clean_stash(self, request, *args, collector_config_id=None, **kwarg):
        """
        @api {GET} /databus/collectors/$collector_config_id/clean_stash 获取采集项清洗缓存
        @apiName databus_collectors_clean_stash
        @apiGroup 10_Collector
        @apiSuccessExample {json} 成功返回(有数据)
        {
            "result":true,
            "data":{
                "collector_config_id":1,
                "clean_template_id": 1,
                "clean_type":"bk_log_text",
                "bk_biz_id": 0,
                "etl_params":{
                    "retain_original_text":true,
                    "separator":" "
                },
                "etl_fields":[
                    {
                        "field_name":"user",
                        "alias_name":"",
                        "field_type":"long",
                        "description":"字段描述",
                        "is_analyzed":true,
                        "is_dimension":false,
                        "is_time":false,
                        "is_delete":false
                    },
                    {
                        "field_name":"report_time",
                        "alias_name":"",
                        "field_type":"string",
                        "description":"字段描述",
                        "tag":"metric",
                        "is_analyzed":false,
                        "is_dimension":false,
                        "is_time":true,
                        "is_delete":false,
                        "option":{
                            "time_zone":8,
                            "time_format":"yyyy-MM-dd HH:mm:ss"
                        }
                    }
                ]
            },
            "code":0,
            "message":""
        }
        @apiSuccessExample {json} 成功返回(空)
        {
            "result": true,
            "data": null,
            "code": 0,
            "message": ""
        }
        """
        return Response(CollectorHandler(collector_config_id=collector_config_id).get_clean_stash())

    @detail_route(methods=["POST"])
    def create_clean_stash(self, request, *args, collector_config_id=None, **kwarg):
        """
        @api {POST} /databus/collectors/$collector_config_id/create_clean_stash 更新采集项清洗缓存
        @apiName databus_collectors_create_clean_stash
        @apiGroup 10_Collector
        @apiParam {Int} [clean_template_id] 清洗模板ID；未应用模板时传null或不传
        @apiParamExample {json} 成功请求
        {
            "bk_biz_id": 0,
            "clean_template_id": 1,
            "clean_type":"bk_log_text",
            "etl_params":{
                "retain_original_text":true,
                "separator":" "
            },
            "etl_fields":[
                {
                    "field_name":"user",
                    "alias_name":"",
                    "field_type":"long",
                    "description":"字段描述",
                    "is_analyzed":true,
                    "is_dimension":false,
                    "is_time":false,
                    "is_delete":false
                },
                {
                    "field_name":"report_time",
                    "alias_name":"",
                    "field_type":"string",
                    "description":"字段描述",
                    "tag":"metric",
                    "is_analyzed":false,
                    "is_dimension":false,
                    "is_time":true,
                    "is_delete":false,
                    "option":{
                        "time_zone":8,
                        "time_format":"yyyy-MM-dd HH:mm:ss"
                    }
                }
            ]
        }
        @apiSuccessExample {json} 成功返回
        {
            "message": "",
            "code": 0,
            "data": {
                "clean_stash_id": 1
            },
            "result": true
        }
        """
        data = self.params_valid(CleanStashSerializer)
        return Response(CollectorHandler(collector_config_id=collector_config_id).create_clean_stash(params=data))

    @insert_permission_field(
        id_field=lambda d: d["collector_config_id"],
        data_field=lambda d: d,
        actions=[ActionEnum.VIEW_COLLECTION, ActionEnum.MANAGE_COLLECTION],
        resource_meta=ResourceEnum.COLLECTION,
    )
    @insert_permission_field(
        id_field=lambda d: d["index_set_id"],
        data_field=lambda d: d,
        actions=[ActionEnum.SEARCH_LOG],
        resource_meta=ResourceEnum.INDICES,
    )
    @list_route(methods=["GET"])
    def list_collectors(self, request, *args, **kwargs):
        """
        @api {get} /databus/collectors/list_collectors/ 34_采集项-获取列表(可不带分页参数)
        @apiName dababus_list_collector
        @apiGroup 10_Collector
        @apiDescription 采集项列表，运行状态通过异步接口获取，可不带分页参数
        @apiParam {Int} bk_biz_id 业务ID
        @apiParam {String} keyword 搜索关键字
        @apiParam {Int} have_table_id 是否过滤掉未完成的采集项（table_id为空）
        @apiSuccess {Array} results 返回结果
        @apiSuccess {Int} results.collector_config_id 采集项ID
        @apiSuccess {Int} results.collector_config_name 采集项名称
        @apiSuccess {String} results.collector_scenario_id 类型id
        @apiSuccess {String} results.collector_scenario_name 类型名称
        @apiSuccess {String} results.category_id 分类ID
        @apiSuccess {String} results.category_name 分类名称
        @apiSuccess {Bool} results.is_active 是否可用
        @apiSuccess {String} results.description 描述
        @apiSuccess {String} results.created_by 创建人
        @apiSuccess {String} results.created_at 创建时间
        @apiSuccess {Boolean} results.create_clean_able 是否可创建基础清洗
        @apiSuccess {List} results.bkdata_index_set_ids 采集对应的高级清洗索引集id列表
        @apiSuccessExample {json} 成功返回:
        {
        "result": true,
        "data": [
            {
                "collector_config_id": 1,
                "collector_scenario_name": "行日志文件",
                "category_name": "操作系统",
                "target_nodes": [
                    {
                        "bk_inst_id": 2000000992,
                        "bk_obj_id": "module"
                    }
                ],
                "task_id_list": [
                    "3469542"
                ],
                "target_subscription_diff": [],
                "create_clean_able": true,
                "bkdata_index_set_ids": [],
                "created_at": "2021-07-20 12:07:25",
                "created_by": "test",
                "updated_at": "2021-08-02 16:38:26",
                "updated_by": "test",
                "is_deleted": false,
                "deleted_at": null,
                "deleted_by": null,
                "collector_config_name": "test",
                "bk_app_code": "bk_log_search",
                "collector_scenario_id": "row",
                "bk_biz_id": 215,
                "category_id": "os",
                "target_object_type": "HOST",
                "target_node_type": "TOPO",
                "description": "test",
                "is_active": true,
                "data_link_id": 0,
                "bk_data_id": 525452,
                "bk_data_name": null,
                "table_id": "215_bklog.test",
                "etl_config": "bk_log_text",
                "subscription_id": 3420,
                "bkdata_data_id": null,
                "index_set_id": 1,
                "data_encoding": "UTF-8",
                "params": "{}",
                "itsm_ticket_sn": null,
                "itsm_ticket_status": "not_apply",
                "can_use_independent_es_cluster": true,
                "collector_package_count": 10,
                "collector_output_format": null,
                "collector_config_overlay": null,
                "storage_shards_nums": 3,
                "storage_shards_size": 30,
                "storage_replies": 1,
                "bkdata_data_id_sync_times": 0,
                "collector_config_name_en": "test"
            }
        ],
        "code": 0,
        "message": ""
        }
        """
        if request.GET.get("space_uid", ""):
            request.GET["bk_biz_id"] = space_uid_to_bk_biz_id(request.GET["space_uid"])

        response = super().list(request, *args, **kwargs)
        response.data = CollectorHandler.add_cluster_info(response.data)
        response.data = CollectorHandler.add_tags_info(response.data)
        return response

    @detail_route(methods=["POST"], url_path="close_clean")
    def close_clean(self, request, collector_config_id=None, *args, **kwargs):
        """
        @api {POST} /databus/collectors/${collector_config_id}/close_clean/ 35_采集项-关闭清洗
        @apiName databus_collectors_close_clean
        @apiGroup 10_Collector
        @apiParam {int} collector_config_id 采集项id
        @apiSuccessExample {json} 成功返回
        {
            "message": "",
            "code": 0,
            "data": {
                "collector_config_id": 1
            },
            "result": true
        }
        """
        etl_handler = EtlHandler.get_instance(collector_config_id)
        return Response(etl_handler.close_clean())

    @list_route(methods=["POST"])
    def custom_create(self, request):
        """
        @api {post} /databus/collectors/custom_create/ 自定义上报-创建自定义采集配置
        @apiName create_custom
        @apiDescription 创建自定义配置
        @apiGroup 10_Collector
        @apiParam {Int} bk_biz_id 所属业务
        @apiParam {String} collector_config_name 采集项名称
        @apiParam {String} collector_config_name_en 采集项名称英文名
        @apiParam {String} custom_type 自定义类型从global_config获取
        @apiParam {Int} data_link_id 数据链路id
        @apiParam {Int} storage_cluster_id 存储集群ID
        @apiParam {Int} retention 保留时间
        @apiParam {Int} allocation_min_days 冷热数据时间
        @apiParam {Int} es_shards es分片数量
        @apiParam {Int} [storage_replies] 副本数量
        @apiParam {String} category_id 数据分类 GlobalsConfig.category读取
        @apiParam {String} description 备注说明
        @apiParam {List} [owners] 授权用户列表，为其授予采集项、索引集权限与所属业务的业务访问权限
        @apiParamExample {json} 请求样例:
        {
            "bk_biz_id": 2,
            "collector_config_name": "xxxxx",
            "collector_config_name_en": "xxx,
            "data_link_id": 1,
            "description": "xxxx",
            "custom_type": "log",
            "category_id": "xx",
            "storage_cluster_id": 3,
            "retention": 1,
            "es_shards": 1,
            "storage_replies": 1,
            "allocation_min_days":  1,
            "owners": ["admin", "user1"]
        }
        @apiSuccessExample {json} 成功返回:
        {

            "message": "",
            "code": 0,

            "data": {
                "collector_config_id": 1,
                "index_set_id": 1,
                "bk_data_id": 12
            },
            "result": true
        }
        """
        data = self.params_valid(CustomCreateSerializer)
        auth_info = Permission.get_auth_info(request, raise_exception=False)
        if auth_info:
            data["bk_app_code"] = auth_info["bk_app_code"]
        data.pop("space_uid", "")  # 移除space_uid，在serializer已经转换为了bk_biz_id
        return Response(CollectorHandler().custom_create(**data))

    @detail_route(methods=["POST"])
    def add_trpc_tag(self, request, collector_config_id):
        """为存量自定义上报补充 tRPC 标签，不更新采集或存储配置。"""
        return Response(CollectorHandler.add_trpc_tag(collector_config_id))

    @detail_route(methods=["POST"])
    def custom_update(self, request, collector_config_id):
        """
        @api {post} /databus/collectors/${collector_config_id}/custom_update/ 自定义上报-更新自定义采集配置
        @apiName update_custom
        @apiDescription 创建自定义配置
        @apiGroup 10_Collector
        @apiParam {String} collector_config_name 采集项名称
        @apiParam {String} category_id 数据分类 GlobalsConfig.category读取
        @apiParam {String} description 备注说明
        @apiParam {Int} storage_cluster_id 存储集群ID
        @apiParam {Int} retention 保留时间
        @apiParam {Int} allocation_min_days 冷热数据时间
        @apiParam {Int} es_shards es分片数量
        @apiParam {Int} [storage_replies] 副本数量
        @apiParam {List} [owners] 授权用户列表，为其授予采集项、索引集权限与所属业务的业务访问权限，仅新增不回收
        @apiParamExample {json} 请求样例:
        {
            "collector_config_name": "xxxxx",
            "description": "xxxx",
            "category_id": "xx",
            "storage_cluster_id": 3,
            "retention": 1,
            "storage_replies": 1,
            "es_shards":  1,
            "allocation_min_days":  1,
            "owners": ["admin", "user1"]
        }
        @apiSuccessExample {json} 成功返回:
        {
            "message": "",
            "code": 0,
            "data": {
            },
            "result": true
        }
        """
        data = self.params_valid(CustomUpdateSerializer)
        return Response(CollectorHandler.get_instance(collector_config_id).custom_update(**data))

    @list_route(methods=["GET"], url_path="pre_check")
    def pre_check(self, request):
        """
        @api {get} /databus/collectors/pre_check/ 预检查创建采集项的参数
        @apiName pre_check
        @apiDescription 预检查采集项英文名是否可以使用
        @apiGroup 10_Collector
        @apiParam {Int} bk_biz_id 所属业务ID
        @apiParam {String} collector_config_name_en 采集项英文名
        @apiSuccess {bool} data.allowed 如果英文名不存在, 则返回True, 反之返回False
        @apiSuccessExample {json} 成功返回:
        {
            "message": "",
            "code": 0,
            "data": {
                "allowed": True,
            },
            "result": true
        }
        """
        data = self.params_valid(PreCheckSerializer)
        return Response(CollectorHandler().pre_check(data))

    @list_route(methods=["POST"], url_path="switch_bcs_collector_storage")
    def switch_bcs_collector_storage(self, request):
        """
        @api {get} /databus/collectors/switch_bcs_collector_storage/ 切换存储集群
        @apiName switch_bcs_collector_storage
        @apiDescription 根据项目ID切换存量&增量存储集群
        @apiGroup 10_Collector
        @apiParam {Int} bk_biz_id 所属业务ID
        @apiParam {Int} space_uid 所属空间唯一标识
        @apiParam {Int} storage_cluster_id 存储集群ID
        """
        auth_info = Permission.get_auth_info(request, raise_exception=False)
        if not auth_info:
            raise BkJwtVerifyException()
        data = self.params_valid(SwitchBCSCollectorStorageSerializer)
        from apps.log_databus.tasks.collector import switch_bcs_collector_storage

        switch_bcs_collector_storage.delay(
            bk_biz_id=data["bk_biz_id"],
            bcs_cluster_id=data["bcs_cluster_id"],
            storage_cluster_id=data["storage_cluster_id"],
            bk_app_code=auth_info["bk_app_code"],
        )
        return Response({"status": "success"})

    @list_route(methods=["GET"], url_path="list_bcs_collector")
    def list_bcs_collector(self, request):
        auth_info = Permission.get_auth_info(request, raise_exception=False)
        if not auth_info:
            raise BkJwtVerifyException()
        data = self.params_valid(ListBCSCollectorSerializer)
        return Response(
            K8sCollectorHandler().list_bcs_collector(
                bcs_cluster_id=data["bcs_cluster_id"],
                bk_biz_id=data.get("bk_biz_id"),
                bk_app_code=auth_info["bk_app_code"],
            )
        )

    @list_route(methods=["GET"], url_path="get_bcs_collector_storage")
    def get_bcs_collector_storage(self, request):
        auth_info = Permission.get_auth_info(request, raise_exception=False)
        if not auth_info:
            raise BkJwtVerifyException()
        data = self.params_valid(GetBCSCollectorStorageSerializer)
        return Response(
            K8sCollectorHandler().get_bcs_collector_storage(
                bcs_cluster_id=data["bcs_cluster_id"],
                bk_biz_id=data.get("bk_biz_id"),
            )
        )

    @list_route(methods=["GET"], url_path="list_bcs_collector_without_rule")
    def list_bcs_collector_without_rule(self, request):
        auth_info = Permission.get_auth_info(request, raise_exception=False)
        if not auth_info:
            raise BkJwtVerifyException()
        data = self.params_valid(ListBCSCollectorWithoutRuleSerializer)
        return Response(
            K8sCollectorHandler.list_bcs_collector_without_rule(
                bcs_cluster_id=data["bcs_cluster_id"],
                bk_biz_id=data.get("bk_biz_id"),
            )
        )

    @list_route(methods=["POST"], url_path="create_bcs_collector")
    def create_bcs_collector(self, request):
        app_code = self._get_verified_bcs_app(request)
        data = self.params_valid(BCSCollectorSerializer)
        handler = K8sCollectorHandler()
        result = handler.create_bcs_container_config(data=data, bk_app_code=app_code)
        handler.sync_bcs_container_bkdata_id(result)
        handler.sync_bcs_container_task(result)
        return Response(result)

    @detail_route(methods=["POST"], url_path="update_bcs_collector")
    def update_bcs_collector(self, request, collector_config_id=None):
        data = self.params_valid(BCSCollectorSerializer)
        rule_id = int(collector_config_id)
        app_code = self._check_bcs_rule_access(request, rule_id, target=data)
        return Response(
            K8sCollectorHandler().update_bcs_container_config(data=data, rule_id=rule_id, bk_app_code=app_code)
        )

    @staticmethod
    def _get_verified_bcs_app(request):
        app = getattr(request, "app", None)
        if not getattr(app, "verified", False) or not app.bk_app_code:
            raise BkJwtVerifyException()
        return app.bk_app_code

    def _check_bcs_rule_access(self, request, rule_id, target=None):
        app_code = self._get_verified_bcs_app(request)
        if rule_id <= 0:
            raise ValidationError(_("采集规则编号无效"))

        collectors = CollectorConfig.objects.filter(rule_id=rule_id)
        rule = BcsRule.objects.filter(pk=rule_id).first()
        if rule is None and target is None and not collectors.exists():
            # Preserve the existing no-op for an already removed rule.
            return app_code
        if rule is None:
            raise PermissionDenied(_("采集规则归属无法确认"))

        # A collector created before this rule belongs to an earlier use of its ID.
        if collectors.filter(created_at__lt=rule.created_at).exists():
            raise PermissionDenied(_("采集规则与子采集项归属不一致"))

        if rule.bk_app_code:
            owner_app, biz_id, cluster_id = rule.bk_app_code, rule.bk_biz_id, rule.bcs_cluster_id
            if collectors.exclude(bk_app_code=owner_app, bk_biz_id=biz_id, bcs_cluster_id=cluster_id).exists():
                raise PermissionDenied(_("采集规则与子采集项归属不一致"))
        else:
            # Older rules stored their owner on the child collectors only.
            scope_fields = ("bk_app_code", "bk_biz_id", "bcs_cluster_id")
            owners = list(collectors.order_by().values_list(*scope_fields).distinct()[:2])
            if not owners:
                previous_collectors = CollectorConfig.origin_objects.filter(
                    rule_id=rule_id, created_at__gte=rule.created_at, is_deleted=True
                )
                owners = list(previous_collectors.order_by().values_list(*scope_fields).distinct()[:2])
            if len(owners) != 1:
                raise PermissionDenied(_("采集规则归属无法确认"))
            owner_app, biz_id, cluster_id = owners[0]

        if owner_app != app_code:
            raise PermissionDenied(_("采集规则不属于调用方应用"))
        if target is not None and (rule.bcs_project_id, biz_id, cluster_id) != (
            target["project_id"],
            target["bk_biz_id"],
            target["bcs_cluster_id"],
        ):
            raise PermissionDenied(_("采集规则不属于目标项目和集群"))
        return app_code

    @detail_route(methods=["POST"], url_path="retry_bcs_collector")
    def retry_bcs_collector(self, request, collector_config_id=None):
        rule_id = int(collector_config_id)
        self._check_bcs_rule_access(request, rule_id)
        return Response(K8sCollectorHandler().retry_bcs_config(rule_id=rule_id))

    @detail_route(methods=["DELETE"], url_path="delete_bcs_collector")
    def delete_bcs_collector(self, request, collector_config_id=None):
        rule_id = int(collector_config_id)
        self._check_bcs_rule_access(request, rule_id)
        return Response(K8sCollectorHandler().delete_bcs_config(rule_id=rule_id))

    @detail_route(methods=["POST"], url_path="start_bcs_collector")
    def start_bcs_collector(self, request, collector_config_id=None):
        rule_id = int(collector_config_id)
        self._check_bcs_rule_access(request, rule_id)
        return Response(K8sCollectorHandler().start_bcs_config(rule_id=rule_id))

    @detail_route(methods=["POST"], url_path="stop_bcs_collector")
    def stop_bcs_collector(self, request, collector_config_id=None):
        rule_id = int(collector_config_id)
        self._check_bcs_rule_access(request, rule_id)
        return Response(K8sCollectorHandler().stop_bcs_config(rule_id=rule_id))

    @list_route(methods=["GET"], url_path="list_bcs_clusters")
    def list_bcs_clusters(self, request):
        bk_biz_id = request.GET.get("bk_biz_id")
        return Response(K8sCollectorHandler().list_bcs_clusters(bk_biz_id=bk_biz_id))

    @list_route(methods=["GET"], url_path="list_workload_type")
    def list_workload_type(self, request):
        return Response(K8sCollectorHandler().list_workload_type())

    @list_route(methods=["GET"], url_path="list_namespace")
    def list_namespace(self, request):
        bcs_cluster_id = request.GET.get("bcs_cluster_id")
        bk_biz_id = request.GET.get("bk_biz_id")
        return Response(K8sCollectorHandler().list_namespace(bk_biz_id=bk_biz_id, bcs_cluster_id=bcs_cluster_id))

    @list_route(methods=["GET"], url_path="list_topo")
    def list_topo(self, request):
        topo_type = request.GET.get("type")
        bk_biz_id = request.GET.get("bk_biz_id")
        bcs_cluster_id = request.GET.get("bcs_cluster_id")
        namespace = request.GET.get("namespace", "")
        namespaces_exclude = request.GET.get("namespaces_exclude", "")
        return Response(
            K8sCollectorHandler().list_topo(
                topo_type=topo_type,
                bk_biz_id=bk_biz_id,
                bcs_cluster_id=bcs_cluster_id,
                namespace=namespace,
                namespaces_exclude=namespaces_exclude,
            )
        )

    @list_route(methods=["GET"], url_path="get_labels")
    def get_labels(self, request):
        topo_type = request.GET.get("type")
        bcs_cluster_id = request.GET.get("bcs_cluster_id")
        namespace = request.GET.get("namespace")
        name = request.GET.get("name")
        return Response(
            K8sCollectorHandler().get_labels(
                topo_type=topo_type, bcs_cluster_id=bcs_cluster_id, namespace=namespace, name=name
            )
        )

    @list_route(methods=["POST"], url_path="preview_containers")
    def preview_containers(self, request):
        """
        @api {post} /databus/collectors/preview_containers/ 容器采集目标预览
        @apiName preview_containers
        @apiDescription 容器采集目标预览
        @apiGroup 10_Collector
        @apiParam {Int} bk_biz_id 所属业务
        @apiParam {Int} bcs_cluster_id 集群ID
        @apiParam {String} type 拓扑类型，可选 node/pod
        @apiParam {List[String]} namespaces 命名空间列表，传空代表全部
        @apiParam {Object} label_selector 标签选择器
        @apiParam {Object} container 容器过滤条件 (topo_type = node 时不生效)
        @apiParam {String} container.workload_type 容器过滤条件 - 工作负载类型
        @apiParam {String} container.workload_name 容器过滤条件 - 工作负载名称
        @apiParam {String} container.container_name 容器过滤条件 - 容器名
        @apiParamExample {json} 请求样例:
        {
            "bk_biz_id": 2,
            "bcs_cluster_id": "BCS-12345",
            "type": "topo",
            "namespaces": ["a", "b", "c"],
            "label_selector": {
                "match_expressions": [],
                "match_labels": [{"key": "app", "value": "kube-prometheus-stack-operator", "operator": "="}]
            },
            "container": {
                "workload_type": "Deployment",
                "workload_name": "^bk-log-",
                "container_name": "abcd"
            }
        }
        @apiSuccessExample {json} 成功返回:
        {

            "message": "",
            "code": 0,
            "data": [
                {
                    "group": "label1 = value1",
                    "total": 110,
                    "items": [
                        "a/b/c1",
                        "a/b/c2"
                    ]
                }
            ],
            "result": true
        }
        """
        data = self.params_valid(PreviewContainersSerializer)
        return Response(
            K8sCollectorHandler().preview_containers(
                topo_type=data["type"],
                bk_biz_id=data["bk_biz_id"],
                bcs_cluster_id=data["bcs_cluster_id"],
                namespaces=data.get("namespaces", []),
                namespaces_exclude=data.get("namespaces_exclude", []),
                label_selector=data.get("label_selector"),
                annotation_selector=data.get("annotation_selector"),
                container=data.get("container"),
            )
        )

    @list_route(methods=["GET"], url_path="get_workload")
    def get_workload(self, request):
        workload_type = request.GET.get("type")
        bcs_cluster_id = request.GET.get("bcs_cluster_id")
        namespace = request.GET.get("namespace", "")
        namespaces_exclude = request.GET.get("namespaces_exclude", "")
        bk_biz_id = request.GET.get("bk_biz_id")
        return Response(
            K8sCollectorHandler().get_workload(
                workload_type=workload_type,
                bcs_cluster_id=bcs_cluster_id,
                namespace=namespace,
                namespaces_exclude=namespaces_exclude,
                bk_biz_id=bk_biz_id,
            )
        )

    @list_route(methods=["POST"], url_path="validate_container_config_yaml")
    def validate_container_config_yaml(self, request):
        data = self.params_valid(ValidateContainerCollectorYamlSerializer)
        return Response(
            K8sCollectorHandler().validate_container_config_yaml(
                data["bk_biz_id"], data["bcs_cluster_id"], data["yaml_config"]
            )
        )

    @list_route(methods=["POST"])
    def fast_create(self, request):
        """
        @api {post} /databus/collectors/fast_create/ 简易创建采集配置
        @apiName fast_create
        @apiDescription 简易创建采集项配置
        @apiGroup 10_Collector
        @apiParam {Int} bk_biz_id 所属业务
        @apiParam {String} collector_config_name 采集项名称
        @apiParam {String} collector_config_name_en 采集项名称英文名
        @apiParam {String} collector_scenario_id 场景ID row,section,wineventlog,custom
        @apiParam {Int} storage_cluster_id 存储集群ID
        @apiParam {String} category_id 数据分类 GlobalsConfig.category读取
        @apiParam {String}  target_object_type 对象类型，目前固定为 HOST
        @apiParam {String}  target_node_type 节点类型 动态：TOPO  静态：INSTANCE
        @apiParam {Array[Dict]} target 已选目标
        @apiParam {Array(json)}  target_nodes 采集目标
        @apiParam {Int} target_nodes.id 服务实例id （暂时没用到）
        @apiParam {Int} target_nodes.bk_inst_id 节点实例id (动态)
        @apiParam {String} target_nodes.bk_obj_id 节点对象id （动态）
        @apiParam {String} target_nodes.ip 主机实例ip （静态）
        @apiParam {Int} target_nodes.bk_cloud_id 蓝鲸云区域id （静态）
        @apiParam {Int} target_nodes.bk_supplier_id 供应商id （静态）
        @apiParam {String} target_nodes.bk_host_id 主机ID （静态）
        @apiParam {String} etl_config 清洗类型（格式化方式）
        @apiParam {Object} etl_params 清洗配置，不同的清洗类型的参数有所不同
        @apiParam {String} etl_params.separator 分隔符，当etl_config=="bk_log_delimiter"时需要传递
        @apiParam {String} etl_params.separator_regexp 正则表达式，当etl_config=="bk_log_regexp"时需要传递
        @apiParam {Bool} etl_params.retain_original_text 是否保留原文
        @apiParam {list} fields 字段列表
        @apiParam {String} fields.field_name 字段名称
        @apiParam {String} [fields.alias_name] 别名
        @apiParam {String} fields.field_type 字段类型
        @apiParam {String} fields.description 字段说明
        @apiParam {Bool} fields.is_analyzed 是否分词
        @apiParam {Bool} fields.is_dimension 是否维度
        @apiParam {Bool} fields.is_time 是否时间字段
        @apiParam {Bool} fields.is_delete 是否删除
        @apiParam {Json} [fields.option] 字段配置
        @apiParam {Int} fields.option.time_zone 时间
        @apiParam {String} fields.option.time_format 时间格式
        @apiParam {Int} storage_cluster_id 存储集群ID
        @apiParam {Int} retention 保留时间
        @apiParam {Int} storage_replies 副本数量
        @apiParam {Int} es_shards es分片数量
        @apiParamExample {json} 请求样例:
        {
            "bk_biz_id": 2,
            "collector_config_name": "xxx",
            "collector_config_name_en": "xxx_en",
            "collector_scenario_id": "row",
            "category_id": "os",
            "target_object_type": "HOST",
            "target_node_type": "TOPO",
            "target_nodes": [{"bk_inst_id": 1, "bk_obj_id": "biz"}],
            "params": {
                "paths": ["/var/log"],
                "conditions": {
                    "type": "match"
                }
            },
            "storage_cluster_id": xx
        }
        @apiSuccessExample {json} 成功返回:
        {
            "result": true,
            "data": {
                "collector_config_id": xx,
                "bk_data_id": xxxx,
                "subscription_id": xxx,
                "task_id_list": [
                    "xxx"
                ]
            },
            "code": 0,
            "message": ""
        }
        """
        handler = CollectorHandler.get_instance(env=request.data.get("environment", Environment.LINUX))
        data = self.params_valid(handler.FAST_CREATE_SERIALIZER)
        return Response(handler.fast_create(data))

    @detail_route(methods=["GET"], url_path="update_context")
    def update_context(self, request, collector_config_id):
        """返回 Fast Update 字段校验所需的最小采集项上下文。"""
        collector = get_object_or_404(CollectorConfig, collector_config_id=collector_config_id)
        return Response(
            {
                "collector_config_id": collector.collector_config_id,
                "bk_biz_id": collector.bk_biz_id,
                "environment": collector.environment,
                "collector_scenario_id": collector.collector_scenario_id,
                "yaml_config_enabled": collector.yaml_config_enabled,
                "subscription_id": collector.subscription_id,
            }
        )

    @detail_route(methods=["POST"])
    def fast_update(self, request, collector_config_id):
        """
        @api {post} /databus/collectors/fast_update/ 简易修改采集配置
        @apiName fast_update
        @apiDescription 简易修改采集项配置
        @apiGroup 10_Collector
        @apiParam {String} collector_config_name 采集项名称
        @apiParam {Array(json)}  target_nodes 采集目标
        @apiParam {Int} target_nodes.id 服务实例id （暂时没用到）
        @apiParam {Int} target_nodes.bk_inst_id 节点实例id (动态)
        @apiParam {String} target_nodes.bk_obj_id 节点对象id （动态）
        @apiParam {String} target_nodes.ip 主机实例ip （静态）
        @apiParam {Int} target_nodes.bk_cloud_id 蓝鲸云区域id （静态）
        @apiParam {Int} target_nodes.bk_supplier_id 供应商id （静态）
        @apiParam {String} target_nodes.bk_host_id 主机ID （静态）
        @apiParam {String} etl_config 清洗类型（格式化方式）
        @apiParam {Object} etl_params 清洗配置，不同的清洗类型的参数有所不同
        @apiParam {String} etl_params.separator 分隔符，当etl_config=="bk_log_delimiter"时需要传递
        @apiParam {String} etl_params.separator_regexp 正则表达式，当etl_config=="bk_log_regexp"时需要传递
        @apiParam {Bool} etl_params.retain_original_text 是否保留原文
        @apiParam {Int} [clean_template_id] 清洗模板ID；传入ID则应用模板，显式传null则解除关联，不传则继续应用当前关联模板
        @apiParam {list} fields 字段列表
        @apiParam {String} fields.field_name 字段名称
        @apiParam {String} [fields.alias_name] 别名
        @apiParam {String} fields.field_type 字段类型
        @apiParam {String} fields.description 字段说明
        @apiParam {Bool} fields.is_analyzed 是否分词
        @apiParam {Bool} fields.is_dimension 是否维度
        @apiParam {Bool} fields.is_time 是否时间字段
        @apiParam {Bool} fields.is_delete 是否删除
        @apiParam {Json} [fields.option] 字段配置
        @apiParam {Int} fields.option.time_zone 时间
        @apiParam {String} fields.option.time_format 时间格式
        @apiParam {Int} storage_cluster_id 存储集群ID
        @apiParam {Int} retention 保留时间
        @apiParam {Int} storage_replies 副本数量
        @apiParam {Int} es_shards es分片数量
        @apiParam {Object[]} alias_settings 别名配置
        @apiParam {String} alias_settings.field_name 原字段名
        @apiParam {String} alias_settings.query_alias 别名
        @apiParam {String} alias_settings.path_type 字段类型
        @apiParamExample {json} 请求样例:
        {
            "collector_config_name": "xxx",
            "target_object_type": "HOST",
            "target_node_type": "TOPO",
            "target_nodes": [{"bk_inst_id": 1, "bk_obj_id": "biz"}],
            "params": {
                "paths": ["/var/log"],
                "conditions": {
                    "type": "match"
                }
            },
            "storage_cluster_id": xx
        }
        @apiSuccessExample {json} 成功返回:
        {
            "result": true,
            "data": {
                "collector_config_id": xx,
                "bk_data_id": xxxx,
                "subscription_id": xxx,
                "task_id_list": [
                    "xxx"
                ]
            },
            "code": 0,
            "message": ""
        }
        """
        handler = CollectorHandler.get_instance(collector_config_id=collector_config_id)
        data = self.params_valid(handler.FAST_UPDATE_SERIALIZER)
        return Response(handler.fast_update(data))

    @detail_route(methods=["GET", "PUT", "DELETE"], url_path="archive")
    def archive(self, request, collector_config_id=None):
        """
        @api {get} /databus/collectors/$collector_config_id/archive/ 采集项归档配置
        @apiName databus_collector_archive
        @apiGroup 10_Collector
        @apiDescription 按采集项查询、设置、关闭日志归档。PUT 幂等，更换仓库需先 DELETE
        @apiParam {Int} collector_config_id 采集项ID
        @apiParam {String} [target_snapshot_repository_name] 目标快照仓库，PUT必填
        @apiParam {Int} [snapshot_days] 归档存储天数，0为永久，PUT必填
        @apiSuccessExample {json} 成功返回:
        {
            "result": true,
            "code": 0,
            "data": {
                "archive_config_id": 1,
                "collector_config_id": 1,
                "bk_biz_id": 12,
                "target_snapshot_repository_name": "2_bklog_test",
                "snapshot_days": 30
            },
            "message": ""
        }
        """
        if request.method in ("GET", "HEAD"):
            return Response(ArchiveHandler.get_collector_archive(collector_config_id))
        if request.method == "PUT":
            data = self.params_valid(CollectorArchivePutSerializer)
            return Response(
                ArchiveHandler.upsert_collector_archive(
                    collector_config_id=collector_config_id,
                    target_snapshot_repository_name=data["target_snapshot_repository_name"],
                    snapshot_days=data["snapshot_days"],
                )
            )
        if request.method == "DELETE":
            return Response(ArchiveHandler.delete_collector_archive(collector_config_id))
        raise MethodNotAllowed(request.method)

    @list_route(methods=["POST"], url_path="container_configs_to_yaml")
    def container_configs_to_yaml(self, request):
        data = self.params_valid(ContainerCollectorConfigToYamlSerializer)
        return Response(
            base64.b64encode(
                K8sCollectorHandler.container_dict_configs_to_yaml(
                    container_configs=data["configs"],
                    add_pod_label=data["add_pod_label"],
                    add_pod_annotation=data["add_pod_annotation"],
                    extra_labels=data["extra_labels"],
                ).encode("utf-8")
            )
        )

    @detail_route(methods=["GET"], url_path="report_token")
    def report_token(self, request, collector_config_id=None):
        return Response(CollectorHandler(collector_config_id).get_report_token())

    @list_route(methods=["GET"], url_path="report_host")
    def report_host(self, request):
        return Response(CollectorHandler().get_report_host())

    @list_route(methods=["POST"], url_path="bulk_operation")
    def collector_batch_operation(self, request):
        params = self.params_valid(CollectorBatchOperationSerializer)
        collector_config_ids = params["collector_config_ids"]
        operation_type = params["operation_type"]
        return Response(CollectorBatchHandler(collector_config_ids, operation_type).batch_operation(params))

    @list_route(methods=["GET"], url_path="search_object_attribute")
    def search_object_attribute(self, request):
        return Response(HostCollectorHandler.search_object_attribute())

    @list_route(methods=["GET"], url_path="proxy_host_info")
    def get_proxy_host_info(self, request):
        """
        @api {get} /databus/collectors/proxy_host_info/ 获取自定义上报代理信息
        @apiName proxy_host_info
        @apiDescription 获取自定义上报代理信息
        @apiGroup 10_Collector
        @apiParam {Int} bk_biz_id 所属业务
        @apiSuccessExample {json} 成功返回:
        {
            "result": true,
            "data": [
                [
                    {
                        "bk_cloud_id": 3,
                        "protocol": "grpc",
                        "report_url": "http://x.x.x.x:4317"
                    },
                    {
                        "bk_cloud_id": 3,
                        "protocol": "http",
                        "report_url": "http://x.x.x.x:4318/v1/traces"
                    }
                ]
            ],
            "code": 0,
            "message": ""
        }
        """
        params = self.params_valid(ProxyHostSerializer)

        proxy_host_info = []
        report_url_list = []
        # 云区域为 0 的地址
        bk_custom_report = FeatureToggleObject.toggle(BK_CUSTOM_REPORT)
        if bk_custom_report:
            conf = bk_custom_report.feature_config
            for item in conf.get("otlp", {}).get("0", []):
                protocol, report_url = item.split(":", maxsplit=1)
                report_url_list.append({"protocol": protocol, "report_url": report_url.strip()})
            if report_url_list:
                proxy_host_info.append({"bk_cloud_id": 0, "urls": report_url_list})

        space = SpaceApi.get_related_space(params.get("space_uid"), SpaceTypeEnum.BKCC.value)
        if not space or not space.bk_biz_id:
            return Response(proxy_host_info)

        # 通过接口获取云区域上报proxy
        if is_nodeman_v3_admitted(space_uid_to_bk_biz_id(params.get("space_uid"))):
            proxy_hosts = get_host_biz_proxies(space.bk_biz_id)
        else:
            proxy_hosts = NodeApi.get_host_biz_proxies({"bk_biz_id": space.bk_biz_id})
        for host in proxy_hosts:
            bk_cloud_id = int(host["bk_cloud_id"])
            # 默认云区域上报proxy，以数据库配置为准！
            if bk_cloud_id == 0:
                continue
            ip = host.get("conn_ip") or host.get("inner_ip")
            proxy_host_info.append(
                {
                    "bk_cloud_id": bk_cloud_id,
                    "urls": [
                        {
                            "protocol": OTLPProxyHostConfig.GRPC,
                            "report_url": OTLPProxyHostConfig.HTTP_SCHEME + ip + OTLPProxyHostConfig.GRPC_TRACE_PATH,
                        },
                        {
                            "protocol": OTLPProxyHostConfig.HTTP,
                            "report_url": OTLPProxyHostConfig.HTTP_SCHEME + ip + OTLPProxyHostConfig.HTTP_TRACE_PATH,
                        },
                    ],
                }
            )

        return Response(proxy_host_info)
