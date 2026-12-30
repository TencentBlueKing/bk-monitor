"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

import copy
import datetime
import json
import logging
import time
from typing import Any

import pytz
from django.conf import settings
from django.db.models import Q
from django.utils.translation import gettext_lazy as _
from rest_framework import serializers
from rest_framework.exceptions import ValidationError

from apm.constants import (
    ACTIVE_PROFILING_DEPLOYMENT_DEPLOYING,
    ACTIVE_PROFILING_DEPLOYMENT_EXPIRED,
    ACTIVE_PROFILING_DEPLOYMENT_SUCCESS,
    ACTIVE_PROFILING_TASK_STATUS_BY_ENABLED,
    GLOBAL_CONFIG_BK_BIZ_ID,
    ApmCacheType,
    ConfigTypes,
    VisibleEnum,
)
from apm.core.discover.instance import InstanceDiscover
from apm.core.handlers.apm_cache_handler import ApmCacheHandler
from apm.core.handlers.application_hepler import ApplicationHelper, SharedDatasourceRuleFactory
from apm.core.handlers.bk_data.helper import FlowHelper
from apm.core.handlers.discover_handler import DiscoverHandler
from apm.core.handlers.profile.active_profiling import (
    ActiveProfilingCancelHandler,
    ActiveProfilingExecutionQueryHandler,
    ActiveProfilingImmediateHandler,
    ActiveProfilingNodeManHandler,
)
from apm.core.handlers.profile.active_profiling_es import ActiveProfilingEventQueryHandler
from apm.core.handlers.query.base import FilterOperator
from apm.core.handlers.query.define import QueryMode
from apm.core.handlers.query.ebpf_query import DeepFlowQuery
from apm.core.handlers.query.proxy import QueryProxy
from apm.models import (
    ActiveProfilingExecution,
    ActiveProfilingTask,
    ApdexConfig,
    ApmApplication,
    ApmDataSourceConfigBase,
    ApmInstanceDiscover,
    ApmMetricDimension,
    ApmTopoDiscoverRule,
    AppConfigBase,
    BkdataFlowConfig,
    CustomServiceConfig,
    DataLink,
    Endpoint,
    HostInstance,
    LicenseConfig,
    LogDataSource,
    MetricDataSource,
    NormalTypeValueConfig,
    ProbeConfig,
    ProfileDataSource,
    QpsConfig,
    RemoteServiceRelation,
    RootEndpoint,
    SamplerConfig,
    TopoInstance,
    TopoNode,
    TopoRelation,
    TraceDataSource,
)
from apm.models.profile import ProfileService
from apm.serializers import FilterSerializer as TraceFilterSerializer
from apm.serializers import (
    ActiveProfilingExecutionCancelRequestSerializer,
    ActiveProfilingExecutionDetailRequestSerializer,
    ActiveProfilingExecutionRenameRequestSerializer,
    ActiveProfilingListRequestSerializer,
    ActiveProfilingTaskEditRequestSerializer,
    ActiveProfilingTaskListRequestSerializer,
    ActiveProfilingTaskRequestSerializer,
    ActiveProfilingTaskSubmitRequestSerializer,
    ActiveProfilingTaskSwitchRequestSerializer,
    ActiveProfilingTopKRequestSerializer,
    TraceFieldStatisticsGraphRequestSerializer,
    TraceFieldStatisticsInfoRequestSerializer,
    TraceFieldsTopkRequestSerializer,
)
from apm.utils.ui_optimizations import HistogramNiceNumberGenerator
from bkm_space.api import SpaceApi
from bkm_space.utils import space_uid_to_bk_biz_id
from bkmonitor.utils.cipher import transform_data_id_to_v1_token
from bkmonitor.utils.common_utils import format_percent
from bkmonitor.utils.request import get_request_tenant_id, get_request_username
from bkmonitor.utils.tenant import bk_biz_id_to_bk_tenant_id
from bkmonitor.utils.thread_backend import InheritParentThread, ThreadPool, run_threads
from constants.apm import (
    BUILTIN_EVENT_GROUP_LABEL,
    BUILTIN_EVENT_GROUP_NAME,
    BUILTIN_PROFILING_APP_NAME,
    DataSamplingLogTypeChoices,
    FlowType,
    TailSamplingSupportMethod,
    TelemetryDataType,
    TraceListQueryMode,
    TraceWaterFallDisplayKey,
)
from constants.data_source import DataSourceLabel, DataTypeLabel
from constants.otel_query import EnabledStatisticsDimension, AggregatedMethod, StatisticsProperty
from core.drf_resource import Resource, api, resource
from core.drf_resource.exceptions import CustomException
from metadata import models
from metadata.models import DataSource
from metadata.models.space.constants import EtlConfigs

logger = logging.getLogger("apm")


class DatasourceConfigRequestSerializer(serializers.Serializer):
    """应用数据库配置"""

    es_storage_cluster = serializers.IntegerField(label="es存储集群")
    es_retention = serializers.IntegerField(required=False, label="es存储周期", min_value=1)
    es_number_of_replicas = serializers.IntegerField(required=False, label="es副本数量", min_value=0)
    es_shards = serializers.IntegerField(required=False, label="索引分片数量", min_value=1)
    es_slice_size = serializers.IntegerField(label="es索引切分大小", default=500)


class PageListResource(Resource):
    def handle_pagination(self, params, data):
        page = params.get("page", 1)
        page_size = params.get("page_size", 10)
        offset = (page - 1) * page_size
        return data[offset : offset + page_size]


class CreateApplicationResource(Resource):
    class RequestSerializer(serializers.Serializer):
        bk_biz_id = serializers.IntegerField(label="业务id")
        app_name = serializers.CharField(label="应用名称", max_length=50)
        app_alias = serializers.CharField(label="应用别名", max_length=255)
        description = serializers.CharField(label="描述", required=False, max_length=255, default="", allow_blank=True)
        es_storage_config = DatasourceConfigRequestSerializer(label="数据库配置", required=False, allow_null=True)
        # ↓ 四个 Module 开关
        enabled_profiling = serializers.BooleanField(label="是否开启 Profiling 功能", required=True)
        enabled_trace = serializers.BooleanField(label="是否开启 Trace 功能", required=True)
        enabled_metric = serializers.BooleanField(label="是否开启 Metric 功能", required=True)
        enabled_log = serializers.BooleanField(label="是否开启 Log 功能", required=True)
        owners = serializers.ListField(
            label="负责人列表",
            child=serializers.CharField(),
            required=False,
            default=list,
            allow_empty=True,
        )
        # 共享数据源类型
        shared_datasource_types = serializers.ListField(
            label="共享数据源类型列表",
            child=serializers.ChoiceField(choices=TelemetryDataType.choices()),
            required=False,
        )

    def perform_request(self, validated_data):
        datasource_options = validated_data.get("es_storage_config")
        if not datasource_options:
            datasource_options = ApplicationHelper.get_default_storage_config(
                validated_data["bk_biz_id"], validated_data["app_name"]
            )

        bk_tenant_id = validated_data.get("bk_tenant_id")
        if not bk_tenant_id:
            bk_tenant_id = get_request_tenant_id()

        # 共享数据源类型：若请求未显式指定，则按 settings.APM_SHARED_DATASOURCE_RULES 配置的规则工厂进行匹配
        shared_datasource_types = validated_data.get(
            "shared_datasource_types",
            SharedDatasourceRuleFactory.list_shared_datasource_types(
                validated_data["bk_biz_id"], validated_data["app_name"]
            ),
        )

        return ApmApplication.create_application(
            bk_tenant_id=bk_tenant_id,
            bk_biz_id=validated_data["bk_biz_id"],
            app_name=validated_data["app_name"],
            app_alias=validated_data["app_alias"],
            description=validated_data["description"],
            es_storage_config=datasource_options,
            options={
                "is_enabled_profiling": validated_data.get("enabled_profiling", False),
                "is_enabled_trace": validated_data.get("enabled_trace", False),
                "is_enabled_metric": validated_data.get("enabled_metric", False),
                "is_enabled_log": validated_data.get("enabled_log", False),
                "shared_datasource_types": shared_datasource_types,
                "owners": validated_data.get("owners") or [],
            },
        )


class ApplyDatasourceResource(Resource):
    """更改数据源配置"""

    class RequestSerializer(serializers.Serializer):
        application_id = serializers.IntegerField(label="应用id")
        trace_datasource_option = DatasourceConfigRequestSerializer(required=False, label="trace 存储配置")
        log_datasource_option = DatasourceConfigRequestSerializer(required=False, label="log 存储配置")
        # 共享数据源类型（不传则表示保持当前数据源现有模式）
        shared_datasource_types = serializers.ListField(
            label="共享数据源类型列表",
            child=serializers.ChoiceField(choices=TelemetryDataType.choices()),
            required=False,
        )

    def perform_request(self, validated_request_data):
        try:
            application = ApmApplication.objects.get(id=validated_request_data["application_id"])
        except ApmApplication.DoesNotExist:
            raise ValueError(_("应用不存在"))

        # 显式传入 shared_datasource_types 参数（含空列表）：以列表值作为本次 apply 的目标状态
        if validated_request_data.get("shared_datasource_types") is not None:
            shared_datasource_types = validated_request_data["shared_datasource_types"]
        # 未传入：查询各数据源的共享配置后构造共享列表，以保持现状不触发迁移
        else:
            shared_datasource_types = []
            trace_ds = TraceDataSource.objects.filter(
                bk_biz_id=application.bk_biz_id, app_name=application.app_name
            ).first()
            if trace_ds and trace_ds.is_shared:
                shared_datasource_types.append(ApmDataSourceConfigBase.TRACE_DATASOURCE)

        return application.apply_datasource(
            trace_storage_config=validated_request_data.get("trace_datasource_option"),
            log_storage_config=validated_request_data.get("log_datasource_option"),
            options={"shared_datasource_types": shared_datasource_types},
        )


class OperateApplicationSerializer(serializers.Serializer):
    application_id = serializers.IntegerField(label="应用id")
    type = serializers.ChoiceField(label="开启/暂停类型", choices=TelemetryDataType.choices(), required=True)


class StartApplicationResource(Resource):
    RequestSerializer = OperateApplicationSerializer

    def perform_request(self, validated_request_data):
        try:
            application = ApmApplication.objects.get(id=validated_request_data["application_id"])
        except ApmApplication.DoesNotExist:
            raise ValueError(_("应用不存在"))

        if validated_request_data["type"] == TelemetryDataType.TRACE.value:
            return application.start_trace()

        if validated_request_data["type"] == TelemetryDataType.PROFILING.value:
            return application.start_profiling()

        if validated_request_data["type"] == TelemetryDataType.METRIC.value:
            return application.start_metric()

        if validated_request_data["type"] == TelemetryDataType.LOG.value:
            return application.start_log()

        raise ValueError(_(f"操作类型不支持: {validated_request_data['type']}"))


class StopApplicationResource(Resource):
    RequestSerializer = OperateApplicationSerializer

    def perform_request(self, validated_request_data):
        try:
            application = ApmApplication.objects.get(id=validated_request_data["application_id"])
        except ApmApplication.DoesNotExist:
            raise ValueError(_("应用不存在"))

        if validated_request_data["type"] == TelemetryDataType.TRACE.value:
            return application.stop_trace()

        if validated_request_data["type"] == TelemetryDataType.PROFILING.value:
            return application.stop_profiling()

        if validated_request_data["type"] == TelemetryDataType.METRIC.value:
            return application.stop_metric()

        if validated_request_data["type"] == TelemetryDataType.LOG.value:
            return application.stop_log()

        raise ValueError(_(f"操作类型不支持: {validated_request_data['type']}"))


class ListApplicationResources(Resource):
    class RequestSerializer(serializers.Serializer):
        bk_biz_id = serializers.IntegerField(label="业务id")

    class ResponseSerializer(serializers.ModelSerializer):
        class Meta:
            model = ApmApplication
            exclude = ("is_deleted", "is_enabled")

        def to_representation(self, instance):
            data = super().to_representation(instance)
            if instance.metric_datasource:
                data["metric_config"] = instance.metric_datasource.to_json()
            if instance.trace_datasource:
                data["trace_config"] = instance.trace_datasource.to_json()
            if instance.profile_datasource:
                data["profiling_config"] = instance.profile_datasource.to_json()
            return data

    many_response_data = True

    def perform_request(self, validated_request_data):
        return ApmApplication.objects.filter(bk_biz_id=validated_request_data["bk_biz_id"])


class ApplicationRequestSerializer(serializers.Serializer):
    application_id = serializers.IntegerField(label="应用id", required=False)
    bk_biz_id = serializers.IntegerField(label="业务id", required=False)
    app_name = serializers.CharField(label="应用名称", max_length=50, required=False)
    space_uid = serializers.CharField(label="空间唯一标识", required=False)

    def validate(self, attrs):
        application_id = attrs.get("application_id", None)
        space_uid = attrs.get("space_uid", "")
        bk_biz_id = attrs.get("bk_biz_id", None)
        app_name = attrs.get("app_name", "")

        if application_id:
            app = ApmApplication.objects.filter(id=application_id).first()
            if app:
                attrs["bk_biz_id"] = app.bk_biz_id
                attrs["app_name"] = app.app_name
                return attrs
            raise ValidationError(f"the application({application_id}) does not exist")

        if app_name and bk_biz_id:
            app = ApmApplication.objects.filter(bk_biz_id=bk_biz_id, app_name=app_name).first()
            if app:
                attrs["application_id"] = app.id
                return attrs
            raise ValidationError(f"the application({app_name}) does not exist")

        if app_name and space_uid:
            bk_biz_id = SpaceApi.get_space_detail(space_uid=space_uid).bk_biz_id
            if bk_biz_id:
                app = ApmApplication.objects.filter(bk_biz_id=bk_biz_id, app_name=app_name).first()
                if app:
                    attrs["application_id"] = app.id
                    attrs["bk_biz_id"] = bk_biz_id
                    return attrs
                # space_uid和app_name都合法并存在，但是组合起来查不到数据
                raise ValidationError(f"the application({app_name}) does not exist")

        raise ValidationError("miss required fields: application_id, or bk_biz_id + app_name, or space_uid + app_name")


