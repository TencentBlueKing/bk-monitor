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

import copy
import hashlib
import json
import uuid
from typing import NamedTuple

import arrow
from django.conf import settings
from django.db import models, transaction
from django.db.models import Q
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from apps.log_clustering.constants import (
    ClusteringOperationStatusEnum,
    ClusteringOperationTypeEnum,
    ClusteringRuntimePhaseEnum,
    LogColShowTypeEnum,
    PatternEnum,
    RegexRuleTypeEnum,
    StorageTypeEnum,
    StrategiesType,
    SubscriptionTypeEnum,
    YearOnYearChangeEnum,
    YearOnYearEnum,
)
from apps.log_clustering.exceptions import (
    ClusteringConfigNotExistException,
    ClusteringOperationConflictException,
    QuixClusteringParamsInvalidException,
)
from apps.log_clustering.handlers.dataflow.constants import OnlineTaskTrainingArgs
from apps.models import OperateRecordModel, SoftDeleteModel
from apps.utils.local import get_external_app_code


class SampleSet(SoftDeleteModel):
    sample_set_id = models.IntegerField(_("样本集ID"), db_index=True)
    sample_set_name = models.CharField(_("样本集名称"), db_index=True, max_length=128)


class AiopsModel(SoftDeleteModel):
    model_id = models.CharField(_("模型ID"), db_index=True, max_length=128)
    model_name = models.CharField(_("模型名称"), db_index=True, max_length=128)


class AiopsModelExperiment(SoftDeleteModel):
    model_id = models.CharField(_("模型ID"), db_index=True, max_length=128)
    # experiment_id后续可能会变化，如需要进一步使用，需要手动维护
    experiment_id = models.IntegerField(_("实验id"), db_index=True)
    experiment_alias = models.CharField(_("实验名称"), db_index=True, max_length=128)
    status = models.CharField(_("实验状态"), null=True, blank=True, max_length=128)
    basic_model_id = models.CharField(_("最新模型实例id"), null=True, blank=True, max_length=128)
    node_id_list = models.JSONField(_("节点列表"), null=True, blank=True)


class AiopsSignatureAndPattern(SoftDeleteModel):
    model_id = models.CharField(_("模型ID"), max_length=128)
    signature = models.CharField(_("数据指纹"), max_length=256)
    pattern = models.TextField("pattern")
    origin_pattern = models.TextField(_("原始pattern"), default="")
    label = models.TextField(_("标签"), default="")
    remark = models.JSONField(_("备注信息"), default=list, null=True, blank=True)
    owners = models.JSONField(_("负责人"), default=list, null=True, blank=True)
    origin_log = models.TextField(_("原始日志"), default="")

    class Meta:
        index_together = ["model_id", "signature"]


class InheritedRemarkContent(NamedTuple):
    """当前分组组合解析出的备注来源，无精确记录时备注与负责人可能来自不同祖先。"""

    exact: object = None
    remark_source: object = None
    owner_source: object = None


