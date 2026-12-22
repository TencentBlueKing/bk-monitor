"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

import uuid

from django.conf import settings
from django.db import models, transaction
from django.db.transaction import atomic
from django.utils import timezone
from django.utils.functional import cached_property
from django.utils.translation import gettext_lazy as _

from apm.constants import DATABASE_CONNECTION_NAME
from apm.models.datasource import (
    ApmDataSourceConfigBase,
    LogDataSource,
    MetricDataSource,
    ProfileDataSource,
    TraceDataSource,
)
from apm.utils.report_event import EventReportHelper
from bkmonitor.utils.cipher import (
    transform_data_id_to_token,
    transform_data_id_to_v1_token,
)
from bkmonitor.utils.model_manager import AbstractRecordModel
from constants.apm import TelemetryDataType, normalize_app_name
from constants.common import DEFAULT_TENANT_ID


class ApmApplication(AbstractRecordModel):
    bk_biz_id = models.IntegerField("业务id")
    app_name = models.CharField("应用名称", max_length=50)
    app_alias = models.CharField("应用别名", max_length=128)
    description = models.CharField("应用描述", max_length=255)

    token = models.CharField("应用 Token", max_length=256, default="")

    is_enabled = models.BooleanField("是否启用", default=True)

    # 数据源开关
    is_enabled_log = models.BooleanField("是否开启 Logs 功能", default=False)
    is_enabled_trace = models.BooleanField("是否开启 Traces 功能", default=True)
    is_enabled_metric = models.BooleanField("是否开启 Metrics 功能", default=True)
    is_enabled_profiling = models.BooleanField("是否开启 Profiling 功能", default=False)
    # 租户id
    bk_tenant_id = models.CharField("租户ID", max_length=64, default=DEFAULT_TENANT_ID)

    class Meta:
        unique_together = ("app_name", "bk_biz_id")

    def start_trace(self):
        """开启 Trace 数据源"""
        TraceDataSource.start(bk_biz_id=self.bk_biz_id, app_name=self.app_name)
        self.is_enabled = True
        self.is_enabled_trace = True
        self.save(update_fields=["is_enabled", "is_enabled_trace"])

    def start_metric(self):
        """开启 Metric 数据源"""
        MetricDataSource.start(bk_biz_id=self.bk_biz_id, app_name=self.app_name)
        self.is_enabled = True
        self.is_enabled_metric = True
        self.save(update_fields=["is_enabled", "is_enabled_metric"])
        MetricRollupBinding.schedule(self.pk)

    def start_profiling(self):
        """开启 Profiling 数据源"""
        profile_datasource = ProfileDataSource.objects.filter(bk_biz_id=self.bk_biz_id, app_name=self.app_name).first()
        if not profile_datasource:
            # 没有则同步创建
            try:
                # Profile
                ProfileDataSource.apply_datasource(bk_biz_id=self.bk_biz_id, app_name=self.app_name, option=True)
            except Exception as e:  # noqa
                self.send_datasource_apply_alert(TelemetryDataType.PROFILING.value)
                raise e

        ProfileDataSource.start(self.bk_biz_id, self.app_name)
        self.is_enabled = True
        self.is_enabled_profiling = True
        self.save(update_fields=["is_enabled", "is_enabled_profiling"])

    def start_log(self):
        """开启 Log 数据源"""
        log_datasource = LogDataSource.objects.filter(bk_biz_id=self.bk_biz_id, app_name=self.app_name).first()
        if not log_datasource:
            # 没有则同步创建
            from apm.core.handlers.application_hepler import ApplicationHelper

            datasource_options = ApplicationHelper.get_default_storage_config(self.bk_biz_id, self.app_name)
            try:
                # Log
                LogDataSource.apply_datasource(
                    bk_biz_id=self.bk_biz_id,
                    app_name=self.app_name,
                    option=True,
                    **datasource_options,
                )
            except Exception as e:  # noqa
                self.send_datasource_apply_alert(TelemetryDataType.LOG.value)
                raise e

        LogDataSource.start(self.bk_biz_id, self.app_name)
        self.is_enabled = True
        self.is_enabled_log = True
        self.save(update_fields=["is_enabled", "is_enabled_log"])

    def stop_trace(self):
        # 已经是停用状态时直接返回，避免共享模式下重复 release 导致 usage_count 被多次递减
        if not self.is_enabled_trace:
            return
        TraceDataSource.stop(bk_biz_id=self.bk_biz_id, app_name=self.app_name)
        self.is_enabled_trace = False
        self.save(update_fields=["is_enabled_trace"])

    def stop_profiling(self):
        ProfileDataSource.stop(bk_biz_id=self.bk_biz_id, app_name=self.app_name)
        self.is_enabled_profiling = False
        self.save(update_fields=["is_enabled_profiling"])

    def stop_metric(self):
        MetricDataSource.stop(bk_biz_id=self.bk_biz_id, app_name=self.app_name)
        self.is_enabled_metric = False
        self.save(update_fields=["is_enabled_metric"])
        MetricRollupBinding.schedule(self.pk)

    def delete(self, *args, **kwargs):
        # 即使其他数据源停用失败，也要保留指标旁路的清理任务。
        application_id = self.pk
        result = super().delete(*args, **kwargs)
        MetricRollupBinding.schedule(application_id)
        return result

    def stop_log(self):
        LogDataSource.stop(bk_biz_id=self.bk_biz_id, app_name=self.app_name)
        self.is_enabled_log = False
        self.save(update_fields=["is_enabled_log"])

    @classmethod
    def get_application(cls, bk_biz_id, app_name):
        try:
            return ApmApplication.objects.get(bk_biz_id=bk_biz_id, app_name=app_name)
        except ApmApplication.DoesNotExist:
            raise ValueError(_("应用不存在"))

    def apply_datasource(
        self,
        trace_storage_config: dict | None,
        log_storage_config: dict | None,
        options: dict | None = None,
    ) -> None:
        """
        创建/更新应用的数据源 (支持重复执行)
        适用以下场景:
        1. 新建应用
        2. 更新应用数据源
        """
        if not options:
            options = {}

        # 功能开关缺失时从应用字段补充
        options.setdefault("is_enabled_trace", self.is_enabled_trace)
        options.setdefault("is_enabled_log", self.is_enabled_log)
        options.setdefault("is_enabled_metric", self.is_enabled_metric)
        options.setdefault("is_enabled_profiling", self.is_enabled_profiling)

        shared_datasource_types = options.get("shared_datasource_types", [])
        # 更新字段（只保留模型类的字段）
        model_field_names = {f.name for f in ApmApplication._meta.get_fields()}
        update_fields = {k: v for k, v in options.items() if k in model_field_names}
        ApmApplication.objects.filter(id=self.id).update(**update_fields)

        try:
            if trace_storage_config:
                # Trace
                TraceDataSource.apply_datasource(
                    bk_biz_id=self.bk_biz_id,
                    app_name=self.app_name,
                    option=options["is_enabled_trace"],
                    is_shared=ApmDataSourceConfigBase.TRACE_DATASOURCE in shared_datasource_types,
                    **trace_storage_config,
                )
        except Exception as e:  # noqa
            self.send_datasource_apply_alert(TelemetryDataType.TRACE.value)
            raise e

        if trace_storage_config:
            # 存储集群可能已切换，开启了尾部采样的应用需让 Flow 的 ES 写入目标跟随
            self._sync_tail_sampling_es_storage()

        try:
            # Metric
            MetricDataSource.apply_datasource(
                bk_biz_id=self.bk_biz_id, app_name=self.app_name, option=options["is_enabled_metric"]
            )
        except Exception as e:  # noqa
            self.send_datasource_apply_alert(TelemetryDataType.METRIC.value)
            raise e
        MetricRollupBinding.schedule(self.pk)

        try:
            if log_storage_config:
                # Log
                LogDataSource.apply_datasource(
                    bk_biz_id=self.bk_biz_id,
                    app_name=self.app_name,
                    option=options["is_enabled_log"],
                    owners=options.get("owners"),
                    **log_storage_config,
                )
        except Exception as e:  # noqa
            self.send_datasource_apply_alert(TelemetryDataType.LOG.value)
            raise e

        try:
            # Profile
            ProfileDataSource.apply_datasource(
                bk_biz_id=self.bk_biz_id,
                app_name=self.app_name,
                option=options["is_enabled_profiling"],
            )
        except Exception as e:  # noqa
            self.send_datasource_apply_alert(TelemetryDataType.PROFILING.value)
            raise e

        # 虚拟指标
        if self.bk_biz_id in settings.APM_CREATE_VIRTUAL_METRIC_ENABLED_BK_BIZ_ID:
            from apm.task.tasks import create_virtual_metric

            create_virtual_metric.delay(self.bk_biz_id, self.app_name)

    def _sync_tail_sampling_es_storage(self) -> None:
        """异步对齐尾部采样 Flow 的 ES 写入目标：Flow 停启需等待 BKBase 调和，不阻塞存储配置保存。"""
        from apm.core.handlers.bk_data.tail_sampling import TailSamplingFlow
        from apm.task.tasks import sync_tail_sampling_es_storage

        if not TailSamplingFlow.should_sync_v4_es_storage(self.bk_biz_id, self.app_name):
            return
        bk_biz_id, app_name = self.bk_biz_id, self.app_name
        # 在结果表存储切换提交后再投递，保证任务读到新集群。
        transaction.on_commit(
            lambda: sync_tail_sampling_es_storage.delay(bk_biz_id, app_name), using=DATABASE_CONNECTION_NAME
        )

    def send_datasource_apply_alert(self, data_type):
        EventReportHelper.report(
            f"[!!!] 应用: [{self.bk_biz_id}]{self.app_name} 创建/更新 {data_type} 数据源失败", application=self
        )

    @classmethod
    def check_application(cls, bk_biz_id, app_name):
        """检查应用是否已经存在"""
        # 1. 名称精确重名校验（大小写不敏感）：`MyApp` 与已存在的 `myapp` 视为同名
        if cls.origin_objects.filter(bk_biz_id=bk_biz_id, app_name__iexact=app_name).first():
            raise ValueError(f"应用: {app_name} 已被创建，请尝试更换应用名称")

        # 2. 归一化重名校验：`.`、`-` 会被替换为 `_`，大写字母会被统一小写化（详见 normalize_app_name），
        # 因此 `MyApp`、`my.app`、`my-app`、`my_app` 在系统内部会指向同一个 table_id，
        # 必须在建应用时拒绝冲突。参考：constants.apm.normalize_app_name
        normalized = normalize_app_name(app_name)
        conflict = (
            cls.origin_objects.filter(bk_biz_id=bk_biz_id)
            .exclude(app_name__iexact=app_name)
            .values_list("app_name", flat=True)
        )
        for exist_name in conflict:
            if normalize_app_name(exist_name) == normalized:
                raise ValueError(
                    f"应用: {app_name} 与已存在应用 {exist_name} 归一化后重名"
                    f"（`.`、`-` 会被统一处理为 `_`，大小写会被统一小写化），请更换应用名称"
                )

    @classmethod
    @atomic(using=DATABASE_CONNECTION_NAME)
    def create_application(
        cls, bk_tenant_id, bk_biz_id, app_name, app_alias, description, es_storage_config, options: dict | None = None
    ):
        cls.check_application(bk_biz_id, app_name)

        # step1: 创建应用
        application = cls.objects.create(
            bk_tenant_id=bk_tenant_id,
            bk_biz_id=bk_biz_id,
            app_name=app_name,
            app_alias=app_alias,
            token=uuid.uuid4().hex,  # 长度 32，(16 个随机字符的 16 进制表示)
            description=description,
        )

        # 只在创建时记录默认接入意愿，存量应用保存或恢复时不重新套用。
        cluster_id = settings.APM_METRIC_ROLLUP_DEFAULT_CLUSTERS.get(bk_tenant_id)
        if type(cluster_id) is int and cluster_id > 0:
            MetricRollupBinding.for_application(application, cluster_id).save(force_insert=True)

        # step2: 异步创建数据源
        from apm.task.tasks import create_application_async

        create_application_async.apply_async(args=(application.id, es_storage_config, options), countdown=3)

        return {
            "bk_biz_id": bk_biz_id,
            "app_name": app_name,
            "application_id": application.id,
            "datasource_option": es_storage_config,
        }

    @cached_property
    def trace_datasource(self) -> TraceDataSource:
        return TraceDataSource.objects.filter(bk_biz_id=self.bk_biz_id, app_name=self.app_name).first()

    @cached_property
    def metric_datasource(self):
        return MetricDataSource.objects.filter(bk_biz_id=self.bk_biz_id, app_name=self.app_name).first()

    @cached_property
    def profile_datasource(self):
        return ProfileDataSource.objects.filter(bk_biz_id=self.bk_biz_id, app_name=self.app_name).first()

    @cached_property
    def log_datasource(self):
        return LogDataSource.objects.filter(bk_biz_id=self.bk_biz_id, app_name=self.app_name).first()

    def get_bk_data_token(self):
        # 1. 优先使用 model 里的 token
        if self.token:
            return self.token

        # 2. 兼容逻辑，保留下面的 token 生成逻辑(历史已创建的应用，使用的是动态生成的 token)
        params = {
            "bk_biz_id": self.bk_biz_id,
            "app_name": self.app_name,
        }
        if self.trace_datasource:
            params["trace_data_id"] = self.trace_datasource.bk_data_id
        if self.metric_datasource:
            params["metric_data_id"] = self.metric_datasource.bk_data_id
        if self.log_datasource:
            params["log_data_id"] = self.log_datasource.bk_data_id
        if self.profile_datasource:
            params["profile_data_id"] = self.profile_datasource.bk_data_id
            # 一开始没有预留 profile 的位置，所以如果开启了 profile，需要走单独的函数生成 token
            return transform_data_id_to_v1_token(**params)
        return transform_data_id_to_token(**params)