class ApplicationInfoResource(Resource):
    RequestSerializer = ApplicationRequestSerializer

    class ResponseSerializer(serializers.ModelSerializer):
        class Meta:
            model = ApmApplication
            exclude = ("is_deleted", "is_enabled")

        def to_representation(self, instance):
            data = super().to_representation(instance)
            data["token"] = instance.get_bk_data_token()
            if instance.metric_datasource:
                data["metric_config"] = instance.metric_datasource.to_json()
            if instance.trace_datasource:
                data["trace_config"] = instance.trace_datasource.to_json()
            if instance.profile_datasource:
                data["profiling_config"] = instance.profile_datasource.to_json()
            if instance.log_datasource:
                data["log_config"] = instance.log_datasource.to_json()
            return data

    def perform_request(self, validated_request_data):
        application_id = validated_request_data.get("application_id", None)
        return ApmApplication.objects.get(id=application_id)


class QueryBkDataTokenInfoResource(Resource):
    class RequestSerializer(serializers.Serializer):
        application_id = serializers.IntegerField(label="应用id")

    def perform_request(self, validated_request_data):
        return ApplicationInfoResource()(**validated_request_data)["token"]


class ApdexSerializer(serializers.Serializer):
    apdex_t = serializers.IntegerField(label="apdex_t", min_value=0)
    span_kind = serializers.CharField(label="span_kind", allow_blank=True)
    predicate_key = serializers.CharField(label="predicate_key", allow_blank=True)


class SampleSerializer(serializers.Serializer):
    sampler_type = serializers.CharField(label="采集类型")
    sampling_percentage = serializers.IntegerField(
        label="采集百分比", required=False, default=100, min_value=0, max_value=100
    )


class DimensionConfigSerializer(serializers.Serializer):
    span_kind = serializers.CharField(label="span_kind")
    predicate_key = serializers.CharField(label="predicate_key", allow_blank=True)
    dimensions = serializers.ListField(child=serializers.CharField())


class ReleaseAppConfigResource(Resource):
    class RequestSerializer(serializers.Serializer):
        class ServiceConfigSerializer(serializers.Serializer):
            service_name = serializers.CharField(label="service_name")
            apdex_config = serializers.ListField(label="Apdex配置规则", child=ApdexSerializer(), required=False)

        class InstanceConfigSerializer(serializers.Serializer):
            id = serializers.IntegerField(label="instance_id")
            apdex_config = serializers.ListField(label="Apdex配置规则", child=ApdexSerializer(), required=False)
            sampler_config = SampleSerializer(label="采样配置", required=False)

        class CustomServiceSerializer(serializers.Serializer):
            rule = serializers.JSONField()
            name = serializers.CharField(allow_null=True)
            type = serializers.CharField()
            match_type = serializers.CharField()

        class LicenseConfigSerializer(serializers.Serializer):
            enabled = serializers.BooleanField(label="是否开启license检查", default=True)
            expire_time = serializers.IntegerField(label="license 过期时间")
            tolerable_expire = serializers.CharField(label="容忍过期时间")
            number_nodes = serializers.IntegerField(label="可接受探针实例数量")
            tolerable_num_ratio = serializers.FloatField(label="可接受探针实例数量倍率", default=1.0)

        class DbConfigSerializer(serializers.Serializer):
            cut = serializers.ListSerializer(label="剪辑配置", child=serializers.DictField(), default=[])
            drop = serializers.ListSerializer(label="丢弃配置", child=serializers.DictField(), default=[])

        class ProbeConfigSerializer(serializers.Serializer):
            sn = serializers.CharField(label="配置变更标识")
            rules = serializers.ListSerializer(label="配置项", child=serializers.DictField(), allow_empty=False)

        class DbSlowCommandConfigSerializer(serializers.Serializer):
            destination = serializers.CharField(label="目标字段")
            rules = serializers.ListSerializer(label="配置项", child=serializers.DictField(), default=[])

        bk_biz_id = serializers.IntegerField(label="业务id")
        app_name = serializers.CharField(label="应用名称", max_length=50)

        apdex_config = serializers.ListField(label="应用Apdex配置规则", child=ApdexSerializer(), required=False)
        sampler_config = SampleSerializer(label="应用采样配置", required=False)
        instance_name_config = serializers.ListField(child=serializers.CharField(), label="实例名称", required=False)
        dimension_config = serializers.ListField(
            child=DimensionConfigSerializer(label="应用维度配置"), required=False, allow_empty=True, allow_null=True
        )
        custom_service_config = serializers.ListField(
            child=CustomServiceSerializer(), required=False, allow_empty=True, allow_null=True
        )

        instance_configs = serializers.ListField(
            label="实例配置", child=InstanceConfigSerializer(), required=False, allow_null=True, allow_empty=True
        )
        service_configs = serializers.ListField(
            label="服务配置", child=ServiceConfigSerializer(), required=False, allow_null=True, allow_empty=True
        )
        license_config = LicenseConfigSerializer(label="license 配置", required=False, default={})

        db_config = DbConfigSerializer(label="sql/nosql配置", default={})

        probe_config = ProbeConfigSerializer(label="探针配置", default={})

        db_slow_command_config = DbSlowCommandConfigSerializer(label="慢命令配置", default={})

        code_relabel_config = serializers.ListField(
            label="返回码重定义配置", child=serializers.DictField(), required=False, allow_null=True
        )

        qps = serializers.IntegerField(label="qps", min_value=1, required=False)

        all_app_config = serializers.DictField(required=False, allow_null=True, default=None)

        all_service_configs = serializers.ListSerializer(child=serializers.DictField(), required=False, default=None)

        all_instance_configs = serializers.ListSerializer(child=serializers.DictField(), required=False, default=None)

    def perform_request(self, validated_request_data):
        bk_biz_id = validated_request_data["bk_biz_id"]
        app_name = validated_request_data["app_name"]

        application = ApmApplication.objects.filter(bk_biz_id=bk_biz_id, app_name=app_name).first()
        if not application:
            raise CustomException(_("业务下的应用: {} 不存在").format(app_name))

        self.validate_all_service_configs(validated_request_data.get("all_service_configs"))
        self.validate_all_instance_configs(validated_request_data.get("all_instance_configs"))

        service_configs = validated_request_data.get("service_configs", [])
        instance_configs = validated_request_data.get("instance_configs", [])
        self.set_config(bk_biz_id, app_name, app_name, ApdexConfig.APP_LEVEL, validated_request_data)
        self.set_custom_service_config(bk_biz_id, app_name, validated_request_data.get("custom_service_config"))
        self.set_qps_config(bk_biz_id, app_name, app_name, ApdexConfig.APP_LEVEL, validated_request_data.get("qps"))
        # 写入 code_relabel 列表
        self.set_code_relabel_config(
            bk_biz_id,
            app_name,
            app_name,
            ApdexConfig.APP_LEVEL,
            validated_request_data.get("code_relabel_config"),
        )

        for service_config in service_configs:
            self.set_config(bk_biz_id, app_name, app_name, ApdexConfig.SERVICE_LEVEL, service_config)

        all_service_configs = validated_request_data.get("all_service_configs")
        self.set_all_service_configs(bk_biz_id, app_name, all_service_configs)

        # 目前暂无实例配置
        for instance_config in instance_configs:
            self.set_config(bk_biz_id, app_name, instance_config["id"], ApdexConfig.INSTANCE_LEVEL, instance_config)

        all_instance_configs = validated_request_data.get("all_instance_configs")
        self.set_all_instance_configs(bk_biz_id, app_name, all_instance_configs)

        from apm.task.tasks import refresh_apm_application_config

        refresh_apm_application_config.delay(bk_biz_id, app_name)

    def set_qps_config(self, bk_biz_id, app_name, config_key, config_level, qps):
        if not qps:
            return
        QpsConfig.refresh_config(bk_biz_id, app_name, config_level, config_key, [{"qps": qps}])

    def set_custom_service_config(self, bk_biz_id, app_name, custom_services):
        """
        custom_services为空列表时，意味着删除所有自定义服务
        """
        if custom_services is None:
            return
        CustomServiceConfig.objects.filter(
            bk_biz_id=bk_biz_id, app_name=app_name, config_level=ApdexConfig.APP_LEVEL, config_key=app_name
        ).delete()
        CustomServiceConfig.refresh_config(bk_biz_id, app_name, ApdexConfig.APP_LEVEL, app_name, custom_services)

    def set_config(self, bk_biz_id, app_name, config_key, config_level, config):
        if config_level == AppConfigBase.APP_LEVEL:
            # 如果是app级别配置 -> 保存实例名配置&维度配置&采样配置
            instance_name_config = config.get("instance_name_config", [])
            dimension_config = config.get("dimension_config", [])
            sampler_config = config.get("sampler_config", {})
            # apdex_configs 为空列表意味删除，因此使用 None
            apdex_configs = config.get("apdex_config", None)
            license_config = config.get("license_config", {})
            db_config = config.get("db_config", {})
            probe_config = config.get("probe_config", {})
            db_slow_command_config = config.get("db_slow_command_config", {})
            all_app_config = config.get("all_app_config")

            self.set_apdex_configs(bk_biz_id, app_name, config_key, config_level, apdex_configs)
            self.set_sampler_configs(bk_biz_id, app_name, config_key, config_level, sampler_config)
            self.set_instance_name_config(bk_biz_id, app_name, instance_name_config)
            self.set_dimension_config(bk_biz_id, app_name, dimension_config)
            self.set_license_config(bk_biz_id, app_name, config_key, config_level, license_config)
            self.set_db_config(bk_biz_id, app_name, config_key, config_level, db_config)
            self.set_probe_config(bk_biz_id, app_name, config_key, config_level, probe_config)
            self.set_db_slow_command_config(bk_biz_id, app_name, config_key, config_level, db_slow_command_config)
            self.set_all_app_config(bk_biz_id, app_name, config_key, config_level, all_app_config)
        elif config_level == AppConfigBase.SERVICE_LEVEL:
            self.set_apdex_configs(
                bk_biz_id, app_name, config["service_name"], AppConfigBase.SERVICE_LEVEL, config["apdex_config"]
            )

    def set_instance_name_config(self, bk_biz_id, app_name, instance_name_config):
        if not instance_name_config:
            return
        ApmInstanceDiscover.refresh_config(bk_biz_id, app_name, instance_name_config)

    def set_dimension_config(self, bk_biz_id, app_name, dimension_configs):
        if not dimension_configs:
            return
        ApmMetricDimension.refresh_config(bk_biz_id, app_name, dimension_configs)

    def set_apdex_configs(self, bk_biz_id, app_name, config_key, config_level, apdex_configs):
        if apdex_configs is None:
            return
        ApdexConfig.refresh_config(bk_biz_id, app_name, config_level, config_key, apdex_configs)

    def set_sampler_configs(self, bk_biz_id, app_name, config_key, config_level, sampler_config):
        if not sampler_config:
            return
        SamplerConfig.refresh_config(bk_biz_id, app_name, config_level, config_key, [sampler_config])

    def set_license_config(self, bk_biz_id, app_name, config_key, config_level, license_config):
        if not license_config:
            return
        LicenseConfig.refresh_config(bk_biz_id, app_name, config_level, config_key, [license_config])

    def set_db_config(self, bk_biz_id, app_name, config_key, config_level, db_config):
        if not db_config:
            return
        type_value_config = {"type": ConfigTypes.DB_CONFIG, "value": json.dumps(db_config)}
        NormalTypeValueConfig.refresh_config(
            bk_biz_id, app_name, config_level, config_key, [type_value_config], need_delete_config=False
        )

    def set_probe_config(self, bk_biz_id, app_name, config_key, config_level, probe_config):
        if not probe_config:
            return
        ProbeConfig.refresh_config(bk_biz_id, app_name, config_level, config_key, [probe_config])

    def set_db_slow_command_config(self, bk_biz_id, app_name, config_key, config_level, db_slow_command_config):
        if not db_slow_command_config:
            return
        type_value_config = {"type": ConfigTypes.DB_SLOW_COMMAND_CONFIG, "value": json.dumps(db_slow_command_config)}
        NormalTypeValueConfig.refresh_config(
            bk_biz_id, app_name, config_level, config_key, [type_value_config], need_delete_config=False
        )

    def set_code_relabel_config(self, bk_biz_id, app_name, config_key, config_level, code_relabel_list):
        if code_relabel_list is None:
            # None：表示本次更新不涉及 code_relabel，直接跳过。
            return

        if not code_relabel_list:
            # []：表示规则清空，需要删除相应的配置项。
            NormalTypeValueConfig.delete_config(
                bk_biz_id,
                app_name,
                [
                    {
                        "config_level": config_level,
                        "config_key": config_key,
                        "type": ConfigTypes.CODE_RELABEL_CONFIG,
                    }
                ],
            )
            return

        type_value_config = {"type": ConfigTypes.CODE_RELABEL_CONFIG, "value": json.dumps(code_relabel_list)}
        NormalTypeValueConfig.refresh_config(
            bk_biz_id, app_name, config_level, config_key, [type_value_config], need_delete_config=False
        )

    def set_all_app_config(self, bk_biz_id, app_name, config_key, config_level, all_app_config):
        if all_app_config is None:
            return
        type_value_config = {"type": ConfigTypes.ALL_APP_CONFIG, "value": json.dumps(all_app_config)}
        NormalTypeValueConfig.refresh_config(
            bk_biz_id, app_name, config_level, config_key, [type_value_config], need_delete_config=False
        )

    def set_all_service_configs(self, bk_biz_id, app_name, all_service_configs):
        if all_service_configs is None:
            return
        type_value_config = {"type": ConfigTypes.ALL_SERVICE_CONFIG, "value": json.dumps(all_service_configs)}
        NormalTypeValueConfig.refresh_config(
            bk_biz_id,
            app_name,
            AppConfigBase.SERVICE_LEVEL,
            ConfigTypes.ALL_SERVICE_CONFIG,
            [type_value_config],
            need_delete_config=False,
        )

    def set_all_instance_configs(self, bk_biz_id, app_name, all_instance_configs):
        if all_instance_configs is None:
            return
        type_value_config = {"type": ConfigTypes.ALL_INSTANCE_CONFIG, "value": json.dumps(all_instance_configs)}
        NormalTypeValueConfig.refresh_config(
            bk_biz_id,
            app_name,
            AppConfigBase.INSTANCE_LEVEL,
            ConfigTypes.ALL_INSTANCE_CONFIG,
            [type_value_config],
            need_delete_config=False,
        )

    def validate_all_service_configs(self, all_service_configs):
        if all_service_configs is None:
            return
        if not isinstance(all_service_configs, list):
            raise ValueError("all_service_configs 应当为list类型")
        if not all(all_service_config.get("service_name") for all_service_config in all_service_configs):
            raise ValueError("all_service_configs 中有配置缺乏键：service_name")

    def validate_all_instance_configs(self, all_instance_configs):
        if all_instance_configs is None:
            return
        if not isinstance(all_instance_configs, list):
            raise ValueError("all_instance_configs 应当为list类型")
        if not all(all_instance_config.get("id") for all_instance_config in all_instance_configs):
            raise ValueError("all_instance_configs 中有配置缺乏键：id")