class ClusteringRemark(SoftDeleteModel):
    bk_biz_id = models.IntegerField(_("业务id"))
    signature = models.CharField(_("数据指纹"), max_length=256)
    origin_pattern = models.TextField(_("原始pattern"), default="")
    groups = models.JSONField(_("分组信息 kv格式"), default=dict, null=True, blank=True)
    group_hash = models.CharField(_("分组hash"), max_length=256)
    remark = models.JSONField(_("备注信息"), default=list, null=True, blank=True)
    owners = models.JSONField(_("负责人"), default=list, null=True, blank=True)
    strategy_id = models.IntegerField(_("策略id"), default=0)
    strategy_enabled = models.BooleanField(_("策略是否启用"), default=False)
    source_app_code = models.CharField(
        verbose_name=_("来源系统"), default=get_external_app_code, max_length=32, blank=True
    )
    notice_group_id = models.IntegerField(_("告警组id"), default=0)

    class Meta:
        index_together = ["signature", "group_hash"]

    @classmethod
    def convert_groups_to_groups_hash(cls, groups: dict) -> str:
        """
        对 groups 字段进行 hash
        """
        sorted_groups = sorted(groups.items(), key=lambda x: x[0])
        return hashlib.md5(json.dumps(sorted_groups).encode("utf-8")).hexdigest()

    @staticmethod
    def _read_candidate_field(candidate, field):
        """候选备注在展示侧是 values() 出来的字典，在写入侧是模型实例。"""
        if isinstance(candidate, dict):
            return candidate.get(field)
        return getattr(candidate, field, None)

    @classmethod
    def is_groups_inheritable(cls, remark_groups: dict, group_dict: dict) -> bool:
        """
        备注分组键集合是当前分组组合的子集，且公共字段取值一致时，可被当前分组组合继承。

        取值按原值严格比较：键集合等长时该判定与 group_hash 相等完全等价，展示端与写入端定位到的记录才不会分裂。
        """
        if not isinstance(remark_groups, dict):
            return False
        return all(field in group_dict and value == group_dict[field] for field, value in remark_groups.items())

    @classmethod
    def is_groups_exact(cls, remark_groups: dict, group_dict: dict) -> bool:
        """备注分组与当前分组组合完全一致，等价于 group_hash 相等。"""
        return len(remark_groups or {}) == len(group_dict) and cls.is_groups_inheritable(remark_groups, group_dict)

    @classmethod
    def _inherit_rank(cls, candidate, remark_groups: dict, group_fields: list, matched_by_signature: bool) -> tuple:
        """继承候选排序键，越小越优先：命中维度多者优先，其次 signature 命中，同长度再按 group_fields 顺序。"""
        group_fields = group_fields or []
        matched_field_orders = sorted(
            group_fields.index(field) if field in group_fields else len(group_fields) for field in remark_groups
        )
        return (
            -len(remark_groups),
            0 if matched_by_signature else 1,
            matched_field_orders,
            cls._read_candidate_field(candidate, "id") or 0,
        )

    @classmethod
    def _matches_signature_or_pattern(cls, candidate, signature: str, origin_pattern: str) -> tuple:
        """返回候选是否归属当前 Pattern，以及是否由 signature 命中（用于继承排序）。"""
        matched_by_signature = cls._read_candidate_field(candidate, "signature") == signature
        matched_by_origin_pattern = bool(origin_pattern) and (
            cls._read_candidate_field(candidate, "origin_pattern") == origin_pattern
        )
        return matched_by_signature or matched_by_origin_pattern, matched_by_signature

    @classmethod
    def select_exact_remark(cls, candidates, signature: str, origin_pattern: str, group_dict: dict):
        """
        定位当前分组组合的精确候选，不要求其有内容。

        用户删光备注后精确记录会变成空记录，此时若不认它，展示端会重新继承祖先内容，删除等于白删。
        """
        selected = None
        for candidate in candidates:
            matched, __ = cls._matches_signature_or_pattern(candidate, signature, origin_pattern)
            if not matched:
                continue
            if not cls.is_groups_exact(cls._read_candidate_field(candidate, "groups") or {}, group_dict):
                continue
            # 并发下可能物化出重复记录，按 id 定序保证展示与写入落到同一条
            if selected is None or (cls._read_candidate_field(candidate, "id") or 0) < (
                cls._read_candidate_field(selected, "id") or 0
            ):
                selected = candidate
        return selected

    @classmethod
    def select_inherited_remark(
        cls,
        candidates,
        signature: str,
        origin_pattern: str,
        group_dict: dict,
        group_fields: list,
        required_field: str,
    ):
        """按子集维度继承规则，挑出 required_field 上有内容的最优祖先候选。"""
        selected = None
        selected_rank = None
        for candidate in candidates:
            if not cls._read_candidate_field(candidate, required_field):
                continue
            matched, matched_by_signature = cls._matches_signature_or_pattern(candidate, signature, origin_pattern)
            if not matched:
                continue
            remark_groups = cls._read_candidate_field(candidate, "groups") or {}
            if not cls.is_groups_inheritable(remark_groups, group_dict):
                continue
            rank = cls._inherit_rank(candidate, remark_groups, group_fields, matched_by_signature)
            if selected_rank is None or rank < selected_rank:
                selected, selected_rank = candidate, rank
        return selected

    @classmethod
    def resolve_inherited_content(
        cls,
        candidates,
        signature: str,
        origin_pattern: str,
        group_dict: dict,
        group_fields: list,
        allow_inherit: bool = True,
    ) -> "InheritedRemarkContent":
        """
        解析当前分组组合应使用的备注与负责人来源，展示与写入物化共用该解析器。

        精确记录整条胜出且不要求有内容：否则用户删光备注后祖先内容会重新展示出来，删除等于白删。
        没有精确记录时备注与负责人各自向上挑最优候选，业务常把默认负责人挂在空维记录、把备注写在中间层，
        绑定成同一条会丢掉其中一半，而负责人为空会直接挡住该行启用告警。
        """
        candidates = list(candidates)

        exact = cls.select_exact_remark(candidates, signature, origin_pattern, group_dict)
        if exact or not allow_inherit:
            return InheritedRemarkContent(exact=exact, remark_source=exact, owner_source=exact)

        select_kwargs = {
            "signature": signature,
            "origin_pattern": origin_pattern,
            "group_dict": group_dict,
            "group_fields": group_fields,
        }
        return InheritedRemarkContent(
            remark_source=cls.select_inherited_remark(candidates, required_field="remark", **select_kwargs),
            owner_source=cls.select_inherited_remark(candidates, required_field="owners", **select_kwargs),
        )

    @classmethod
    def filter_matched_remarks(cls, bk_biz_id: int, signature: str, origin_pattern: str = ""):
        """同一业务下 signature 或 origin_pattern 命中的全部备注。"""
        condition = Q(signature=signature)
        if origin_pattern:
            condition |= Q(origin_pattern=origin_pattern)
        return cls.objects.filter(condition).filter(bk_biz_id=bk_biz_id, source_app_code=get_external_app_code())

    @classmethod
    def get_exact_remark(cls, bk_biz_id: int, signature: str, origin_pattern: str, groups: dict):
        """定位当前分组组合的精确备注记录。"""
        # 并发下可能物化出重复记录，按 id 定序保证后续写入始终落到同一条
        return (
            cls.filter_matched_remarks(bk_biz_id, signature, origin_pattern)
            .filter(group_hash=cls.convert_groups_to_groups_hash(groups))
            .order_by("id")
            .first()
        )

    @classmethod
    def materialize_inherited_remark(
        cls,
        bk_biz_id: int,
        signature: str,
        origin_pattern: str,
        groups: dict,
        group_fields: list,
        allow_inherit: bool = True,
    ):
        """
        写入前把继承来的内容复制成当前分组组合的独立记录。

        写入一旦建出精确记录，展示端就会优先命中它，继承内容会从该行消失，因此写入前先物化。
        strategy_id、strategy_enabled、notice_group_id 绑定具体分组组合的策略与告警组，复制后两条记录会指向
        同一策略互相干扰，因此不参与复制。
        """
        exact_remark = cls.get_exact_remark(bk_biz_id, signature, origin_pattern, groups)
        if exact_remark or not allow_inherit:
            return exact_remark

        content = cls.resolve_inherited_content(
            cls.filter_matched_remarks(bk_biz_id, signature, origin_pattern),
            signature=signature,
            origin_pattern=origin_pattern,
            group_dict=groups,
            group_fields=group_fields,
        )
        remark_source, owner_source = content.remark_source, content.owner_source
        if not remark_source and not owner_source:
            return None

        remark_obj, __ = cls.objects.get_or_create(
            bk_biz_id=bk_biz_id,
            signature=signature,
            group_hash=cls.convert_groups_to_groups_hash(groups),
            source_app_code=get_external_app_code(),
            is_deleted=False,
            defaults={
                "origin_pattern": origin_pattern or (remark_source or owner_source).origin_pattern,
                "groups": groups,
                # 编辑与删除按 create_time + username + 原文匹配，复制时必须原样保留这些字段
                "remark": copy.deepcopy(remark_source.remark) if remark_source else [],
                "owners": list(owner_source.owners or []) if owner_source else [],
            },
        )
        return remark_obj


