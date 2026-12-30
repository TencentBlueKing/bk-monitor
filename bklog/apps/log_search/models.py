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

import datetime
import hashlib
import json
import os
import sys
import time
from collections import defaultdict
from contextlib import contextmanager
from typing import Any

import arrow
from django.conf import settings
from django.core.cache import cache
from django.core.cache.backends.locmem import LocMemCache
from django.db import connection, models
from django.db.models import Exists, OuterRef, Q, Value
from django.db.models.fields.json import KeyTransform, KeyTransformExact
from django.db.models.functions import Cast
from django.db.transaction import atomic, on_commit
from django.utils.html import format_html
from django.utils.translation import gettext_lazy as _
from jinja2 import FileSystemLoader
from jinja2.sandbox import SandboxedEnvironment as Environment
from redis.exceptions import RedisError

from apps.api import TransferApi
from apps.constants import USERNAME_MAX_LENGTH, SpacePropertyEnum
from apps.exceptions import BizNotExistError, ValidationError
from apps.feature_toggle.handlers.toggle import feature_switch
from apps.log_clustering.constants import PatternEnum, YearOnYearEnum
from apps.log_databus.constants import DORIS_CLUSTER_TYPE, EsSourceType
from apps.log_search.constants import (
    MAX_REPORT_TAGS,
    ASYNC_EXPORT_SCENE_ID,
    DEFAULT_INDEX_SET_FIELDS_CONFIG_NAME,
    DEFAULT_TIME_FIELD,
    ExportJobStatus,
    ExportSearchType,
    ExportStatus,
    ExportType,
    INDEX_SET_NO_DATA_CHECK_INTERVAL,
    INDEX_SET_NO_DATA_CHECK_PREFIX,
    INDEX_SET_NOT_EXISTED,
    CollectorScenarioEnum,
    CustomTypeEnum,
    EncodingsEnum,
    EtlConfigEnum,
    FavoriteGroupType,
    FavoriteListOrderType,
    FavoriteSourceType,
    FavoriteType,
    FavoriteVisibleType,
    FieldBuiltInEnum,
    FieldDataTypeEnum,
    FieldDateFormatEnum,
    GlobalCategoriesEnum,
    GlobalTypeEnum,
    IndexSetType,
    InnerTag,
    SearchMode,
    SearchScopeEnum,
    SeparatorEnum,
    StorageDurationTimeEnum,
    TagColor,
    TimeFieldTypeEnum,
    TimeFieldUnitEnum,
    TimeZoneEnum,
    LogBuiltInFieldTypeEnum,
    IndexSetDataType,
    PLATFORM_INDEX_OWNER_SPACE_UID_FIELD,
    PlatformIndexVisibleType,
)
from apps.log_search.exceptions import (
    AsyncExportRequestBusyException,
    ConcurrentExportLimitException,
    CouldNotFindTemplateException,
    DefaultConfigNotAllowedDelete,
    GetAllFieldsException,
    GrepRouteTargetTableNotReadyException,
    IndexSetNameDuplicateException,
    ScenarioNotSupportedException,
    SourceDuplicateException,
)
from apps.log_search.utils import display_index_set_name, fetch_request_username
from apps.log_search.export.models import ExportJob  # noqa: F401
from apps.models import (
    JsonField,
    MultiStrSplitByCommaField,
    OperateRecordModel,
    SoftDeleteModel,
    model_to_dict,
)
from apps.utils.base_crypt import BaseCrypt
from apps.utils.db import array_group, array_hash
from apps.utils.local import get_request_app_code, get_request_tenant_id
from apps.utils.log import logger
from apps.utils.time_handler import (
    datetime_to_timestamp,
    timestamp_to_datetime,
    timestamp_to_timeformat,
)
from bkm_ipchooser.constants import CommonEnum
from bkm_space.api import AbstractSpaceApi
from bkm_space.define import Space as SpaceDefine
from bkm_space.define import SpaceTypeEnum
from bkm_space.utils import (
    batch_space_uid_to_bk_biz_id,
    bk_biz_id_to_space_uid,
    parse_space_uid,
    space_uid_to_bk_biz_id,
)


class GlobalConfig(models.Model):
    """
    全局变量：统一管理全局变量
    - category 数据分类（二级分类，目前只支持HOST方式，不使用CMDB服务实例变量）
    - data_encoding 编码格式
    - data_delimiter 分隔符列表
    - storage_duration_time：数据保存时间
    - collector_scenario：采集场景：行日志、段日志、window event等
    """

    config_id = models.CharField(_("配置标识"), max_length=32, primary_key=True)
    configs = JsonField(_("具体配置"))

    @classmethod
    def get_configs(cls) -> dict:
        """
        获取所有全局配置
        :return: dict[config_id: configs] 所有全局配置
        """
        configs = {
            config.config_id: config.configs
            for config in cls.objects.all()
            if config.config_id not in ["APIGW_PUBLIC_KEY"]
        }
        # 过期时间
        configs[GlobalTypeEnum.STORAGE_DURATION_TIME.value] = StorageDurationTimeEnum.get_choices_list_dict()
        # 分类
        configs[GlobalTypeEnum.CATEGORY.value] = GlobalCategoriesEnum.get_init_categories()
        # 接入场景
        configs[GlobalTypeEnum.COLLECTOR_SCENARIO.value] = CollectorScenarioEnum.get_choices_list_dict()
        # 清洗场景
        configs[GlobalTypeEnum.ETL_CONFIG.value] = EtlConfigEnum.get_choices_list_dict()
        # 字段类型
        configs[GlobalTypeEnum.FIELD_DATA_TYPE.value] = FieldDataTypeEnum.get_choices_list_dict()
        # 时间格式
        configs[GlobalTypeEnum.Field_DATE_FORMAT.value] = FieldDateFormatEnum.get_choices_list_dict()
        # 系统内置字段
        configs[GlobalTypeEnum.FIELD_BUILT_IN.value] = FieldBuiltInEnum.get_choices_list_dict()
        # 时区
        configs[GlobalTypeEnum.TIME_ZONE.value] = TimeZoneEnum.get_choices_list_dict()
        # 分隔符
        configs[GlobalTypeEnum.DATA_DELIMITER.value] = SeparatorEnum.get_choices_list_dict()
        # 时间字段类型
        configs[GlobalTypeEnum.TIME_FIELD_TYPE.value] = TimeFieldTypeEnum.get_choices_list_dict()
        # 时间字段单位
        configs[GlobalTypeEnum.TIME_FIELD_UNIT.value] = TimeFieldUnitEnum.get_choices_list_dict()
        # 日志编码
        configs[GlobalTypeEnum.DATA_ENCODING.value] = EncodingsEnum.get_choices_list_dict()
        # ES日志来源类型
        configs[GlobalTypeEnum.ES_SOURCE_TYPE.value] = EsSourceType.get_choices_list_dict()
        # 日志聚类
        configs[GlobalTypeEnum.LOG_CLUSTERING_LEVEL.value] = list(PatternEnum.get_dict_choices().keys())
        configs[GlobalTypeEnum.LOG_CLUSTERING_YEAR_ON_YEAR.value] = YearOnYearEnum.get_choices_list_dict()
        # 自定义上报
        configs[GlobalTypeEnum.DATABUS_CUSTOM.value] = CustomTypeEnum.get_choices_list_dict()
        # 主机标识优先级
        configs[GlobalTypeEnum.HOST_IDENTIFIER_PRIORITY.value] = []
        host_identifier_priority = settings.HOST_IDENTIFIER_PRIORITY.split(",")
        for i in host_identifier_priority:
            if i in CommonEnum.DEFAULT_HOST_FIELDS.value and i in CommonEnum.IPCHOOSER_FIELD_MAP.value:
                configs[GlobalTypeEnum.HOST_IDENTIFIER_PRIORITY.value].append(CommonEnum.IPCHOOSER_FIELD_MAP.value[i])
        # 是否容器化部署
        configs[GlobalTypeEnum.IS_K8S_DEPLOY.value] = settings.IS_K8S_DEPLOY_MODE
        # 网关域名
        configs[GlobalTypeEnum.PAAS_API_HOST.value] = (
            settings.PAAS_API_HOST if settings.DEPLOY_MODE == "kubernetes" else settings.BK_PAAS_HOST
        )
        # Cookie域名
        configs[GlobalTypeEnum.BK_DOMAIN.value] = settings.BK_DOMAIN
        configs[GlobalTypeEnum.RETAIN_EXTRA_JSON.value] = settings.RETAIN_EXTRA_JSON
        # 日志内置字段列表
        configs[GlobalTypeEnum.LOG_BUILT_IN_FIELD.value] = LogBuiltInFieldTypeEnum.get_choices()
        return configs

    class Meta:
        verbose_name = _("00_全局配置")
        verbose_name_plural = _("00_全局配置")


# todo 翻译映射表（key(中文), language(和settings.language对应), content(翻译语言内容)）
# 全量获取后获得 (key, language): content内容  根据key中文 + language 获取对应翻译内容
# class TranslateRelationship


class Scenario:
    """
    接入场景
    """

    LOG = "log"
    BKDATA = "bkdata"
    ES = "es"

    CHOICES = (
        (LOG, _("采集接入")),
        (BKDATA, _("数据平台")),
        (ES, _("第三方ES")),
    )

    @classmethod
    def get_scenarios(cls):
        data = []
        for key, value in cls.CHOICES:
            if feature_switch(f"scenario_{key}"):
                data.append({"scenario_id": key, "scenario_name": value})
        return data


class ProjectInfo(SoftDeleteModel):
    project_id = models.AutoField(_("项目ID"), primary_key=True)
    project_name = models.CharField(_("项目名称"), max_length=64)
    bk_biz_id = models.IntegerField(_("业务ID"), null=True, default=None)
    bk_app_code = models.CharField(_("接入的来源APP"), max_length=64)
    time_zone = models.CharField(_("时区"), max_length=64)
    description = models.TextField(_("描述"), null=True)
    ip_topo_switch = models.BooleanField(_("是否可以使用ip快选"), default=True)
    is_v3_biz = models.BooleanField(_("是否为 CMDB V3 业务"), default=True)
    is_v3_mixed = models.BooleanField(_("是否混合使用CMDB V3 业务"), default=False)
    feature_toggle = models.CharField(_("功能白名单"), max_length=255, default=None, null=True)

    @classmethod
    def get_cmdb_projects(cls):
        return array_hash(
            ProjectInfo.objects.exclude(bk_biz_id__isnull=True).values("project_id", "bk_biz_id"),
            "bk_biz_id",
            "project_id",
        )

    @classmethod
    def get_bizs(cls, biz_ids=None):
        """
        获取CMDB业务列表
        """
        qs = ProjectInfo.objects.filter()
        if biz_ids:
            qs = qs.filter(bk_biz_id__in=biz_ids)
        return [{"bk_biz_id": item.bk_biz_id, "bk_biz_name": item.project_name} for item in qs.all()]

    def get_feature_toggle(self):
        if not self.feature_toggle:
            return []
        feature_toggles = []
        for item in self.feature_toggle.split(","):
            if not item:
                continue
            feature_toggles.append(item.strip())
        return feature_toggles

    @classmethod
    def get_biz(cls, biz_id=None):
        projects = ProjectInfo.objects.filter(bk_biz_id=biz_id)
        if not projects.exists():
            raise BizNotExistError(BizNotExistError.MESSAGE.format(bk_biz_id=biz_id))

        project = projects.first()
        return {"bk_biz_id": project.bk_biz_id, "bk_biz_name": project.project_name}

    @classmethod
    def get_project(cls, biz_id=None):
        projects = ProjectInfo.objects.filter(bk_biz_id=biz_id)
        if not projects.exists():
            raise BizNotExistError(BizNotExistError.MESSAGE.format(bk_biz_id=biz_id))
        project = projects.first()
        return {"project_id": project.project_id, "bk_biz_name": project.project_name}

    class Meta:
        verbose_name = _("项目列表")
        verbose_name_plural = _("02_项目列表")


class AccessSourceConfig(SoftDeleteModel):
    """
    properties: 对于用户ES的敏感信息必须使用加密方式写入
    """

    source_id = models.AutoField(_("数据源ID"), primary_key=True)
    source_name = models.CharField(_("数据源名称"), max_length=64)
    scenario_id = models.CharField(_("接入场景标识"), max_length=64, choices=Scenario.CHOICES)
    space_uid = models.CharField(_("空间唯一标识"), blank=True, default="", max_length=256)
    project_id = models.IntegerField(_("项目ID"), null=True, default=None)

    properties = JsonField(_("属性"), default=None, null=True)
    orders = models.IntegerField(_("顺序"), default=0)
    is_editable = models.BooleanField(_("是否可以编辑"), default=True)

    def save(self, *args, **kwargs):
        queryset = AccessSourceConfig.objects.filter(space_uid=self.space_uid, source_name=self.source_name).first()

        # 判断名称是否重复
        if queryset and queryset.source_id != self.source_id:
            raise SourceDuplicateException(SourceDuplicateException.MESSAGE.format(source_name=self.source_name))

        if self.scenario_id == Scenario.ES and not self.is_deleted:
            # 同项目下，不允许添加相同ip和端口的数据源
            for source in AccessSourceConfig.objects.filter(space_uid=self.space_uid):
                if (
                    source.properties["es_host"] == self.properties["es_host"]
                    and source.properties["es_port"] == self.properties["es_port"]
                    and source.source_id != self.source_id
                ):
                    raise SourceDuplicateException(
                        _("此空间[{space_uid}]下已存在 {es_host}:{es_port}的ES数据源 ——名称为：[{source_name}]").format(
                            space_uid=self.space_uid,
                            es_host=self.properties["es_host"],
                            es_port=self.properties["es_port"],
                            source_name=source.source_name,
                        )
                    )

        self.properties["es_password"] = BaseCrypt().encrypt(self.properties["es_password"])

        super().save(*args, **kwargs)

    def decode_password(self):
        """
        ES属性加密（仅针对ES密码）
        """
        if self.scenario_id == Scenario.ES:
            if not self.properties.get("es_password"):
                return ""
            return BaseCrypt().decrypt(self.properties["es_password"])
        else:
            raise ScenarioNotSupportedException(_("暂不支持除ES自定义场景意外的其它场景"))

    class Meta:
        ordering = ("-orders", "-source_id")
        verbose_name = _("ES集群配置")
        verbose_name_plural = _("03_ES集群配置")


