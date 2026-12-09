# -*- coding: utf-8 -*-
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

import arrow
from django.conf import settings
from django.db.models import Count
from django.utils.translation import gettext as _

from apps.feature_toggle.handlers.toggle import FeatureToggleObject
from apps.feature_toggle.plugins.constants import SCENARIO_BKDATA
from apps.log_clustering.models import ClusteringConfig
from apps.log_databus.models import (
    ArchiveConfig,
    BKDataClean,
    CollectorConfig,
    EtlConfig,
)
from apps.log_extract.models import Tasks
from apps.log_measure.constants import INDEX_SCENARIO, TIME_RANGE
from apps.log_measure.utils.metric import SPACE_QUERY_BATCH_SIZE, MetricUtils
from apps.log_search.models import LogIndexSet, Scenario, UserIndexSetSearchHistory
from apps.utils.db import array_chunk
from bk_monitor.constants import TimeFilterEnum
from bk_monitor.utils.metric import Metric, register_metric

FUNCTION_MODEL = {
    "log_collector": CollectorConfig,
    "log_archive": ArchiveConfig,
    "log_extract": Tasks,
    "log_clustering": ClusteringConfig,
}


class BusinessMetricCollector(object):
    @staticmethod
    @register_metric(
        "business_active", prefix="bklog", description=_("活跃业务"), data_name="metric", time_filter=TimeFilterEnum.MINUTE5
    )
    def business_active():
        metrics = []
        for timedelta in TIME_RANGE:
            metrics.extend(BusinessMetricCollector().business_active_by_time_range(timedelta))

        return metrics

    @staticmethod
    def business_active_by_time_range(timedelta: str):
        # 一个星期内检索过日志的，才被认为是活跃业务
        end_time = (
            arrow.get(MetricUtils.get_instance().report_ts).to(settings.TIME_ZONE).strftime("%Y-%m-%d %H:%M:%S%z")
        )
        timedelta_v = TIME_RANGE[timedelta]
        start_time = (
            datetime.datetime.strptime(end_time, "%Y-%m-%d %H:%M:%S%z") - datetime.timedelta(minutes=timedelta_v)
        ).strftime("%Y-%m-%d %H:%M:%S%z")

        history_ids = UserIndexSetSearchHistory.objects.filter(
            created_at__range=[start_time, end_time],
        ).values_list("index_set_id", flat=True)

        space_uids = set(
            LogIndexSet.objects.filter(index_set_id__in=set(history_ids)).values_list("space_uid", flat=True)
        )

        space_info_map = MetricUtils.get_instance().get_space_info_by_uids(space_uids)
        metrics = [
            Metric(
                metric_name="count",
                metric_value=1,
                dimensions={
                    "bk_biz_id": space_info_map[space_uid].bk_biz_id,
                    "bk_biz_name": space_info_map[space_uid].space_name,
                    "time_range": timedelta,
                },
                timestamp=MetricUtils.get_instance().report_ts,
            )
            for space_uid in space_uids
            if space_uid in space_info_map
        ]
        metrics.append(
            Metric(
                metric_name="total",
                metric_value=len(space_uids),
                dimensions={"time_range": timedelta},
                timestamp=MetricUtils.get_instance().report_ts,
            )
        )

        return metrics

    @staticmethod
    @register_metric("business", description=_("业务"), data_name="metric", time_filter=TimeFilterEnum.MINUTE5)
    def business():
        biz_info = MetricUtils.get_instance().biz_info
        metrics = [
            Metric(
                metric_name="total",
                metric_value=len(biz_info),
                dimensions=None,
                timestamp=MetricUtils.get_instance().report_ts,
            )
        ]
        for bk_biz_id, info in biz_info.items():
            metrics.append(
                Metric(
                    metric_name="bk_biz_info",
                    metric_value=1,
                    dimensions={
                        "bk_biz_id": bk_biz_id,
                        "bk_biz_name": info["bk_biz_name"],
                    },
                    timestamp=MetricUtils.get_instance().report_ts,
                )
            )

        return metrics

    @staticmethod
    @register_metric(
        "business_collector", description=_("有配置日志采集业务"), data_name="metric", time_filter=TimeFilterEnum.MINUTE5
    )
    def business_collector():
        collector_config_group = list(
            CollectorConfig.objects.all().values("bk_biz_id").annotate(total=Count("bk_biz_id")).order_by()
        )
        MetricUtils.get_instance().prefetch_biz_names([item["bk_biz_id"] for item in collector_config_group])
        metrics = []
        total = 0
        for collector_config in collector_config_group:
            metrics.append(
                Metric(
                    metric_name="count",
                    metric_value=collector_config["total"],
                    dimensions={
                        "bk_biz_id": collector_config["bk_biz_id"],
                        "bk_biz_name": MetricUtils.get_instance().get_biz_name(collector_config["bk_biz_id"]),
                    },
                    timestamp=MetricUtils.get_instance().report_ts,
                )
            )
            total += collector_config["total"]

        metrics.append(
            Metric(
                metric_name="total",
                metric_value=total,
                dimensions=None,
                timestamp=MetricUtils.get_instance().report_ts,
            )
        )

        return metrics

    @staticmethod
    @register_metric("biz_usage", description=_("功能使用的业务数"), data_name="metric", time_filter=TimeFilterEnum.MINUTE5)
    def biz_usage():
        metrics = []
        for function_name in FUNCTION_MODEL:
            metrics.extend(BusinessMetricCollector().function_biz_usage(function_name))

        metrics.extend(BusinessMetricCollector().index_set_function_biz_usage())
        metrics.extend(BusinessMetricCollector().trace_biz_usage())
        metrics.extend(BusinessMetricCollector().clean_biz_usage())

        return metrics

    @staticmethod
    def function_biz_usage(function_name: str):
        groups = (
            FUNCTION_MODEL[function_name]
            .objects.all()
            .values("bk_biz_id")
            .annotate(count=Count("bk_biz_id"))
            .order_by("bk_biz_id")
        )
        metrics = [
            Metric(
                metric_name="count",
                metric_value=len(groups),
                dimensions={"function": function_name},
                timestamp=MetricUtils.get_instance().report_ts,
            )
        ]
        return metrics

    @staticmethod
    def index_set_function_biz_usage():
        metrics = []
        groups = (
            LogIndexSet.objects.values("scenario_id")
            .distinct()
            .order_by("scenario_id")
            .annotate(count=Count("space_uid", distinct=True))
        )
        for group in groups:
            if group["scenario_id"] == Scenario.LOG:
                continue
            function_name = INDEX_SCENARIO[group["scenario_id"]]
            metrics.append(
                Metric(
                    metric_name="count",
                    metric_value=group["count"],
                    dimensions={"function": function_name},
                    timestamp=MetricUtils.get_instance().report_ts,
                )
            )
        return metrics

    @staticmethod
    def trace_biz_usage():
        groups = (
            LogIndexSet.objects.values("space_uid")
            .filter(is_trace_log=True)
            .order_by("space_uid")
            .annotate(count=Count("space_uid", distinct=True))
        )
        metrics = [
            Metric(
                metric_name="count",
                metric_value=len(groups),
                dimensions={"function": "log_trace"},
                timestamp=MetricUtils.get_instance().report_ts,
            )
        ]
        return metrics

    @staticmethod
    def clean_biz_usage():
        metrics = [
            Metric(
                metric_name="count",
                metric_value=BusinessMetricCollector().get_clean_biz_usage(),
                dimensions={"function": "log_clean"},
                timestamp=MetricUtils.get_instance().report_ts,
            )
        ]
        return metrics

    @staticmethod
    def get_clean_biz_usage():
        # 清除 CollectorConfig 默认的 -updated_at 排序，确保 SQL 仅按 bk_biz_id 去重
        etl_biz_ids = list(
            CollectorConfig.objects.exclude(index_set_id__isnull=True)
            .exclude(etl_config__isnull=True)
            .exclude(etl_config=EtlConfig.BK_LOG_TEXT)
            .order_by()
            .values_list("bk_biz_id", flat=True)
            .distinct()
        )
        bk_data_cleans = []
        candidate_biz_ids = set(etl_biz_ids)
        if FeatureToggleObject.switch(name=SCENARIO_BKDATA):
            bk_data_cleans = list(BKDataClean.objects.all().values("bk_biz_id", "collector_config_id"))
            candidate_biz_ids.update(item["bk_biz_id"] for item in bk_data_cleans)

        valid_biz_ids = set(MetricUtils.get_instance().get_biz_names(candidate_biz_ids).keys())
        clean_biz_set = {biz_id for biz_id in etl_biz_ids if biz_id in valid_biz_ids}

        if not bk_data_cleans:
            return len(clean_biz_set)

        valid_collector_config_ids = sorted(
            {item["collector_config_id"] for item in bk_data_cleans if item["bk_biz_id"] in valid_biz_ids}
        )
        collector_biz_map = {}
        for chunk in array_chunk(valid_collector_config_ids, SPACE_QUERY_BATCH_SIZE):
            collector_biz_map.update(
                CollectorConfig.objects.filter(collector_config_id__in=chunk).values_list(
                    "collector_config_id", "bk_biz_id"
                )
            )
        for bk_data_clean in bk_data_cleans:
            if bk_data_clean["bk_biz_id"] not in valid_biz_ids:
                continue
            collector_biz_id = collector_biz_map.get(bk_data_clean["collector_config_id"])
            if collector_biz_id is None:
                continue
            clean_biz_set.add(collector_biz_id)

        return len(clean_biz_set)