class DeleteAppConfigResource(Resource):
    class RequestSerializer(serializers.Serializer):
        class ServiceConfigSerializer(serializers.Serializer):
            service_name = serializers.CharField(label="service_name")
            apdex_config = serializers.ListField(label="Apdex配置规则", child=ApdexSerializer(), required=False)

        class InstanceConfigSerializer(serializers.Serializer):
            id = serializers.IntegerField(label="instance_id")
            apdex_config = serializers.ListField(label="Apdex配置规则", child=ApdexSerializer(), required=False)
            sampler_config = SampleSerializer(label="采样配置", required=False)

        bk_biz_id = serializers.IntegerField(label="业务id")
        app_name = serializers.CharField(label="应用名称", max_length=50)

        apdex_config = serializers.ListField(label="Apdex配置规则", child=ApdexSerializer(), required=False)
        sampler_config = SampleSerializer(label="采样配置", required=False)
        instance_name_config = serializers.ListField(child=serializers.CharField(), label="实例名称")
        dimension_config = serializers.ListField(child=DimensionConfigSerializer(label="应用维度配置"), required=False)

        service_configs = serializers.ListField(label="服务配置", child=ServiceConfigSerializer(), required=False)
        instance_configs = serializers.ListField(label="实例配置", child=InstanceConfigSerializer(), required=False)

    def perform_request(self, validated_request_data):
        bk_biz_id = validated_request_data["bk_biz_id"]
        app_name = validated_request_data["app_name"]

        application = ApmApplication.objects.filter(bk_biz_id=bk_biz_id, app_name=app_name).first()
        if not application:
            raise CustomException(_("业务下的应用: {} 不存在").format(app_name))

        service_configs = validated_request_data.get("service_configs", [])
        instance_configs = validated_request_data.get("instance_configs", [])
        self.delete_config(bk_biz_id, app_name, app_name, ApdexConfig.APP_LEVEL, validated_request_data)

        for service_config in service_configs:
            self.delete_config(bk_biz_id, app_name, app_name, ApdexConfig.SERVICE_LEVEL, service_config)

        for instance_config in instance_configs:
            self.delete_config(bk_biz_id, app_name, instance_config["id"], ApdexConfig.INSTANCE_LEVEL, instance_config)
        from apm.task.tasks import refresh_apm_application_config

        refresh_apm_application_config.delay(bk_biz_id, app_name)

    def delete_config(self, bk_biz_id, app_name, config_key, config_level, config):
        apdex_configs = config.get("apdex_config", [])
        self.delete_apdex_configs(bk_biz_id, app_name, config_key, config_level, apdex_configs)

        if config_level == ApdexConfig.APP_LEVEL:
            # 应用配置需要删除采样配置&维度配置&实例名配置
            sampler_config = config.get("sampler_config")
            self.delete_sampler_configs(bk_biz_id, app_name, config_key, config_level, sampler_config)
            self.delete_instance_name_configs(bk_biz_id, app_name)
            self.delete_dimension_configs(bk_biz_id, app_name)

    def delete_instance_name_configs(self, bk_biz_id, app_name):
        ApmInstanceDiscover.delete_config(bk_biz_id, app_name)

    def delete_dimension_configs(self, bk_biz_id, app_name):
        ApmMetricDimension.delete_config(bk_biz_id, app_name)

    def delete_apdex_configs(self, bk_biz_id, app_name, config_key, config_level, apdex_configs):
        delete_configs = []
        for apdex_config in apdex_configs:
            delete_configs.append({"config_key": config_key, "config_level": config_level, **apdex_config})
        ApdexConfig.delete_config(bk_biz_id, app_name, delete_configs)

    def delete_sampler_configs(self, bk_biz_id, app_name, config_key, config_level, sampler_config):
        if not sampler_config:
            return
        SamplerConfig.delete_config(
            bk_biz_id, app_name, [{"config_key": config_key, "config_level": config_level, **sampler_config}]
        )


class AppConfigResource(Resource):
    class RequestSerializer(serializers.Serializer):
        bk_biz_id = serializers.IntegerField(label="业务id")
        app_name = serializers.CharField(label="应用名称", max_length=50)

    def perform_request(self, validated_request_data):
        return {
            "apdex_config_rules": [
                apdex_config.to_json()
                for apdex_config in ApdexConfig.objects.filter(
                    bk_biz_id=validated_request_data["bk_biz_id"], app_name=validated_request_data["app_name"]
                )
            ],
            "sampler_config": [
                sampler_config.to_json()
                for sampler_config in SamplerConfig.objects.filter(
                    bk_biz_id=validated_request_data["bk_biz_id"], app_name=validated_request_data["app_name"]
                )
            ],
            "instance_id_config": [
                instance.to_json()
                for instance in ApmInstanceDiscover.get_biz_config(validated_request_data["bk_biz_id"])
            ],
            "metric_dimension_config": [
                metric.to_json() for metric in ApmMetricDimension.get_biz_config(validated_request_data["bk_biz_id"])
            ],
        }


class QueryTopoNodeResource(Resource):
    class RequestSerializer(serializers.Serializer):
        bk_biz_id = serializers.IntegerField(label="业务id")
        app_name = serializers.CharField(label="应用名称", max_length=50)
        topo_key = serializers.CharField(label="Topo Key", required=False, allow_null=True)

    class NodeResponseSerializer(serializers.ModelSerializer):
        class Meta:
            model = TopoNode
            fields = (
                "extra_data",
                "system",
                "platform",
                "sdk",
                "source",
                "heartbeat",
                "topo_key",
                "created_at",
                "updated_at",
            )

        def to_representation(self, instance):
            data = super().to_representation(instance)
            data["extra_data"] = instance.extra_data
            return data

    def perform_request(self, data):
        filter_params = DiscoverHandler.get_retention_filter_params(
            data["bk_biz_id"], data["app_name"], TopoNode.EXPIRED_DAYS
        )

        if data.get("topo_key"):
            filter_params["topo_key"] = data["topo_key"]

        res = []
        nodes = TopoNode.objects.filter(**filter_params)
        for n in nodes:
            extra = n.extra_data
            if (
                extra.get("kind") == ApmTopoDiscoverRule.TOPO_REMOTE_SERVICE
                and extra.get("category") != ApmTopoDiscoverRule.APM_TOPO_CATEGORY_HTTP
            ):
                # 过滤掉非 http 类型的自定义服务(目前还没有支持)
                continue

            res.append(self.NodeResponseSerializer(instance=n).data)
        return res


class SearchServiceNamesResource(Resource):
    """在业务范围内匹配服务名称，由调用方校验命中应用的权限。"""

    class RequestSerializer(serializers.Serializer):
        bk_biz_ids = serializers.ListField(
            label="业务ID列表，空列表表示全量授权", child=serializers.IntegerField(), allow_empty=True
        )
        app_names = serializers.ListField(
            label="应用名称列表",
            child=serializers.CharField(max_length=50),
            required=False,
            allow_empty=True,
            max_length=100,
        )
        query = serializers.CharField(label="服务名称关键字")
        limit = serializers.IntegerField(label="返回数量", min_value=1, max_value=100, default=20)

    def perform_request(self, data):
        scope = {"bk_biz_id__in": data["bk_biz_ids"]} if data["bk_biz_ids"] else {}
        if data.get("app_names"):
            scope["app_name__in"] = data["app_names"]
        limit = data.get("limit", 20)
        services = {}
        nodes = (
            TopoNode.objects.filter(
                **scope,
                topo_key__icontains=data["query"],
                updated_at__gte=datetime.datetime.now() - datetime.timedelta(days=TopoNode.EXPIRED_DAYS),
            )
            .order_by("id")
            .values("bk_biz_id", "app_name", "topo_key")[:limit]
        )
        for node in nodes:
            key = (node["bk_biz_id"], node["app_name"], node["topo_key"])
            services[key] = {"bk_biz_id": key[0], "app_name": key[1], "service_name": key[2]}
            if len(services) >= limit:
                return list(services.values())

        profiles = (
            ProfileService.objects.filter(**scope, name__icontains=data["query"])
            .order_by("bk_biz_id", "app_name", "name")
            .values("bk_biz_id", "app_name", "name")
            .distinct()[:limit]
        )
        for profile in profiles:
            key = (profile["bk_biz_id"], profile["app_name"], profile["name"])
            services[key] = {"bk_biz_id": key[0], "app_name": key[1], "service_name": key[2]}
            if len(services) >= limit:
                break
        return list(services.values())


class DiscoverQueryResource(Resource):
    many_response_data = True
    model = None
    cache_type = None
    discover_class = None

    @staticmethod
    def build_filter_params(data: dict) -> dict:
        """构建基础查询过滤条件"""
        return {
            "bk_biz_id": data["bk_biz_id"],
            "app_name": data["app_name"],
        }

    def apply_additional_filters(self, queryset, data: dict):
        """应用额外的过滤条件（子类可重写）"""
        return queryset

    def build_result_item(self, obj, updated_at) -> dict:
        """构建返回结果的单个项（子类必须实现）"""
        raise NotImplementedError("Subclass must implement build_result_item()")

    def sort_results(self, results: list) -> list:
        """对结果进行排序（子类可重写）"""
        return results

    def perform_request(self, data):
        # 1. 获取过期时间分界线，确保使用UTC时区
        retention = DiscoverHandler.get_app_retention(data["bk_biz_id"], data["app_name"])
        retention_cutoff = datetime.datetime.now(tz=pytz.UTC) - datetime.timedelta(retention)

        # 2. 构建查询并获取数据库对象
        filter_params = self.build_filter_params(data)
        queryset = self.model.objects.filter(**filter_params)
        queryset = self.apply_additional_filters(queryset, data)
        objs = list(queryset)

        # 3. 获取 discover_class（支持 @property 动态导入）
        discover_class = self.discover_class

        # 4. 批量获取缓存并合并更新时间
        id_to_updated_at = DiscoverHandler.batch_merge_cache_updated_time(
            data["bk_biz_id"], data["app_name"], self.cache_type, objs, discover_class
        )

        # 5. 根据合并后的时间进行过期过滤并构建结果
        result = []
        for obj in objs:
            updated_at = id_to_updated_at[obj.id]
            if updated_at >= retention_cutoff:
                result.append(self.build_result_item(obj, updated_at))

        # 6. 排序结果
        return self.sort_results(result)


class QueryTopoRelationResource(DiscoverQueryResource):
    model = TopoRelation
    cache_type = ApmCacheType.RELATION

    class RequestSerializer(serializers.Serializer):
        bk_biz_id = serializers.IntegerField(label="业务id")
        app_name = serializers.CharField(label="应用名称", max_length=50)
        from_topo_key = serializers.CharField(label="调用方Topo Key", allow_null=True, required=False)
        to_topo_key = serializers.CharField(label="被调方Topo Key", allow_null=True, required=False)
        filters = serializers.DictField(label="查询条件", allow_null=True, required=False, default={})

    @property
    def discover_class(self):
        from apm.core.discover.relation import RelationDiscover

        return RelationDiscover

    def apply_additional_filters(self, queryset, data: dict):
        """根据 from_topo_key 和 to_topo_key 进行额外过滤"""
        if data.get("from_topo_key"):
            queryset = queryset.filter(from_topo_key=data["from_topo_key"])
        if data.get("to_topo_key"):
            queryset = queryset.filter(to_topo_key=data["to_topo_key"])
        if data.get("filters"):
            queryset = queryset.filter(**data["filters"])
        return queryset

    def build_result_item(self, obj, updated_at) -> dict:
        """构建返回结果的单个项"""
        return {
            "id": obj.id,
            "bk_biz_id": obj.bk_biz_id,
            "app_name": obj.app_name,
            "from_topo_key": obj.from_topo_key,
            "to_topo_key": obj.to_topo_key,
            "kind": obj.kind,
            "to_topo_key_kind": obj.to_topo_key_kind,
            "to_topo_key_category": obj.to_topo_key_category,
            "extra_data": obj.extra_data,
        }