class LogIndexSet(SoftDeleteModel):
    class Status:
        """
        审批状态
        """

        PENDING = "pending"
        NORMAL = "normal"

    index_set_id = models.AutoField(_("索引集ID"), primary_key=True)
    index_set_name = models.CharField(_("索引集名称"), max_length=64)
    space_uid = models.CharField(_("空间唯一标识"), blank=True, default="", max_length=256, db_index=True)
    project_id = models.IntegerField(_("项目ID"), default=0, db_index=True)
    category_id = models.CharField(_("数据分类"), max_length=64, null=True, default=None)
    bkdata_project_id = models.IntegerField(_("绑定的数据平台项目ID"), null=True, default=None)
    collector_config_id = models.IntegerField(_("绑定Transfer采集ID"), null=True, default=None)
    scenario_id = models.CharField(_("接入场景标识"), max_length=64, choices=Scenario.CHOICES)
    storage_cluster_id = models.IntegerField(_("存储集群ID"), default=None, null=True, blank=True)
    source_id = models.IntegerField(_("数据源ID"), default=None, null=True, blank=True)
    orders = models.IntegerField(_("顺序"), default=0)
    view_roles = MultiStrSplitByCommaField(
        _("查看权限"), max_length=255, sub_type=int, null=True, blank=True
    )  # 冗余字段: 权限由AUTH模块处理
    # 预查询校验
    pre_check_tag = models.BooleanField(_("是否通过"), default=True)
    pre_check_msg = models.TextField(_("预查询描述"), null=True)
    is_active = models.BooleanField(_("是否可用"), default=True)
    # 字段快照
    GREP_ROUTE_FIELDS_SNAPSHOT_KEY = "grep_route_fields_snapshot"
    fields_snapshot = JsonField(_("字段快照"), default=None, null=True)

    #  是否trace索引集
    is_trace_log = models.BooleanField(_("是否trace"), default=False)

    source_app_code = models.CharField(
        verbose_name=_("来源系统"), default=get_request_app_code, max_length=32, blank=True
    )

    # 时间字段
    time_field = models.CharField(_("时间字段"), max_length=32, default=None, null=True)
    time_field_type = models.CharField(_("时间字段类型"), max_length=32, default=None, null=True)
    time_field_unit = models.CharField(_("时间字段单位"), max_length=32, default=None, null=True)
    tag_ids = MultiStrSplitByCommaField(_("标签id记录"), max_length=255, default="")
    bcs_project_id = models.CharField(_("项目ID"), max_length=64, default="")
    is_editable = models.BooleanField(_("是否可以编辑"), default=True)

    # 上下文、实时日志 定位字段 排序字段
    target_fields = models.JSONField(_("定位字段"), null=True, default=list)
    sort_fields = models.JSONField(_("排序字段"), null=True, default=list)

    result_window = models.IntegerField(default=10000, verbose_name=_("单次导出的日志条数"))

    max_analyzed_offset = models.IntegerField(default=0, verbose_name=_("日志长文本高亮长度限制"))
    max_async_count = models.IntegerField(default=0, verbose_name=_("日志异步下载最大条数限制"))

    # doris
    support_doris = models.BooleanField(_("是否支持doris存储类型"), default=False)
    doris_table_id = models.TextField(_("doris表名"), null=True, default=None)

    query_alias_settings = models.JSONField(_("查询别名配置"), null=True, blank=True)

    is_group = models.BooleanField(_("是否索引组"), default=False)

    # 平台级索引集
    is_platform_index = models.BooleanField(_("是否为平台级索引集"), default=False)
    platform_index_visibility = models.JSONField(_("平台级可见范围"), null=True, blank=True, default=None)
    platform_index_filter = models.JSONField(_("平台级数据隔离维度"), null=True, blank=True, default=None)

    def get_name(self):
        return self.index_set_name

    def list_operate(self):
        return format_html(
            _(
                '<a href="../logindexsetdata/?index_set_id={index_set_id}">详情</a>&nbsp;&nbsp;'
                '<a href="../../log_auth/authpolicyinfo/?action_id=index_set.retrieve'
                '&resource_scope_id={index_set_id}">查看权限</a>&nbsp;&nbsp;'
            ).format(index_set_id=self.index_set_id)
        )

    list_operate.__name__ = "操作列表"

    def save(self, *args, **kwargs):
        if self.pk is None:
            queryset = LogIndexSet.objects.filter(
                space_uid=self.space_uid, index_set_name=self.index_set_name, is_deleted=False
            )
            if queryset.exists() and queryset[0].index_set_id != self.index_set_id:
                raise IndexSetNameDuplicateException(
                    IndexSetNameDuplicateException.MESSAGE.format(index_set_name=self.index_set_name)
                )
        super().save(*args, **kwargs)

    @property
    def indexes(self):
        """
        返回当前索引集下的索引列表
        :return:
        """
        return self.get_indexes()

    @property
    def scenario_name(self):
        return self.get_scenario_id_display()

    @property
    def source_name(self):
        if not self.source_id:
            return "--"
        return AccessSourceConfig.objects.get(source_id=self.source_id).source_name

    @property
    def bkdata_auth_url(self):
        from apps.utils.bk_data_auth import BkDataAuthHandler

        # 获取数据平台权限申请url
        if self.scenario_id != Scenario.BKDATA:
            return ""
        not_applied_indices = (
            LogIndexSetData.objects.filter(index_set_id=self.index_set_id)
            .exclude(apply_status=LogIndexSetData.Status.NORMAL)
            .values_list("result_table_id", flat=True)
        )
        if not not_applied_indices:
            return ""

        return BkDataAuthHandler.get_auth_url(not_applied_indices)

    def get_parent_index_set_ids(self) -> list[int]:
        """
        获取当前索引集的归属索引集ID列表
        """
        parent_ids = LogIndexSetData.objects.filter(
            result_table_id=self.index_set_id,
            type=IndexSetDataType.INDEX_SET.value,
        ).values_list("index_set_id", flat=True)

        return list(parent_ids)

    def get_child_index_set_ids(self) -> list[int]:
        """
        获取当前索引集的子索引集ID列表
        """
        child_ids = LogIndexSetData.objects.filter(
            index_set_id=self.index_set_id,
            type=IndexSetDataType.INDEX_SET.value,
        ).values_list("result_table_id", flat=True)

        return [int(child_id) for child_id in child_ids]

    @staticmethod
    def no_data_check_time(index_set_id: str):
        result = cache.get(INDEX_SET_NO_DATA_CHECK_PREFIX + index_set_id)
        if result is None:
            temp = timestamp_to_datetime(time.time()) - datetime.timedelta(minutes=INDEX_SET_NO_DATA_CHECK_INTERVAL)
            result = datetime_to_timestamp(temp)
        return timestamp_to_timeformat(result)

    def get_log_index_set_data(self):
        if self.is_group:
            child_index_set_ids = self.get_child_index_set_ids()
            index_set_data = LogIndexSetData.objects.filter(index_set_id__in=child_index_set_ids)
        else:
            index_set_data = LogIndexSetData.objects.filter(
                index_set_id=self.index_set_id, type=IndexSetDataType.RESULT_TABLE.value
            )
        return index_set_data

    def get_indexes(self, has_applied=None):
        """
        返回当前索引集下的索引列表
        :return:
        """
        if self.is_group:
            child_index_set_ids = self.get_child_index_set_ids()
            index_set_data = LogIndexSetData.objects.filter(index_set_id__in=child_index_set_ids)
        else:
            index_set_data = LogIndexSetData.objects.filter(
                index_set_id=self.index_set_id, type=IndexSetDataType.RESULT_TABLE.value
            )
        if has_applied:
            index_set_data = index_set_data.filter(apply_status=LogIndexSetData.Status.NORMAL)
        source_name = self.source_name

        return [
            {
                "index_id": data.index_id,
                "index_set_id": self.index_set_id,
                "bk_biz_id": data.bk_biz_id,
                "source_id": self.source_id,
                "source_name": source_name,
                "result_table_id": data.result_table_id,
                "scenario_id": data.scenario_id,
                "storage_cluster_id": data.storage_cluster_id,
                "time_field": data.time_field,
                "result_table_name": data.result_table_name,
                "apply_status": data.apply_status,
                "apply_status_name": data.get_apply_status_display(),
            }
            for data in index_set_data
        ]

    @staticmethod
    def build_space_visibility_context(space_uids: list, current_space_uid: str = None) -> dict:
        """
        汇总请求侧空间的判定依据，避免每个平台级索引集重复查关联空间。
        """
        from bkm_space.api import SpaceApi

        bk_biz_ids, cmdb_biz_ids = set(), set()
        bk_biz_id_map = batch_space_uid_to_bk_biz_id(space_uids)
        for space_uid in space_uids:
            bk_biz_id = bk_biz_id_map.get(space_uid, 0)
            if bk_biz_id:
                bk_biz_ids.add(str(bk_biz_id))
            # 非 BKCC 空间的 bk_biz_id 是负数，配置方填的是关联的 CMDB 业务
            related_space = SpaceApi.get_related_space(space_uid, SpaceTypeEnum.BKCC.value)
            if related_space:
                bk_biz_ids.add(str(related_space.bk_biz_id))
                cmdb_biz_ids.add(related_space.bk_biz_id)
        current_space_uid = current_space_uid or (space_uids[0] if space_uids else None)
        current_space_type = parse_space_uid(current_space_uid)[0] if current_space_uid else None
        return {
            "bk_biz_ids": bk_biz_ids,
            "current_space_type": current_space_type,
            "cmdb_biz_ids": cmdb_biz_ids,
        }

    @staticmethod
    def is_platform_index_visible(visibility: dict, context: dict) -> bool:
        """
        判定平台级可见范围是否命中请求侧空间。调用方必须先确认 is_platform_index 为 True。
        """
        visibility = visibility or {}
        visible_type = visibility.get("type")

        if visible_type == PlatformIndexVisibleType.MULTI_BIZ.value:
            allowed_biz_ids = {str(bk_biz_id) for bk_biz_id in visibility.get("bk_biz_ids") or []}
            return bool(allowed_biz_ids & context["bk_biz_ids"])

        if visible_type == PlatformIndexVisibleType.BIZ_ATTR.value:
            bk_biz_labels = visibility.get("bk_biz_labels") or {}
            if not bk_biz_labels:
                return False
            # 存量脏配置也必须按不可见处理，避免 reduce([]) 打成 500 或空条件放大范围
            if any(not isinstance(label_values, list) or not label_values for label_values in bk_biz_labels.values()):
                return False
            # 与 StorageHandler.can_visible 对齐：配了空间类型就只按空间类型判定
            label_space_types = bk_biz_labels.get(SpacePropertyEnum.SPACE_TYPE.value, [])
            if label_space_types:
                # SPACE_TYPE 只能匹配当前空间，不能被关联空间的 type 并集放大
                return context["current_space_type"] in label_space_types
            if not context["cmdb_biz_ids"]:
                return False
            # 每条 BizProperty 只承载一个 biz_property_id，多个属性 key 不能 AND 进同一次查询，
            # 否则等价于要求同一行同时是两个属性，恒为假。按 key 分别取业务集合再求交集：
            # 同 key 的多个取值是「或」，不同 key 之间是「且」
            candidate_biz_ids = set(context["cmdb_biz_ids"])
            for label_key, label_values in bk_biz_labels.items():
                candidate_biz_ids &= set(
                    BizProperty.objects.filter(
                        biz_property_id=label_key,
                        biz_property_value__in=label_values,
                        bk_biz_id__in=candidate_biz_ids,
                    ).values_list("bk_biz_id", flat=True)
                )
                if not candidate_biz_ids:
                    return False
            return bool(candidate_biz_ids)

        return False

    @classmethod
    def get_visible_platform_index_set_ids(cls, space_uids: list, current_space_uid: str = None) -> list:
        """
        取对请求侧空间开放检索入口的平台级索引集。归属空间自身走 space_uid__in，这里只补跨空间的部分。
        """
        if not space_uids:
            return []
        candidates = list(
            cls.objects.filter(is_active=True, is_platform_index=True)
            .exclude(space_uid__in=space_uids)
            .values("index_set_id", "is_group", "platform_index_visibility")
        )
        if not candidates:
            return []
        context = cls.build_space_visibility_context(space_uids, current_space_uid=current_space_uid)
        visible = [
            candidate
            for candidate in candidates
            if cls.is_platform_index_visible(candidate["platform_index_visibility"], context)
        ]
        index_set_ids = [candidate["index_set_id"] for candidate in visible]

        # 索引组的 indices 要由子索引集拼出来，子索引集不放行的话跨空间看到的会是一个空组
        group_ids = [candidate["index_set_id"] for candidate in visible if candidate["is_group"]]
        if group_ids:
            child_ids = LogIndexSetData.objects.filter(
                index_set_id__in=group_ids, type=IndexSetDataType.INDEX_SET.value
            ).values_list("result_table_id", flat=True)
            index_set_ids.extend(int(child_id) for child_id in child_ids if str(child_id).isdigit())

        return index_set_ids

    @classmethod
    def get_index_set(
        cls,
        index_set_ids=None,
        scenarios=None,
        space_uids=None,
        is_trace_log=False,
        show_indices=True,
        current_space_uid=None,
    ):
        qs = cls.objects.filter(is_active=True)
        if index_set_ids:
            qs = qs.filter(index_set_id__in=index_set_ids)
        if scenarios and isinstance(scenarios, list):
            qs = qs.filter(scenario_id__in=scenarios)
        if space_uids:
            space_filter = Q(space_uid__in=space_uids)
            visible_platform_index_set_ids = cls.get_visible_platform_index_set_ids(
                space_uids, current_space_uid=current_space_uid
            )
            if visible_platform_index_set_ids:
                space_filter |= Q(index_set_id__in=visible_platform_index_set_ids)
            qs = qs.filter(space_filter)
        if is_trace_log:
            qs = qs.filter(is_trace_log=is_trace_log)

        index_sets = list(
            qs.values(
                "space_uid",
                "index_set_id",
                "index_set_name",
                "collector_config_id",
                "scenario_id",
                "storage_cluster_id",
                "category_id",
                "created_at",
                "time_field",
                "time_field_type",
                "time_field_unit",
                "tag_ids",
                "target_fields",
                "sort_fields",
                "support_doris",
                "doris_table_id",
                "is_group",
                "is_platform_index",
                "platform_index_visibility",
                "platform_index_filter",
            )
        )

        # 获取接入场景
        scenarios = array_hash(Scenario.get_scenarios(), "scenario_id", "scenario_name")

        # 获取索引详情和标签信息
        index_set_ids, tag_id_list = [], []
        for index_set in index_sets:
            tag_id_list.extend(index_set["tag_ids"])
            index_set_ids.append(index_set["index_set_id"])

        tags_data_dic = IndexSetTag.batch_get_tags(set(tag_id_list))

        no_data_check_time = None
        for index_set_id in index_set_ids:
            no_data_check_time = cls.no_data_check_time(str(index_set_id))
            if no_data_check_time:
                # 这里只要近似值，只要取到其中一个即可，没有必要将全部索引的时间都查出来
                break

        mark_index_set_ids = set(IndexSetUserFavorite.batch_get_mark_index_set(index_set_ids, fetch_request_username()))

        index_set_data = array_group(
            list(
                LogIndexSetData.objects.filter(
                    index_set_id__in=index_set_ids, apply_status=LogIndexSetData.Status.NORMAL
                )
                .values("bk_biz_id", "index_set_id", "result_table_id", "result_table_name", "time_field")
                .all()
            ),
            "index_set_id",
        )

        def _resolve_non_group_time_field(item, indices):
            if item["time_field"]:
                return (
                    item["time_field"],
                    item["time_field_type"] or TimeFieldTypeEnum.DATE.value,
                    item["time_field_unit"] or TimeFieldUnitEnum.MILLISECOND.value,
                )
            resolved_field = indices[0].get("time_field") if indices else None
            if item["scenario_id"] in [Scenario.BKDATA, Scenario.LOG] and not resolved_field:
                resolved_field = DEFAULT_TIME_FIELD
            return resolved_field, TimeFieldTypeEnum.DATE.value, TimeFieldUnitEnum.MILLISECOND.value

        # 索引组默认以 Scenario.LOG 创建且自身不存 time_field，需从子索引集继承真实时间字段，
        # 避免子索引集为第三方 ES（如 time）时被误填为 dtEventTimeStamp。
        non_group_time_fields = {
            item["index_set_id"]: _resolve_non_group_time_field(item, index_set_data.get(item["index_set_id"], []))
            for item in index_sets
            if not item["is_group"]
        }
        group_child_ids_map = {}
        missing_child_ids = set()
        for item in index_sets:
            if item["is_group"] and not item["time_field"]:
                child_ids = [
                    int(idx["result_table_id"])
                    for idx in index_set_data.get(item["index_set_id"], [])
                    if str(idx["result_table_id"]).isdigit()
                ]
                group_child_ids_map[item["index_set_id"]] = child_ids
                missing_child_ids.update(cid for cid in child_ids if cid not in non_group_time_fields)

        if missing_child_ids:
            missing_children = list(
                cls.objects.filter(index_set_id__in=missing_child_ids, is_active=True).values(
                    "index_set_id", "scenario_id", "time_field", "time_field_type", "time_field_unit"
                )
            )
            need_data_child_ids = [c["index_set_id"] for c in missing_children if not c["time_field"]]
            missing_child_data = (
                array_group(
                    list(
                        LogIndexSetData.objects.filter(
                            index_set_id__in=need_data_child_ids, apply_status=LogIndexSetData.Status.NORMAL
                        )
                        .values("index_set_id", "time_field")
                        .all()
                    ),
                    "index_set_id",
                )
                if need_data_child_ids
                else {}
            )
            for child in missing_children:
                non_group_time_fields[child["index_set_id"]] = _resolve_non_group_time_field(
                    child, missing_child_data.get(child["index_set_id"], [])
                )

        result = []
        for index_set in index_sets:
            if show_indices:
                index_set["indices"] = index_set_data.get(index_set["index_set_id"], [])
                if not index_set["indices"]:
                    continue

            if not index_set["time_field"]:
                if index_set["is_group"]:
                    resolved_time = None
                    for child_id in group_child_ids_map.get(index_set["index_set_id"], []):
                        candidate = non_group_time_fields.get(child_id)
                        if candidate and candidate[0]:
                            resolved_time = candidate
                            break
                    if resolved_time:
                        time_field, time_field_type, time_field_unit = resolved_time
                    else:
                        time_field = (
                            DEFAULT_TIME_FIELD if index_set["scenario_id"] in [Scenario.BKDATA, Scenario.LOG] else None
                        )
                        time_field_type = TimeFieldTypeEnum.DATE.value
                        time_field_unit = TimeFieldUnitEnum.MILLISECOND.value
                else:
                    time_field, time_field_type, time_field_unit = non_group_time_fields[index_set["index_set_id"]]
                index_set["time_field_type"] = time_field_type
                index_set["time_field_unit"] = time_field_unit
                index_set["time_field"] = time_field

            index_set["scenario_name"] = scenarios.get(index_set["scenario_id"])
            if index_set["is_platform_index"] and current_space_uid and index_set["space_uid"] != current_space_uid:
                # 跨空间入口必须以请求方空间对外，否则前端拿归属业务发起检索会命中 metadata 的归属空间分支，
                # 拿到的是 filters 为空的全量路由，数据隔离形同虚设
                index_set[PLATFORM_INDEX_OWNER_SPACE_UID_FIELD] = index_set["space_uid"]
                index_set["space_uid"] = current_space_uid
            # 排除场景化检索路由标签（tag_type=scene），仅后端使用，不暴露给前端
            index_set["tags"] = [
                tag
                for tag_id in index_set["tag_ids"]
                if (tag := tags_data_dic.get(tag_id)) and tag.get("tag_type") != TAG_TYPE_SCENE
            ]

            index_set["is_favorite"] = index_set["index_set_id"] in mark_index_set_ids
            index_set["no_data_check_time"] = no_data_check_time
            index_set["target_fields"] = [] if not index_set["target_fields"] else index_set["target_fields"]
            index_set["sort_fields"] = [] if not index_set["sort_fields"] else index_set["sort_fields"]
            for del_field in ["tag_ids"]:
                index_set.pop(del_field)
            result.append(index_set)

        bk_biz_ids = batch_space_uid_to_bk_biz_id(index_set["space_uid"] for index_set in result)
        for index_set in result:
            index_set["bk_biz_id"] = bk_biz_ids[index_set["space_uid"]]

        return sorted(result, key=lambda i: i["is_favorite"], reverse=True)

    @staticmethod
    def resolve_search_scope(index_set, request_bk_biz_id=None, request_space_uid=None):
        """解析检索请求方的 ``(bk_biz_id, space_uid)``，显式业务优先于请求空间。"""
        if not getattr(index_set, "is_platform_index", False):
            return space_uid_to_bk_biz_id(index_set.space_uid), index_set.space_uid

        if request_bk_biz_id not in (None, ""):
            try:
                bk_biz_id = int(request_bk_biz_id)
                return bk_biz_id, bk_biz_id_to_space_uid(bk_biz_id)
            except (TypeError, ValueError):
                return None, None

        if request_space_uid:
            try:
                return space_uid_to_bk_biz_id(request_space_uid), request_space_uid
            except (TypeError, ValueError):
                return None, None

        return None, None

    @classmethod
    def is_platform_index_visible_to_space(cls, index_set, request_space_uid: str) -> bool:
        """归属空间天然可见；跨空间必须命中平台索引集的分发范围。"""
        if not getattr(index_set, "is_platform_index", False):
            return True
        if not request_space_uid:
            return False
        if index_set.space_uid == request_space_uid:
            return True
        context = cls.build_space_visibility_context([request_space_uid], current_space_uid=request_space_uid)
        return cls.is_platform_index_visible(index_set.platform_index_visibility, context)

    @staticmethod
    def resolve_search_bk_biz_id(index_set, request_bk_biz_id=None, request_space_uid=None):
        """
        解析检索要用的 bk_biz_id。

        平台级索引集必须用请求方业务：归属空间会被 metadata 当成全量（filters=[]）。
        请求方没带 bk_biz_id 时返回 None，由调用方拒绝，不能回落成 skip space。
        普通索引集保持原行为，用归属空间。
        """
        return LogIndexSet.resolve_search_scope(index_set, request_bk_biz_id, request_space_uid)[0]

    def get_fields(self, use_snapshot=True):
        """
        取出或更新字段快照
        """
        if (
            not isinstance(self.fields_snapshot, dict)
            or not self.fields_snapshot
            or not self.fields_snapshot.get("fields")
            or not use_snapshot
        ):
            self.sync_fields_snapshot()
        snapshot = self.fields_snapshot
        if isinstance(snapshot, dict) and self.GREP_ROUTE_FIELDS_SNAPSHOT_KEY in snapshot:
            public_snapshot = dict(snapshot)
            public_snapshot.pop(self.GREP_ROUTE_FIELDS_SNAPSHOT_KEY, None)
            return public_snapshot
        return snapshot

    def _get_fields_by_unify_query(self) -> dict:
        """字段快照统一经 unify-query 取字段。"""
        from apps.log_unifyquery.handler.base import UnifyQueryHandler

        end_time = arrow.now()
        start_time = end_time.shift(days=-1)
        result = UnifyQueryHandler(
            {
                "index_set_ids": [self.index_set_id],
                "bk_biz_id": space_uid_to_bk_biz_id(self.space_uid),
                "start_time": start_time.int_timestamp * 1000,
                "end_time": end_time.int_timestamp * 1000,
            }
        ).fields()
        # UQ field_map 单路由失败时仍可能 200 且 data=[]。空字段字典为真值，
        # 若当成功快照落库，get_fields(use_snapshot=True) 不会再回源。
        if not result or not result.get("fields"):
            raise GetAllFieldsException(
                GetAllFieldsException.MESSAGE.format(
                    index_set_id=self.index_set_id,
                    e="unify-query returned empty fields",
                )
            )
        return result

    def sync_fields_snapshot(self):
        old_snapshot = self.fields_snapshot if isinstance(self.fields_snapshot, dict) else {}
        route_snapshot = old_snapshot.get(self.GREP_ROUTE_FIELDS_SNAPSHOT_KEY)
        fields = {}
        try:
            fields = self._get_fields_by_unify_query()
            fields = self.fields_to_string(fields=fields)
            snapshot = dict(fields)
            if route_snapshot is not None:
                snapshot[self.GREP_ROUTE_FIELDS_SNAPSHOT_KEY] = route_snapshot
            self.fields_snapshot = snapshot
        except Exception as e:  # pylint: disable=broad-except
            # 如果字段获取失败，则不修改原来的值
            self.fields_snapshot = self.fields_snapshot or fields
            raise e
        finally:
            self.save(update_fields=["fields_snapshot"])
        return fields

    @staticmethod
    def get_analysis_data_label(index_set_id) -> str:
        """构造图表分析路由的数据标签。"""
        return f"bklog_index_set_{index_set_id}_analysis"

    @classmethod
    def resolve_sql_query_data_label(cls, index_set_obj, *, is_native_doris: bool) -> str:
        """按索引集存储形态解析 SQL/Grep 查询使用的 data label。"""
        base_label = f"bklog_index_set_{index_set_obj.index_set_id}"
        is_manual_connect_doris = bool(index_set_obj.support_doris and index_set_obj.doris_table_id)
        if not is_manual_connect_doris and is_native_doris:
            return base_label
        return cls.get_analysis_data_label(index_set_obj.index_set_id)

    @staticmethod
    def _stable_sha256(value) -> str:
        """对稳定的 JSON 载荷计算 SHA-256 十六进制摘要。"""
        payload = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()

    def get_grep_route_signature(self) -> str:
        """仅使用已加载的内存字段计算路由配置签名。"""
        payload = {
            "support_doris": bool(self.support_doris),
            "doris_table_id": self.doris_table_id or "",
            "is_group": bool(self.is_group),
        }
        return self._stable_sha256(payload)

    def get_grep_route_fields_snapshot(self, route_data_label):
        """读取并校验当前 Grep 路由的字段快照，不匹配时返回 None。"""
        base_snapshot = self.fields_snapshot if isinstance(self.fields_snapshot, dict) else {}
        snapshot = base_snapshot.get(self.GREP_ROUTE_FIELDS_SNAPSHOT_KEY)
        if not isinstance(snapshot, dict):
            return None
        if snapshot.get("route_data_label") != route_data_label:
            return None
        if snapshot.get("route_signature") != self.get_grep_route_signature():
            return None
        if not isinstance(snapshot.get("fields"), list) or not snapshot["fields"]:
            return None
        return snapshot

    def _save_grep_route_fields_snapshot(self, route_snapshot):
        """在 fields_snapshot 内更新或移除 Grep 路由字段子快照，保留默认字段快照。"""
        snapshot = dict(self.fields_snapshot) if isinstance(self.fields_snapshot, dict) else {}
        if route_snapshot is None:
            snapshot.pop(self.GREP_ROUTE_FIELDS_SNAPSHOT_KEY, None)
        else:
            snapshot[self.GREP_ROUTE_FIELDS_SNAPSHOT_KEY] = route_snapshot
        self.fields_snapshot = snapshot
        self.save(update_fields=["fields_snapshot"])

    @classmethod
    def invalidate_grep_route_fields_snapshots(cls, index_set_ids):
        """清空指定索引集的 Grep 路由字段子快照，保留默认字段快照。"""
        ids = {int(index_set_id) for index_set_id in index_set_ids if index_set_id is not None}
        if not ids:
            return
        updated = []
        for index_set in cls.objects.filter(index_set_id__in=ids):
            snapshot = index_set.fields_snapshot
            if not isinstance(snapshot, dict) or cls.GREP_ROUTE_FIELDS_SNAPSHOT_KEY not in snapshot:
                continue
            new_snapshot = dict(snapshot)
            new_snapshot.pop(cls.GREP_ROUTE_FIELDS_SNAPSHOT_KEY, None)
            index_set.fields_snapshot = new_snapshot
            updated.append(index_set)
        if updated:
            cls.objects.bulk_update(updated, ["fields_snapshot"])

    @staticmethod
    def _intersect_route_fields(field_sets: list, time_field: str = "") -> dict:
        """对逐表字段取交集，只保留所有表都存在且类型/可排序性一致的字段。"""
        if not field_sets:
            return {"fields": [], "time_field": ""}
        common = {}
        for index, fields in enumerate(field_sets):
            names = {field["field_name"].lower(): field for field in fields}
            if index == 0:
                common = names
                continue
            next_common = {}
            for key, field in common.items():
                other = names.get(key)
                if not other:
                    continue
                if (
                    field.get("field_name") != other.get("field_name")
                    or field.get("field_type") != other.get("field_type")
                    or field.get("es_doc_values") is not other.get("es_doc_values")
                ):
                    continue
                next_common[key] = field
            common = next_common
        ordered = [common[key] for key in sorted(common)]
        time_candidates = []
        if isinstance(time_field, str) and time_field.strip():
            time_candidates.append(time_field.strip())
        if not any(candidate.lower() == "dteventtimestamp" for candidate in time_candidates):
            time_candidates.append("dtEventTimeStamp")
        resolved_time_field = ""
        for candidate in time_candidates:
            for field in ordered:
                if field["field_name"].lower() == candidate.lower() and field.get("es_doc_values") is True:
                    resolved_time_field = field["field_name"]
                    break
            if resolved_time_field:
                break
        return {"fields": ordered, "time_field": resolved_time_field}

    def sync_grep_route_fields_snapshot(self):
        """按 Grep 实际路由逐表确认字段并保存交集快照，失败时保留或清理旧值。"""
        from apps.log_search.handlers.index_set import BaseIndexSetHandler
        from apps.log_unifyquery.handler.mapping import UnifyQueryMappingHandler

        base_snapshot = self.fields_snapshot if isinstance(self.fields_snapshot, dict) else {}
        snapshot = base_snapshot.get(self.GREP_ROUTE_FIELDS_SNAPSHOT_KEY)
        if not isinstance(snapshot, dict):
            snapshot = {}
        native_doris = LogIndexSet.batch_get_is_native_doris([self.index_set_id]).get(self.index_set_id, False)
        route_data_label = LogIndexSet.resolve_sql_query_data_label(self, is_native_doris=native_doris)
        signature = self.get_grep_route_signature()
        base_changed = (
            snapshot.get("route_data_label") != route_data_label or snapshot.get("route_signature") != signature
        )
        if base_changed:
            self._save_grep_route_fields_snapshot(None)
        try:
            enumerated_table_ids = BaseIndexSetHandler.enumerate_grep_route_tables(
                self, is_analysis=route_data_label.endswith("_analysis")
            )
        except Exception:
            # 枚举失败时无法确认表集合是否变化，清空旧路由子快照避免沿用可能过期的交集。
            self._save_grep_route_fields_snapshot(None)
            raise
        unique_table_ids = list(dict.fromkeys(enumerated_table_ids))
        table_ids = sorted(set(unique_table_ids))
        table_ids_hash = self._stable_sha256(table_ids)
        changed = base_changed or snapshot.get("table_ids_hash") != table_ids_hash
        if changed:
            self._save_grep_route_fields_snapshot(None)
        if not unique_table_ids:
            self._save_grep_route_fields_snapshot(None)
            raise GrepRouteTargetTableNotReadyException(GrepRouteTargetTableNotReadyException.MESSAGE)
        try:
            field_sets = []
            route_bk_biz_id = space_uid_to_bk_biz_id(self.space_uid)
            for table_id in unique_table_ids:
                fields = UnifyQueryMappingHandler.get_fields_by_table_id(route_bk_biz_id, table_id)
                if not fields:
                    raise ValueError("empty field map for target table")
                field_sets.append(UnifyQueryMappingHandler.normalize_route_fields(fields))
            route_time_field = UnifyQueryMappingHandler.get_time_field(self.index_set_id, self)
            intersection = self._intersect_route_fields(field_sets, time_field=route_time_field or "")
            if not intersection["fields"]:
                raise ValueError("no common sortable fields for grep route")
            route_snapshot = {
                "route_data_label": route_data_label,
                "route_signature": signature,
                "table_ids_hash": table_ids_hash,
                "table_count": len(table_ids),
                "time_field": intersection["time_field"],
                "fields": intersection["fields"],
            }
        except Exception:
            if changed:
                self._save_grep_route_fields_snapshot(None)
            raise
        self._save_grep_route_fields_snapshot(route_snapshot)
        return route_snapshot

    @classmethod
    @atomic
    def set_tag(cls, index_set_id, *names):
        index_set = cls.objects.select_for_update().get(index_set_id=index_set_id)
        add_tag_ids = [str(IndexSetTag.get_tag_id(name, tag_type=TAG_TYPE_INNER)) for name in names]
        tag_ids = set(index_set.tag_ids)
        for add_tag_id in add_tag_ids:
            tag_ids.add(add_tag_id)
        index_set.tag_ids = list(tag_ids)
        index_set.save(update_fields=["tag_ids"])

    @classmethod
    @atomic
    def replace_report_tags(cls, index_set_id, names):
        """仅替换自定义上报维护的标签，保留其他来源的标签。"""
        index = cls.objects.select_for_update().get(pk=index_set_id)
        source = {"tag_type": TAG_TYPE_INNER, "space_uid": index.space_uid, "value": "report"}
        existing = {str(pk) for pk in index.tag_ids or [] if str(pk).isdigit()}
        previous = IndexSetTag.objects.filter(pk__in=existing, **source).values_list("pk", flat=True)
        remaining = existing.difference(map(str, previous))
        current = {str(IndexSetTag.get_tag_id(name, **source)) for name in sorted(set(names))}
        if remaining | current != existing:
            index._save_report_tag_ids(sorted(remaining | current))

    def append_report_tag(self, name: str, *, dry_run: bool = False) -> bool:
        """返回是否需要追加。写入时调用方须持有索引集行锁。"""
        source = {"tag_type": TAG_TYPE_INNER, "space_uid": self.space_uid, "value": "report"}
        existing = [str(pk) for pk in self.tag_ids or []]
        tags = IndexSetTag.objects.filter(**source)
        tag_id = tags.filter(name=name).values_list("pk", flat=True).first()
        if tag_id is not None and str(tag_id) in existing:
            return False
        if tags.filter(pk__in=existing).count() >= MAX_REPORT_TAGS:
            raise ValidationError(_("上报标签数量已达上限"))
        if dry_run:
            # 新标签尚无主键，按 AutoField 最长的十位数预留空间，不推进自增序列。
            self._validate_report_tag_ids([*existing, str(tag_id) if tag_id is not None else "2147483647"])
            return True
        if tag_id is None:
            tag_id = IndexSetTag.get_tag_id(name, **source)
        self._save_report_tag_ids([*existing, str(tag_id)])
        return True

    def _validate_report_tag_ids(self, tag_ids):
        field = self._meta.get_field("tag_ids")
        if len(field.get_prep_value(tag_ids)) > field.max_length:
            raise ValidationError(_("索引集标签过多，请减少上报标签数量"))

    def _save_report_tag_ids(self, tag_ids):
        self._validate_report_tag_ids(tag_ids)
        self.tag_ids = tag_ids
        self.save(update_fields=["tag_ids"])

    @classmethod
    def delete_tag_by_name(cls, index_set_id, tag_name):
        delete_tag_id = IndexSetTag.get_tag_id(tag_name, tag_type=TAG_TYPE_INNER)
        cls.delete_tag(index_set_id, delete_tag_id)

    @classmethod
    @atomic
    def delete_tag(cls, index_set_id, *tag_ids):
        index_set = cls.objects.select_for_update().get(index_set_id=index_set_id)
        original_tag_ids = set(index_set.tag_ids)
        delete_tag_ids = {str(tag_id) for tag_id in tag_ids}
        remain_tag_ids = original_tag_ids - delete_tag_ids
        index_set.tag_ids = list(remain_tag_ids)
        index_set.save(update_fields=["tag_ids"])

    def mark_favorite(self, username: str):
        IndexSetUserFavorite.mark(username, self.index_set_id)

    def cancel_favorite(self, username: str):
        IndexSetUserFavorite.cancel(username, self.index_set_id)

    @staticmethod
    def fields_to_string(fields):
        """
        translate __proxy__ obj usable_reason to str
        @params fields {dict}
        """
        fields["usable_reason"] = str(fields.get("usable_reason", ""))
        return fields

    @staticmethod
    def is_support_sql_and_grep(index_set_id, index_set_obj=None) -> bool:
        index_set_obj = index_set_obj or LogIndexSet.objects.filter(index_set_id=index_set_id).first()

        if not index_set_obj:
            return False

        if index_set_obj.support_doris and index_set_obj.doris_table_id:
            return True

        if index_set_obj.is_native_doris():
            return True

        return False

    def is_native_doris(self) -> bool:
        return self.check_is_native_doris(self)

    @classmethod
    def get_is_native_doris(cls, index_set_id: int):
        index_set_obj = LogIndexSet.objects.filter(index_set_id=index_set_id).first()
        if not index_set_obj:
            return False
        else:
            return cls.check_is_native_doris(index_set_obj)

    @staticmethod
    def check_is_native_doris(index_set_obj):
        from apps.log_databus.models import CollectorConfig

        if index_set_obj.is_group:
            child_index_set_ids = index_set_obj.get_child_index_set_ids()
            collector_config_ids = [
                collector_config_id
                for collector_config_id in LogIndexSet.objects.filter(index_set_id__in=child_index_set_ids).values_list(
                    "collector_config_id", flat=True
                )
                if collector_config_id
            ]
            if not child_index_set_ids or len(child_index_set_ids) != len(collector_config_ids):
                return False
            storage_cluster_types = set(
                CollectorConfig.objects.filter(collector_config_id__in=collector_config_ids).values_list(
                    "storage_cluster_type", flat=True
                )
            )
            if {DORIS_CLUSTER_TYPE} == storage_cluster_types:
                return True
        else:
            if not index_set_obj.collector_config_id:
                return False
            collector_config_obj = CollectorConfig.objects.filter(
                collector_config_id=index_set_obj.collector_config_id
            ).first()
            if collector_config_obj and collector_config_obj.storage_cluster_type == DORIS_CLUSTER_TYPE:
                return True
        return False

    @staticmethod
    def batch_get_is_native_doris(index_set_ids: list) -> dict:
        if not index_set_ids:
            return {}

        from apps.log_databus.models import CollectorConfig
        from apps.log_search.constants import IndexSetDataType

        index_set_id_to_storage_map = {}

        index_set_infos = LogIndexSet.objects.filter(index_set_id__in=index_set_ids).values(
            "index_set_id", "is_group", "collector_config_id"
        )

        index_set_group_ids = []
        non_index_set_group_map = {}

        for index_set_info in index_set_infos:
            if index_set_info["is_group"]:
                index_set_group_ids.append(index_set_info["index_set_id"])
            else:
                non_index_set_group_map[index_set_info["index_set_id"]] = index_set_info["collector_config_id"]

        # 处理非索引组
        non_index_set_group_cc_ids = [cc_id for cc_id in non_index_set_group_map.values() if cc_id]

        cc_storage_map = {}

        if non_index_set_group_cc_ids:
            cc_storage_map = dict(
                CollectorConfig.objects.filter(collector_config_id__in=non_index_set_group_cc_ids).values_list(
                    "collector_config_id", "storage_cluster_type"
                )
            )

        for index_set_id, cc_id in non_index_set_group_map.items():
            if not cc_id:
                index_set_id_to_storage_map[index_set_id] = False
            else:
                index_set_id_to_storage_map[index_set_id] = cc_storage_map.get(cc_id) == DORIS_CLUSTER_TYPE

        # 处理索引组
        if index_set_group_ids:
            index_set_data_infos = LogIndexSetData.objects.filter(
                index_set_id__in=index_set_group_ids,
                type=IndexSetDataType.INDEX_SET.value,
            ).values("index_set_id", "result_table_id")

            parent_is_id_to_child_is_ids_map = defaultdict(set)
            all_child_is_ids = set()

            for index_set_data_info in index_set_data_infos:
                parent_is_id = index_set_data_info["index_set_id"]
                child_is_id = int(index_set_data_info["result_table_id"])
                parent_is_id_to_child_is_ids_map[parent_is_id].add(child_is_id)
                all_child_is_ids.add(child_is_id)

            if all_child_is_ids:
                is_id_to_cc_id_map = dict(
                    LogIndexSet.objects.filter(index_set_id__in=all_child_is_ids).values_list(
                        "index_set_id", "collector_config_id"
                    )
                )

                all_child_cc_ids = [cc_id for cc_id in is_id_to_cc_id_map.values() if cc_id]
                child_cc_to_storage_map = {}

                if all_child_cc_ids:
                    child_cc_to_storage_map = dict(
                        CollectorConfig.objects.filter(collector_config_id__in=all_child_cc_ids).values_list(
                            "collector_config_id", "storage_cluster_type"
                        )
                    )

                for index_set_group_id in index_set_group_ids:
                    child_is_ids = parent_is_id_to_child_is_ids_map.get(index_set_group_id, set())

                    if not child_is_ids:
                        index_set_id_to_storage_map[index_set_group_id] = False
                        continue

                    child_cc_ids = [
                        is_id_to_cc_id_map.get(child_is_id)
                        for child_is_id in child_is_ids
                        if is_id_to_cc_id_map.get(child_is_id)
                    ]

                    if len(child_is_ids) != len(child_cc_ids):
                        index_set_id_to_storage_map[index_set_group_id] = False
                        continue

                    storage_types = {
                        child_cc_to_storage_map.get(child_cc_id) for child_cc_id in child_cc_ids if child_cc_id
                    }

                    index_set_id_to_storage_map[index_set_group_id] = storage_types == {DORIS_CLUSTER_TYPE}
            else:
                for index_set_group_id in index_set_group_ids:
                    index_set_id_to_storage_map[index_set_group_id] = False

        return index_set_id_to_storage_map

    @staticmethod
    def get_default_sort_list(index_set_id, index_set_obj=None):
        index_set_obj = index_set_obj or LogIndexSet.objects.filter(index_set_id=index_set_id).first()

        default_sort_list = []

        if index_set_obj:
            time_field = None

            if index_set_obj.scenario_id in [Scenario.BKDATA, Scenario.LOG]:
                time_field = "dtEventTimeStamp"
            elif index_set_obj.time_field:
                time_field = index_set_obj.time_field
            else:
                # 遍历 index_set_data 取任意一个不为空的时间字段
                time_fields = LogIndexSetData.objects.filter(index_set_id=index_set_id).values_list(
                    "time_field", flat=True
                )
                for t_f in time_fields:
                    if t_f:
                        time_field = t_f

            if time_field:
                if index_set_obj.sort_fields:
                    return [[field, "desc"] for field in index_set_obj.sort_fields]

                default_sort_list = [[time_field, "desc"]]

        return default_sort_list

    class Meta:
        ordering = ("-orders", "-index_set_id")
        verbose_name = _("索引集配置")
        verbose_name_plural = _("21_索引集配置")


