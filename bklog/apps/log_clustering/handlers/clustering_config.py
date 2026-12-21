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

import json

import arrow
from django.core.cache import cache
from django.utils.translation import gettext_lazy as _

from apps.feature_toggle.handlers.toggle import FeatureToggleObject
from apps.feature_toggle.plugins.constants import MINI_CLUSTERING_CONFIG
from apps.log_clustering.constants import (
    CLUSTERING_CONFIG_DEFAULT,
    CLUSTERING_CONFIG_EXCLUDE,
    DEFAULT_CLUSTERING_FIELDS,
    RegexRuleTypeEnum,
    StorageTypeEnum,
)
from apps.log_clustering.exceptions import (
    BkdataFieldsException,
    ClusteringAccessNotSupportedException,
    ClusteringConfigHasExistException,
    ClusteringConfigNotExistException,
    ClusteringDebugException,
    CollectorEsStorageNotExistException,
    CollectorStorageNotExistException,
    DorisStorageNotExistException,
    QuixClusteringParamsInvalidException,
    RegexTemplateNotExistException,
)
from apps.log_clustering.handlers.aiops.config import get_online_clustering_config
from apps.log_clustering.handlers.dataflow.constants import OnlineTaskTrainingArgs
from apps.log_clustering.handlers.dataflow.dataflow_handler import DataFlowHandler
from apps.log_clustering.handlers.pipline_service.constants import OperatorServiceEnum
from apps.log_clustering.handlers.quix.handler import QuixClusteringHandler
from apps.log_clustering.handlers.regex_template import RegexTemplateHandler
from apps.log_clustering.models import ClusteringConfig, LogClusteringRuntime, RegexTemplate
from apps.log_clustering.tasks.msg import access_clustering
from apps.log_clustering.utils import pattern
from apps.log_databus.models import CollectorConfig
from apps.log_search.constants import TimeEnum
from apps.log_search.models import LogIndexSet, Scenario
from apps.log_unifyquery.handler.field import UnifyQueryFieldHandler
from apps.models import model_to_dict
from apps.utils.log import logger
from bkm_space.api import SpaceApi
from bkm_space.define import SpaceTypeEnum
from bkm_space.errors import NoRelatedResourceError
from bkm_space.utils import bk_biz_id_to_space_uid, space_uid_to_bk_biz_id