class ClusteringConfig(SoftDeleteModel):
    group_fields = models.JSONField(_("分组字段"), default=list, null=True, blank=True)
    collector_config_id = models.IntegerField(_("采集项id"), null=True, blank=True)
    collector_config_name_en = models.CharField(_("采集项英文名"), max_length=255, null=True, blank=True)
    index_set_id = models.IntegerField(_("索引集id"), db_index=True)
    sample_set_id = models.IntegerField(_("样本集id"), null=True, blank=True)
    model_id = models.CharField(_("模型id"), max_length=128, null=True, blank=True)
    min_members = models.IntegerField(_("最小日志数量"))
    max_dist_list = models.CharField(_("敏感度"), max_length=128)
    st_list = models.CharField(_("相似度阈值"), max_length=128, default=OnlineTaskTrainingArgs.ST_LIST)
    predefined_varibles = models.TextField(_("预先定义的正则表达式"))
    delimeter = models.TextField(_("分词符"))
    max_log_length = models.IntegerField(_("最大日志长度"))
    is_case_sensitive = models.IntegerField(_("是否大小写忽略"), default=0)
    depth = models.IntegerField(_("搜索树深度"), default=5)
    max_child = models.IntegerField(_("搜索树最大子节点数"), default=100)
    clustering_fields = models.CharField(_("聚合字段"), max_length=128)
    filter_rules = models.JSONField(_("过滤规则"), null=True, blank=True)
    bk_biz_id = models.IntegerField(_("业务id"))
    related_space_pre_bk_biz_id = models.IntegerField(_("关联空间业务id之前的业务id"), null=True, blank=True)
    pre_treat_flow = models.JSONField(_("预处理flow配置"), null=True, blank=True)
    new_cls_pattern_rt = models.CharField(_("新类结果表id"), max_length=255, default="", null=True, blank=True)
    new_cls_index_set_id = models.IntegerField(_("新聚类类索引集id"), null=True, blank=True)
    bkdata_data_id = models.IntegerField(_("计算平台接入dataid"), null=True, blank=True)
    bkdata_etl_result_table_id = models.CharField(_("计算平台清洗结果表"), max_length=255, null=True, blank=True)
    bkdata_etl_processing_id = models.CharField(_("计算平台清洗id"), max_length=255, null=True, blank=True)
    log_bk_data_id = models.IntegerField(_("入库数据源"), null=True, blank=True)
    signature_enable = models.BooleanField(_("数据指纹开关"), default=False)
    pre_treat_flow_id = models.IntegerField(_("预处理flowid"), null=True, blank=True)
    after_treat_flow = models.JSONField(_("after_treat_flow配置"), null=True, blank=True)
    after_treat_flow_id = models.IntegerField(_("模型应用flowid"), null=True, blank=True)
    source_rt_name = models.CharField(_("源rt名"), max_length=255, null=True, blank=True)
    category_id = models.CharField(_("数据分类"), max_length=64, null=True, blank=True, default=None)
    python_backend = models.JSONField(_("模型训练配置"), null=True, blank=True)
    es_storage = models.CharField(_("es 集群"), max_length=64, null=True, blank=True, default=None)
    modify_flow = models.JSONField(_("修改after_treat_flow调用的配置"), null=True, blank=True)
    options = models.JSONField(_("额外配置"), null=True, blank=True)
    task_records = models.JSONField(_("任务记录"), default=list)
    # task_details 任务详情格式 list of dict as below
    # {
    #     "node_id": node_id,  # 节点id
    #     "node_name": node_name,  # 节点名称
    #     "status": status,  # 状态
    #     "message": message,  # 任务信息
    #     "exc_info": exc_info,  # 异常信息
    #     "create_at": now,  # 创建时间
    #     "update_at": now,  # 更新时间
    # }
    task_details = models.JSONField(_("任务详情"), default=dict)
    model_output_rt = models.CharField(_("模型输出结果表"), max_length=255, default="", null=True, blank=True)
    clustered_rt = models.CharField(_("聚类结果表"), max_length=255, default="", null=True, blank=True)
    signature_pattern_rt = models.CharField(_("Pattern 结果表"), max_length=255, default="", null=True, blank=True)
    predict_flow = models.JSONField(_("predict_flow配置"), null=True, blank=True)
    predict_flow_id = models.IntegerField(_("预测flow_id"), null=True, blank=True)
    online_task_id = models.IntegerField(_("在线任务id"), null=True, blank=True)
    log_count_aggregation_flow = models.JSONField(_("日志数量聚合flow配置"), null=True, blank=True)
    log_count_aggregation_flow_id = models.IntegerField(_("日志数量聚合flow_id"), null=True, blank=True)
    new_cls_strategy_enable = models.BooleanField(_("是否开启新类告警"), default=False)
    new_cls_strategy_output = models.CharField(
        _("日志新类告警输出结果表"), max_length=255, default="", null=True, blank=True
    )
    normal_strategy_enable = models.BooleanField(_("是否开启数量突增告警"), default=False)
    normal_strategy_output = models.CharField(
        _("日志数量告警输出结果表"), max_length=255, default="", null=True, blank=True
    )
    access_finished = models.BooleanField(_("是否接入完成"), default=True)

    regex_rule_type = models.CharField(
        _("规则类型"),
        max_length=64,
        choices=RegexRuleTypeEnum.get_choices(),
        default=RegexRuleTypeEnum.CUSTOMIZE.value,
    )
    regex_template_id = models.IntegerField(_("模板ID"), default=0)

    # 小型化链路
    use_mini_link = models.BooleanField(_("是否启用小型化链路"), default=False)
    predict_cluster = models.CharField(_("预测集群名称"), max_length=64, default="", null=True, blank=True)
    storage_type = models.CharField(
        _("聚类结果存储类型"),
        max_length=32,
        default=StorageTypeEnum.ELASTICSEARCH.value,
    )
    doris_storage = models.CharField(_("doris 存储集群"), max_length=64, null=True, blank=True, default=None)

    @property
    def placeholder_analysis_supported(self) -> bool:
        return self.storage_type == StorageTypeEnum.DORIS.value and bool(self.clustered_rt)

    @classmethod
    def get_by_index_set_id(cls, index_set_id: int, raise_exception: bool = True) -> "ClusteringConfig":
        obj = ClusteringConfig.objects.filter(
            Q(index_set_id=index_set_id) | Q(new_cls_index_set_id=index_set_id)
        ).first()
        if obj:
            return obj
        if raise_exception:
            raise ClusteringConfigNotExistException()

    @classmethod
    def get_by_flow_id(cls, flow_id: int, raise_exception: bool = True):
        try:
            return ClusteringConfig.objects.get(
                Q(pre_treat_flow_id=flow_id) | Q(after_treat_flow_id=flow_id) | Q(predict_flow_id=flow_id)
            )
        except ClusteringConfig.DoesNotExist:
            if raise_exception:
                raise ClusteringConfigNotExistException()

    @classmethod
    def update_task_details(cls, index_set_id, pipline_id, node_id, node_name, status, message="", exc_info=""):
        """
        更新任务详情
        """
        conf = cls.get_by_index_set_id(index_set_id, raise_exception=False)
        if not conf:
            return

        conf.task_details = conf.task_details or {}
        conf.task_details.setdefault(pipline_id, [])

        now = arrow.now().format("YYYY-MM-DD HH:mm:ss")

        # 查找当前节点，如果已经存在则更新，
        for step in conf.task_details[pipline_id]:
            if step["node_id"] == node_id:
                step.update(status=status, message=message, exc_info=exc_info, update_at=now)
                break
        else:
            conf.task_details[pipline_id].append(
                {
                    "node_id": node_id,
                    "node_name": node_name,
                    "status": status,
                    "message": message,
                    "exc_info": exc_info,
                    "create_at": now,
                    "update_at": now,
                }
            )

        conf.save(update_fields=["task_details"])