class LogIndexSetData(SoftDeleteModel):
    class Status:
        """
        审批状态维护
        """

        PENDING = "pending"
        NORMAL = "normal"
        DENY = "deny"
        ABNORMAL = "abnormal"

        StatusChoices = (
            (PENDING, _("审批中")),
            (NORMAL, _("正常")),
            (DENY, _("拒绝")),
            (ABNORMAL, _("异常")),
        )

    index_id = models.AutoField(_("索引ID"), primary_key=True)
    index_set_id = models.IntegerField(_("索引集ID"), db_index=True)
    bk_biz_id = models.IntegerField(_("业务ID"), null=True, default=None)
    result_table_id = models.CharField(_("结果表"), max_length=255, db_index=True)
    result_table_name = models.CharField(_("结果表名称"), max_length=255, null=True, default=None, blank=True)
    time_field = models.CharField(_("时间字段"), max_length=64, null=True, default=None, blank=True)
    apply_status = models.CharField(_("审核状态"), max_length=64, choices=Status.StatusChoices, default=Status.PENDING)
    scenario_id = models.CharField(_("接入场景"), max_length=64, null=True, blank=True)
    storage_cluster_id = models.IntegerField(_("存储集群ID"), default=None, null=True, blank=True)
    time_field_type = models.CharField(_("时间字段类型"), max_length=32, default=None, null=True)
    time_field_unit = models.CharField(_("时间字段单位"), max_length=32, default=None, null=True)

    type = models.CharField(
        _("类型"), max_length=64, choices=IndexSetDataType.get_choices(), default=IndexSetDataType.RESULT_TABLE.value
    )

    def list_operate(self):
        return format_html(_('<a href="../logindexset/?index_set_id=%s">索引集</a>&nbsp;&nbsp;') % self.index_set_id)

    list_operate.__name__ = "操作列表"

    class Meta:
        ordering = ("-index_id",)
        verbose_name = _("索引集数据")
        verbose_name_plural = _("22_索引集详情")


