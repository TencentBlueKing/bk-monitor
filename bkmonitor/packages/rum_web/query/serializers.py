"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

from typing import Any
from django.utils.translation import gettext_lazy as _
from rest_framework import serializers

from bkmonitor.utils.time_tools import TIME_ABBREVIATION_MATCH
from rum_web.constants import FULL_TEXT_KEY, RumQueryMode, RumGroupName
from constants.apm import OperatorGroupRelation
from constants.otel_query import EnabledStatisticsDimension, AggregatedMethod


class FilterValueCharField(serializers.CharField):
    """存储查询侧过滤值字段：布尔值收敛为小写 true / false 字符串，而非报错"""

    def to_internal_value(self, data):
        if isinstance(data, bool):
            return "true" if data else "false"
        return super().to_internal_value(data)


class FilterSerializer(serializers.Serializer):
    """存储查询侧过滤条件，value 收敛为字符串列表，对齐 UnifyQuery condition 协议"""

    class OptionsSerializer(serializers.Serializer):
        is_wildcard = serializers.BooleanField(label=_("是否使用通配符"), default=False)
        group_relation = serializers.ChoiceField(
            label=_("分组关系"), choices=OperatorGroupRelation.choices(), default=OperatorGroupRelation.OR
        )

    key = serializers.CharField(label=_("查询键"))
    operator = serializers.CharField(label=_("操作符"))
    options = OptionsSerializer(label=_("操作符选项"), default=dict)
    value = serializers.ListSerializer(
        label=_("查询值"), child=FilterValueCharField(allow_blank=True, trim_whitespace=False), allow_empty=True
    )

    def validate(self, attrs: dict[str, Any]) -> dict[str, Any]:
        if attrs["key"] != FULL_TEXT_KEY:
            return attrs

        # UI 选择器直接输入文本时使用 include，字段条件使用 like。
        if attrs["operator"] not in {"like", "include"} or attrs["options"].get("is_wildcard"):
            raise serializers.ValidationError(_("全文检索仅支持不带通配符的包含操作"))
        # 转语句接口接受 JSON 原值，全文条件与存储查询统一按字符串处理。
        field = FilterValueCharField(trim_whitespace=False)
        values = [field.run_validation(value) for value in attrs["value"]]
        if not values or any(not value.strip() for value in values):
            raise serializers.ValidationError(_("全文检索内容不能为空"))
        attrs["value"] = values
        return attrs


class QueryStringFilterSerializer(FilterSerializer):
    """查询串渲染侧过滤条件"""

    value = serializers.ListSerializer(label=_("查询值"), child=serializers.JSONField(), allow_empty=True)


class BaseRumRequestSerializer(serializers.Serializer):
    """应用上下文：bk_biz_id、app_name、mode"""

    bk_biz_id = serializers.IntegerField(label=_("业务 ID"))
    app_name = serializers.CharField(label=_("应用名称"))
    mode = serializers.ChoiceField(
        label=_("查询层级模式"), choices=RumQueryMode.choices(), default=RumQueryMode.SPAN.value
    )


class BaseRumTimeRangeSerializer(BaseRumRequestSerializer):
    """时间范围：start_time、end_time"""

    start_time = serializers.IntegerField(label=_("开始时间"))
    end_time = serializers.IntegerField(label=_("结束时间"))


class RumViewConfigRequestSerializer(BaseRumTimeRangeSerializer):
    """获取页面视图配置

    start_time / end_time 允许不传：未传时由查询层基于数据保留期自动补齐时间窗口。
    """

    start_time = serializers.IntegerField(label=_("开始时间"), required=False)
    end_time = serializers.IntegerField(label=_("结束时间"), required=False)


class BaseRumSearchSerializer(BaseRumTimeRangeSerializer):
    """检索条件：filters、query_string"""

    filters = serializers.ListField(label=_("过滤条件"), child=FilterSerializer(), default=list)
    query_string = serializers.CharField(label=_("查询字符串"), default="", allow_blank=True)


class RumRecordsRequestSerializer(BaseRumSearchSerializer):
    """分页查询记录列表"""

    offset = serializers.IntegerField(label=_("偏移量"), default=0, min_value=0)
    limit = serializers.IntegerField(label=_("每页数量"), default=10, min_value=1)
    sort = serializers.ListField(label=_("排序条件"), child=serializers.CharField(), default=list)


class RumTimeSeriesRequestSerializer(BaseRumSearchSerializer):
    interval = serializers.CharField(label=_("时间分桶间隔（秒或 auto）"), default="auto")

    def validate_interval(self, interval: str) -> str | int:
        if interval == "auto":
            return interval
        return serializers.IntegerField(min_value=1).run_validation(interval)

    def validate(self, attrs: dict[str, Any]) -> dict[str, Any]:
        attrs = super().validate(attrs)
        # interval 为 auto 时保留到查询层，按有效时间窗口（ID 查询为保留期）换算。
        attrs["group_by"] = ["attributes.span_type"] if attrs["mode"] == RumQueryMode.SPAN.value else []
        return attrs


class RumFieldsOptionValuesRequestSerializer(BaseRumSearchSerializer):
    """批量查询字段可选枚举值"""

    fields = serializers.ListField(label=_("查询字段列表"), child=serializers.CharField())
    limit = serializers.IntegerField(label=_("查询条数"), default=10, min_value=1)