class SignatureStrategySettings(SoftDeleteModel):
    signature = models.CharField(_("数据指纹"), max_length=256, db_index=True, blank=True)
    index_set_id = models.IntegerField(_("索引集id"), db_index=True)
    strategy_id = models.IntegerField(_("监控策略id"), null=True, blank=True)
    enabled = models.BooleanField(_("是否启用"), default=True)
    bk_biz_id = models.IntegerField(_("业务id"))
    pattern_level = models.CharField(_("聚类级别"), max_length=64, null=True, blank=True)
    strategy_type = models.CharField(
        _("策略类型"), max_length=64, null=True, blank=True, default=StrategiesType.NORMAL_STRATEGY
    )

    @classmethod
    def get_monitor_config(cls, signature, index_set_id, pattern_level):
        signature_strategy_settings = SignatureStrategySettings.objects.filter(
            signature=signature, index_set_id=index_set_id, pattern_level=pattern_level
        ).first()
        if not signature_strategy_settings:
            return {
                "is_active": False,
                "strategy_id": None,
            }
        return {"is_active": True, "strategy_id": signature_strategy_settings.strategy_id}


class NoticeGroup(SoftDeleteModel):
    index_set_id = models.IntegerField(_("索引集id"), db_index=True)
    notice_group_id = models.IntegerField(_("通知人组id"))
    bk_biz_id = models.IntegerField(_("业务id"), null=True, blank=True)