class UserIndexSetConfig(SoftDeleteModel):
    index_set_id = models.IntegerField(_("索引集ID"), db_index=True)
    display_fields = JsonField(_("字段配置"))
    sort_list = JsonField(_("排序规则"), null=True, default=None)
    scope = models.CharField(_("应用范围"), max_length=32, default="default")

    class Meta:
        verbose_name = _("索引集自定义显示")
        verbose_name_plural = _("31_搜索-索引集自定义显示")


class UserIndexSetSearchHistory(SoftDeleteModel):
    created_by = models.CharField(_("创建者"), max_length=USERNAME_MAX_LENGTH, default="")
    updated_by = models.CharField(_("修改者"), max_length=USERNAME_MAX_LENGTH, blank=True, default="")
    deleted_by = models.CharField(_("删除者"), max_length=USERNAME_MAX_LENGTH, blank=True, null=True)
    index_set_id = models.IntegerField(_("索引集ID"), null=True, default=None)
    params = JsonField(_("检索条件"), null=True, default=None)
    search_type = models.CharField(_("检索类型"), max_length=32, default="default")
    search_mode = models.CharField(
        _("检索模式"), max_length=32, choices=SearchMode.get_choices(), default=SearchMode.UI.value
    )
    duration = models.FloatField(_("查询耗时"), null=True, default=None)
    rank = models.IntegerField(_("排序"), default=0)
    index_set_ids = models.JSONField(_("索引集ID列表"), null=True, default=list)
    index_set_type = models.CharField(
        _("索引集类型"), max_length=32, choices=IndexSetType.get_choices(), default=IndexSetType.SINGLE.value
    )
    from_favorite_id = models.IntegerField(_("检索收藏ID"), default=0, db_index=True)

    class Meta:
        verbose_name = _("索引集用户检索记录")
        verbose_name_plural = _("32_搜索-索引集用户检索记录")
        indexes = [models.Index(fields=["created_by"])]