class QueryTopoInstanceResource(PageListResource):
    UNIQUE_UPDATED_AT = "updated_at"

    topo_instance_all_fields = [field.column for field in TopoInstance._meta.fields]
    merge_data_need_fields = [
        "updated_at",
        "topo_node_key",
        "instance_id",
        "instance_topo_kind",
        "component_instance_category",
        "component_instance_predicate_value",
        "sdk_name",
        "sdk_version",
        "sdk_language",
    ]

    class RequestSerializer(serializers.Serializer):
        bk_biz_id = serializers.IntegerField(label="业务id")
        app_name = serializers.CharField(label="应用名称", max_length=50)
        service_name = serializers.ListField(label="服务列表", required=False, default=[])
        filters = serializers.DictField(label="查询条件", required=False)
        page = serializers.IntegerField(required=False, label="页码", min_value=1)
        page_size = serializers.IntegerField(required=False, label="每页条数", min_value=1)
        sort = serializers.CharField(required=False, label="排序条件", allow_blank=True)
        fields = serializers.ListField(required=False, label="返回字段", default=[])

    class TopoInstanceSerializer(serializers.ModelSerializer):
        class Meta:
            model = TopoInstance
            fields = "__all__"

    def sort_data(self, queryset, sort_field: str):
        """
        updated_at 字段排序
        :param queryset: 结果集
        :param sort_field: 排序字段
        :return:
        """
        if sort_field in (self.UNIQUE_UPDATED_AT,):
            return sorted(queryset, key=lambda item: item["updated_at"])
        return sorted(queryset, key=lambda item: item["updated_at"], reverse=True)

    def filter_data(self, queryset, filter_flag):
        """
        updated_at 字段过滤
        :param queryset: 结果集
        :param filter_flag: 过滤字段
        :return:
        """
        if "updated_at__gte" in filter_flag:
            queryset = [i for i in queryset if i["updated_at"] >= filter_flag.get("updated_at__gte")]
        if "updated_at__gt" in filter_flag:
            queryset = [i for i in queryset if i["updated_at"] > filter_flag.get("updated_at__gt")]
        if "updated_at__lte" in filter_flag:
            queryset = [i for i in queryset if i["updated_at"] <= filter_flag.get("updated_at__lte")]
        if "updated_at__lt" in filter_flag:
            queryset = [i for i in queryset if i["updated_at"] < filter_flag.get("updated_at__lt")]
        if self.UNIQUE_UPDATED_AT in filter_flag:
            queryset = [i for i in queryset if i["updated_at"] == filter_flag.get("updated_at")]
        return queryset

    def pre_process(self, filter_params, validated_request_data):
        # 去除 updated_at 过滤条件
        filter_flag = {}
        for k in list(filter_params.keys()):
            if self.UNIQUE_UPDATED_AT in k:
                filter_flag[k] = filter_params.pop(k)

        sort_flag = ""
        sort = validated_request_data.get("sort")
        if sort and self.UNIQUE_UPDATED_AT in sort:
            sort_flag = sort
        return {"filter_flag": filter_flag, "sort_flag": sort_flag}

    def post_process(self, unique_params, data):
        if unique_params.get("sort_flag"):
            data = self.sort_data(data, unique_params.get("sort_flag"))
        if unique_params.get("filter_flag"):
            data = self.filter_data(data, unique_params.get("filter_flag"))
        return data

    def merge_data(self, instance_list, validated_request_data):
        merge_data = []
        name = ApmCacheHandler.get_cache_key(
            ApmCacheType.TOPO_INSTANCE, validated_request_data["bk_biz_id"], validated_request_data["app_name"]
        )
        cache_data = ApmCacheHandler().get_cache_data(name)
        # 更新 updated_at 字段
        for instance in instance_list:
            instance_data = InstanceDiscover.build_instance_data(instance)
            key = InstanceDiscover.to_cache_key(instance_data)

            if key in cache_data:
                instance["updated_at"] = datetime.datetime.fromtimestamp(cache_data.get(key)).strftime(
                    "%Y-%m-%d %H:%M:%S"
                )
            else:
                # 缓存中没有命中，使用数据库中的时间
                instance["updated_at"] = (
                    instance["updated_at"].astimezone().replace(tzinfo=None).strftime("%Y-%m-%d %H:%M:%S")
                )
            merge_data.append(instance)
        return merge_data

    def param_preprocessing(self, validated_request_data, total):
        """
        page, page_size, fields 预处理
        """
        page = validated_request_data.get("page") or 1
        page_size = validated_request_data.get("page_size") or total
        fields = validated_request_data.get("fields") or self.topo_instance_all_fields
        query_fields = copy.deepcopy(fields)
        sort_field = validated_request_data.get("sort")
        if sort_field and self.UNIQUE_UPDATED_AT in sort_field:
            query_fields.append(self.UNIQUE_UPDATED_AT)
        return page, page_size, query_fields

    def perform_request(self, validated_request_data):
        filter_params = DiscoverHandler.get_retention_filter_params(
            validated_request_data["bk_biz_id"], validated_request_data["app_name"]
        )
        filter_params["updated_at__gte"] = str(filter_params["updated_at__gte"])
        service_name = validated_request_data["service_name"]
        if service_name:
            filter_params["topo_node_key__in"] = service_name

        if validated_request_data.get("filters"):
            filter_params.update(validated_request_data["filters"])

        unique_params = self.pre_process(filter_params, validated_request_data)

        queryset = TopoInstance.objects.filter(**filter_params)

        total = queryset.count()

        page, page_size, fields = self.param_preprocessing(validated_request_data, total)

        # 排序
        sort_field = validated_request_data.get("sort")
        if sort_field and self.UNIQUE_UPDATED_AT not in sort_field:
            queryset = queryset.order_by(sort_field)

        # 新功能，包含字段 updated_at 时，从缓存中读取数据并更新 updated_at
        # 不含 updated_at 时，按需返回
        if self.UNIQUE_UPDATED_AT in fields:
            # 补充字段，防止 merge_data 报错
            tem_fields = set(fields) | set(self.merge_data_need_fields)
            data = [obj for obj in queryset.values(*tem_fields)]
            merge_data = self.merge_data(data, validated_request_data)
            data = self.post_process(unique_params, merge_data)
            # 去除补充的字段
            return_fields = validated_request_data.get("fields")
            if return_fields:
                data = [{field: i[field] for field in return_fields} for i in data]
            total = len(data)
        else:
            data = queryset

        res = self.handle_pagination(data=data, params={"page": page, "page_size": page_size})
        if isinstance(res, list):
            return {"total": total, "data": res}
        return {"total": total, "data": [obj for obj in res.values(*fields)]}


class QueryRootEndpointResource(DiscoverQueryResource):
    model = RootEndpoint
    cache_type = ApmCacheType.ROOT_ENDPOINT

    class RequestSerializer(serializers.Serializer):
        bk_biz_id = serializers.IntegerField(label="业务id")
        app_name = serializers.CharField(label="应用名称", max_length=50)

    @property
    def discover_class(self):
        from apm.core.discover.root_endpoint import RootEndpointDiscover

        return RootEndpointDiscover

    def build_result_item(self, obj, updated_at) -> dict:
        return {
            "endpoint_name": obj.endpoint_name,
            "category_id": obj.category_id,
            "service_name": obj.service_name,
        }


class FilterSerializer(serializers.Serializer):
    key = serializers.CharField(label="key", max_length=50)
    value = serializers.ListField(label="value", required=False, default=[])
    op = serializers.CharField(label="op", max_length=50)
    condition = serializers.CharField(label="condition", max_length=50, required=False)


class QuerySpanResource(Resource):
    class RequestSerializer(serializers.Serializer):
        bk_biz_id = serializers.IntegerField(label="业务id")
        app_name = serializers.CharField(label="应用名称", max_length=50)
        start_time = serializers.IntegerField(required=True, label="数据开始时间")
        end_time = serializers.IntegerField(required=True, label="数据开始时间")
        filter_params = serializers.ListField(required=False, label="过滤条件", child=FilterSerializer())
        fields = serializers.ListField(required=False, label="过滤字段")
        category = serializers.CharField(required=False, label="类别")
        group_keys = serializers.ListField(required=False, label="聚和字段", default=[])
        limit = serializers.IntegerField(required=False, label="限制数量", default=10_000, min_value=1)

    def perform_request(self, validated_request_data):
        bk_biz_id = validated_request_data["bk_biz_id"]
        app_name = validated_request_data["app_name"]
        application = ApmApplication.objects.filter(bk_biz_id=bk_biz_id, app_name=app_name).first()
        if not application:
            raise CustomException(_("业务下的应用: {} 不存在").format(app_name))

        param = {
            "start_time": validated_request_data["start_time"],
            "end_time": validated_request_data["end_time"],
            "filter_params": validated_request_data.get("filter_params"),
            "category": validated_request_data.get("category"),
        }
        if not validated_request_data.get("group_keys"):
            param["fields"] = validated_request_data.get("fields")
            param["limit"] = validated_request_data["limit"]
            return application.trace_datasource.query_span(**param)

        param["group_keys"] = validated_request_data.get("group_keys")
        return application.trace_datasource.query_span_with_group_keys(**param)


class QueryEndpointResource(DiscoverQueryResource):
    model = Endpoint
    cache_type = ApmCacheType.ENDPOINT

    class RequestSerializer(serializers.Serializer):
        bk_biz_id = serializers.IntegerField(label="业务id")
        app_name = serializers.CharField(label="应用名称", max_length=50)
        # start_time = serializers.IntegerField(required=True, label="数据开始时间")
        # end_time = serializers.IntegerField(required=True, label="数据开始时间")
        category = serializers.ListField(child=serializers.CharField(), required=False, label="类别", default=list)
        category_kind_value = serializers.CharField(required=False, label="类型具体值", default="")
        service_name = serializers.CharField(required=False, label="服务名称", allow_blank=True, default="")
        bk_instance_id = serializers.CharField(required=False, label="实例id", allow_blank=True, default="")
        filters = serializers.DictField(label="查询条件", required=False)

        def to_internal_value(self, data):
            """
            允许 "category:xxx"（单个字符串），
            也可以 "category:[]"（列表）
            """
            if isinstance(data, dict):
                category = data.get("category")
                # 单个字符串时转成列表
                if isinstance(category, str):
                    data["category"] = [category]
            return super().to_internal_value(data)

    @property
    def discover_class(self):
        from apm.core.discover.endpoint import EndpointDiscover

        return EndpointDiscover

    def apply_additional_filters(self, queryset, data: dict):
        """应用额外的过滤条件"""
        if data["category"]:
            queryset = queryset.filter(category_id__in=data["category"])
        if data["category_kind_value"]:
            queryset = queryset.filter(category_kind_value=data["category_kind_value"])
        if data["service_name"]:
            queryset = queryset.filter(service_name=data["service_name"])
        if data["bk_instance_id"]:
            instance = TopoInstance.objects.filter(
                instance_id=data["bk_instance_id"],
                bk_biz_id=data["bk_biz_id"],
                app_name=data["app_name"],
            ).first()
            queryset = queryset.filter(service_name=instance.topo_node_key)
        if data.get("filters"):
            queryset = queryset.filter(**data["filters"])
        return queryset

    def build_result_item(self, obj, updated_at) -> dict:
        return {
            "endpoint_name": obj.endpoint_name,
            "kind": obj.span_kind,
            "service_name": obj.service_name,
            "category_kind": {"key": obj.category_kind_key, "value": obj.category_kind_value},
            "category": obj.category_id,
            "extra_data": obj.extra_data,
            "app_name": obj.app_name,
            "created_at": obj.created_at,
            "updated_at": updated_at,
        }

    def sort_results(self, results: list) -> list:
        """按照更新时间倒序排序（最新的在前面）"""
        results.sort(key=lambda x: x["updated_at"], reverse=True)
        return results


class QueryEventResource(Resource):
    class RequestSerializer(serializers.Serializer):
        bk_biz_id = serializers.IntegerField(label="业务id")
        app_name = serializers.CharField(label="应用名称", max_length=50)
        start_time = serializers.IntegerField(required=True, label="数据开始时间")
        end_time = serializers.IntegerField(required=True, label="数据开始时间")
        filter_params = serializers.ListField(required=False, label="过滤条件", child=FilterSerializer())
        name = serializers.ListField(required=False, label="事件名称", default=[])
        category = serializers.CharField(required=False, label="类别")

    def perform_request(self, validated_request_data):
        bk_biz_id = validated_request_data["bk_biz_id"]
        app_name = validated_request_data["app_name"]
        application = ApmApplication.objects.filter(bk_biz_id=bk_biz_id, app_name=app_name).first()
        if not application:
            raise CustomException(_("业务下的应用: {} 不存在").format(app_name))

        return application.trace_datasource.query_event(
            start_time=validated_request_data["start_time"],
            end_time=validated_request_data["end_time"],
            name=validated_request_data["name"],
            filter_params=validated_request_data.get("filter_params"),
            category=validated_request_data.get("category"),
        )


class QuerySerializer(serializers.Serializer):
    bk_biz_id = serializers.IntegerField(label="业务id")
    app_name = serializers.CharField(label="应用名称", max_length=50)
    start_time = serializers.IntegerField(required=False, allow_null=True, default=None, label="数据开始时间")
    end_time = serializers.IntegerField(required=False, allow_null=True, default=None, label="数据开始时间")
    offset = serializers.IntegerField(required=False, label="偏移量", default=0)
    limit = serializers.IntegerField(required=False, label="每页数量", default=10)
    filters = serializers.ListSerializer(required=False, label="查询条件", child=TraceFilterSerializer())
    exclude_field = serializers.ListSerializer(required=False, label="排除字段", child=serializers.CharField())
    query_mode = serializers.ChoiceField(
        required=False,
        label="查询模式",
        choices=TraceListQueryMode.choices(),
        default=TraceListQueryMode.PRE_CALCULATION,
    )
    query_string = serializers.CharField(label="查询字符串", allow_blank=True, required=False)
    sort = serializers.ListSerializer(label="排序字段", required=False, child=serializers.CharField())

    def validate(self, attrs: dict[str, Any]) -> dict[str, Any]:
        has_start_time: bool = attrs.get("start_time") is not None
        has_end_time: bool = attrs.get("end_time") is not None
        if has_start_time != has_end_time:
            raise ValidationError(_("start_time 和 end_time 必须同时提供"))
        if not has_start_time and not QueryProxy.is_trace_or_span_id_query(
            attrs.get("filters"), attrs.get("query_string")
        ):
            raise ValidationError(_("仅 TraceID / SpanID 精确查询允许省略时间范围"))

        processed_sort: list[str] = []
        for ordering in attrs.get("sort") or []:
            if not ordering:
                continue
            if ordering.startswith("-"):
                processed_sort.append(ordering[1:] + " desc")
            else:
                processed_sort.append(ordering)

        attrs["sort"] = processed_sort
        return attrs


class QueryTraceListResource(Resource):
    """查询Trace概览信息列表"""

    RequestSerializer = QuerySerializer

    def perform_request(self, validated_data):
        if validated_data["query_mode"] == TraceListQueryMode.PRE_CALCULATION:
            qm = QueryMode.TRACE
        else:
            qm = QueryMode.ORIGIN_TRACE

        return QueryProxy(validated_data["bk_biz_id"], validated_data["app_name"]).query_list(
            qm,
            validated_data["start_time"],
            validated_data["end_time"],
            validated_data["limit"],
            validated_data["offset"],
            validated_data.get("filters"),
            validated_data.get("exclude_field"),
            validated_data.get("query_string"),
            validated_data.get("sort"),
        )


class QuerySpanListResource(Resource):
    """查询Span概览信息列表"""

    RequestSerializer = QuerySerializer

    def perform_request(self, validated_data):
        return QueryProxy(validated_data["bk_biz_id"], validated_data["app_name"]).query_list(
            QueryMode.SPAN,
            validated_data["start_time"],
            validated_data["end_time"],
            validated_data["limit"],
            validated_data["offset"],
            validated_data.get("filters"),
            validated_data.get("exclude_field"),
            validated_data.get("query_string"),
            validated_data.get("sort"),
        )


class QueryOptionValuesSerializer(serializers.Serializer):
    bk_biz_id = serializers.IntegerField(label="业务id")
    app_name = serializers.CharField(label="应用名称", max_length=50)
    start_time = serializers.IntegerField(required=True, label="数据开始时间")
    end_time = serializers.IntegerField(required=True, label="数据开始时间")
    fields = serializers.ListField(child=serializers.CharField(), label="查询字段")
    datasource_type = serializers.ChoiceField(
        required=False,
        label="数据源类型",
        default=ApmDataSourceConfigBase.TRACE_DATASOURCE,
        choices=(ApmDataSourceConfigBase.METRIC_DATASOURCE, ApmDataSourceConfigBase.TRACE_DATASOURCE),
    )
    filters = serializers.ListSerializer(label="查询条件", child=TraceFilterSerializer(), default=[])
    query_string = serializers.CharField(label="查询字符串", default="", allow_blank=True)
    limit = serializers.IntegerField(label="数量限制", default=500)