class ClusteringSubscription(SoftDeleteModel):
    """
    # frequency 频率&发送范围存储格式示例
    {
        "type": 1,
        "day_list": [],
        "run_time": "10",
        "week_list": [1, 2, 3, 4, 5, 6, 7],
        "data_range": {
            "number": 30,
            "time_level": "minutes"
        }
    }
    """

    subscription_type = models.CharField(
        _("订阅类型"),
        max_length=64,
        choices=SubscriptionTypeEnum.get_choices(),
        default=SubscriptionTypeEnum.WECHAT.value,
    )
    space_uid = models.CharField(_("空间ID"), db_index=True, max_length=256)
    index_set_id = models.IntegerField(_("索引集id"), db_index=True)
    title = models.TextField(_("标题"))
    receivers = models.JSONField(_("接收人"))
    managers = models.JSONField(_("管理员"))
    frequency = models.JSONField(_("发送频率"))
    pattern_level = models.CharField(
        _("敏感度"), choices=PatternEnum.get_choices(), max_length=64, default=PatternEnum.LEVEL_05.value
    )
    log_display_count = models.IntegerField(_("日志条数"), default=5)
    log_col_show_type = models.CharField(
        _("日志列显示"),
        choices=LogColShowTypeEnum.get_choices(),
        max_length=64,
        default=LogColShowTypeEnum.PATTERN.value,
    )
    group_by = models.JSONField(_("统计维度"), default=[], null=True, blank=True)
    year_on_year_hour = models.IntegerField(
        _("同比"), choices=YearOnYearEnum.get_choices(), default=YearOnYearEnum.NOT.value
    )
    year_on_year_change = models.CharField(
        _("同比变化"), choices=YearOnYearChangeEnum.get_choices(), default=YearOnYearChangeEnum.ALL.value, max_length=64
    )
    query_string = models.TextField(_("查询语句"), default="*", null=True, blank=True)
    addition = models.JSONField(_("查询条件"), default=[], null=True, blank=True)
    host_scopes = models.JSONField(_("主机范围"), default={}, null=True, blank=True)
    is_show_new_pattern = models.BooleanField(_("是否只要新类"), default=True)
    is_enabled = models.BooleanField(_("是否启用"), default=True)
    last_run_at = models.DateTimeField(_("最后运行时间"), blank=True, null=True)

    created_at = models.DateTimeField(_("创建时间"), auto_now_add=True)
    updated_at = models.DateTimeField(_("更新时间"), auto_now=True)

    class Meta:
        verbose_name = _("日志聚类订阅")
        verbose_name_plural = _("日志聚类订阅")