class ResourceChange(OperateRecordModel):
    """
    数据平台索引集变更记录
    1. 用户组变更：找出用户组对应的索引集
    2. 索引集变更：同步索引集角色信息

    同步方式：
    1. project.manage => project.manage
    2. index_set.retrieve => project.flow_member
    """

    class ChangeType:
        """
        变更类型
        """

        USER_GROUP = "user_group"
        RESOURCE = "resource"

        ChangeTypeChoices = (
            (USER_GROUP, _("用户组")),
            (RESOURCE, _("资源")),
        )

    class SyncStatus:
        """
        变更类型
        """

        PENDING = "pending"
        SUCCESS = "success"
        FAILED = "failed"

        SyncStatusChoices = (
            (PENDING, _("待处理")),
            (SUCCESS, _("同步完成")),
            (FAILED, _("同步失败")),
        )

    class ResourceType:
        """
        资源类型
        """

        INDEX_SET = "index_set"

        ResourceTypeChoices = ((INDEX_SET, _("索引集")),)

    space_uid = models.CharField(_("空间唯一标识"), blank=True, default="", max_length=256, db_index=True)
    project_id = models.IntegerField(_("项目ID"), default=0, db_index=True)
    change_type = models.CharField(_("变更类型"), max_length=64, choices=ChangeType.ChangeTypeChoices)
    group_id = models.IntegerField(_("用户组ID"), null=True, default=None)
    resource_id = models.CharField(_("资源类型"), max_length=64, choices=ResourceType.ResourceTypeChoices)
    resource_scope_id = models.CharField(_("范围"), max_length=64)
    sync_status = models.CharField(_("同步状态"), max_length=32, db_index=True)
    sync_time = models.DateTimeField(_("同步时间"), null=True, default=None)

    @classmethod
    def change_index_set(cls, index_set: LogIndexSet):
        """
        索引集用户组变更后调用此函数同步数据平台权限
        """
        index_set = LogIndexSet.objects.get(index_set_id=index_set.index_set_id)
        if index_set.scenario_id != Scenario.BKDATA:
            return True

        return ResourceChange(
            space_uid=index_set.space_uid,
            change_type=cls.ChangeType.RESOURCE,
            resource_id=cls.ResourceType.INDEX_SET,
            resource_scope_id=index_set.index_set_id,
            sync_status=cls.SyncStatus.PENDING,
        ).save()

    class Meta:
        verbose_name = _("资源变更任务")
        verbose_name_plural = _("23_资源变更任务")


def build_favorite_scope_query(scope: dict[str, str] = None) -> Q:
    """将收藏作用域转换为 JSONField 字面键精确匹配条件。"""
    scope_query: Q = Q()
    for key, value in (scope or {}).items():
        scope_query &= Q(
            KeyTransformExact(
                KeyTransform(key, "scope"),
                Value(value, output_field=models.JSONField()),
            )
        )
    return scope_query


class FavoriteSearch(SoftDeleteModel):
    """检索收藏记录"""

    search_history_id = models.IntegerField(_("用户检索历史记录ID"), db_index=True)
    space_uid = models.CharField(_("空间唯一标识"), blank=True, default="", max_length=256, db_index=True)
    project_id = models.IntegerField(_("项目ID"), default=0, db_index=True)
    description = models.CharField(_("收藏描述"), max_length=255)


class Favorite(OperateRecordModel):
    created_by = models.CharField(_("创建者"), max_length=USERNAME_MAX_LENGTH, default="")
    updated_by = models.CharField(_("修改者"), max_length=USERNAME_MAX_LENGTH, blank=True, default="")
    space_uid = models.CharField(_("空间唯一标识"), blank=True, default="", max_length=256, db_index=True)
    index_set_id = models.IntegerField(_("索引集ID"), null=True, default=None)
    name = models.CharField(_("收藏名称"), max_length=255)
    group_id = models.IntegerField(_("收藏组ID"), db_index=True)
    params = JsonField(_("检索条件"), null=True, default=None)
    visible_type = models.CharField(
        _("可见类型"), max_length=64, choices=FavoriteVisibleType.get_choices()
    )  # 个人 | 公开
    search_mode = models.CharField(
        _("检索模式"), max_length=32, choices=SearchMode.get_choices(), default=SearchMode.UI.value
    )
    is_enable_display_fields = models.BooleanField(_("是否同时显示字段"), default=False)
    display_fields = models.JSONField(_("显示字段"), blank=True, default=None)
    source_app_code = models.CharField(
        verbose_name=_("来源系统"), default=get_request_app_code, max_length=32, blank=True
    )
    index_set_ids = models.JSONField(_("索引集ID列表"), null=True, default=list)
    index_set_type = models.CharField(
        _("索引集类型"), max_length=32, choices=IndexSetType.get_choices(), default=IndexSetType.SINGLE.value
    )
    favorite_type = models.CharField(
        _("收藏类型"), max_length=32, choices=FavoriteType.get_choices(), default=FavoriteType.SEARCH.value
    )
    # 收藏来源类型：index_set / scene；用于区分索引集检索与场景化检索的收藏，老数据默认 index_set。
    source_type = models.CharField(
        _("收藏来源类型"),
        max_length=16,
        choices=FavoriteSourceType.get_choices(),
        default=FavoriteSourceType.INDEX_SET.value,
        db_index=True,
    )
    # 场景化收藏专属：场景标识（如 k8s / host / bk_paas），与 /search/scene/scenes/ 的 id 对齐。
    scene_id = models.CharField(_("场景ID"), max_length=64, null=True, blank=True, default=None, db_index=True)
    # 场景化收藏专属：数据范围路由，与 /search/scene/search 的 table_id_conditions 同结构。
    table_id_conditions = models.JSONField(_("场景路由条件"), null=True, blank=True, default=None)
    # 场景化收藏专属：场景维度筛选值（可空），与前端 scene_filter_values 同结构。
    scene_filter_values = models.JSONField(_("场景维度筛选"), null=True, blank=True, default=None)
    scope = models.JSONField(_("收藏作用域"), blank=True, default=dict)

    class Meta:
        verbose_name = _("检索收藏")
        verbose_name_plural = _("34_搜索-检索收藏")
        ordering = ("-updated_at",)
        unique_together = [("name", "space_uid", "group_id", "source_app_code", "created_by")]

    @classmethod
    def get_user_favorite(
        cls,
        space_uid: str,
        username: str,
        order_type: str = FavoriteListOrderType.NAME_ASC.value,
        public_group_ids: list = None,
        source_type: str = None,
        scope: dict[str, str] = None,
    ):
        """获取用户所有能看到的收藏

        :param source_type: 可选过滤；不传则全返，传 "scene" 仅场景化、"index_set" 仅索引集。
        :param scope: 可选作用域；仅过滤公开收藏，个人收藏不受影响。
        """
        source_app_code = get_request_app_code()
        favorites = []
        public_query = Q(space_uid=space_uid, visible_type=FavoriteVisibleType.PUBLIC.value)
        if public_group_ids:
            public_query &= Q(group_id__in=public_group_ids)
        public_query &= build_favorite_scope_query(scope)
        qs = cls.objects.filter(
            Q(
                space_uid=space_uid,
                created_by=username,
                visible_type=FavoriteVisibleType.PRIVATE.value,
            )
            | public_query
        )
        qs = qs.filter(source_app_code=source_app_code)
        if source_type:
            qs = qs.filter(source_type=source_type)
        if order_type == FavoriteListOrderType.NAME_ASC.value:
            qs = qs.order_by("name")
        elif order_type == FavoriteListOrderType.NAME_DESC.value:
            qs = qs.order_by("-name")
        else:
            qs = qs.order_by("-updated_at")

        # scene 收藏不挂 index_set，避免查询 LogIndexSet 与处理 is_active 字段
        index_set_id_list = list()
        for obj in qs.all():
            if (obj.source_type or FavoriteSourceType.INDEX_SET.value) == FavoriteSourceType.SCENE.value:
                continue
            obj_index_set_type = obj.index_set_type or IndexSetType.SINGLE.value
            if obj_index_set_type == IndexSetType.SINGLE.value:
                index_set_id_list.append(obj.index_set_id)
            else:
                index_set_ids = obj.index_set_ids or []
                index_set_id_list.extend(index_set_ids)
        index_set_id_list = list(set(index_set_id_list))
        active_index_set_id_dict = {
            i["index_set_id"]: {
                "index_set_name": display_index_set_name(i["index_set_name"], i["collector_config_id"]),
                "is_active": i["is_active"],
            }
            for i in LogIndexSet.objects.filter(index_set_id__in=index_set_id_list).values(
                "index_set_id", "index_set_name", "is_active", "collector_config_id"
            )
        }
        for fi in qs.all():
            fi_dict = model_to_dict(fi)
            if (fi.source_type or FavoriteSourceType.INDEX_SET.value) == FavoriteSourceType.SCENE.value:
                # 场景化收藏：跳过索引集回显，保留 scene_id / table_id_conditions / scene_filter_values
                favorites.append(fi_dict)
                continue
            index_set_type = fi.index_set_type or IndexSetType.SINGLE.value
            if index_set_type == IndexSetType.SINGLE.value:
                if active_index_set_id_dict.get(fi.index_set_id):
                    fi_dict["is_active"] = active_index_set_id_dict[fi.index_set_id]["is_active"]
                    fi_dict["index_set_name"] = active_index_set_id_dict[fi.index_set_id]["index_set_name"]
                else:
                    fi_dict["is_active"] = False
                    fi_dict["index_set_name"] = INDEX_SET_NOT_EXISTED
            else:
                is_actives = []
                index_set_names = []
                for index_set_id in fi.index_set_ids:
                    if active_index_set_id_dict.get(index_set_id):
                        is_actives.append(active_index_set_id_dict[index_set_id]["is_active"])
                        index_set_names.append(active_index_set_id_dict[index_set_id]["index_set_name"])
                    else:
                        is_actives.append(False)
                        index_set_names.append(INDEX_SET_NOT_EXISTED)
                fi_dict["is_actives"] = is_actives
                fi_dict["index_set_names"] = index_set_names
            favorites.append(fi_dict)

        return favorites

    @classmethod
    def get_favorite_index_set_ids(cls, username: str, index_set_ids: list = None) -> list:
        if not index_set_ids:
            return []
        source_app_code = get_request_app_code()
        return cls.objects.filter(
            index_set_id__in=index_set_ids, created_by=username, source_app_code=source_app_code
        ).values_list("index_set_id", flat=True)


class FavoriteGroup(OperateRecordModel):
    """收藏组"""

    created_by = models.CharField(_("创建者"), max_length=USERNAME_MAX_LENGTH, default="")
    updated_by = models.CharField(_("修改者"), max_length=USERNAME_MAX_LENGTH, blank=True, default="")
    name = models.CharField(_("收藏组名称"), max_length=64)
    group_type = models.CharField(_("收藏组类型"), max_length=64, choices=FavoriteGroupType.get_choices())
    space_uid = models.CharField(_("空间唯一标识"), blank=True, default="", max_length=256, db_index=True)
    source_app_code = models.CharField(
        verbose_name=_("来源系统"), default=get_request_app_code, max_length=32, blank=True
    )
    source_type = models.CharField(
        _("收藏来源类型"),
        max_length=16,
        choices=FavoriteSourceType.get_choices(),
        default=FavoriteSourceType.INDEX_SET.value,
        db_index=True,
    )
    scope = models.JSONField(_("收藏组作用域"), blank=True, default=dict)

    class Meta:
        verbose_name = _("检索收藏组")
        verbose_name_plural = _("34_搜索-检索收藏组")
        ordering = ("-updated_at",)
        unique_together = [("name", "space_uid", "created_by", "source_app_code", "source_type")]

    @classmethod
    def get_or_create_private_group(
        cls, space_uid: str, username: str, source_type: str = FavoriteSourceType.INDEX_SET.value
    ) -> "FavoriteGroup":
        source_app_code = get_request_app_code()
        obj, __ = cls.objects.get_or_create(
            group_type=FavoriteGroupType.PRIVATE.value,
            space_uid=space_uid,
            created_by=username,
            source_app_code=source_app_code,
            source_type=source_type,
            defaults={"name": _("个人收藏")},
        )
        return obj

    @classmethod
    def get_or_create_ungrouped_group(
        cls, space_uid: str, source_type: str = FavoriteSourceType.INDEX_SET.value
    ) -> "FavoriteGroup":
        source_app_code = get_request_app_code()
        obj, __ = cls.objects.get_or_create(
            group_type=FavoriteGroupType.UNGROUPED.value,
            space_uid=space_uid,
            source_app_code=source_app_code,
            source_type=source_type,
            defaults={"name": _("未分组")},
        )
        return obj

    @classmethod
    def get_public_group(
        cls, space_uid: str, source_type: str = FavoriteSourceType.INDEX_SET.value
    ) -> list["FavoriteGroup"]:
        source_app_code = get_request_app_code()
        return list(
            cls.objects.filter(
                group_type=FavoriteGroupType.PUBLIC.value,
                space_uid=space_uid,
                source_app_code=source_app_code,
                source_type=source_type,
            )
            .order_by("created_at")
            .all()
        )

    @classmethod
    def get_user_groups(
        cls,
        space_uid: str,
        username: str,
        source_type: str = FavoriteSourceType.INDEX_SET.value,
        scope: dict[str, str] = None,
    ) -> list[dict[str, Any]]:
        """获取用户所有能看到的组。

        私有组和未分组始终返回；公开组按传入 scope 的所有键值做包含匹配。
        """
        groups = list()
        source_app_code = get_request_app_code()
        # Lazy create private/ungrouped per source_type, so scene 与 index_set 各有一套
        private_group = cls.get_or_create_private_group(space_uid=space_uid, username=username, source_type=source_type)
        ungrouped_group = cls.get_or_create_ungrouped_group(space_uid=space_uid, source_type=source_type)
        public_groups = (
            cls.objects.filter(
                group_type=FavoriteGroupType.PUBLIC.value,
                space_uid=space_uid,
                source_app_code=source_app_code,
                source_type=source_type,
            )
            .order_by("created_at")
            .all()
        )
        public_groups = public_groups.filter(build_favorite_scope_query(scope))
        # 组顺序, 先个人, 再公共, 最后未归类
        groups.append(model_to_dict(private_group))
        for gi in public_groups:
            groups.append(model_to_dict(gi))
        groups.append(model_to_dict(ungrouped_group))
        return groups