class ClusteringConfigHandler:
    class AccessStatusCode:
        PENDING = "PENDING"
        RUNNING = "RUNNING"
        SUCCESS = "SUCCESS"
        FAILED = "FAILED"

    def __init__(self, index_set_id=None, collector_config_id=None):
        self.index_set_id = index_set_id
        self.data = None
        if index_set_id:
            self.data = ClusteringConfig.get_by_index_set_id(index_set_id=self.index_set_id)
        if collector_config_id:
            try:
                self.data = ClusteringConfig.objects.get(collector_config_id=collector_config_id)
            except ClusteringConfig.DoesNotExist:
                raise ClusteringConfigNotExistException()

    @classmethod
    def list_all_configs(cls):
        configs = []
        for config in ClusteringConfig.objects.all():
            data = model_to_dict(config, exclude=CLUSTERING_CONFIG_EXCLUDE)
            data["placeholder_analysis_supported"] = config.placeholder_analysis_supported
            configs.append(data)
        return configs

    def retrieve(self):
        data = model_to_dict(self.data, exclude=CLUSTERING_CONFIG_EXCLUDE)
        data["placeholder_analysis_supported"] = self.data.placeholder_analysis_supported
        return data

    def online_start(self):
        from apps.log_clustering.handlers.pipline_service.aiops_service_online import (
            operator_aiops_service_online,
        )

        pipeline_id = operator_aiops_service_online(self.index_set_id)
        return pipeline_id

    @staticmethod
    def _use_quix_clustering(log_index_set: LogIndexSet) -> bool:
        if log_index_set.scenario_id != Scenario.LOG or not FeatureToggleObject.switch(
            MINI_CLUSTERING_CONFIG, biz_id=space_uid_to_bk_biz_id(log_index_set.space_uid)
        ):
            return False
        if not CollectorConfig.objects.filter(pk=log_index_set.collector_config_id).exists():
            return False
        if LogClusteringRuntime.objects.filter(index_set_id=log_index_set.index_set_id).exists():
            return True
        return not ClusteringConfig.objects.filter(index_set_id=log_index_set.index_set_id).exists()

    def create(self, index_set_id, params):
        log_index_set = LogIndexSet.objects.get(index_set_id=index_set_id)

        if not log_index_set.scenario_id == Scenario.BKDATA and not (
            log_index_set.scenario_id == Scenario.LOG and log_index_set.collector_config_id
        ):
            # 以下类型允许接入聚类: 1. 计算平台索引，2. 采集项索引
            raise ClusteringAccessNotSupportedException()

        if self._use_quix_clustering(log_index_set):
            return QuixClusteringHandler(log_index_set).enable(params)

        self._check_legacy_replacements(params)
        clustering_config = ClusteringConfig.get_by_index_set_id(index_set_id=index_set_id, raise_exception=False)

        if clustering_config:
            # 已接入过聚类的，不允许再创建
            raise ClusteringConfigHasExistException(
                ClusteringConfigHasExistException.MESSAGE.format(index_set_id=index_set_id)
            )

        collector_config_id = log_index_set.collector_config_id
        log_index_set_data, *_ = log_index_set.indexes

        clustering_fields = params.get("clustering_fields", DEFAULT_CLUSTERING_FIELDS)

        collector_config_name_en = ""

        # 非业务类型的项目空间业务 id 为负数，需要通过 Space 的关系拿到其关联的真正的业务ID。然后以这个关联业务ID在计算平台操作, 没有则不允许创建聚类
        related_space_pre_bk_biz_id = space_uid_to_bk_biz_id(log_index_set.space_uid)
        bk_biz_id = self.validate_bk_biz_id(related_space_pre_bk_biz_id)
        conf = get_online_clustering_config(bk_biz_id)
        default_conf = conf.get(CLUSTERING_CONFIG_DEFAULT) or {}
        storage_type = conf.get("storage_type", StorageTypeEnum.ELASTICSEARCH.value)
        doris_storage = conf.get("doris_storage", "") if storage_type == StorageTypeEnum.DORIS.value else ""
        es_storage = (
            (conf.get("predict_es_storage") or "") if storage_type == StorageTypeEnum.ELASTICSEARCH.value else ""
        )

        if collector_config_id:
            # 配置检查
            collector_config = CollectorConfig.objects.filter(collector_config_id=collector_config_id).first()
            collector_config_name_en = collector_config.collector_config_name_en

            collector_clustering_es_storage = conf.get("collector_clustering_es_storage", {})
            if not collector_clustering_es_storage:
                raise CollectorStorageNotExistException(
                    CollectorStorageNotExistException.MESSAGE.format(collector_config_id=collector_config_id)
                )
            es_storage = es_storage or collector_clustering_es_storage.get("es_storage", "")
            if not es_storage:
                raise CollectorEsStorageNotExistException(
                    CollectorEsStorageNotExistException.MESSAGE.format(collector_config_id=collector_config_id)
                )

            # 校验清洗配置合法性
            all_etl_config = collector_config.get_etl_config()
            self.pre_check_fields(
                fields=all_etl_config["fields"],
                etl_config=collector_config.etl_config,
                clustering_fields=clustering_fields,
            )

        if storage_type == StorageTypeEnum.DORIS.value and not doris_storage:
            raise DorisStorageNotExistException(DorisStorageNotExistException.MESSAGE.format(index_set_id=index_set_id))

        # 创建流程
        # 聚类配置优先级：参数传入 -> 数据库默认配置 -> 代码默认配置
        clustering_config, created = ClusteringConfig.objects.update_or_create(
            index_set_id=index_set_id,
            defaults=dict(
                model_id=conf.get("model_id", ""),  # 模型id 需要判断是否为预测 flow流程
                collector_config_id=collector_config_id,
                collector_config_name_en=collector_config_name_en,
                es_storage=es_storage,
                storage_type=storage_type,
                doris_storage=doris_storage,
                min_members=params.get(
                    "min_members", default_conf.get("min_members", OnlineTaskTrainingArgs.MIN_MEMBERS)
                ),
                max_dist_list=OnlineTaskTrainingArgs.MAX_DIST_LIST,
                predefined_varibles=default_conf.get("predefined_varibles", OnlineTaskTrainingArgs.PREDEFINED_VARIBLES),
                depth=OnlineTaskTrainingArgs.DEPTH,
                delimeter=params.get("delimeter", default_conf.get("delimeter", OnlineTaskTrainingArgs.DELIMETER)),
                max_log_length=params.get(
                    "max_log_length", default_conf.get("max_log_length", OnlineTaskTrainingArgs.MAX_LOG_LENGTH)
                ),
                is_case_sensitive=params.get(
                    "is_case_sensitive", default_conf.get("is_case_sensitive", OnlineTaskTrainingArgs.IS_CASE_SENSITIVE)
                ),
                clustering_fields=clustering_fields,
                bk_biz_id=bk_biz_id,
                filter_rules=params.get("filter_rules", default_conf.get("filter_rules", [])),
                signature_enable=True,
                source_rt_name=log_index_set_data["result_table_id"],
                category_id=log_index_set.category_id,
                related_space_pre_bk_biz_id=related_space_pre_bk_biz_id,  # 查询space关联的真实业务之前的业务id
                new_cls_strategy_enable=params["new_cls_strategy_enable"],
                normal_strategy_enable=params["normal_strategy_enable"],
                access_finished=False,
            ),
        )
        # 空间是否存在模板
        regex_template = RegexTemplateHandler().list_templates(space_uid=log_index_set.space_uid)[0]
        clustering_config.regex_template_id = regex_template["id"]
        clustering_config.predefined_varibles = regex_template["predefined_varibles"]
        clustering_config.regex_rule_type = RegexRuleTypeEnum.TEMPLATE.value
        clustering_config.save()

        access_clustering.delay(index_set_id=index_set_id)
        return model_to_dict(clustering_config, exclude=CLUSTERING_CONFIG_EXCLUDE)

    def update(self, params):
        """
        更新聚类接入
        """
        from apps.log_clustering.handlers.pipline_service.aiops_service_online import (
            UpdateOnlineService,
        )

        if LogClusteringRuntime.objects.filter(index_set_id=self.index_set_id).exists():
            log_index_set = LogIndexSet.objects.get(index_set_id=self.index_set_id)
            return QuixClusteringHandler(log_index_set).update(params)

        self._check_legacy_replacements(params)
        params = {
            "index_set_id": self.index_set_id,
            "params": params,
        }

        service = UpdateOnlineService()
        data = service.build_data_context(params)
        pipeline = service.build_pipeline(data, **params)

        if not pipeline:
            # 如果无需任何调整，则直接返回空
            return None

        service.start_pipeline(pipeline)

        now_time = arrow.now()
        self.data.task_records.append(
            {"operate": OperatorServiceEnum.UPDATE, "task_id": pipeline.id, "time": int(now_time.timestamp())}
        )
        self.data.save(update_fields=["task_records"])

        # 延迟10分钟重启flow
        from apps.log_clustering.tasks.flow import restart_flow

        index_set_id = self.data.index_set_id
        # 缓存15分钟
        cache.set(
            f"start_pipeline_time_{index_set_id}",
            now_time.shift(minutes=10).timestamp(),
            15 * TimeEnum.ONE_MINUTE_SECOND.value,
        )
        flow_ids = [self.data.predict_flow_id, self.data.pre_treat_flow_id, self.data.after_treat_flow_id]
        restart_flow.apply_async(
            args=[index_set_id, flow_ids],
            countdown=10 * TimeEnum.ONE_MINUTE_SECOND.value,
        )
        return pipeline.id

    def close(self) -> str:
        """关闭轻量化聚类，仅支持通过 BKBase LogClusteringSink 链路接入的索引集"""
        return self._get_quix_handler().disable()

    def close_preview(self) -> dict:
        return self._get_quix_handler().get_disable_preview()

    def retry(self, operation_id: str) -> str:
        return self._get_quix_handler().retry(operation_id)

    def reopen(self) -> str:
        """重开已关闭的轻量化聚类"""
        return self._get_quix_handler().reopen()

    def _get_quix_handler(self) -> QuixClusteringHandler:
        if not LogClusteringRuntime.objects.filter(index_set_id=self.index_set_id).exists():
            raise ClusteringAccessNotSupportedException()
        return QuixClusteringHandler(LogIndexSet.objects.get(index_set_id=self.index_set_id))

    @staticmethod
    def _check_legacy_replacements(params):
        if "log_replacements" in params:
            raise QuixClusteringParamsInvalidException(
                QuixClusteringParamsInvalidException.MESSAGE.format(detail=_("仅 V4 聚类支持配置日志替换规则"))
            )

    def synchronous_update(self, params):
        if "regex_rule_type" not in params and "log_replacements" in params:
            return [self.update(params)]
        regex_template_id = params["regex_template_id"]
        if params["regex_rule_type"] == RegexRuleTypeEnum.CUSTOMIZE.value:
            # 当 regex_rule_type 为 customize 时，regex_template_id 设为0，predefined_varibles 按前端的传的保存
            params["regex_template_id"] = 0
        else:
            # 模板必须属于目标索引集所在空间，避免只凭模板 ID 绑定并复制其他空间的规则
            instance = self._get_space_scoped_regex_template(regex_template_id)
            params["predefined_varibles"] = instance.predefined_varibles
        pipeline_id = self.update(params)
        return [pipeline_id]

    def _get_space_scoped_regex_template(self, regex_template_id):
        log_index_set = LogIndexSet.objects.get(index_set_id=self.index_set_id)
        instance = RegexTemplate.objects.filter(id=regex_template_id, space_uid=log_index_set.space_uid).first()
        if not instance:
            raise RegexTemplateNotExistException(
                RegexTemplateNotExistException.MESSAGE.format(regex_template_id=regex_template_id)
            )
        return instance

    @staticmethod
    def _get_access_check_time_range():
        now = arrow.now()
        return now.shift(minutes=-15).int_timestamp * 1000, now.int_timestamp * 1000

    def _get_access_total_count(self, clustering_config, addition=None):
        start_time, end_time = self._get_access_check_time_range()
        params = {
            "bk_biz_id": clustering_config.bk_biz_id,
            "index_set_ids": [clustering_config.index_set_id],
            "start_time": start_time,
            "end_time": end_time,
            "time_range": "customized",
        }
        if addition:
            params["addition"] = addition
        return UnifyQueryFieldHandler(params).get_total_count()

    def get_access_status(self, task_id=None, include_update=False):
        """
        接入状态检测
        """
        if LogClusteringRuntime.objects.filter(index_set_id=self.index_set_id).exists():
            log_index_set = LogIndexSet.objects.get(index_set_id=self.index_set_id)
            return QuixClusteringHandler(log_index_set).get_access_status()

        clustering_config = ClusteringConfig.get_by_index_set_id(index_set_id=self.index_set_id)

        result = {
            "access_finished": clustering_config.access_finished,
            "flow_create": {
                "status": self.AccessStatusCode.SUCCESS,
                "message": _("步骤完成"),
            },
            "flow_run": {
                "status": self.AccessStatusCode.SUCCESS,
                "message": _("步骤完成"),
            },
            "data_check": {
                "status": self.AccessStatusCode.SUCCESS,
                "message": _("步骤完成"),
            },
        }

        # 1. 先校验数据写入是否正常
        access_finished = False
        if clustering_config.clustered_rt:
            # 此处简化流程，只检查模型预测 flow 的输出
            try:
                origin_log_count = self._get_access_total_count(clustering_config)
                if origin_log_count > 0:
                    # 如果原始数据有上报，需要判定聚类数据有没有上报，有上报才算接入完成
                    clustering_log_count = self._get_access_total_count(
                        clustering_config,
                        addition=[{"field": "__dist_05", "operator": "exists"}],
                    )
                    if clustering_log_count > 0:
                        access_finished = True
                    else:
                        result["data_check"].update(status=self.AccessStatusCode.RUNNING, message=_("暂无数据"))
                else:
                    # 如果原始数据也没有上报，那么就直接判定为接入完成
                    access_finished = True
            except Exception as e:
                result["data_check"].update(
                    status=self.AccessStatusCode.PENDING, message=_("数据获取失败: {}").format(e)
                )
        else:
            result["data_check"].update(status=self.AccessStatusCode.PENDING, message=_("等待执行"))

        if access_finished:
            clustering_config.access_finished = True
            clustering_config.save(update_fields=["access_finished"])
            result["access_finished"] = True

            if not include_update and not task_id:
                return result

        # 2. 判断 flow 状态
        if clustering_config.predict_flow_id and clustering_config.log_count_aggregation_flow_id:
            # 此处简化流程，只检查模型预测 flow 的状态即可
            result["flow_run"].update(
                self.check_dataflow_status(clustering_config.predict_flow_id, bk_biz_id=clustering_config.bk_biz_id)
            )
        else:
            # 如果 flow 不存在，说明基本流程没走完
            result["flow_run"].update(status=self.AccessStatusCode.PENDING, message=_("等待执行"))

        # 3. 检查数据接入状态
        if not task_id:
            # 如果没有给出任务ID，默认用最新的任务ID
            for record in clustering_config.task_records[::-1]:
                if include_update or record["operate"] == OperatorServiceEnum.CREATE:
                    task_id = record["task_id"]
                    break

        # 如果找不到任务结果，说明任务尚未启动
        if not task_id or task_id not in clustering_config.task_details:
            result["flow_create"].update(status=self.AccessStatusCode.PENDING, message=_("等待执行"))
            return result

        # 更新接入任务状态
        result["flow_create"].update(
            task_id=task_id,
            task_detail=clustering_config.task_details[task_id],
            status=clustering_config.task_details[task_id][-1]["status"],
            message=clustering_config.task_details[task_id][-1]["message"],
        )

        return result

    def check_dataflow_status(self, flow_id, bk_biz_id):
        """
        检查 dataflow 状态
        """
        flow_status = ""
        try:
            flow = DataFlowHandler().get_dataflow_info(flow_id=flow_id, bk_biz_id=bk_biz_id)
            if flow:
                flow_status = flow["status"]
        except Exception as e:  # pylint:disable=broad-except
            return {"status": self.AccessStatusCode.FAILED, "message": _(f"dataflow({flow_id}) 获取信息失败: {e}")}

        flow_status_mapping = {
            "": {"status": self.AccessStatusCode.FAILED, "message": _("未创建")},
            "no-start": {"status": self.AccessStatusCode.RUNNING, "message": _("未启动")},
            "running": {"status": self.AccessStatusCode.SUCCESS, "message": _("状态正常")},
            "starting": {"status": self.AccessStatusCode.RUNNING, "message": _("启动中")},
            "failure": {"status": self.AccessStatusCode.FAILED, "message": _("状态异常")},
            "stopping": {"status": self.AccessStatusCode.RUNNING, "message": _("停止中")},
        }

        task_detail = {}
        if flow_status == "running":
            deploy_data = DataFlowHandler().get_latest_deploy_data(flow_id=flow_id, bk_biz_id=bk_biz_id)
            if deploy_data["status"] == "failure":
                flow_status = "failure"
            elif deploy_data["status"] == "success":
                flow_status = "running"
            else:
                flow_status = "starting"
            task_detail = deploy_data

        return {
            "status": flow_status_mapping[flow_status]["status"],
            "message": _("dataflow({}) {}".format(flow_id, flow_status_mapping[flow_status]["message"])),
            "task_detail": task_detail,
        }

    def sample_log(self):
        """按索引集抽样采集原始日志，供聚类调试填充日志源。

        采集项 ID 只从服务端聚类配置或索引集反查，不接受前端传入，避免越权抽样。
        """
        collector_config_id = getattr(self.data, "collector_config_id", None)
        if not collector_config_id and self.index_set_id:
            log_index_set = LogIndexSet.objects.filter(index_set_id=self.index_set_id).first()
            collector_config_id = getattr(log_index_set, "collector_config_id", None) if log_index_set else None
        if not collector_config_id:
            raise ClusteringAccessNotSupportedException()

        from apps.log_databus.handlers.collector import CollectorHandler

        return CollectorHandler.get_instance(collector_config_id).tail()

    def debug(self, input_data, predefined_varibles, delimeter, max_log_length):
        """
        正则调试
        """
        try:
            return pattern.debug(
                log=input_data,
                predefined_variables=predefined_varibles,
                delimeter=delimeter,
                max_log_length=max_log_length,
            )
        except Exception as e:
            raise ClusteringDebugException(ClusteringDebugException.MESSAGE.format(e=e))

    @classmethod
    def _deal_preview(cls, aiops_experiments_debug_result):
        result = []
        for predict_output_data in aiops_experiments_debug_result["predict_output_data"]:
            pattern = cls._deal_pattern(json.loads(predict_output_data["pattern"]))
            token_with_regex = cls._deal_token_with_regex(json.loads(predict_output_data["token_with_regex"]))
            result.append({"patterns": pattern, "token_with_regex": token_with_regex})
        return result

    @classmethod
    def _deal_pattern(cls, pattern_result: dict):
        result = []
        for sensitivity, pattern_result in pattern_result.items():
            sensitive_pattern_list = []
            for sensitive_pattern in pattern_result:
                if isinstance(sensitive_pattern, dict):
                    sensitive_pattern_list.append("#{}#".format(sensitive_pattern["name"]))
                    continue
                sensitive_pattern_list.append(sensitive_pattern)
            result.append({"sensitivity": sensitivity, "pattern": " ".join(sensitive_pattern_list)})
        return result

    @classmethod
    def _deal_token_with_regex(cls, token_with_regex_result: list):
        result = {}
        for token_with_regex in token_with_regex_result:
            if isinstance(token_with_regex, dict):
                result[token_with_regex["name"]] = token_with_regex["regex"]
        return result

    def collector_config_reset(self, clustering_config: ClusteringConfig):
        # todo need reset collector_config
        # collector_config = CollectorConfig.objects.get(collector_config_id=clustering_config.collector_config_id)
        pass

    @classmethod
    def pre_check_fields(cls, fields, etl_config, clustering_fields):
        """
        判断字段是否符合要求
        """
        for field in fields:
            alias_name = field.get("alias_name") or field.get("field_name")
            # 存在聚类字段则允许跳出循环
            if alias_name == clustering_fields:
                break
        else:
            if clustering_fields == DEFAULT_CLUSTERING_FIELDS:
                return True
            logger.error(_("不允许删除参与日志聚类字段: {}").format(clustering_fields))
            raise ValueError(BkdataFieldsException(BkdataFieldsException.MESSAGE.format(field=clustering_fields)))

        return True

    @staticmethod
    def validate_bk_biz_id(bk_biz_id: int) -> int:
        """
        注入业务id校验
        :return:
        """

        # 业务id为正数，表示空间类型是bkcc，可以调用cmdb相关接口
        bk_biz_id = int(bk_biz_id)
        if bk_biz_id > 0:
            return bk_biz_id
        # 业务id为负数，需要获取空间关联的真实业务id
        space_uid = bk_biz_id_to_space_uid(bk_biz_id)
        space = SpaceApi.get_related_space(space_uid, SpaceTypeEnum.BKCC.value)
        if space:
            return space.bk_biz_id
        # 无业务关联的空间，不允许创建日志聚类 当前抛出异常
        raise NoRelatedResourceError(
            _(f"当前业务:{bk_biz_id}通过Space关系查询不到关联的真实业务ID，不允许创建日志聚类").format(
                bk_biz_id=bk_biz_id
            )
        )