class RegexTemplate(models.Model):
    space_uid = models.CharField(_("空间唯一标识"), db_index=True, max_length=256)
    template_name = models.CharField(_("模板名称"), db_index=True, max_length=256)
    predefined_varibles = models.TextField(_("模板的正则表达式"))

    class Meta:
        verbose_name = _("聚类正则模板")
        verbose_name_plural = _("聚类正则模板")


class LogClusteringRuntime(OperateRecordModel):
    """
    轻量化聚类（BKBase LogClusteringSink + BKFara Quix）的运行绑定，每个索引集一条
    业务配置仍由 ClusteringConfig 维护；这里只保存跨系统身份、版本和业务收尾所需的事实。
    Worker 消费恢复、原日志投递边界与覆盖进度由 BKFara/BKBase 管理，不在日志平台另存一份。
    """

    index_set_id = models.IntegerField(_("索引集id"), unique=True)
    bk_biz_id = models.IntegerField(_("业务id"))
    bk_tenant_id = models.CharField(_("租户ID"), max_length=64, default=settings.BK_APP_TENANT_ID)
    collector_config_id = models.IntegerField(_("采集项id"))
    table_id = models.CharField(_("监控结果表ID"), max_length=255)
    bk_data_id = models.IntegerField(_("数据源ID"))
    phase = models.CharField(_("运行阶段"), max_length=32, choices=ClusteringRuntimePhaseEnum.get_choices())

    bkfara_task_id = models.CharField(_("BKFara 任务ID"), max_length=64, default="", blank=True)
    generation = models.IntegerField(_("BKFara 任务代际"), null=True, blank=True)
    input_revision = models.IntegerField(_("BKFara 输入配置修订"), null=True, blank=True)
    control_version = models.IntegerField(_("BKFara 控制版本"), null=True, blank=True)
    kafka_binding = models.JSONField(_("Kafka 绑定"), default=dict, blank=True)

    active_config = models.JSONField(_("生效的聚类配置"), default=dict, blank=True)
    pending_config = models.JSONField(_("待生效的聚类配置"), null=True, blank=True)

    sink = models.JSONField(_("LogClusteringSink 资源身份"), default=dict, blank=True)
    state_index = models.CharField(_("结果关联上下文索引"), max_length=255, default="", blank=True)

    # 仅用于业务关闭时向 BKFara 交接，由 BKBase 回执提供；不用于模型更新或 Worker 维护重启。
    candidate_boundary = models.JSONField(_("候选 Topic 停止边界"), null=True, blank=True)

    class Meta:
        verbose_name = _("日志聚类轻量化运行绑定")
        verbose_name_plural = _("日志聚类轻量化运行绑定")

    @classmethod
    @transaction.atomic
    def start_operation(
        cls,
        index_set_id: int,
        operation_type: str,
        request_snapshot: dict,
        defaults: dict | None = None,
        allowed_phases: tuple | None = None,
        updates: dict | None = None,
    ) -> tuple["LogClusteringRuntime", "LogClusteringOperation"]:
        """
        在运行绑定的行锁内创建控制操作，同一索引集同时只允许一个未结束的操作
        :param defaults: 首次开启时创建运行绑定所需的字段
        :param allowed_phases: 允许发起该操作的运行阶段
        :param updates: 校验通过后与操作同时写入运行绑定的字段
        """
        runtime, _created = cls.objects.select_for_update().get_or_create(
            index_set_id=index_set_id, defaults=defaults or {}
        )
        if allowed_phases and runtime.phase not in allowed_phases:
            raise QuixClusteringParamsInvalidException(
                QuixClusteringParamsInvalidException.MESSAGE.format(
                    detail=f"phase({runtime.phase}) does not allow {operation_type}"
                )
            )
        unfinished = LogClusteringOperation.objects.filter(
            index_set_id=index_set_id, status__in=ClusteringOperationStatusEnum.unfinished_statuses()
        ).first()
        if unfinished:
            raise ClusteringOperationConflictException(
                ClusteringOperationConflictException.MESSAGE.format(
                    index_set_id=index_set_id, operation_id=unfinished.operation_id
                )
            )
        if updates:
            for field, value in updates.items():
                setattr(runtime, field, value)
            runtime.save(update_fields=[*updates, "updated_at", "updated_by"])
        operation = LogClusteringOperation.objects.create(
            operation_id=uuid.uuid4().hex,
            index_set_id=index_set_id,
            operation_type=operation_type,
            request_snapshot=request_snapshot,
        )
        return runtime, operation