class FavoriteUnionSearch(OperateRecordModel):
    """联合检索组合收藏"""

    space_uid = models.CharField(_("空间唯一标识"), max_length=256)
    username = models.CharField(_("用户名"), max_length=255, db_index=True)
    name = models.CharField(_("收藏名称"), max_length=64)
    index_set_ids = models.JSONField(_("索引集ID列表"))

    class Meta:
        verbose_name = _("联合检索组合收藏")
        verbose_name_plural = _("34_搜索-联合检索组合收藏")
        unique_together = (("space_uid", "username", "name"),)
        ordering = ("-updated_at",)


class FavoriteGroupCustomOrder(models.Model):
    """
    space_uid: 空间唯一标识
    username: 用户名
    group_order: 用户自定义收藏组ID顺序
    """

    space_uid = models.CharField(_("空间唯一标识"), blank=True, default="", max_length=256, db_index=True)
    username = models.CharField(_("用户名"), max_length=255, db_index=True)
    group_order = models.JSONField(_("用户自定义收藏组ID顺序"), blank=True, null=True)

    class Meta:
        verbose_name = _("用户检索收藏组顺序")
        verbose_name_plural = _("34_搜索-用户检索收藏组顺序")


class IndexSetUserFavorite(models.Model):
    id = models.AutoField(_("id"), primary_key=True)
    index_set_id = models.IntegerField(_("索引集id"))
    username = models.CharField(_("用户name"), max_length=255)

    class Meta:
        verbose_name = _("检索收藏记录")
        verbose_name_plural = _("33_搜索-检索收藏记录")
        unique_together = ("index_set_id", "username")

    @classmethod
    def is_mark(cls, username: str, index_set_id: int):
        return cls.objects.filter(username, index_set_id).exists()

    @classmethod
    def mark(cls, username: str, index_set_id: int):
        if not cls.objects.filter(username=username, index_set_id=index_set_id).exists():
            cls.objects.create(username=username, index_set_id=index_set_id)

    @classmethod
    def cancel(cls, username: str, index_set_id: int):
        cls.objects.filter(username=username, index_set_id=index_set_id).delete()

    @classmethod
    def batch_get_mark_index_set(cls, index_set_ids: list, username: str):
        return cls.objects.filter(index_set_id__in=index_set_ids, username=username).values_list(
            "index_set_id", flat=True
        )

    @classmethod
    def fetch_user_favorite_index_set(cls, username: str):
        return cls.objects.filter(username=username).values_list("index_set_id", flat=True)


TAG_TYPE_USER = "user"
TAG_TYPE_INNER = "inner"
TAG_TYPE_SCENE = "scene"
TAG_TYPE_CHOICES = (
    (TAG_TYPE_USER, _("用户自定义")),
    (TAG_TYPE_INNER, _("系统内置")),
    (TAG_TYPE_SCENE, _("场景维度")),
)


class IndexSetTag(models.Model):
    tag_id = models.AutoField(_("标签id"), primary_key=True)
    space_uid = models.CharField(_("空间唯一标识"), blank=True, default="", max_length=240, db_index=True)
    name = models.CharField(_("标签名称"), max_length=255, db_index=True)
    value = models.CharField(_("标签值"), max_length=255, default="", blank=True)
    color = models.CharField(_("配色"), max_length=255, choices=TagColor.get_choices(), default=TagColor.GREEN.value)
    tag_type = models.CharField(
        _("标签类型"),
        max_length=16,
        choices=TAG_TYPE_CHOICES,
        default=TAG_TYPE_USER,
        db_index=True,
    )

    class Meta:
        verbose_name = _("标签表")
        verbose_name_plural = _("标签表")
        unique_together = (("space_uid", "name", "value", "tag_type"),)

    @classmethod
    def get_tag_id(cls, name: str, value: str = "", tag_type: str = TAG_TYPE_USER, space_uid: str = "") -> int:
        tag, _created = cls.objects.get_or_create(space_uid=space_uid, name=name, value=value, tag_type=tag_type)
        return tag.tag_id

    @classmethod
    def batch_get_tags(cls, tag_ids: set):
        tags = cls.objects.filter(tag_id__in=tag_ids).values(
            "space_uid", "name", "value", "color", "tag_id", "tag_type"
        )
        return {
            str(tag["tag_id"]): {
                "space_uid": tag["space_uid"],
                "name": InnerTag.get_choice_label(tag["name"]),
                "value": tag["value"],
                "color": tag["color"],
                "tag_id": tag["tag_id"],
                "tag_type": tag["tag_type"],
            }
            for tag in tags
        }

    @classmethod
    def _normalize_dimension_filters(cls, filters) -> list:
        """Accept list-of-dict (preferred) or legacy dict; always return normalized filter list."""
        if not filters:
            return []
        if isinstance(filters, dict):
            normalized = []
            for f_key, f_values in filters.items():
                if isinstance(f_values, str):
                    f_values = [f_values]
                normalized.append({"field_name": f_key, "value": list(f_values), "op": "eq"})
            return normalized
        return list(filters)

    @classmethod
    def _match_filter_tag_ids(cls, field_name: str, values: list, op: str) -> set:
        import re

        matched = set()
        if op in ("eq", "ne"):
            for v in values:
                try:
                    f_tag = cls.objects.get(name=field_name, value=v, tag_type=TAG_TYPE_SCENE)
                    matched.add(str(f_tag.tag_id))
                except cls.DoesNotExist:
                    pass
        elif op in ("req", "nreq"):
            for v in values:
                try:
                    pattern = re.compile(v)
                except re.error:
                    continue
                for f_tag in cls.objects.filter(name=field_name, tag_type=TAG_TYPE_SCENE).exclude(value=""):
                    if pattern.search(f_tag.value):
                        matched.add(str(f_tag.tag_id))
        return matched

    @classmethod
    def get_dimension_values(
        cls, bk_biz_id: int, scene: str, dimension_key: str, filters=None, space_uids=None
    ) -> list:
        """
        Query distinct dimension values for *dimension_key* across index sets
        that match *scene* + optional cascading *filters*.

        By default only the space resolved from *bk_biz_id* is scanned.
        Pass *space_uids* (typically IndexSetHandler.get_all_related_space_uids)
        to include BKCC-related BCS/PaaS spaces as well.

        filters: list[dict] with field_name, value (list), op (eq/ne/req/nreq);
        legacy dict {key: value|[values]} is auto-converted to op=eq.

        space_uids: optional explicit space list (current space + related spaces).
        When omitted, only the space resolved from bk_biz_id is scanned so unit
        tests stay independent of SpaceApi. The view layer should pass
        IndexSetHandler.get_all_related_space_uids(...) so BCS/PaaS related
        spaces are included.
        """
        scene_tag_id = cls.get_tag_id(name="scene", value=scene, tag_type=TAG_TYPE_SCENE)
        required_groups = [{str(scene_tag_id)}]
        excluded_tag_ids = set()

        for f in cls._normalize_dimension_filters(filters):
            field_name = f.get("field_name")
            if not field_name:
                continue
            values = f.get("value") or []
            if isinstance(values, str):
                values = [values]
            op = f.get("op") or "eq"
            matched = cls._match_filter_tag_ids(field_name, values, op)
            if op in ("eq", "req") and not matched:
                return []
            if op in ("eq", "req"):
                required_groups.append(matched)
            else:
                excluded_tag_ids |= matched

        # 必须按完整 space_uid 精确匹配（space_uid__in 给定列表）；
        # 旧实现 space_uid__endswith=str(bk_biz_id) 会串业务
        # （如 bk_biz_id=2 会命中 bkcc__12 / bkcc__102），放大维度值数据范围泄漏。
        if space_uids is None:
            space_uids = [bk_biz_id_to_space_uid(bk_biz_id)]
        index_sets = LogIndexSet.objects.filter(
            space_uid__in=space_uids,
            is_active=True,
        ).values_list("tag_ids", flat=True)

        candidate_tag_ids = set()
        for raw_tag_ids in index_sets:
            if not raw_tag_ids:
                continue
            id_set = {str(t) for t in raw_tag_ids if t}
            if not all(group & id_set for group in required_groups):
                continue
            if excluded_tag_ids & id_set:
                continue
            candidate_tag_ids.update(id_set)

        if not candidate_tag_ids:
            return []

        return list(
            cls.objects.filter(
                tag_id__in=[int(i) for i in candidate_tag_ids],
                name=dimension_key,
                tag_type=TAG_TYPE_SCENE,
            )
            .exclude(value="")
            .values_list("value", flat=True)
            .distinct()
        )


class AsyncTask(OperateRecordModel):
    """
    导出任务状态表
    """

    created_by = models.CharField(_("创建者"), max_length=USERNAME_MAX_LENGTH, default="")
    updated_by = models.CharField(_("修改者"), max_length=USERNAME_MAX_LENGTH, blank=True, default="")
    request_param = models.JSONField(_("检索请求参数"))
    sorted_param = models.JSONField(_("异步导出排序字段"), null=True, blank=True)
    scenario_id = models.CharField(_("接入场景"), max_length=64, null=True, blank=True)
    index_set_id = models.IntegerField(_("索引集id"), null=True, blank=True)
    result = models.BooleanField(_("异步导出结果"), default=False)
    failed_reason = models.TextField(_("异步导出异常原因"), null=True, blank=True)
    file_name = models.CharField(_("文件名"), max_length=256, null=True, blank=True)
    file_size = models.FloatField(_("文件大小"), null=True, blank=True)
    download_url = models.TextField(_("下载地址"), null=True, blank=True)
    exported_count = models.IntegerField(_("已导出数量"), default=0)
    export_total_count = models.IntegerField(_("目标导出数量"), default=0)
    download_count = models.IntegerField(_("下载次数"), default=0)
    is_clean = models.BooleanField(_("是否被清理"), default=False)
    export_status = models.CharField(_("导出状态"), max_length=128, null=True, blank=True)
    start_time = models.CharField(_("导出选择请求时间"), max_length=64, null=True, blank=True)
    end_time = models.CharField(_("导出选择结束时间"), max_length=64, null=True, blank=True)
    export_type = models.CharField(_("导出类型"), max_length=64, null=True, blank=True)
    bk_biz_id = models.IntegerField(_("业务ID"), null=True, default=None)
    completed_at = models.DateTimeField(_("任务完成时间"), null=True, blank=True)
    source_app_code = models.CharField(
        verbose_name=_("来源系统"), default=get_request_app_code, max_length=32, blank=True
    )
    index_set_ids = models.JSONField(_("索引集ID列表"), null=True, default=list)
    index_set_type = models.CharField(
        _("索引集类型"), max_length=32, choices=IndexSetType.get_choices(), default=IndexSetType.SINGLE.value
    )

    @classmethod
    def check_running_count_by_user(cls, username: str, is_scene: bool = False):
        running_status = [
            ExportStatus.DOWNLOAD_LOG,
            ExportStatus.EXPORT_PACKAGE,
            ExportStatus.EXPORT_UPLOAD,
        ]
        qs = cls.objects.filter(created_by=username, export_type=ExportType.ASYNC)

        if is_scene:
            qs = qs.filter(scenario_id=ASYNC_EXPORT_SCENE_ID)
        else:
            qs = qs.exclude(scenario_id=ASYNC_EXPORT_SCENE_ID)

        running_count = qs.filter(Q(export_status__in=running_status) | Q(export_status__isnull=True)).count()

        export_job_qs = ExportJob.objects.filter(created_by=username, status__in=ExportJobStatus.ACTIVE)
        if is_scene:
            export_job_qs = export_job_qs.filter(search_type=ExportSearchType.SCENE)
        else:
            export_job_qs = export_job_qs.exclude(search_type=ExportSearchType.SCENE)
        running_count += export_job_qs.count()
        if running_count >= settings.MAX_CONCURRENT_EXPORT_TASKS:
            raise ConcurrentExportLimitException(
                ConcurrentExportLimitException.MESSAGE.format(limit_count=settings.MAX_CONCURRENT_EXPORT_TASKS)
            )

    @classmethod
    def export_create_lock_key(cls, username: str, is_scene: bool = False) -> str:
        """用户级导出创建锁的 key：新旧导出链路必须算出同一个 key 才能共用同一份用户额度。"""
        task_group = ASYNC_EXPORT_SCENE_ID if is_scene else "default"
        username_hash = hashlib.sha256(username.encode("utf-8")).hexdigest()[:32]
        return f"async_export_create:{task_group}:{username_hash}"

    @classmethod
    @contextmanager
    def export_create_lock(cls, username: str, is_scene: bool = False):
        """
        用户级导出创建锁：Redis 可用时在锁内复检并发数并创建任务，避免并发请求击穿限制；
        Redis 禁用或连接异常时降级为非原子校验，极端并发下任务数可能短暂超过限制。
        """
        if not settings.USE_REDIS:
            yield
            return

        lock_key = cls.export_create_lock_key(username, is_scene)
        try:
            lock = cache.lock(lock_key, timeout=30, blocking_timeout=5)
            lock_acquired = lock.acquire()
        except RedisError:
            logger.exception(
                "[AsyncTask.export_create_lock] Redis is unavailable, falling back to non-atomic validation, lock_key=%s",
                lock_key,
            )
            yield
            return

        if not lock_acquired:
            logger.warning("[AsyncTask.export_create_lock] failed to acquire lock, lock_key=%s", lock_key)
            raise AsyncExportRequestBusyException()

        try:
            yield
        finally:
            try:
                lock.release()
            except RedisError:
                logger.exception("[AsyncTask.export_create_lock] failed to release lock, lock_key=%s", lock_key)

    @classmethod
    def async_export_task_create_with_running_limit(cls, username: str, is_scene: bool = False, **task_params):
        """校验并创建异步导出任务：在用户级创建锁内复检并发数，避免并发请求击穿限制。"""

        def check_and_create_task():
            cls.check_running_count_by_user(username, is_scene=is_scene)
            task_params["created_by"] = username
            task_params["export_type"] = ExportType.ASYNC
            return cls.objects.create(**task_params)

        with cls.export_create_lock(username, is_scene=is_scene):
            with atomic():
                return check_and_create_task()

    class Meta:
        db_table = "export_task"
        verbose_name = _("导出任务")
        verbose_name_plural = _("42_导出任务")
        indexes = [
            models.Index(
                fields=[
                    "created_by",
                    "export_type",
                    "export_status",
                ],
                name="export_task_user_run_idx",
            ),
        ]