class RootEndpoint(models.Model):
    id = models.BigAutoField(primary_key=True)
    bk_biz_id = models.IntegerField("业务id")
    app_name = models.CharField("应用名称", max_length=50)
    endpoint_name = models.CharField("接口", max_length=2048)
    service_name = models.CharField("服务名称", max_length=2048)
    category_id = models.CharField("分类名称", max_length=128)
    created_at = models.DateTimeField("创建时间", auto_now_add=True, db_index=True)
    updated_at = models.DateTimeField("更新时间", blank=True, null=True, auto_now=True, db_index=True)

    class Meta:
        index_together = [["bk_biz_id", "app_name"]]


class Endpoint(models.Model):
    id = models.BigAutoField(primary_key=True)
    bk_biz_id = models.IntegerField("业务id")
    app_name = models.CharField("应用名称", max_length=50)
    endpoint_name = models.CharField("接口", max_length=2048)
    service_name = models.CharField("服务名称", max_length=2048)
    category_id = models.CharField("分类名称", max_length=128)
    category_kind_key = models.CharField("分类类型key", max_length=255)
    category_kind_value = models.CharField("分类类型值", max_length=255)
    span_kind = models.IntegerField("跟踪类型", default=0)
    extra_data = models.TextField(null=True, verbose_name="额外数据")
    created_at = models.DateTimeField("创建时间", auto_now_add=True, db_index=True)
    updated_at = models.DateTimeField("更新时间", blank=True, null=True, auto_now=True, db_index=True)

    class Meta:
        index_together = [["bk_biz_id", "app_name"]]