class LogClusteringOperation(OperateRecordModel):
    """
    轻量化聚类的控制操作记录，每一步完成后落库，供异步任务续跑和状态展示
    """

    operation_id = models.CharField(_("操作ID"), max_length=64, unique=True)
    index_set_id = models.IntegerField(_("索引集id"), db_index=True)
    operation_type = models.CharField(_("操作类型"), max_length=32, choices=ClusteringOperationTypeEnum.get_choices())
    status = models.CharField(
        _("操作状态"),
        max_length=32,
        choices=ClusteringOperationStatusEnum.get_choices(),
        default=ClusteringOperationStatusEnum.PENDING.value,
    )
    step = models.CharField(_("当前步骤"), max_length=64, default="", blank=True)
    steps = models.JSONField(_("步骤记录"), default=list, blank=True)
    # 模型参数更新复用请求快照承载逐索引参数，调用协议由 BKFara 适配层映射。
    request_snapshot = models.JSONField(_("请求快照"), default=dict, blank=True)
    request_payloads = models.JSONField(_("外部写调用请求体"), default=dict, blank=True)
    retry_count = models.IntegerField(_("重试次数"), default=0)
    next_retry_at = models.DateTimeField(_("下次重试时间"), null=True, blank=True)
    last_error = models.TextField(_("最近错误"), default="", blank=True)
    finished_at = models.DateTimeField(_("结束时间"), null=True, blank=True)

    class Meta:
        verbose_name = _("日志聚类轻量化操作记录")
        verbose_name_plural = _("日志聚类轻量化操作记录")

    def get_idempotency_key(self, action: str) -> str:
        """由已持久化的操作 ID 和动作确定，重试保持一致，无需额外存储或写库。"""
        return f"{self.operation_id}-{action}"

    def get_request_payload(self, action: str, build_payload) -> dict:
        """同一幂等键必须对应同一请求体：首次发送前落库，重试时原样重放，不随环境配置变化重新组装"""
        if action not in self.request_payloads:
            self.request_payloads[action] = build_payload()
            self.save(update_fields=["request_payloads", "updated_at", "updated_by"])
        return self.request_payloads[action]

    def record_step(self, step: str, status: str, message: str = ""):
        self.step = step
        self.steps.append(
            {"step": step, "status": status, "message": message, "time": timezone.now().strftime("%Y-%m-%d %H:%M:%S")}
        )
        self.save(update_fields=["step", "steps", "updated_at", "updated_by"])


class ClusteringGroupConfig(SoftDeleteModel):
    index_set_id = models.IntegerField(_("索引组ID"), unique=True, db_index=True)
    bk_biz_id = models.IntegerField(_("业务ID"), db_index=True)
    related_space_pre_bk_biz_id = models.IntegerField(_("关联空间业务ID"), null=True, blank=True)
    group_fields = models.JSONField(_("分组字段"), default=list)
    new_cls_strategy_enable = models.BooleanField(_("是否开启新类告警"), default=False)
    normal_strategy_enable = models.BooleanField(_("是否开启数量突增告警"), default=False)

    class Meta:
        verbose_name = _("日志聚类索引组配置")
        verbose_name_plural = _("日志聚类索引组配置")


