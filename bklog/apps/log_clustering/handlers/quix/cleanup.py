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

from django.db import transaction
from django.utils.translation import gettext as _

from apps.api import MonitorApi
from apps.log_clustering.constants import StrategiesType
from apps.log_clustering.models import (
    ClusteringConfig,
    ClusteringRemark,
    ClusteringSubscription,
    SignatureStrategySettings,
)

STRATEGY_SEARCH_BATCH_SIZE = 100

# 删除策略后需要同步关闭的聚类配置开关
SIGNATURE_STRATEGY_CONFIG_FIELDS = {
    StrategiesType.NEW_CLS_strategy: {"new_cls_strategy_output": "", "new_cls_strategy_enable": False},
    StrategiesType.NORMAL_STRATEGY: {"normal_strategy_output": "", "normal_strategy_enable": False},
}


class ClusteringAlertCleaner:
    """
    停用聚类时清理索引集的聚类告警策略和邮件订阅，默认告警组保留
    每次执行按当前存量收集，已删除的不再处理，失败后续跑只处理剩余项
    """

    def __init__(self, index_set_id: int, is_group=False):
        self.is_group = is_group
        self.index_set_id = index_set_id
        self.clustering_config = ClusteringConfig.get_by_index_set_id(index_set_id=index_set_id, raise_exception=False)

    @property
    def bk_biz_id(self) -> int | None:
        # 与 ClusteringMonitorHandler 创建策略时使用的业务一致
        if not self.clustering_config:
            return None
        return self.clustering_config.related_space_pre_bk_biz_id or self.clustering_config.bk_biz_id

    def preview(self) -> dict:
        return {
            "new_cls_strategy_count": self._signature_strategies(StrategiesType.NEW_CLS_strategy).count(),
            "normal_strategy_count": self._signature_strategies(StrategiesType.NORMAL_STRATEGY).count(),
            "pattern_strategy_count": len(self._pattern_remarks()),
            "subscription_count": self._subscriptions().count(),
        }

    def run(self):
        self._subscriptions().delete()
        for strategy_type, config_fields in SIGNATURE_STRATEGY_CONFIG_FIELDS.items():
            for setting in self._signature_strategies(strategy_type):
                self._delete_strategy(
                    setting.strategy_id,
                    self.bk_biz_id or setting.bk_biz_id,
                    lambda setting=setting, config_fields=config_fields: self._clear_signature_strategy(
                        setting, config_fields
                    ),
                )
        if self.is_group:
            for binding in SignatureStrategySettings.objects.filter(
                index_set_id=self.index_set_id, strategy_type=StrategiesType.PATTERN_STRATEGY
            ):
                if binding.strategy_id:
                    self._delete_strategy(binding.strategy_id, binding.bk_biz_id, binding.delete)
                else:
                    binding.delete()
            return
        for remark in self._pattern_remarks():
            self._delete_strategy(
                remark.strategy_id,
                self.bk_biz_id,
                lambda remark=remark: ClusteringRemark.objects.filter(pk=remark.pk).update(
                    strategy_id=0, strategy_enabled=False
                ),
            )

    def _signature_strategies(self, strategy_type: str):
        return SignatureStrategySettings.objects.filter(
            index_set_id=self.index_set_id, strategy_type=strategy_type, signature="", strategy_id__gt=0
        )

    def _subscriptions(self):
        return ClusteringSubscription.objects.filter(index_set_id=self.index_set_id)

    def _pattern_remarks(self) -> list[ClusteringRemark]:
        """备注按业务存储，同一业务的多个索引集共用；按监控策略查询的索引集确定归属"""
        if not self.clustering_config:
            return []
        remarks = list(ClusteringRemark.objects.filter(bk_biz_id=self.clustering_config.bk_biz_id, strategy_id__gt=0))
        if not remarks:
            return []
        owned = self._owned_strategy_ids(sorted({remark.strategy_id for remark in remarks}))
        return [remark for remark in remarks if remark.strategy_id in owned]

    def _owned_strategy_ids(self, strategy_ids: list[int]) -> set[int]:
        label_index_set_id = str(self.clustering_config.new_cls_index_set_id or self.index_set_id)
        owned = set()
        for start in range(0, len(strategy_ids), STRATEGY_SEARCH_BATCH_SIZE):
            batch = strategy_ids[start : start + STRATEGY_SEARCH_BATCH_SIZE]
            result = MonitorApi.search_alarm_strategy_v3(
                {
                    "bk_biz_id": self.bk_biz_id,
                    "conditions": [{"key": "strategy_id", "value": batch}],
                    "page": 1,
                    "page_size": len(batch),
                    "with_notice_group": False,
                }
            )
            for strategy in result["strategy_config_list"]:
                if any(
                    str(query_config.get("index_set_id")) == label_index_set_id
                    for item in strategy.get("items") or []
                    for query_config in item.get("query_configs") or []
                ):
                    owned.add(strategy["id"])
        return owned

    def _clear_signature_strategy(self, setting: SignatureStrategySettings, config_fields: dict):
        setting.delete()
        ClusteringConfig.objects.filter(index_set_id=self.index_set_id).update(**config_fields)

    @staticmethod
    def _delete_strategy(strategy_id: int, bk_biz_id: int, clear_local):
        # 本地记录与监控策略一起删除，监控删除失败时本地回滚，重试时仍能找到该策略
        with transaction.atomic():
            clear_local()
            try:
                MonitorApi.delete_alarm_strategy_v3(params={"bk_biz_id": bk_biz_id, "ids": [strategy_id]})
            except Exception as error:  # pylint: disable=broad-except
                raise RuntimeError(
                    _("删除告警策略失败：{error}（strategy_id={strategy_id}），请重试").format(
                        error=error, strategy_id=strategy_id
                    )
                ) from error