class QueryTraceOptionValues(Resource):
    """获取Trace候选值"""

    RequestSerializer = QueryOptionValuesSerializer

    def perform_request(self, validated_data):
        return QueryProxy(validated_data["bk_biz_id"], validated_data["app_name"]).query_option_values(
            QueryMode.TRACE,
            validated_data["datasource_type"],
            validated_data["start_time"],
            validated_data["end_time"],
            validated_data["fields"],
            validated_data["limit"],
            validated_data["filters"],
            validated_data["query_string"],
        )


class QuerySpanOptionValues(Resource):
    """获取Span候选值"""

    RequestSerializer = QueryOptionValuesSerializer

    def perform_request(self, validated_data):
        return QueryProxy(validated_data["bk_biz_id"], validated_data["app_name"]).query_option_values(
            QueryMode.SPAN,
            validated_data["datasource_type"],
            validated_data["start_time"],
            validated_data["end_time"],
            validated_data["fields"],
            validated_data["limit"],
            validated_data["filters"],
            validated_data["query_string"],
        )


class QueryTraceDetailResource(Resource):
    class RequestSerializer(serializers.Serializer):
        bk_biz_id = serializers.IntegerField(label="业务id")
        app_name = serializers.CharField(label="应用名称", max_length=50)
        trace_id = serializers.CharField(label="trace_id")
        displays = serializers.ListField(
            child=serializers.ChoiceField(
                choices=TraceWaterFallDisplayKey.choices(),
                default=TraceWaterFallDisplayKey.SOURCE_CATEGORY_OPENTELEMETRY,
            ),
            default=list,
            allow_empty=True,
            required=False,
        )
        query_trace_relation_app = serializers.BooleanField(required=False, default=False)

    def perform_request(self, validated_data):
        # otel data must be in displays choice
        displays = validated_data.get("displays")
        if TraceWaterFallDisplayKey.SOURCE_CATEGORY_OPENTELEMETRY not in displays:
            displays.append(TraceWaterFallDisplayKey.SOURCE_CATEGORY_OPENTELEMETRY)

        trace, relation_mapping, options = QueryProxy(
            validated_data["bk_biz_id"], validated_data["app_name"]
        ).query_trace_detail(
            trace_id=validated_data["trace_id"],
            displays=validated_data["displays"],
            bk_biz_id=validated_data["bk_biz_id"],
            query_trace_relation_app=validated_data["query_trace_relation_app"],
        )

        return {"trace_data": trace, "relation_mapping": relation_mapping, "options": options}


class QuerySpanDetailResource(Resource):
    class RequestSerializer(serializers.Serializer):
        bk_biz_id = serializers.IntegerField(label="业务id")
        app_name = serializers.CharField(label="应用名称", max_length=50)
        span_id = serializers.CharField(label="span_id")

    def perform_request(self, validated_data):
        return QueryProxy(validated_data["bk_biz_id"], validated_data["app_name"]).query_span_detail(
            validated_data["span_id"]
        )


class UpdateMetricFieldsResource(Resource):
    class RequestSerializer(serializers.Serializer):
        bk_biz_id = serializers.IntegerField(label="业务id")
        app_name = serializers.CharField(label="应用名称", max_length=50)
        field_list = serializers.ListField(label="字段列表")

    def perform_request(self, validated_request_data):
        bk_biz_id = validated_request_data["bk_biz_id"]
        app_name = validated_request_data["app_name"]
        application = ApmApplication.objects.filter(bk_biz_id=bk_biz_id, app_name=app_name).first()
        if not application:
            raise CustomException(_("业务下的应用: {} 不存在").format(app_name))
        return application.metric_datasource.update_fields(validated_request_data["field_list"])


class ListEsClusterInfoResource(Resource):
    class RequestSerializer(serializers.Serializer):
        bk_biz_id = serializers.IntegerField(label="业务id")

    def can_visible(self, bk_biz_id, visible_bk_biz) -> bool:
        if bk_biz_id == str(GLOBAL_CONFIG_BK_BIZ_ID):
            return True
        return bk_biz_id in visible_bk_biz

    def perform_request(self, validated_request_data: dict[str, Any]):
        bk_tenant_id = get_request_tenant_id(peaceful=True) or bk_biz_id_to_bk_tenant_id(
            validated_request_data["bk_biz_id"]
        )
        bk_biz_id = str(validated_request_data["bk_biz_id"])
        query_result = models.ClusterInfo.objects.filter(
            cluster_type=models.ClusterInfo.TYPE_ES, bk_tenant_id=bk_tenant_id
        )
        result = []
        for cluster in query_result:
            cluster_info = cluster.consul_config
            cluster_info.pop("auth_info", None)
            custom_option = cluster_info["cluster_config"].get("custom_option", {})
            try:
                custom_option = json.loads(custom_option) if custom_option else {"bk_biz_id": ""}
                cluster_info["cluster_config"]["custom_option"] = custom_option

                # 兼容日志平台可见业务
                cluster_create_biz_id = custom_option["bk_biz_id"]
                if str(bk_biz_id) == str(cluster_create_biz_id):
                    result.append(cluster_info)
                    continue

                visible_config = custom_option.get("visible_config", {})
                if visible_config:
                    # 1. 可见范围配置是使用visible_config字段控制
                    # {'visible_type': 'multi_biz', 'visible_bk_biz': [481], 'bk_biz_labels': {}}
                    visible_type = str(visible_config.get("visible_type"))
                    if visible_type == VisibleEnum.ALL_BIZ:
                        result.append(cluster_info)
                    elif visible_type == VisibleEnum.CURRENT_BIZ:
                        if str(bk_biz_id) == str(cluster_create_biz_id):
                            result.append(cluster_info)
                    elif visible_type == VisibleEnum.MULTI_BIZ:
                        if str(bk_biz_id) in [str(i) for i in visible_config.get("visible_bk_biz", [])]:
                            result.append(cluster_info)
                    elif visible_type == VisibleEnum.BIZ_ATTR:
                        # 如果CMDB的属性一致，则集群可见
                        bk_biz_labels = visible_config.get("bk_biz_labels", {})
                        bizs = api.cmdb.get_business(bk_biz_ids=[bk_biz_id])
                        if bizs and bizs[0]:
                            biz_obj = bizs[0]
                            if all(
                                [
                                    getattr(biz_obj, label_key) in label_val
                                    for label_key, label_val in bk_biz_labels.items()
                                ]
                            ):
                                result.append(cluster_info)
                else:
                    # 2. 老的可见范围配置是使用visible_bk_biz控制
                    custom_visible_bk_biz = custom_option.get("visible_bk_biz", [])
                    custom_visible_bk_biz = {str(item) for item in custom_visible_bk_biz} & {str(bk_biz_id)}
                    if (
                        self.can_visible(bk_biz_id, custom_visible_bk_biz)
                        or cluster_info["cluster_config"]["registered_system"]
                        == models.ClusterInfo.DEFAULT_REGISTERED_SYSTEM
                    ):
                        result.append(cluster_info)

            except ValueError:
                continue

        # 获取 Datalink 信息
        datalink = DataLink.get_data_link(bk_biz_id)
        return {"clusters": result, "datalink": datalink.to_json()}


class QueryAppByHostInstanceResource(Resource):
    class RequestSerializer(serializers.Serializer):
        class IpSerializer(serializers.Serializer):
            ip = serializers.CharField()
            bk_cloud_id = serializers.CharField()

        ips = serializers.ListField(child=IpSerializer(), allow_empty=True)

    def perform_request(self, validated_data):
        if not validated_data["ips"]:
            return {}

        res = {}
        for item in validated_data["ips"]:
            query = HostInstance.objects.filter(bk_cloud_id=item["bk_cloud_id"], ip=item["ip"])
            if not query.exists():
                continue
            for instance in query:
                key = f"{item['ip']}|{item['bk_cloud_id']}"
                if key in res:
                    res[key]["relations"].append(
                        {
                            "bk_biz_id": instance.bk_biz_id,
                            "app_name": instance.app_name,
                            "topo_node_key": instance.topo_node_key,
                        }
                    )
                else:
                    res[key] = {
                        "relations": [
                            {
                                "bk_biz_id": instance.bk_biz_id,
                                "app_name": instance.app_name,
                                "topo_node_key": instance.topo_node_key,
                            }
                        ]
                    }

        return res


class QueryTraceByIdsResource(Resource):
    class RequestSerializer(serializers.Serializer):
        bk_biz_id = serializers.IntegerField()
        trace_ids = serializers.ListField(child=serializers.CharField(), allow_empty=True)
        start_time = serializers.IntegerField()
        end_time = serializers.IntegerField()

    def perform_request(self, validated_request_data):
        """根据trace_id列表查询trace信息"""
        trace_ids = list(set(validated_request_data["trace_ids"]))
        if len(trace_ids) > settings.APM_APP_QUERY_TRACE_MAX_COUNT:
            logger.warning(
                f"QueryTraceByIdsResource len of trace_ids({len(trace_ids)}) has exceeded the maximum number({settings.APM_APP_QUERY_TRACE_MAX_COUNT})"
            )
            validated_request_data["trace_ids"] = trace_ids[: settings.APM_APP_QUERY_TRACE_MAX_COUNT]

        return QueryProxy.query_trace_by_ids(**validated_request_data)


class QueryTraceByHostInstanceResource(Resource):
    class RequestSerializer(serializers.Serializer):
        bk_biz_id = serializers.IntegerField()
        ip = serializers.CharField()
        bk_cloud_id = serializers.CharField()
        start_time = serializers.IntegerField()
        end_time = serializers.IntegerField()
        offset = serializers.IntegerField(default=0)
        limit = serializers.IntegerField(default=10)

    def perform_request(self, data):
        host_instance = DiscoverHandler.get_host_instance(data["bk_biz_id"], data["ip"], data["bk_cloud_id"])

        if not host_instance:
            return None

        trace_mapping, total = QueryProxy(host_instance.bk_biz_id, host_instance.app_name).query_simple_info(
            data["start_time"], data["end_time"], data["offset"], data["limit"]
        )

        return {
            "app_info": {"bk_biz_id": host_instance.bk_biz_id, "app_name": host_instance.app_name},
            "data": {"total": total, "data": trace_mapping},
        }


class QueryAppByTraceResource(Resource):
    CONCURRENT_NUMBER = 5

    class RequestSerializer(serializers.Serializer):
        bk_biz_id = serializers.IntegerField()
        trace_ids = serializers.ListField(child=serializers.CharField(), allow_empty=True)
        start_time = serializers.IntegerField()
        end_time = serializers.IntegerField()

    @classmethod
    def _exists_by_trace_ids(
        cls, app: ApmApplication, trace_ids: list[str], start_time: int, end_time: int
    ) -> dict[str, dict[str, int | str]]:
        app_info: dict[str, int | str] = {"bk_biz_id": app.bk_biz_id, "app_name": app.app_name}
        return {
            trace_id: app_info
            for trace_id in app.trace_datasource.query_exists_trace_ids(trace_ids, start_time, end_time)
        }

    def perform_request(self, validated_request_data):
        """根据trace_id列表查询对应app信息"""
        trace_ids = validated_request_data["trace_ids"]
        if len(trace_ids) > settings.APM_APP_QUERY_TRACE_MAX_COUNT:
            logger.warning(
                f"QueryTraceByIdsResource len of trace_ids({len(trace_ids)}) has exceeded the maximum number({settings.APM_APP_QUERY_TRACE_MAX_COUNT})"
            )
            trace_ids = trace_ids[: settings.APM_APP_QUERY_TRACE_MAX_COUNT]

        apps = ApmApplication.objects.filter(bk_biz_id=validated_request_data["bk_biz_id"])
        params = []
        for app in apps:
            params.append([app, trace_ids, validated_request_data["start_time"], validated_request_data["end_time"]])

        pool = ThreadPool(self.CONCURRENT_NUMBER)
        results = pool.map_ignore_exception(self._exists_by_trace_ids, params)
        res = {}
        for result in results:
            res.update(result)

        return res


class QueryHostInstanceResource(DiscoverQueryResource):
    model = HostInstance
    cache_type = ApmCacheType.HOST

    class RequestSerializer(serializers.Serializer):
        bk_biz_id = serializers.IntegerField()
        app_name = serializers.CharField()
        service_name = serializers.CharField(required=False)

    @property
    def discover_class(self):
        from apm.core.discover.host import HostDiscover

        return HostDiscover

    def apply_additional_filters(self, queryset, data: dict):
        """根据 service_name 进行额外过滤"""
        if data.get("service_name"):
            queryset = queryset.filter(topo_node_key=data["service_name"])
        return queryset

    def build_result_item(self, obj, updated_at) -> dict:
        return {
            "bk_cloud_id": obj.bk_cloud_id,
            "ip": obj.ip,
            "bk_host_id": obj.bk_host_id,
        }


class QueryRemoteServiceRelationResource(DiscoverQueryResource):
    model = RemoteServiceRelation
    cache_type = ApmCacheType.REMOTE_SERVICE_RELATION

    class RequestSerializer(serializers.Serializer):
        bk_biz_id = serializers.IntegerField()
        app_name = serializers.CharField()
        topo_node_key = serializers.CharField()
        category = serializers.CharField(allow_null=True, required=False)

    @property
    def discover_class(self):
        from apm.core.discover.remote_service_relation import RemoteServiceRelationDiscover

        return RemoteServiceRelationDiscover

    def apply_additional_filters(self, queryset, data: dict):
        """根据 topo_node_key 和 category 进行额外过滤"""
        queryset = queryset.filter(topo_node_key=data["topo_node_key"])
        if data.get("category"):
            queryset = queryset.filter(category=data["category"])
        return queryset

    def build_result_item(self, obj, updated_at) -> dict:
        return {
            "topo_node_key": obj.topo_node_key,
            "from_endpoint_name": obj.from_endpoint_name,
            "category": obj.category,
        }