class ClusteringGroupPatternStrategy(SoftDeleteModel):
    index_set_id = models.IntegerField(_("索引组ID"), db_index=True)
    remark_id = models.IntegerField(_("聚类备注ID"), db_index=True)
    strategy_id = models.IntegerField(_("监控策略ID"), default=0)
    strategy_enabled = models.BooleanField(_("是否启用策略"), default=False)
    notice_group_id = models.IntegerField(_("通知组ID"), default=0)

    class Meta:
        verbose_name = _("日志聚类组级单Pattern策略")
        verbose_name_plural = _("日志聚类组级单Pattern策略")
        unique_together = (("index_set_id", "remark_id"),)


class ClusteringGroupRouteState(OperateRecordModel):
    bk_tenant_id = models.CharField(_("租户ID"), max_length=64, default=settings.BK_APP_TENANT_ID, db_index=True)
    index_set_id = models.IntegerField(_("索引组ID"), db_index=True)
    pending_version = models.BigIntegerField(_("待同步版本"), default=0)
    published_version = models.BigIntegerField(_("已发布版本"), default=0)
    pending_sync = models.BooleanField(_("是否待同步"), default=False)
    first_ready_at = models.DateTimeField(_("首次路由就绪时间"), null=True, blank=True)
    last_error = models.TextField(_("最近错误"), default="", blank=True)

    class Meta:
        verbose_name = _("日志聚类组路由同步状态")
        verbose_name_plural = _("日志聚类组路由同步状态")
        unique_together = (("bk_tenant_id", "index_set_id"),)


class ClusteringGroupDeleteTask(OperateRecordModel):
    class Stage:
        CLEAN_STRATEGIES = "CLEAN_STRATEGIES"
        CLEAN_ROUTES = "CLEAN_ROUTES"
        DONE = "DONE"

        CHOICES = (
            (CLEAN_STRATEGIES, _("清理策略")),
            (CLEAN_ROUTES, _("清理路由")),
            (DONE, _("已完成")),
        )

    bk_tenant_id = models.CharField(_("租户ID"), max_length=64, default=settings.BK_APP_TENANT_ID, db_index=True)
    index_set_id = models.IntegerField(_("索引组ID"), db_index=True)
    space_type = models.CharField(_("空间类型"), max_length=32, default="", blank=True)
    space_id = models.CharField(_("空间ID"), max_length=64, default="", blank=True)
    bk_biz_id = models.IntegerField(_("业务ID"), default=0)
    monitor_bk_biz_id = models.IntegerField(_("监控业务ID"), default=0)
    strategy_snapshot = models.JSONField(_("策略归属快照"), default=dict)
    data_labels = models.JSONField(_("待清理路由标签"), default=list)
    completed_data_labels = models.JSONField(_("已完成路由标签"), default=list)
    stage = models.CharField(_("当前阶段"), max_length=32, choices=Stage.CHOICES, default=Stage.CLEAN_STRATEGIES)
    last_error = models.TextField(_("最近错误"), default="", blank=True)
    finished_at = models.DateTimeField(_("结束时间"), null=True, blank=True)

    class Meta:
        verbose_name = _("日志聚类索引组删除任务")
        verbose_name_plural = _("日志聚类索引组删除任务")
        unique_together = (("bk_tenant_id", "index_set_id"),)


class ClusteringGroupStrategyOperation(OperateRecordModel):
    class Status:
        PENDING = "pending"
        REMOTE_APPLIED = "remote_applied"
        CONFIRMED = "confirmed"
        FAILED = "failed"

    bk_tenant_id = models.CharField(_("租户ID"), max_length=64, default=settings.BK_APP_TENANT_ID, db_index=True)
    index_set_id = models.IntegerField(_("索引组ID"), db_index=True)
    bk_biz_id = models.IntegerField(_("监控业务ID"), default=0)
    strategy_type = models.CharField(_("策略类型"), max_length=32)
    remark_id = models.IntegerField(_("聚类备注ID"), default=0)
    operation = models.CharField(_("操作意图"), max_length=32)
    status = models.CharField(_("进度状态"), max_length=32, default=Status.PENDING)
    ownership_key = models.CharField(_("归属键"), max_length=255, default="", blank=True)
    remote_strategy_id = models.IntegerField(_("远端策略ID"), default=0)
    progress = models.JSONField(_("操作进度"), default=dict)
    last_error = models.TextField(_("最近错误"), default="", blank=True)
    finished_at = models.DateTimeField(_("结束时间"), null=True, blank=True)

    class Meta:
        verbose_name = _("日志聚类组策略待处理操作")
        verbose_name_plural = _("日志聚类组策略待处理操作")
        indexes = [models.Index(fields=["bk_tenant_id", "index_set_id", "status"], name="group_strategy_op_status_idx")]