class RumGenerateQueryStringRequestSerializer(BaseRumRequestSerializer):
    """将过滤条件转换为查询字符串"""

    filters = serializers.ListField(label=_("查询条件"), child=QueryStringFilterSerializer(), default=list)


class RumFieldsTopKRequestSerializer(BaseRumSearchSerializer):
    """查询字段 Top-K 值"""

    fields = serializers.ListField(label=_("查询字段列表"), child=serializers.CharField())
    limit = serializers.IntegerField(label=_("数量限制"), default=5, min_value=1)


class RumDownloadTopKRequestSerializer(RumFieldsTopKRequestSerializer):
    """下载 Top-K"""

    fields = serializers.ListField(label=_("查询字段列表"), child=serializers.CharField(), min_length=1, max_length=1)


class RumStatisticsFieldSerializer(serializers.Serializer):
    field_type = serializers.CharField(label=_("字段类型"))
    field_name = serializers.CharField(label=_("字段名称"))
    values = serializers.ListField(label=_("查询过滤条件值列表"), allow_empty=True, default=list)

    def validate(self, attrs):
        if attrs["field_type"] not in EnabledStatisticsDimension.values():
            raise serializers.ValidationError(_("不支持的字段类型"))
        return attrs


class RumFieldStatisticsInfoRequestSerializer(BaseRumSearchSerializer):
    """查询字段统计信息"""

    field = RumStatisticsFieldSerializer(label=_("字段"))


class RumFieldStatisticsGraphRequestSerializer(BaseRumSearchSerializer):
    """查询字段统计图表配置"""

    field = RumStatisticsFieldSerializer(label=_("字段"))

    def validate(self, attrs: dict[str, Any]) -> dict[str, Any]:
        attrs = super().validate(attrs)
        field = attrs["field"]
        values = field["values"]

        # 将布尔值转换为小写字符串
        if field["field_type"] == EnabledStatisticsDimension.BOOLEAN.value:
            for i, v in enumerate(values):
                if isinstance(v, bool):
                    values[i] = str(v).lower()

        if not EnabledStatisticsDimension.from_value(field["field_type"]).is_numeric():
            return attrs

        if len(values) < 4:
            raise serializers.ValidationError(_("数值类型查询条件不足"))
        return attrs


class RumRecordDetailRequestSerializer(BaseRumRequestSerializer):
    """查询单条记录详情"""

    record_id = serializers.CharField(label=_("记录 ID"))


class RumStatisticsRequestSerializer(BaseRumSearchSerializer):
    """数据统计：多时间偏移聚合查询

    支持 baseline + time_shifts 增长率对比、分组维度以及时间分桶（``group_by`` 含 ``time`` 时启用 ``interval``）。
    """

    #: 基准时间偏移，会自动补入 time_shifts
    ZERO_TIME_SHIFT: str = "0s"
    #: 最多支持两个对比时间点 + 基准共 3 个 time_shift
    MAX_TIME_SHIFTS: int = 3

    #: start_time / end_time 允许不传：未传时由查询层基于数据保留期自动补齐时间窗口
    start_time = serializers.IntegerField(label=_("开始时间"), required=False)
    end_time = serializers.IntegerField(label=_("结束时间"), required=False)

    group_name = serializers.ChoiceField(label=_("计算组"), choices=RumGroupName.choices())
    cal_type = serializers.ChoiceField(label=_("指标计算类型"), choices=AggregatedMethod.choices())
    field = serializers.CharField(label=_("计算字段"))
    baseline = serializers.CharField(label=_("对比基准时间偏移"), default=ZERO_TIME_SHIFT)
    time_shifts = serializers.ListField(label=_("时间偏移列表"), child=serializers.CharField(), default=list)
    group_by = serializers.ListField(label=_("分组字段列表"), child=serializers.CharField(), default=list)
    interval = serializers.IntegerField(label=_("时间分桶间隔（秒）"), required=False, min_value=1)

    def validate(self, attrs: dict[str, Any]) -> dict[str, Any]:
        attrs = super().validate(attrs)
        for time_shift in [attrs["baseline"], *attrs["time_shifts"]]:
            if not TIME_ABBREVIATION_MATCH.fullmatch(time_shift):
                raise serializers.ValidationError(str(_("不支持的时间偏移：{}")).format(time_shift))
        # 保序去重并保证 baseline 一定在 time_shifts 中
        time_shifts: list[str] = list(dict.fromkeys([attrs["baseline"], *attrs["time_shifts"]]))
        if len(time_shifts) > self.MAX_TIME_SHIFTS:
            raise serializers.ValidationError(_("最多支持 2 个对比时间点"))
        attrs["time_shifts"] = time_shifts
        return attrs


class RumTimelineRequestSerializer(BaseRumRequestSerializer):
    """按会话或视图查询时间线，两种查询范围必须且只能选择一种。"""

    mode = None
    session_id = serializers.CharField(label=_("会话 ID"), required=False)
    view_id = serializers.CharField(label=_("视图 ID"), required=False)

    def validate(self, attrs: dict[str, Any]) -> dict[str, Any]:
        attrs = super().validate(attrs)
        if bool(attrs.get("session_id")) == bool(attrs.get("view_id")):
            raise serializers.ValidationError(_("session_id 和 view_id 必须且只能提供一个"))
        return attrs