class QueryLogRelationByIndexSetIdResource(Resource):
    """根据索引集 ID 获取关联的 APM 应用 (日志平台 Trace 检索跳转处使用)"""

    class RequestSerializer(serializers.Serializer):
        index_set_id = serializers.IntegerField()

        # bk_data_id，bk_biz_id，start_time，end_time 等参数用来限定自动关联范围
        # 索引集对应采集ID, 不一定有，这里只做尽可能的关联
        bk_data_id = serializers.IntegerField(required=False, label=_("索引集对应采集ID"), default=None)
        bk_biz_id = serializers.IntegerField(required=False, label="业务ID", default=0, allow_null=True)
        related_bk_biz_id = serializers.IntegerField(
            required=False, label="关联 CC 的业务ID", default=0, allow_null=True
        )
        start_time = serializers.IntegerField(required=False, label="关联开始时间", default=None, allow_null=True)
        end_time = serializers.IntegerField(required=False, label="关联结束时间", default=None, allow_null=True)

    def perform_request(self, data):
        from apm_web.models import LogServiceRelation

        # Step: 从服务关联中找
        log_relation = LogServiceRelation.filter_by_index_set_id(data["index_set_id"]).order_by("created_at").first()
        if log_relation:
            return {
                "bk_biz_id": log_relation.bk_biz_id,
                "app_name": log_relation.app_name,
                "service_name": log_relation.service_name,
            }

        # Step: 从自定义上报中找
        qs = LogDataSource.objects.filter(index_set_id=data["index_set_id"])
        if qs.exists():
            relate_log_data_source = qs.first()
            return {
                "bk_biz_id": relate_log_data_source.bk_biz_id,
                "app_name": relate_log_data_source.app_name,
            }

        # Step: 检查是否是 index_set
        ds = TraceDataSource.objects.filter(index_set_id=data["index_set_id"])
        if ds.exists():
            relate_ds = ds.first()
            return {
                "bk_biz_id": relate_ds.bk_biz_id,
                "app_name": relate_ds.app_name,
            }

        # Step: 通过 Pod / Host 的自动关联
        bk_data_id = data.get("bk_data_id")
        if bk_data_id:
            start_time = data.get("start_time")
            end_time = data.get("end_time")
            one_hour_seconds = 3600
            if not start_time or not end_time:
                # 取最近一小时的关联关系
                end_time = int(time.time())
                start_time = end_time - one_hour_seconds
            else:
                # 从日志平台传过来的时间是毫秒的时间戳，需要转换一下
                start_time = start_time // 1000
                end_time = end_time // 1000

            if end_time - start_time > one_hour_seconds:
                # 防止时间范围太大，导致接口查询过慢
                start_time = end_time - one_hour_seconds

            bk_data_id_bk_biz_id = data.get("bk_biz_id")
            related_bk_biz_id = data.get("related_bk_biz_id")
            response = api.unify_query.query_multi_resource_range(
                bk_biz_ids=[related_bk_biz_id or bk_data_id_bk_biz_id],
                query_list=[
                    {
                        "start_time": start_time,
                        "end_time": end_time,
                        "target_type": "apm_service_instance",
                        "source_info": {"bk_data_id": str(bk_data_id)},
                        "source_type": "datasource",
                        "step": f"{end_time - start_time}s",
                        "path_resource": ["datasource", "pod", "apm_service_instance"],
                    }
                ],
            )
            if response:
                for each_data in response.get("data", []):
                    for target in each_data.get("target_list", []):
                        for item in target.get("items", []):
                            app_name = item["apm_application_name"]
                            app = ApmApplication.objects.filter(
                                app_name=app_name, bk_biz_id__in=[bk_data_id_bk_biz_id, related_bk_biz_id]
                            ).first()
                            if app:
                                return {"bk_biz_id": app.bk_biz_id, "app_name": app_name}

        return {}


class QueryDiscoverRulesResource(Resource):
    class RequestSerializer(serializers.Serializer):
        bk_biz_id = serializers.IntegerField(required=False)
        app_name = serializers.CharField(required=False)
        filters = serializers.DictField(required=False, default={})
        global_guarantee = serializers.BooleanField(required=False, default=True)

    class ResponseSerializer(serializers.ModelSerializer):
        class Meta:
            model = ApmTopoDiscoverRule
            fields = "__all__"

    many_response_data = True

    def perform_request(self, data):
        filter_params = {}
        custom = False
        if data.get("bk_biz_id") and data.get("app_name"):
            filter_params["bk_biz_id"] = data["bk_biz_id"]
            filter_params["app_name"] = data["app_name"]
            custom = True
        else:
            filter_params["bk_biz_id"] = GLOBAL_CONFIG_BK_BIZ_ID

        filter_params.update(data["filters"])
        rules = ApmTopoDiscoverRule.objects.filter(**filter_params)

        if not rules.exists() and custom and data["global_guarantee"]:
            filter_params["bk_biz_id"] = GLOBAL_CONFIG_BK_BIZ_ID
            filter_params["app_name"] = ""
            rules = ApmTopoDiscoverRule.objects.filter(**filter_params)

        return rules


class QueryMetricDimensionsResource(Resource):
    class RequestSerializer(serializers.Serializer):
        bk_biz_id = serializers.IntegerField()
        app_name = serializers.CharField(allow_null=True, required=False)

    def perform_request(self, data):
        q = Q(bk_biz_id=data["bk_biz_id"])
        if data.get("app_name"):
            q &= Q(app_name=data["app_name"])

        dimensions = ApmMetricDimension.objects.filter(q)
        metric_dimensions = {}
        for q in dimensions:
            metric_dimensions.setdefault(q.span_kind, {}).setdefault(q.predicate_key, []).append(q.dimension_key)

        return [
            {"kind": kind, "predicate_key": predicate_key, "dimensions": dimensions}
            for kind, kind_configs in metric_dimensions.items()
            for predicate_key, dimensions in kind_configs.items()
        ]


class DeleteApplicationResource(Resource):
    class RequestSerializer(serializers.Serializer):
        application_id = serializers.IntegerField(label="应用id")

    def perform_request(self, data):
        app = ApmApplication.objects.filter(id=data["application_id"]).first()
        if not app:
            raise ValueError(_("应用不存在"))

        # Read-only resources are also loaded by Web processes without worker configuration.
        from apm.task.tasks import delete_application_async

        delete_application_async.delay(app.bk_biz_id, app.app_name, get_request_username())


class QueryBuiltinProfileDatasourceResource(Resource):
    """Query builtin profile datasource"""

    class ProfileDataSourceSerializer(serializers.ModelSerializer):
        bk_data_token = serializers.SerializerMethodField()

        def get_bk_data_token(self, obj: ProfileDataSource):
            params = {"bk_biz_id": obj.bk_biz_id, "app_name": obj.app_name, "profile_data_id": obj.bk_data_id}
            return transform_data_id_to_v1_token(**params)

        class Meta:
            model = ProfileDataSource
            fields = "__all__"

    def perform_request(self, validated_request_data: dict):
        builtin_source = ProfileDataSource.get_builtin_source()
        if builtin_source is None:
            raise ValueError(_("未找到内置数据源，请联系管理员创建"))

        return self.ProfileDataSourceSerializer(builtin_source).data


class EnableActiveProfilingResource(Resource):
    """按业务幂等创建主动 Profiling 的 Profiling 数据源与事件分组，并同步事件分组 DataID 到 consul"""

    class RequestSerializer(serializers.Serializer):
        bk_biz_id = serializers.IntegerField(label="业务ID")

    def perform_request(self, validated_request_data):
        from apm.task.tasks import refresh_active_profiling_consul_config

        bk_biz_id = validated_request_data["bk_biz_id"]
        self._enable_profiling_datasource(bk_biz_id)
        self._enable_event_datasource(bk_biz_id, get_request_username())
        refresh_active_profiling_consul_config.delay(bk_biz_id)

    def _enable_profiling_datasource(self, bk_biz_id):
        """开通业务的 Profiling 数据源，只建数据源不建应用，重复调用由 apply_datasource 内部短路"""
        ProfileDataSource.apply_datasource(bk_biz_id=bk_biz_id, app_name=BUILTIN_PROFILING_APP_NAME, option=True)

    def _enable_event_datasource(self, bk_biz_id, operator):
        """开通业务的事件分组，不写 monitor_web 自定义事件表"""
        if resource.metadata.query_event_group(bk_biz_id=bk_biz_id, event_group_name=BUILTIN_EVENT_GROUP_NAME):
            return

        resource.metadata.create_event_group(
            operator=operator,
            bk_data_id=self._get_or_create_event_data_id(bk_biz_id, operator),
            bk_biz_id=bk_biz_id,
            event_group_name=BUILTIN_EVENT_GROUP_NAME,
            label=BUILTIN_EVENT_GROUP_LABEL,
            data_label=BUILTIN_EVENT_GROUP_NAME,
        )

    def _get_or_create_event_data_id(self, bk_biz_id, operator):
        """DataID 与事件分组分两次调用创建，先复用上一次可能已创建成功的 DataID"""
        data_name = f"{bk_biz_id}_{BUILTIN_EVENT_GROUP_NAME}"
        try:
            return resource.metadata.query_data_source(data_name=data_name, with_rt_info=False)["bk_data_id"]
        except DataSource.DoesNotExist:
            pass

        return resource.metadata.create_data_id(
            bk_biz_id=bk_biz_id,
            data_name=data_name,
            data_description="主动 Profiling 内置资源，请勿删除",
            etl_config=EtlConfigs.BK_STANDARD_V2_EVENT.value,
            operator=operator,
            type_label=DataTypeLabel.EVENT,
            source_label=DataSourceLabel.CUSTOM,
            option={"inject_local_time": True},
        )["bk_data_id"]


# 查询默认读 MySQL 执行表，source=es 时按 Event ES 聚合
ACTIVE_PROFILING_QUERY_HANDLERS = {
    "mysql": ActiveProfilingExecutionQueryHandler,
    "es": ActiveProfilingEventQueryHandler,
}


class CheckActiveProfilingLagResource(Resource):
    """判定业务的主动 Profiling 预计算是否落后，结论写入共享缓存供列表查询读取；页面打开时由 SaaS 异步调用"""

    class RequestSerializer(serializers.Serializer):
        bk_biz_id = serializers.IntegerField(label="业务ID")

    def perform_request(self, validated_request_data):
        handler = ActiveProfilingExecutionQueryHandler(validated_request_data["bk_biz_id"])
        return {"lagging": handler.check_precalculate_lag() is not None}


class QueryActiveProfilingHostsResource(Resource):
    """查询主动 Profiling 已采数据：一台主机的一次执行一行，返回本页的行 data 与筛选后的总行数 total"""

    RequestSerializer = ActiveProfilingListRequestSerializer

    def perform_request(self, validated_request_data):
        handler = ACTIVE_PROFILING_QUERY_HANDLERS[validated_request_data["source"]](validated_request_data["bk_biz_id"])
        return handler.query_hosts(validated_request_data)


class ListActiveProfilingExecutionsResource(Resource):
    """查询主动 Profiling 任务历史：一次执行一行，返回本页的行 data 与筛选后的总行数 total"""

    RequestSerializer = ActiveProfilingListRequestSerializer

    def perform_request(self, validated_request_data):
        handler = ACTIVE_PROFILING_QUERY_HANDLERS[validated_request_data["source"]](validated_request_data["bk_biz_id"])
        return handler.list_executions(validated_request_data)


class QueryActiveProfilingTopKResource(Resource):
    """查询主动 Profiling 两个列表搜索框的候选值"""

    RequestSerializer = ActiveProfilingTopKRequestSerializer

    def perform_request(self, validated_request_data):
        handler = ACTIVE_PROFILING_QUERY_HANDLERS[validated_request_data["source"]](validated_request_data["bk_biz_id"])
        return handler.query_topk(validated_request_data)


class QueryActiveProfilingExecutionDetailResource(Resource):
    """查询主动 Profiling 单次执行详情及全部主机"""

    RequestSerializer = ActiveProfilingExecutionDetailRequestSerializer

    def perform_request(self, validated_request_data):
        handler = ACTIVE_PROFILING_QUERY_HANDLERS[validated_request_data["source"]](validated_request_data["bk_biz_id"])
        return handler.query_execution_detail(validated_request_data)


class CancelActiveProfilingExecutionResource(Resource):
    """取消主动 Profiling 执行"""

    RequestSerializer = ActiveProfilingExecutionCancelRequestSerializer

    def perform_request(self, validated_request_data):
        ActiveProfilingCancelHandler(validated_request_data["bk_biz_id"]).cancel(validated_request_data)


class RenameActiveProfilingExecutionResource(Resource):
    """修改单次执行的任务名：只改执行行上的任务名快照，计划本身的名字不变，允许重复；
    BMW 与执行汇总重算都不改任务名，不会被覆盖"""

    RequestSerializer = ActiveProfilingExecutionRenameRequestSerializer

    def perform_request(self, validated_request_data):
        execution = ActiveProfilingExecution.get_execution(
            get_request_tenant_id(),
            validated_request_data["bk_biz_id"],
            validated_request_data["scheduled_at"],
            validated_request_data.get("task_id"),
        )
        execution.task_name = validated_request_data["task_name"]
        execution.save(update_fields=["task_name", "updated_at"])


class ListActiveProfilingTasksResource(Resource):
    """查询主动 Profiling 的指定时间/周期计划"""

    RequestSerializer = ActiveProfilingTaskListRequestSerializer

    def perform_request(self, validated_request_data):
        page = validated_request_data["page"]
        page_size = validated_request_data["page_size"]
        # 同一时间写入的计划靠 id 兜底定序，避免翻页时行序抖动
        queryset = ActiveProfilingTask.objects.filter(bk_biz_id=validated_request_data["bk_biz_id"]).order_by(
            "-update_time", "-id"
        )
        if "task_id" in validated_request_data:
            queryset = queryset.filter(id=validated_request_data["task_id"])
        offset = (page - 1) * page_size
        return {
            "data": [self._serialize_task(task) for task in queryset[offset : offset + page_size]],
            "page": page,
            "page_size": page_size,
            "total": queryset.count(),
        }

    def _serialize_task(self, task):
        config = {field: getattr(task, field) for field in ActiveProfilingTask.CONFIG_FIELDS}
        return {
            "task_id": task.id,
            "task_status": ACTIVE_PROFILING_TASK_STATUS_BY_ENABLED[task.is_enabled],
            "deployment_status": self._display_deployment_status(task),
            "creator": task.create_user,
            "updated_at": int(task.update_time.timestamp() * 1000),
            **config,
        }

    @staticmethod
    def _display_deployment_status(task):
        """计划时间已过时列表显示已过期，不写库，定时清理仍按库里的成功状态拆除配置"""
        if task.deployment_status != ACTIVE_PROFILING_DEPLOYMENT_SUCCESS:
            return task.deployment_status
        schedule = task.schedule
        if schedule["type"] == "once_at":
            last_run_at = schedule["execute_at"]
        elif schedule["type"] == "cron":
            last_run_at = schedule.get("effective_end_at")
        else:
            last_run_at = None
        if last_run_at is not None and last_run_at < int(time.time() * 1000):
            return ACTIVE_PROFILING_DEPLOYMENT_EXPIRED
        return task.deployment_status