class EmailTemplate(OperateRecordModel):
    """
    邮件模板
    """

    name = models.CharField(_("模板名"), max_length=128, db_index=True)
    path = models.TextField(_("模板路径"), max_length=256)
    language = models.CharField(_("语言级别"), max_length=128, default="")

    @classmethod
    def get_content(cls, name, language, **kwargs):
        """
        获取初始化模板
        @param name: str 模板名
        @param language: str 语言
        @param kwargs: dict 需要渲染的参数
        """
        email_template = (
            EmailTemplate.objects.filter(name=name, language__in=(language, "")).filter().order_by("-language").first()
        )
        if not email_template:
            raise CouldNotFindTemplateException(
                CouldNotFindTemplateException.MESSAGE.format(template_name=name, language=language)
            )

        path = email_template.path
        if not os.path.isabs(path):
            path = os.path.join(settings.BASE_DIR, path)

        file_path, file_name = os.path.split(path)
        file_loader = FileSystemLoader(file_path)
        env = Environment(loader=file_loader)
        template = env.get_template(file_name)
        return template.render(kwargs)

    class Meta:
        verbose_name = _("邮件模板")
        verbose_name_plural = _("43_邮件模板")


class UserMetaConf(models.Model):
    username = models.CharField(_("创建者"), max_length=USERNAME_MAX_LENGTH, default="")
    conf = models.JSONField(_("用户meta配置"), default=dict)
    type = models.CharField(_("数据类型"), max_length=64)

    class Meta:
        verbose_name = _("用户元配置")
        verbose_name_plural = _("44_用户元配置")
        unique_together = (("username", "type"),)


class BizProperty(models.Model):
    bk_biz_id = models.IntegerField(_("业务ID"), null=True, default=None)
    biz_property_id = models.CharField(_("业务属性ID"), max_length=64, null=True, default="")
    biz_property_name = models.CharField(_("业务属性名称"), max_length=64, null=True, default="")
    biz_property_value = models.CharField(_("业务属性值"), max_length=256, null=True, default="")

    class Meta:
        verbose_name = _("业务属性")
        verbose_name_plural = _("45_业务属性")

    @classmethod
    def list_biz_property(cls) -> list:
        biz_properties = BizProperty.objects.all()
        biz_properties_dict = defaultdict(lambda: {"biz_property_name": "", "biz_property_value": []})
        # 注入空间类型空间属性
        biz_properties_dict[SpacePropertyEnum.SPACE_TYPE.value] = {
            "biz_property_name": _("空间类型"),
            "biz_property_value": [space_type.value for space_type in SpaceTypeEnum],
        }
        for bi in biz_properties:
            biz_properties_dict[bi.biz_property_id]["biz_property_name"] = bi.biz_property_name
            biz_properties_dict[bi.biz_property_id]["biz_property_value"].append(bi.biz_property_value)
        return [
            {
                "biz_property_id": biz_property_id,
                "biz_property_name": biz_properties_dict[biz_property_id]["biz_property_name"],
                "biz_property_value": list(set(biz_properties_dict[biz_property_id]["biz_property_value"])),
            }
            for biz_property_id in biz_properties_dict
        ]


class SpaceType(SoftDeleteModel):
    """
    空间类型
    """

    type_id = models.CharField(_("空间类型英文名称"), max_length=64, primary_key=True)
    type_name = models.CharField(_("空间类型中文名称"), max_length=64, unique=True)

    properties = models.JSONField(_("额外属性"), default=dict)

    class Meta:
        verbose_name = _("空间类型")
        verbose_name_plural = _("空间类型")

    @classmethod
    def get_name_by_id(cls, type_id: str):
        try:
            return cls.objects.get(type_id=type_id).type_name
        except cls.DoesNotExist:
            return type_id


class Space(SoftDeleteModel):
    """
    空间信息
    """

    id = models.AutoField(_("空间自增ID"), primary_key=True)

    space_uid = models.CharField(_("空间唯一标识"), max_length=256, db_index=True)
    bk_biz_id = models.IntegerField(_("业务ID"), unique=True)

    space_type_id = models.CharField(_("空间类型英文名称"), max_length=64)
    space_type_name = models.CharField(_("空间类型中文名称"), max_length=64)

    space_id = models.CharField(_("空间 ID"), max_length=128)
    space_name = models.CharField(_("空间中文名称"), max_length=128)
    space_code = models.CharField(_("空间英文名称"), max_length=64, blank=True, null=True)

    properties = models.JSONField(_("额外属性"), default=dict)

    bk_tenant_id = models.CharField("租户ID", max_length=64, default=settings.BK_APP_TENANT_ID, db_index=True)

    class Meta:
        verbose_name = _("空间信息")
        verbose_name_plural = _("空间信息")

    @classmethod
    def get_all_spaces(cls, bk_tenant_id, space_uid: str = None):
        with connection.cursor() as cursor:
            if space_uid:
                cursor.execute(
                    """
                    SELECT id,
                           space_type_id,
                           space_type_name,
                           space_id,
                           space_name,
                           space_uid,
                           space_code,
                           bk_biz_id,
                           bk_tenant_id,
                           JSON_EXTRACT(properties, '$.time_zone') AS time_zone
                    FROM log_search_space
                    WHERE bk_tenant_id = %s AND space_uid = %s
                    """,
                    (bk_tenant_id, space_uid),
                )
            else:
                cursor.execute(
                    """
                    SELECT id,
                           space_type_id,
                           space_type_name,
                           space_id,
                           space_name,
                           space_uid,
                           space_code,
                           bk_biz_id,
                           bk_tenant_id,
                           JSON_EXTRACT(properties, '$.time_zone') AS time_zone
                    FROM log_search_space
                    WHERE bk_tenant_id = %s
                    """,
                    (bk_tenant_id,),
                )
            columns = [col[0] for col in cursor.description]
            spaces = [dict(zip(columns, row)) for row in cursor.fetchall()]

        return spaces

    @classmethod
    def get_spaces_by_bk_biz_ids(cls, bk_tenant_id: str, bk_biz_ids: list | set) -> list:
        """按租户与 bk_biz_id 列表定向查询未删除空间，字段与 get_all_spaces 一致。"""
        biz_ids = []
        for biz_id in bk_biz_ids or []:
            try:
                biz_ids.append(int(biz_id))
            except (TypeError, ValueError):
                continue
        if not biz_ids:
            return []

        placeholders = ", ".join(["%s"] * len(biz_ids))
        with connection.cursor() as cursor:
            cursor.execute(
                f"""
                SELECT id,
                       space_type_id,
                       space_type_name,
                       space_id,
                       space_name,
                       space_uid,
                       space_code,
                       bk_biz_id,
                       bk_tenant_id,
                       JSON_EXTRACT(properties, '$.time_zone') AS time_zone
                FROM log_search_space
                WHERE bk_tenant_id = %s AND is_deleted = 0 AND bk_biz_id IN ({placeholders})
                """,
                (bk_tenant_id, *biz_ids),
            )
            columns = [col[0] for col in cursor.description]
            return [dict(zip(columns, row)) for row in cursor.fetchall()]

    @classmethod
    def get_spaces_page(
        cls,
        bk_tenant_id: str,
        *,
        offset: int,
        limit: int,
        keywords: list[str] | None = None,
    ) -> tuple[list[dict], int]:
        """按租户查询 IAM 回调所需的空间分页数据，并在数据库侧完成搜索。"""
        offset = max(int(offset), 0)
        limit = max(int(limit), 0)
        queryset = cls.objects.filter(bk_tenant_id=bk_tenant_id).annotate(
            bk_biz_id_text=Cast("bk_biz_id", output_field=models.CharField())
        )

        search_condition = Q()
        for raw_keyword in keywords or []:
            keyword = str(raw_keyword or "").strip()
            if not keyword:
                continue
            search_condition |= (
                Q(space_name__icontains=keyword)
                | Q(space_type_name__icontains=keyword)
                | Q(bk_biz_id_text__icontains=keyword)
            )
        if search_condition.children:
            queryset = queryset.filter(search_condition)

        count = queryset.count()
        spaces = list(
            queryset.order_by("id").values("bk_biz_id", "space_type_name", "space_name")[offset : offset + limit]
        )
        return spaces, count

    @classmethod
    def get_tenant_id(cls, space_uid: str = "", bk_biz_id: int = 0, is_need_default: bool = True) -> str | None:
        """
        获取空间的租户ID
        """
        default_tenant_id = get_request_tenant_id()

        if space_uid:
            space = cls.objects.filter(space_uid=space_uid).first()
            if not space:
                if not is_need_default:
                    return None
                return default_tenant_id
            return space.bk_tenant_id

        if bk_biz_id:
            space = cls.objects.filter(bk_biz_id=bk_biz_id).first()
            if not space:
                if not is_need_default:
                    return None
                return default_tenant_id
            return space.bk_tenant_id

        return default_tenant_id

    @classmethod
    def get_space_uid_list(cls, tenant_id: str) -> list:
        """
        获取租户的所有空间ID
        """
        return cls.objects.filter(bk_tenant_id=tenant_id).values_list("space_uid", flat=True)


_SPACE_DETAIL_CACHE = LocMemCache("bklog_space_detail", {"OPTIONS": {"MAX_ENTRIES": 5000}})


class SpaceApi(AbstractSpaceApi):
    """
    空间的API实现
    """

    # 进程内短缓存（测试默认关闭以避免用例间串缓存，单测可显式开启验证）
    SPACE_DETAIL_CACHE_TTL = 0 if "test" in sys.argv else 60

    @classmethod
    def _space_detail_cache_key(cls, space_uid: str = "", id: int = 0) -> str:
        if space_uid and id:
            # 双参数查询可能回退到另一空间，不能复用单参数缓存。
            return ""
        if space_uid:
            return f"uid:{space_uid}"
        if id:
            return f"id:{id}"
        return ""

    @classmethod
    def clear_space_detail_cache(cls) -> None:
        _SPACE_DETAIL_CACHE.clear()

    @classmethod
    def _get_space_detail_from_metadata(cls, space_uid: str = "", id: int = 0) -> None | SpaceDefine:
        if space_uid:
            space_type, space_id = cls.parse_space_uid(space_uid)
            return SpaceDefine.from_dict(
                TransferApi.get_space_detail({"space_type_id": space_type, "space_id": space_id, "no_request": True})
            )
        if id:
            return SpaceDefine.from_dict(TransferApi.get_space_detail({"id": id, "no_request": True}))
        return None

    @classmethod
    def _init_space(cls, space: Space) -> SpaceDefine:
        # 补充 space_type 描述
        return SpaceDefine(
            id=space.id,
            space_type_id=space.space_type_id,
            space_id=space.space_id,
            space_name=space.space_name,
            status=space.properties.get("status"),
            space_code=space.space_code,
            space_uid=space.space_uid,
            type_name=space.space_type_name,
            bk_biz_id=space.bk_biz_id,
            bk_tenant_id=space.bk_tenant_id,
            extend=space.properties,
        )

    @classmethod
    def get_space_detail(cls, space_uid: str = "", id: int = 0) -> None | SpaceDefine:
        ttl = cls.SPACE_DETAIL_CACHE_TTL
        cache_key = cls._space_detail_cache_key(space_uid=space_uid, id=id) if ttl > 0 else ""
        if cache_key:
            cached_space = _SPACE_DETAIL_CACHE.get(cache_key)
            if cached_space is not None:
                return cached_space

        space = None
        if space_uid:
            space = Space.objects.filter(space_uid=space_uid).first()
        if not space and id:
            space = Space.objects.filter(id=id).first()

        space_detail = (
            cls._init_space(space) if space else cls._get_space_detail_from_metadata(space_uid=space_uid, id=id)
        )
        if cache_key and space_detail is not None:
            _SPACE_DETAIL_CACHE.set(cache_key, space_detail, timeout=ttl)
        return space_detail

    @classmethod
    def batch_get_space_detail(cls, space_uids: set[str]) -> dict:
        space_uids = {uid for uid in space_uids if uid}
        if not space_uids:
            return {}

        ttl = cls.SPACE_DETAIL_CACHE_TTL
        space_detail_map = {}
        missing_uids = set(space_uids)
        if ttl > 0:
            key_to_uid = {cls._space_detail_cache_key(space_uid=uid): uid for uid in space_uids}
            cached_map = _SPACE_DETAIL_CACHE.get_many(list(key_to_uid.keys()))
            for cache_key, space_detail in cached_map.items():
                if space_detail is not None:
                    uid = key_to_uid[cache_key]
                    space_detail_map[uid] = space_detail
                    missing_uids.discard(uid)

        if not missing_uids:
            return space_detail_map

        # 由数据库判断 UID 是否等价，并与单查一致地保留主键最小的记录。
        earlier_spaces = Space.objects.filter(space_uid=OuterRef("space_uid"), pk__lt=OuterRef("pk"))
        spaces = list(Space.objects.filter(space_uid__in=missing_uids).filter(~Exists(earlier_spaces)))
        fetched_map = {space.space_uid: cls._init_space(space) for space in spaces if space.space_uid in missing_uids}

        unresolved_uids = missing_uids - fetched_map.keys()
        if not spaces:
            # 批查返回 0 行说明本地库中无任何匹配（含大小写/重音变体），直接回源 metadata 避免冗余空查
            for space_uid in unresolved_uids:
                fetched_map[space_uid] = cls._get_space_detail_from_metadata(space_uid=space_uid)
        else:
            for space_uid in unresolved_uids:
                fetched_map[space_uid] = cls.get_space_detail(space_uid=space_uid)

        if ttl > 0:
            to_cache = {
                cls._space_detail_cache_key(space_uid=uid): detail
                for uid, detail in fetched_map.items()
                if detail is not None
            }
            if to_cache:
                _SPACE_DETAIL_CACHE.set_many(to_cache, timeout=ttl)

        space_detail_map.update(fetched_map)
        return space_detail_map

    @classmethod
    def list_spaces(cls) -> list[SpaceDefine]:
        return [cls._init_space(space) for space in Space.objects.all()]