class EbpfApplicationConfig(models.Model):
    bk_biz_id = models.IntegerField(verbose_name="业务id")
    application_id = models.IntegerField("应用Id")

    class Meta:
        verbose_name = "ebpf应用配置"


class BcsClusterDefaultApplicationRelation(models.Model):
    bk_biz_id = models.IntegerField("业务 ID")
    app_name = models.CharField("应用名称", max_length=50)

    cluster_id = models.CharField("集群 ID", max_length=128)

    class Meta:
        verbose_name = "BCS 集群中默认上报 APM 应用关联配置"

    @property
    def application(self):
        return ApmApplication.objects.filter(bk_biz_id=self.bk_biz_id, app_name=self.app_name).first()


class MetricRollupBinding(models.Model):
    """独立保留应用身份，删除应用后仍需按依赖顺序停用两张表。"""

    application_id = models.BigIntegerField(primary_key=True)
    bk_tenant_id = models.CharField(max_length=64)
    bk_biz_id = models.IntegerField()
    app_name = models.CharField(max_length=50)
    cluster_id = models.PositiveIntegerField()
    enabled = models.BooleanField(default=True)
    bk_data_id = models.PositiveIntegerField(null=True)
    source_table_id = models.CharField(max_length=128, default="")
    available_from = models.BigIntegerField(null=True)
    publish_pending = models.BooleanField(default=False)
    raw_table_id = models.CharField(max_length=128, default="")
    aggregate_table_id = models.CharField(max_length=128, default="")
    started_at = models.DateTimeField(null=True)
    next_check = models.DateTimeField(null=True, db_index=True)
    status = models.CharField(max_length=128, default="waiting_for_metric")

    @classmethod
    def for_application(cls, application: ApmApplication, cluster_id: int) -> "MetricRollupBinding":
        return cls(
            application_id=application.pk,
            bk_tenant_id=application.bk_tenant_id,
            bk_biz_id=application.bk_biz_id,
            app_name=application.app_name,
            cluster_id=cluster_id,
        )

    @classmethod
    def schedule(cls, application_id: int) -> None:
        # 只唤醒已登记的应用，Worker 在事务提交后读取最新开关。
        cls.objects.filter(pk=application_id).update(next_check=timezone.now())