class SubmitActiveProfilingTaskResource(Resource):
    """提交主动 Profiling 的立即、指定时间或周期采集"""

    RequestSerializer = ActiveProfilingTaskSubmitRequestSerializer

    def perform_request(self, validated_request_data):
        """返回本次提交的 task_id：立即执行为执行行 id，计划为计划 ID。
        立即执行按计划时间定位时同一毫秒可能有多次执行，调用方带上 task_id 才能精确定位"""
        bk_biz_id = validated_request_data["bk_biz_id"]
        if validated_request_data["schedule"]["type"] == "immediate":
            return {"task_id": ActiveProfilingImmediateHandler(bk_biz_id).execute(validated_request_data)}

        handler = ActiveProfilingNodeManHandler(bk_biz_id)
        task = ActiveProfilingTask.create_task(bk_biz_id, validated_request_data)
        handler.deploy(task, validated_request_data.get("upgrade_host_ids"))
        return {"task_id": task.id}


class EditActiveProfilingTaskResource(Resource):
    """编辑主动 Profiling 计划"""

    RequestSerializer = ActiveProfilingTaskEditRequestSerializer

    def perform_request(self, validated_request_data):
        task = ActiveProfilingTask.get_task(validated_request_data["bk_biz_id"], validated_request_data["task_id"])
        handler = ActiveProfilingNodeManHandler(validated_request_data["bk_biz_id"])
        task.update_config(validated_request_data)
        handler.deploy(task, validated_request_data.get("upgrade_host_ids"))


class DeleteActiveProfilingTaskResource(Resource):
    """删除主动 Profiling 计划"""

    RequestSerializer = ActiveProfilingTaskRequestSerializer

    def perform_request(self, validated_request_data):
        task = ActiveProfilingTask.get_task(validated_request_data["bk_biz_id"], validated_request_data["task_id"])
        if task.is_enabled:
            raise ValueError(_("删除前请先停用计划"))

        if not ActiveProfilingNodeManHandler(validated_request_data["bk_biz_id"]).uninstall(task):
            raise ValueError(_("节点管理卸载失败，请稍后重试"))
        task.delete()


class SwitchActiveProfilingTaskResource(Resource):
    """启停主动 Profiling 计划"""

    RequestSerializer = ActiveProfilingTaskSwitchRequestSerializer

    def perform_request(self, validated_request_data):
        task = ActiveProfilingTask.get_task(validated_request_data["bk_biz_id"], validated_request_data["task_id"])
        handler = ActiveProfilingNodeManHandler(validated_request_data["bk_biz_id"])
        task.is_enabled = validated_request_data["enabled"]
        task.deployment_status = ACTIVE_PROFILING_DEPLOYMENT_DEPLOYING
        task.save()
        # SaaS 校验之后计划可能又被编辑，已移出计划的主机不用升级
        target_host_ids = {node["bk_host_id"] for node in task.target_config["nodes"]}
        upgrade_host_ids = [
            bk_host_id
            for bk_host_id in validated_request_data.get("upgrade_host_ids", [])
            if bk_host_id in target_host_ids
        ]
        handler.switch(task, upgrade_host_ids=upgrade_host_ids)


class GetBkDataFlowDetailResource(Resource):
    """获取APM在计算平台中创建的Flow列表"""

    class RequestSerializer(serializers.Serializer):
        bk_biz_id = serializers.IntegerField(label="业务id")
        app_name = serializers.CharField(label="应用名称", max_length=50)
        flow_type = serializers.ChoiceField(label="数据开始时间", choices=FlowType.choices)

    class FlowResponseSerializer(serializers.ModelSerializer):
        class Meta:
            model = BkdataFlowConfig
            fields = "__all__"

    def perform_request(self, validated_request_data):
        instance = FlowHelper.get_detail(**validated_request_data)
        if instance:
            return self.FlowResponseSerializer(instance=instance).data

        return None


class CreateOrUpdateBkdataFlowResource(Resource):
    """创建/更新计算平台Flow"""

    class RequestSerializer(serializers.Serializer):
        class TailSamplingConfigSerializer(serializers.Serializer):
            class TailConditions(serializers.Serializer):
                """尾部采样-采样规则数据格式"""

                condition_choices = (
                    ("and", "and"),
                    ("or", "or"),
                )

                condition = serializers.ChoiceField(label="Condition", choices=condition_choices, required=False)
                key = serializers.CharField(label="Key")
                method = serializers.ChoiceField(label="Method", choices=TailSamplingSupportMethod.choices)
                value = serializers.ListSerializer(label="Value", child=serializers.CharField())

            tail_percentage = serializers.IntegerField(label="尾部采样-采集百分比", required=False)
            tail_trace_session_gap_min = serializers.IntegerField(label="尾部采样-会话过期时间", required=False)
            tail_trace_mark_timeout = serializers.IntegerField(label="尾部采样-标记状态最大存活时间", required=False)
            tail_conditions = serializers.ListSerializer(child=TailConditions(), required=False, allow_empty=True)

        bk_biz_id = serializers.IntegerField(label="业务id")
        app_name = serializers.CharField(label="应用名称", max_length=50)
        flow_type = serializers.ChoiceField(label="Flow类型", choices=FlowType.choices)
        config = serializers.DictField(label="Flow配置", allow_empty=True)

    def perform_request(self, validated_data):
        bk_biz_id = validated_data["bk_biz_id"]
        app_name = validated_data["app_name"]

        # 目前仅支持创建尾部采样Flow
        if validated_data["flow_type"] == FlowType.TAIL_SAMPLING.value:
            ser = self.RequestSerializer.TailSamplingConfigSerializer(data=validated_data["config"])
            ser.is_valid(raise_exception=True)

            logger.info(
                f"[create_trace_tail_sampling] start create tail sampling, bk_biz_id: {bk_biz_id} app_name: {app_name}"
            )
            trace = TraceDataSource.objects.filter(bk_biz_id=bk_biz_id, app_name=app_name).first()
            if not trace:
                raise ValueError(f"没有找到app_name: {app_name}的Trace数据表")

            if settings.IS_ACCESS_BK_DATA:
                from apm.task.tasks import create_or_update_tail_sampling

                create_or_update_tail_sampling.delay(trace, ser.data, get_request_username())
                return

            raise ValueError("环境中未开启计算平台，无法创建")

        raise ValueError(f"不支持的Flow类型: {validated_data['flow_type']}")


class OperateApmDataIdResource(Resource):
    """操作APM Dataid的链路"""

    class RequestSerializer(serializers.Serializer):
        datalink_operate = (("stop", "暂停"), ("recover", "恢复"))

        bk_biz_id = serializers.IntegerField(label="业务id")
        app_name = serializers.CharField(label="应用名称", max_length=50)
        datasource_type = serializers.ChoiceField(label="采样类型", choices=DataSamplingLogTypeChoices.choices())
        operate = serializers.ChoiceField(choices=datalink_operate, label="操作")

    def perform_request(self, validated_data):
        if validated_data["datasource_type"] == DataSamplingLogTypeChoices.TRACE:
            datasource = TraceDataSource.objects.get(
                bk_biz_id=validated_data["bk_biz_id"], app_name=validated_data["app_name"]
            )
            # 共享数据源的多个应用复用同一 bk_data_id，单个应用暂停或恢复会影响共享池内所有应用的上报，因此需拒绝该操作
            if datasource.is_shared:
                raise ValueError(
                    f"应用 {validated_data['app_name']} 的 Trace 上报共享数据源，不支持单应用去暂停/恢复数据链路操作"
                )
            data_id = datasource.bk_data_id
        else:
            data_id = MetricDataSource.objects.get(
                bk_biz_id=validated_data["bk_biz_id"], app_name=validated_data["app_name"]
            ).bk_data_id

        ds = DataSource.objects.filter(bk_data_id=data_id).first()
        if not ds:
            raise ValueError(f"data_id: {data_id} not found in metadata.DataSource")

        logger.info(f"[OPERATE_APM_DATA_ID] --> {validated_data['operate']} dataId: {data_id}")
        if validated_data["operate"] == "stop":
            ds.is_enable = False
            ds.save()
            ds.delete_consul_config()
            return data_id

        ds.is_enable = True
        ds.save()
        ds.refresh_consul_config()
        return data_id


class QueryProfileServiceDetailResource(Resource):
    """查询Profile服务详情信息"""

    class RequestSerializer(serializers.Serializer):
        bk_biz_id = serializers.IntegerField()
        app_name = serializers.CharField(required=False)
        service_name = serializers.CharField(required=False, allow_null=True, allow_blank=True)
        data_type = serializers.CharField(required=False, allow_null=True, allow_blank=True)
        sample_type = serializers.CharField(required=False, allow_null=True, allow_blank=True)
        order = serializers.CharField(required=False, default="created_at")
        is_large = serializers.BooleanField(required=False, allow_null=True)
        last_check_time__gt = serializers.IntegerField(required=False, allow_null=True)

    class ResponseSerializer(serializers.ModelSerializer):
        last_check_time = serializers.DateTimeField(format="%Y-%m-%d %H:%M:%S")
        created_at = serializers.DateTimeField(format="%Y-%m-%d %H:%M:%S")
        updated_at = serializers.DateTimeField(format="%Y-%m-%d %H:%M:%S")

        class Meta:
            model = ProfileService
            fields = "__all__"

    many_response_data = True

    def perform_request(self, validated_data):
        params = {"bk_biz_id": validated_data["bk_biz_id"]}

        if validated_data.get("app_name"):
            params["app_name"] = validated_data["app_name"]
        if validated_data.get("service_name"):
            params["name"] = validated_data["service_name"]
        if validated_data.get("data_type"):
            params["data_type"] = validated_data["data_type"]
        if validated_data.get("sample_type"):
            params["sample_type"] = validated_data["sample_type"]
        if validated_data.get("is_large"):
            params["is_large"] = validated_data["is_large"]
        if validated_data.get("last_check_time__gt"):
            params["last_check_time__gt"] = datetime.datetime.fromtimestamp(validated_data["last_check_time__gt"])

        return ProfileService.objects.filter(**params).order_by(validated_data.get("order", "created_at"))


class QueryEbpfServiceListResource(Resource):
    class RequestSerializer(serializers.Serializer):
        bk_biz_id = serializers.IntegerField(label="业务 ID")

    def perform_request(self, validated_request_data):
        return DeepFlowQuery.list_app_service(validated_request_data["bk_biz_id"])


class QueryEbpfProfileResource(Resource):
    class RequestSerializer(serializers.Serializer):
        bk_biz_id = serializers.IntegerField(label="业务 ID")
        app_name = serializers.CharField(label="应用名称", max_length=50)
        service_name = serializers.CharField(label="服务名称")
        sample_type = serializers.CharField(required=False, allow_null=True, allow_blank=True)

    def perform_request(self, validated_request_data):
        return DeepFlowQuery.get_profile(
            validated_request_data["bk_biz_id"],
            validated_request_data["app_name"],
            validated_request_data["service_name"],
            validated_request_data.get("sample_type", ""),
            validated_request_data["start"],
            validated_request_data["end"],
        )


# ==================== 外部 API（网关侧对外简化调用入口） ====================


class CreateApplicationSimpleResource(Resource):
    from apm_web.meta.plugin.plugin import DeploymentEnum, LanguageEnum, Opentelemetry

    DEFAULT_PLUGIN_ID = Opentelemetry.id
    DEFAULT_DEPLOYMENT_IDS = [DeploymentEnum.CENTOS.id]
    DEFAULT_LANGUAGE_IDS = [LanguageEnum.PYTHON.id]

    DEFAULT_CLUSTER = "_default"
    CLUSTER_TYPE = "elasticsearch"

    class RequestSerializer(serializers.Serializer):
        bk_biz_id = serializers.IntegerField(label="业务id", required=False)
        app_name = serializers.RegexField(label="应用名称", max_length=50, regex=r"^[a-zA-Z0-9_.-]+$")
        app_alias = serializers.CharField(label="应用别名", max_length=255, required=False)
        description = serializers.CharField(label="描述", required=False, max_length=255, default="", allow_blank=True)
        plugin_id = serializers.CharField(label="插件ID", max_length=255, required=False)
        deployment_ids = serializers.ListField(
            label="环境", child=serializers.CharField(max_length=255), required=False
        )
        language_ids = serializers.ListField(label="语言", child=serializers.CharField(max_length=255), required=False)
        space_uid = serializers.CharField(label="空间唯一标识", required=False, default="")
        enabled_profiling = serializers.BooleanField(label="是否开启 Profiling 功能", required=False, default=False)
        enabled_trace = serializers.BooleanField(label="是否开启 Trace 功能", required=False, default=True)
        enabled_metric = serializers.BooleanField(label="是否开启 Metric 功能", required=False, default=True)
        enabled_log = serializers.BooleanField(label="是否开启 Log 功能", required=False, default=False)
        owners = serializers.ListField(
            label="负责人列表",
            child=serializers.CharField(),
            required=False,
            allow_empty=True,
        )

    def fill_default(self, validate_data):
        if not validate_data.get("bk_biz_id"):
            validate_data["bk_biz_id"] = settings.DEFAULT_BK_BIZ_ID

        if not validate_data.get("app_alias"):
            validate_data["app_alias"] = validate_data["app_name"]

        if not validate_data.get("plugin_id"):
            validate_data["plugin_id"] = self.DEFAULT_PLUGIN_ID

        if not validate_data.get("deployment_ids"):
            validate_data["deployment_ids"] = self.DEFAULT_DEPLOYMENT_IDS

        if not validate_data.get("language_ids"):
            validate_data["language_ids"] = self.DEFAULT_LANGUAGE_IDS

        validate_data["datasource_option"] = ApplicationHelper.get_default_storage_config(
            validate_data["bk_biz_id"], validate_data["app_name"]
        )

    def perform_request(self, validated_request_data):
        """api侧创建应用 需要保持和saas侧创建应用接口逻辑一致"""

        if validated_request_data.get("space_uid"):
            validated_request_data["bk_biz_id"] = space_uid_to_bk_biz_id(validated_request_data["space_uid"])

        from apm_web.meta.resources import CreateApplicationResource

        self.fill_default(validated_request_data)
        app = CreateApplicationResource()(**validated_request_data)
        return ApplicationInfoResource()(application_id=app["application_id"])["token"]