class IndexSetConfigRuleGroup(OperateRecordModel):
    """按索引集标签提供检索默认配置。"""

    CACHE_KEY = "bklog:index_set_config_rules:v1"

    code = models.CharField(_("规则编码"), max_length=64, unique=True)
    name = models.CharField(_("规则名称"), max_length=128)
    is_enabled = models.BooleanField(_("是否启用"), default=True)
    priority = models.IntegerField(_("优先级"), default=100)
    match_conditions = models.JSONField(_("匹配条件"), help_text='{"tags": ["example"]}')
    config = models.JSONField(_("索引配置"), help_text='{"display_fields": ["body"]}')
    description = models.TextField(_("描述"), blank=True, default="")

    class Meta:
        ordering = ("-priority", "id")
        verbose_name = verbose_name_plural = _("索引集配置规则组")

    def clean(self):
        from apps.log_search.handlers.search.config_rule import validate_rule

        super().clean()
        validate_rule(self.match_conditions, self.config)

    def __str__(self):
        return self.name

    @classmethod
    def invalidate_cache(cls, using=None):
        on_commit(lambda: cache.delete(cls.CACHE_KEY), using=using, robust=True)

    def save(self, *args, **kwargs):
        super().save(*args, **kwargs)
        self.invalidate_cache(self._state.db)

    def delete(self, using=None, keep_parents=False):
        result = super().delete(using=using, keep_parents=keep_parents)
        self.invalidate_cache(using or self._state.db)
        return result


class IndexSetFieldsConfig(models.Model):
    """索引集展示字段以及排序配置"""

    # 历史模板来源未知，只有明确由系统生成的模板才允许规则覆盖。
    is_customized = models.BooleanField(_("是否手工配置"), null=True, default=None)

    name = models.CharField(_("配置名称"), max_length=255)
    index_set_id = models.IntegerField(_("索引集ID"), null=True, blank=True, db_index=True)
    display_fields = JsonField(_("字段配置"))
    sort_list = JsonField(_("排序规则"), null=True, default=None)
    scope = models.CharField(_("范围"), max_length=16, default=SearchScopeEnum.DEFAULT.value, db_index=True)
    source_app_code = models.CharField(
        verbose_name=_("来源系统"), default=get_request_app_code, max_length=32, blank=True
    )
    index_set_ids = models.JSONField(_("索引集ID列表"), null=True, default=list)
    index_set_ids_hash = models.CharField("索引集ID哈希", max_length=32, null=True, db_index=True, default="")
    index_set_type = models.CharField(
        _("索引集类型"), max_length=32, choices=IndexSetType.get_choices(), default=IndexSetType.SINGLE.value
    )

    class Meta:
        verbose_name = _("索引集自定义显示")
        verbose_name_plural = _("31_搜索-索引集自定义显示")
        unique_together = (("index_set_id", "index_set_ids_hash", "name", "scope", "source_app_code"),)

    @classmethod
    @atomic
    def delete_config(cls, config_id: int, source_app_code: str = settings.APP_CODE):
        """删除配置"""
        obj = cls.objects.get(pk=config_id)
        # 默认配置不允许删除
        if obj.name == DEFAULT_INDEX_SET_FIELDS_CONFIG_NAME:
            raise DefaultConfigNotAllowedDelete()

        if obj.index_set_type == IndexSetType.UNION.value:
            default_config_id = cls.objects.get(
                index_set_ids_hash=obj.index_set_ids_hash,
                name=DEFAULT_INDEX_SET_FIELDS_CONFIG_NAME,
                scope=obj.scope,
                source_app_code=source_app_code,
            ).id
        else:
            index_set_id = obj.index_set_id
            # 删除配置的时候
            default_config_id = cls.objects.get(
                index_set_id=index_set_id,
                name=DEFAULT_INDEX_SET_FIELDS_CONFIG_NAME,
                scope=obj.scope,
                source_app_code=source_app_code,
            ).id
        UserIndexSetFieldsConfig.objects.filter(config_id=config_id).update(config_id=default_config_id)
        cls.objects.filter(id=config_id).delete()

    @classmethod
    def get_index_set_ids_hash(cls, index_set_ids: list):
        return hashlib.md5(str(index_set_ids).encode("utf-8")).hexdigest() if index_set_ids else ""


class UserIndexSetFieldsConfig(models.Model):
    """用户索引集展示字段以及排序配置"""

    index_set_id = models.IntegerField(_("索引集ID"), null=True, blank=True, db_index=True)
    config_id = models.IntegerField(_("索引集配置ID"), db_index=True)
    username = models.CharField(_("用户名"), max_length=USERNAME_MAX_LENGTH, default="", db_index=True)
    scope = models.CharField(_("范围"), max_length=16, default=SearchScopeEnum.DEFAULT.value, db_index=True)
    source_app_code = models.CharField(
        verbose_name=_("来源系统"), default=get_request_app_code, max_length=32, blank=True
    )
    index_set_ids = models.JSONField(_("索引集ID列表"), null=True, default=list)
    index_set_ids_hash = models.CharField("索引集ID哈希", max_length=32, null=True, db_index=True, default="")
    index_set_type = models.CharField(
        _("索引集类型"), max_length=32, choices=IndexSetType.get_choices(), default=IndexSetType.SINGLE.value
    )

    class Meta:
        verbose_name = _("用户索引集配置")
        verbose_name_plural = _("31_搜索-用户索引集配置")
        unique_together = (("index_set_id", "index_set_ids_hash", "username", "scope", "source_app_code"),)

    @classmethod
    @atomic
    def get_config(
        cls,
        index_set_id: int,
        username: str,
        scope: str = SearchScopeEnum.DEFAULT.value,
    ):
        """
        获取用户索引集配置
        """
        source_app_code = get_request_app_code()
        try:
            obj = cls.objects.get(
                index_set_id=index_set_id, username=username, scope=scope, source_app_code=source_app_code
            )
            return IndexSetFieldsConfig.objects.get(pk=obj.config_id)
        except IndexSetFieldsConfig.DoesNotExist:
            return None
        except cls.DoesNotExist:
            obj = IndexSetFieldsConfig.objects.filter(
                index_set_id=index_set_id,
                name=DEFAULT_INDEX_SET_FIELDS_CONFIG_NAME,
                scope=scope,
                source_app_code=source_app_code,
            ).first()
            if obj:
                return obj
        return None

    @classmethod
    def get_index_set_ids_hash(cls, index_set_ids: list):
        return hashlib.md5(str(index_set_ids).encode("utf-8")).hexdigest() if index_set_ids else ""


class StorageClusterRecord(SoftDeleteModel):
    index_set_id = models.IntegerField(_("索引集ID"), db_index=True)
    storage_cluster_id = models.IntegerField(_("集群ID"))

    class Meta:
        verbose_name = _("索引集存储集群记录")
        verbose_name_plural = _("索引集存储集群记录")
        ordering = ("-updated_at",)


class UserIndexSetCustomConfig(models.Model):
    """用户索引集自定义配置"""

    username = models.CharField(_("用户name"), max_length=256)
    index_set_id = models.IntegerField(_("索引集ID"), null=True)
    index_set_ids = models.JSONField(_("索引集ID列表"), null=True, default=list)
    index_set_hash = models.CharField("索引集哈希", max_length=32)
    index_set_config = models.JSONField(_("用户索引集配置"), default=dict)

    class Meta:
        verbose_name = _("用户索引集自定义配置")
        verbose_name_plural = _("用户索引集自定义配置")
        unique_together = ("username", "index_set_hash")

    @classmethod
    def get_index_set_hash(cls, index_set_id: list | int):
        return hashlib.md5(str(index_set_id).encode("utf-8")).hexdigest()


class UserCustomConfig(SoftDeleteModel):
    user_id = models.IntegerField(_("用户ID"), db_index=True)
    custom_config = models.JSONField(_("自定义配置"))

    class Meta:
        verbose_name = _("用户自定义配置")
        verbose_name_plural = _("用户自定义配置")
        ordering = ("-updated_at",)


class IndexSetCustomConfig(models.Model):
    index_set_id = models.IntegerField(_("索引集ID"), null=True)
    index_set_ids = models.JSONField(_("索引集ID列表"), null=True, default=list)
    index_set_hash = models.CharField("索引集哈希", max_length=32, unique=True)
    index_set_config = models.JSONField(_("索引集自定义配置"), default=dict)

    class Meta:
        verbose_name = _("索引集自定义配置")
        verbose_name_plural = _("索引集自定义配置")

    @classmethod
    def get_index_set_hash(cls, index_set_id: list | int):
        return hashlib.md5(str(index_set_id).encode("utf-8")).hexdigest()


class SceneFieldsConfig(models.Model):
    """场景化检索：业务+场景维度下的命名字段展示模板（对标 IndexSetFieldsConfig 模板表）。"""

    name = models.CharField(_("配置名称"), max_length=255)
    bk_biz_id = models.IntegerField(_("业务ID"), db_index=True)
    scene_id = models.CharField(_("场景ID"), max_length=64, db_index=True)
    scope = models.CharField(_("范围"), max_length=16, default=SearchScopeEnum.DEFAULT.value, db_index=True)
    source_app_code = models.CharField(
        verbose_name=_("来源系统"), default=get_request_app_code, max_length=32, blank=True
    )
    display_fields = JsonField(_("字段配置"), default=list)
    sort_list = JsonField(_("排序规则"), null=True, default=None)
    created_at = models.DateTimeField(_("创建时间"), auto_now_add=True)
    created_by = models.CharField(_("创建者"), max_length=64, default="", blank=True)
    updated_at = models.DateTimeField(_("更新时间"), auto_now=True)
    updated_by = models.CharField(_("更新者"), max_length=64, default="", blank=True)

    class Meta:
        verbose_name = _("场景化检索-字段配置模板")
        verbose_name_plural = _("场景化检索-字段配置模板")
        unique_together = (("bk_biz_id", "scene_id", "name", "scope", "source_app_code"),)

    @classmethod
    @atomic
    def delete_config(cls, config_id: int, source_app_code: str = None):
        """删除模板：默认模板禁删；引用该模板的用户记录回指到同 (biz, scene, scope) 下的默认模板。"""
        from apps.log_search.exceptions import SceneDefaultConfigNotAllowedDelete

        if source_app_code is None:
            source_app_code = get_request_app_code()
        obj = cls.objects.get(pk=config_id)
        if obj.name == DEFAULT_INDEX_SET_FIELDS_CONFIG_NAME:
            raise SceneDefaultConfigNotAllowedDelete()
        default_config = cls.objects.get(
            bk_biz_id=obj.bk_biz_id,
            scene_id=obj.scene_id,
            name=DEFAULT_INDEX_SET_FIELDS_CONFIG_NAME,
            scope=obj.scope,
            source_app_code=source_app_code,
        )
        UserSceneFieldsConfig.objects.filter(config_id=config_id).update(config_id=default_config.id)
        cls.objects.filter(id=config_id).delete()


class UserSceneFieldsConfig(models.Model):
    """场景化检索：用户在 (业务, 场景, 范围, 来源) 下当前应用的字段模板指针。"""

    bk_biz_id = models.IntegerField(_("业务ID"), db_index=True)
    username = models.CharField(_("用户名"), max_length=64, db_index=True)
    scene_id = models.CharField(_("场景ID"), max_length=64, db_index=True)
    scope = models.CharField(
        _("检索范围"),
        max_length=16,
        default=SearchScopeEnum.DEFAULT.value,
    )
    source_app_code = models.CharField(
        verbose_name=_("来源系统"), default=get_request_app_code, max_length=32, blank=True
    )
    config_id = models.IntegerField(_("场景字段配置ID"), db_index=True)
    created_at = models.DateTimeField(_("创建时间"), auto_now_add=True)
    updated_at = models.DateTimeField(_("更新时间"), auto_now=True)

    class Meta:
        verbose_name = _("场景化检索-用户字段展示配置")
        verbose_name_plural = _("场景化检索-用户字段展示配置")
        unique_together = [("bk_biz_id", "username", "scene_id", "scope", "source_app_code")]

    @classmethod
    @atomic
    def get_config(
        cls,
        bk_biz_id: int,
        username: str,
        scene_id: str,
        scope: str = SearchScopeEnum.DEFAULT.value,
    ):
        """读取用户当前应用的场景字段模板；用户未指针则回退默认模板（懒创建发生在调用方）。"""
        source_app_code = get_request_app_code()
        try:
            obj = cls.objects.get(
                bk_biz_id=bk_biz_id,
                username=username,
                scene_id=scene_id,
                scope=scope,
                source_app_code=source_app_code,
            )
        except cls.DoesNotExist:
            return SceneFieldsConfig.objects.filter(
                bk_biz_id=bk_biz_id,
                scene_id=scene_id,
                name=DEFAULT_INDEX_SET_FIELDS_CONFIG_NAME,
                scope=scope,
                source_app_code=source_app_code,
            ).first()
        try:
            return SceneFieldsConfig.objects.get(pk=obj.config_id)
        except SceneFieldsConfig.DoesNotExist:
            return None


class UserSceneCustomConfig(models.Model):
    """场景化检索：用户在 (业务, 场景, 范围, 来源) 下的 UI 偏好（display/sort/filter/列宽 等），与模板系统解耦。

    对标 `UserIndexSetCustomConfig.index_set_config`；7 字段 camelCase 直接由前端持久化为完整 JSON。
    """

    bk_biz_id = models.IntegerField(_("业务ID"), db_index=True)
    username = models.CharField(_("用户名"), max_length=64, db_index=True)
    scene_id = models.CharField(_("场景ID"), max_length=64, db_index=True)
    scope = models.CharField(
        _("检索范围"),
        max_length=16,
        default=SearchScopeEnum.DEFAULT.value,
    )
    source_app_code = models.CharField(
        verbose_name=_("来源系统"), default=get_request_app_code, max_length=32, blank=True
    )
    scene_config = models.JSONField(_("场景用户配置"), default=dict)
    created_at = models.DateTimeField(_("创建时间"), auto_now_add=True)
    updated_at = models.DateTimeField(_("更新时间"), auto_now=True)

    class Meta:
        verbose_name = _("场景化检索-用户UI偏好")
        verbose_name_plural = _("场景化检索-用户UI偏好")
        unique_together = [("bk_biz_id", "username", "scene_id", "scope", "source_app_code")]