class UpdateApplicationSimpleResource(Resource):
    """外部系统更新 APM 应用信息（支持修改别名/描述/负责人，并对新增负责人主动授权）"""

    class RequestSerializer(serializers.Serializer):
        bk_biz_id = serializers.IntegerField(label="业务id", required=False)
        space_uid = serializers.CharField(label="空间唯一标识", required=False, default="")
        app_name = serializers.CharField(label="应用名称", max_length=50)
        app_alias = serializers.CharField(label="应用别名", max_length=255, required=False)
        description = serializers.CharField(label="描述", required=False, max_length=255, allow_blank=True)
        owners = serializers.ListField(
            label="负责人列表",
            child=serializers.CharField(),
            required=False,
            allow_empty=True,
        )

    def perform_request(self, validated_request_data):
        if validated_request_data.get("space_uid"):
            validated_request_data["bk_biz_id"] = space_uid_to_bk_biz_id(validated_request_data["space_uid"])

        from apm_web.models import Application
        from apm_web.meta.resources import SetupResource

        application = Application.origin_objects.filter(
            bk_biz_id=validated_request_data["bk_biz_id"],
            app_name=validated_request_data["app_name"],
        ).first()
        if not application:
            raise ValueError(
                f"应用不存在: bk_biz_id={validated_request_data['bk_biz_id']}, "
                f"app_name={validated_request_data['app_name']}"
            )

        setup_params = {"application_id": application.application_id}
        for field in ("app_alias", "description", "owners"):
            if field in validated_request_data:
                setup_params[field] = validated_request_data[field]

        if len(setup_params) == 1:
            # 只传了 application_id，没有任何可更新字段
            return {"application_id": application.application_id}

        SetupResource()(**setup_params)
        return {"application_id": application.application_id}


class DetailApplicationSimpleResource(Resource):
    """外部系统查询 APM 应用详情（在原详情基础上补充 SaaS 层的 owners 字段）"""

    RequestSerializer = ApplicationRequestSerializer

    def perform_request(self, validated_request_data):
        # 复用现有详情接口，拿到数据链路层的完整信息
        data = ApplicationInfoResource()(**validated_request_data)

        # 补充 SaaS 层管理属性 owners（数据层模型无此字段，需反查 apm_web.Application）
        owners: list = []
        try:
            from apm_web.models import Application as WebApplication

            web_app = WebApplication.origin_objects.filter(
                bk_biz_id=data.get("bk_biz_id"),
                app_name=data.get("app_name"),
            ).first()
            if web_app and web_app.owners:
                owners = list(web_app.owners)
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "get application owners failed, bk_biz_id=%s, app_name=%s, err=%s",
                data.get("bk_biz_id"),
                data.get("app_name"),
                exc,
            )

        data["owners"] = owners
        return data


class DeleteApplicationSimpleResource(Resource):
    RequestSerializer = ApplicationRequestSerializer

    def perform_request(self, validated_request_data):
        bk_biz_id = validated_request_data.get("bk_biz_id")
        app_name = validated_request_data.get("app_name")
        from apm_web.meta.resources import DeleteApplicationResource

        DeleteApplicationResource()(bk_biz_id=bk_biz_id, app_name=app_name)
        logger.info(f"删除应用 {app_name} 成功")


class StartApplicationSimpleResource(Resource):
    class RequestSerializer(ApplicationRequestSerializer):
        type = serializers.ChoiceField(label="开启/暂停类型", choices=TelemetryDataType.choices(), required=True)

    def perform_request(self, validated_request_data):
        from apm_web.meta.resources import StartResource

        return StartResource().request(validated_request_data)


class StopApplicationSimpleResource(Resource):
    class RequestSerializer(ApplicationRequestSerializer):
        type = serializers.ChoiceField(label="开启/暂停类型", choices=TelemetryDataType.choices(), required=True)

    def perform_request(self, validated_request_data):
        from apm_web.meta.resources import StopResource

        return StopResource().request(validated_request_data)


class QueryFieldsTopkResource(Resource):
    RequestSerializer = TraceFieldsTopkRequestSerializer

    def perform_request(self, validated_data):
        base_query_params = {
            "query_mode": validated_data["mode"],
            "start_time": validated_data["start_time"],
            "end_time": validated_data["end_time"],
            "query_string": validated_data["query_string"],
            "filters": validated_data["filters"],
        }
        proxy = QueryProxy(validated_data["bk_biz_id"], validated_data["app_name"])
        # 字段 topk 值字典
        field_topk_map = {}
        # 字段去重数字典
        field_distinct_map = {}
        field_total_map = {}
        fields = validated_data["fields"]
        # 查询字段总行数
        total_threads = [
            InheritParentThread(
                target=self.query_aggregated_value,
                args=(
                    proxy,
                    {**base_query_params, "field": field, "method": AggregatedMethod.COUNT.value},
                    field_total_map,
                ),
            )
            for field in fields
        ]
        run_threads(total_threads)

        # 查询字段去重数和topk值
        to_be_executed_threads = []
        for field in fields:
            if field_total_map[field] == 0:
                continue

            # 构建去重数查询线程
            to_be_executed_threads.append(
                InheritParentThread(
                    target=self.query_aggregated_value,
                    args=(
                        proxy,
                        {**base_query_params, "field": field, "method": AggregatedMethod.DISTINCT.value},
                        field_distinct_map,
                    ),
                )
            )

            # 构建topk查询线程
            to_be_executed_threads.append(
                InheritParentThread(
                    target=self.query_topk,
                    args=(
                        proxy,
                        {**base_query_params, "field": field, "limit": validated_data["limit"]},
                        field_topk_map,
                    ),
                )
            )
        run_threads(to_be_executed_threads)

        # 组装 topk 返回结果
        processed_topk_fields = []
        for field in fields:
            topk_field = {"field": field, "distinct_count": field_distinct_map.get(field, 0), "list": []}
            for field_topk in field_topk_map.get(field, []):
                topk_field["list"].append(
                    {
                        "value": field_topk["field_value"],
                        "count": field_topk["count"],
                        "proportions": format_percent(
                            100 * (field_topk["count"] / field_total_map[field]) if field_total_map[field] > 0 else 0,
                            precision=3,
                            sig_fig_cnt=3,
                            readable_precision=3,
                        ),
                    }
                )
            processed_topk_fields.append(topk_field)
        return processed_topk_fields

    @classmethod
    def query_aggregated_value(cls, proxy, query_params, field_aggregated_map):
        field_aggregated_map[query_params["field"]] = proxy.query_field_aggregated_value(**query_params)

    @classmethod
    def query_topk(cls, proxy, query_params, field_topk_map):
        field_topk_map[query_params["field"]] = proxy.query_field_topk(**query_params)


class QueryFieldStatisticsInfoResource(Resource):
    RequestSerializer = TraceFieldStatisticsInfoRequestSerializer

    @classmethod
    def _is_number_field(cls, field: dict[str, Any]) -> bool:
        """判断一个字段是否为数值类型。"""
        return EnabledStatisticsDimension.from_value(field["field_type"]).is_numeric()

    def perform_request(self, validated_data):
        proxy = QueryProxy(validated_data["bk_biz_id"], validated_data["app_name"])
        statistics_properties = [
            StatisticsProperty.TOTAL_COUNT.value,
            StatisticsProperty.FIELD_COUNT.value,
            StatisticsProperty.DISTINCT_COUNT.value,
        ]

        # 数值类型，补充数值类型统计信息
        if self._is_number_field(validated_data["field"]):
            statistics_properties.extend(
                [
                    StatisticsProperty.MAX.value,
                    StatisticsProperty.MIN.value,
                    StatisticsProperty.MEDIAN.value,
                    StatisticsProperty.AVG.value,
                ]
            )
        statistics_properties = set(statistics_properties) - set(validated_data["exclude_property"])

        statistics_info = {}
        run_threads(
            [
                InheritParentThread(
                    target=self.query_statistics_info,
                    args=(
                        proxy,
                        validated_data,
                        property_name,
                        statistics_info,
                    ),
                )
                for property_name in statistics_properties
            ]
        )
        # 格式化统计信息
        return self.process_statistics_info(statistics_info)

    @classmethod
    def query_statistics_info(cls, proxy, validated_data, property_name, statistics_info) -> None:
        query_property_method_map = StatisticsProperty.method_mapping()
        if property_name not in query_property_method_map:
            raise ValueError(_(f"未知的字段统计属性: {property_name}"))

        # 数值类型、不为字段计数时，需要计入空值。
        field: dict[str, Any] = validated_data["field"]
        filters: list[dict[str, Any]] = copy.deepcopy(validated_data["filters"])
        if property_name == StatisticsProperty.FIELD_COUNT.value:
            # 数值类型与布尔类型使用 exists 判断，其余类型排除空字符串
            use_exists = cls._is_number_field(field) or field["field_type"] == EnabledStatisticsDimension.BOOLEAN.value
            exclude_empty_operator: str = FilterOperator.EXISTS if use_exists else FilterOperator.NOT_EQUAL
            filters.append({"key": field["field_name"], "value": [""], "operator": exclude_empty_operator})

        statistics_info[property_name] = proxy.query_field_aggregated_value(
            validated_data["mode"],
            validated_data["start_time"],
            validated_data["end_time"],
            field["field_name"],
            query_property_method_map[property_name],
            filters,
            validated_data["query_string"],
        )

    @classmethod
    def process_statistics_info(cls, statistics_info: dict[str, Any]) -> dict[str, Any]:
        processed_statistics_info: dict[str, Any] = {}
        # 分类并处理结果
        for statistics_property, value in statistics_info.items():
            value = format_percent(value, 3, 3, 3)
            if statistics_property in [
                StatisticsProperty.MAX.value,
                StatisticsProperty.MIN.value,
                StatisticsProperty.MEDIAN.value,
                StatisticsProperty.AVG.value,
            ]:
                processed_statistics_info.setdefault("value_analysis", {})[statistics_property] = value
                continue
            processed_statistics_info[statistics_property] = value

        # 计算百分比
        if (
            StatisticsProperty.FIELD_COUNT.value in statistics_info
            and StatisticsProperty.TOTAL_COUNT.value in statistics_info
        ):
            field_percent = 0
            total_count = statistics_info[StatisticsProperty.TOTAL_COUNT.value]
            if total_count > 0:
                field_percent = statistics_info[StatisticsProperty.FIELD_COUNT.value] / total_count * 100
            processed_statistics_info["field_percent"] = format_percent(field_percent, 3, 3, 3)
        return processed_statistics_info


class QueryFieldStatisticsGraphResource(Resource):
    RequestSerializer = TraceFieldStatisticsGraphRequestSerializer

    def perform_request(self, validated_data):
        proxy = QueryProxy(validated_data["bk_biz_id"], validated_data["app_name"])
        # keyword类型，返回时序数据图
        field = validated_data["field"]
        values = field["values"]
        base_query_params = {
            "query_mode": validated_data["mode"],
            "start_time": validated_data["start_time"],
            "end_time": validated_data["end_time"],
            "query_string": validated_data["query_string"],
            "filters": validated_data["filters"],
            "field": field["field_name"],
        }
        if not EnabledStatisticsDimension.from_value(field["field_type"]).is_numeric():
            base_query_params["filters"].append(
                {
                    "key": field["field_name"],
                    "value": values,
                    "operator": FilterOperator.EQUAL,
                }
            )
            config = proxy.query_graph_config(**base_query_params)
            config.update(
                {
                    "query_method": validated_data["query_method"],
                    "time_alignment": validated_data["time_alignment"],
                    "null_as_zero": not validated_data["time_alignment"],
                    "start_time": config["start_time"] // 1000,
                    "end_time": config["end_time"] // 1000,
                }
            )
            return resource.grafana.graph_unify_query(config)

        min_value, max_value, distinct_count, interval_num = values[:4]
        if min_value is None or max_value is None:
            return self.process_graph_info([])

        # 字段枚举数量小于等于区间数量或者区间的最大数量小于等于区间数，直接查询枚举值返回
        if distinct_count is not None and (
            distinct_count <= interval_num or (max_value - min_value + 1) <= interval_num
        ):
            field_topk = proxy.query_field_topk(**base_query_params, limit=distinct_count)
            value_parser = float if EnabledStatisticsDimension.from_value(field["field_type"]).is_float() else int
            return self.process_graph_info(
                [
                    [topk_item["count"], value_parser(topk_item["field_value"])]
                    for topk_item in sorted(field_topk, key=lambda topk_item: topk_item["field_value"])
                ]
            )
        return self.process_graph_info(
            self.calculate_interval_buckets(
                base_query_params, proxy, self.calculate_intervals(min_value, max_value, interval_num)
            )
        )

    @classmethod
    def calculate_intervals(cls, min_value, max_value, interval_num):
        """
        计算区间
        :param min_value: int
            区间的最小值。
        :param max_value: int
            区间的最大值。
        :param interval_num: int
            区间数量。
        :return: List[Tuple[int, int]]
            返回各区间的元组列表，每个元组包含闭合区间 (最小值, 最大值)
        """
        left_x, _, bucket_size, num_buckets = HistogramNiceNumberGenerator.align_histogram_bounds(
            min_value, max_value, interval_num
        )
        return [(left_x + i * bucket_size, left_x + (i + 1) * bucket_size) for i in range(num_buckets)]

    @classmethod
    def process_graph_info(cls, buckets):
        """
        处理数值趋势图格式，和时序趋势图保持一致
        """
        # 如果只有一个 bucket，且数据为 0，则返回空数据
        if len(buckets) == 1 and buckets[0][0] == 0:
            buckets = []
        return {"series": [{"datapoints": buckets}]}

    @classmethod
    def calculate_interval_buckets(cls, base_query_params, proxy, intervals) -> list:
        """
        统计各区间计数
        """
        buckets = []
        run_threads(
            [
                InheritParentThread(
                    target=cls.collect_interval_buckets,
                    args=(
                        base_query_params,
                        proxy,
                        buckets,
                        interval,
                    ),
                )
                for interval in intervals
            ]
        )
        buckets.sort(key=lambda item: item[0])
        return [data_point for _start, data_point in buckets]

    @classmethod
    def collect_interval_buckets(cls, base_query_params, proxy, bucket, interval: tuple[int, int]):
        interval_query_params = copy.deepcopy(base_query_params)
        interval_query_params["filters"].append(
            {
                "key": interval_query_params["field"],
                "value": [interval[0], interval[1]],
                "operator": FilterOperator.BETWEEN,
            }
        )
        interval_query_params["method"] = AggregatedMethod.COUNT.value
        interval_count = proxy.query_field_aggregated_value(
            **interval_query_params,
        )
        bucket.append((interval[0], [interval_count, f"{interval[0]}-{interval[1]}"]))
