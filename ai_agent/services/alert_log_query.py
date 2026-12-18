"""只在能同时限定告警时间、关联索引、服务和级别时直接查询 APM 日志。"""

from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import re

from ai_agent.services.alert_questions import alert_question_key

_QUESTION = re.compile(r"告警([0-9]{1,32})期间有哪些异常日志")
_TRACE_QUESTION = re.compile(r"告警([0-9]{1,32})的错误日志能和trace对上吗")
_LOCAL = timezone(timedelta(hours=8))
_TIME = "dtEventTimeStamp"
_SERVICE = "resource.service.name"
_LEVEL = "severity_text"
_LEVELS = ("ERROR", "FATAL")
_TRACE = re.compile(r"[0-9a-fA-F]{32}")
_LIMIT = 100


class LogScopeError(ValueError):
    """无法证明查询范围时，仅向会话返回固定提示。"""


def log_alert_id(question):
    if match := _QUESTION.fullmatch(alert_question_key(question)):
        return match[1]
    return None


def trace_log_alert_id(question):
    if match := _TRACE_QUESTION.fullmatch(alert_question_key(question)):
        return match[1]
    return None


def _trace_id(value):
    if isinstance(value, str) and _TRACE.fullmatch(value) and value != "0" * 32:
        return value.lower()
    return None


@dataclass(frozen=True)
class LogSummary:
    answer: str
    samples: list[str]
    trace_counts: Counter[str]
    size: int
    query_complete: bool


@dataclass(frozen=True)
class AlertLogScope:
    alert_id: str
    biz_id: int
    app: str
    service: str
    start: datetime
    end: datetime

    @classmethod
    def from_alert(cls, alert, alert_id, biz_id):
        if (
            not isinstance(alert, dict)
            or str(alert.get("id")) != alert_id
            or str(alert.get("bk_biz_id")) != str(biz_id)
            or alert.get("truncated")
            or alert.get("is_partial")
        ):
            raise LogScopeError("未取得当前业务的完整告警详情，请核对告警 ID。")
        if alert.get("target_type") != "APM-SERVICE" or alert.get("status") not in ("RECOVERED", "CLOSED"):
            return None
        start, end = alert.get("begin_time"), alert.get("end_time")
        if type(start) is not int or type(end) is not int or not 0 < start < end < 10**11 or end - start > 86400:
            return None
        target, dimensions = alert.get("target"), alert.get("dimensions")
        if not isinstance(target, str) or not isinstance(dimensions, list):
            return None
        app, _, service = target.partition(":")
        # 共享索引中不能只依赖关联关系。交叉核对目标与触发维度，不将通配符作为服务名。
        if not app or not re.fullmatch(r"[a-zA-Z0-9_.-]{1,128}", service):
            return None
        names = [d.get("value") for d in dimensions if isinstance(d, dict) and d.get("key") == "tags.service_name"]
        if names != [service]:
            return None
        return cls(
            alert_id,
            int(biz_id),
            app,
            service,
            datetime.fromtimestamp(start, _LOCAL),
            datetime.fromtimestamp(end, _LOCAL),
        )

    def index_id(self, relations):
        if not isinstance(relations, list) or len(relations) != 1 or not isinstance(relations[0], dict):
            raise LogScopeError("无法唯一确定关联日志索引集，请指定要查询的索引集。")
        row = relations[0]
        index_id = row.get("index_set_id")
        if (
            type(index_id) is not int
            or index_id <= 0
            or str(row.get("bk_biz_id")) != str(self.biz_id)
            or row.get("is_group") is not False
            or row.get("is_platform_index") is not False
            or row.get("time_field") != _TIME
            or any(
                row.get(k)
                for k in ("addition", "query_string", "conditions", "keyword", "filter", "platform_index_filter")
            )
        ):
            raise LogScopeError("无法核实关联索引的归属或筛选条件，请在告警详情中核对关联日志。")
        return index_id

    def query(self, index_id, metadata, *, trace_only=False):
        fields = metadata.get("fields") if isinstance(metadata, dict) else None
        if not isinstance(fields, list) or metadata.get("time_field") != _TIME:
            raise LogScopeError("未取得关联索引的时间字段，请核对日志索引配置。")
        schema = {f["field_name"]: f for f in fields if isinstance(f, dict) and isinstance(f.get("field_name"), str)}
        if (
            schema.get(_TIME, {}).get("field_type") != "date"
            or (not trace_only and "body" not in schema)
            or any(
                schema.get(k, {}).get("field_type") != "keyword" or schema[k].get("is_analyzed")
                for k in (_SERVICE, _LEVEL)
            )
        ):
            raise LogScopeError("关联索引无法按服务名和日志级别精确筛选，请指定日志字段和过滤条件。")
        if trace_only and "trace_id" not in schema:
            raise LogScopeError("关联日志没有 Trace ID 字段，无法按标识核对。")
        columns = [_TIME, _SERVICE, _LEVEL]
        if not trace_only:
            columns.append("body")
        if "trace_id" in schema:
            columns.append("trace_id")
        return {
            "tool_name": "search_logs",
            "time_range": {"start": self.start.isoformat(), "end": self.end.isoformat()},
            "tool_args": {
                "index_set_id": index_id,
                "query_string": "*",
                "limit": _LIMIT,
                "order_by": [f"-{_TIME}"],
                "keep_columns": columns,
                "conditions": {
                    "field_list": [
                        {"field_name": _SERVICE, "op": "eq", "value": [self.service]},
                        {"field_name": _LEVEL, "op": "eq", "value": list(_LEVELS)},
                    ],
                    "condition_list": ["and"],
                },
            },
        }

    def summarize(self, data, *, trace_only=False) -> LogSummary:
        from ai_agent.services.tool_presentation import sanitize_value

        rows, total = data.get("list"), data.get("total")
        if type(total) is not int or not isinstance(rows, list) or not 0 <= len(rows) <= min(total, _LIMIT):
            raise LogScopeError("日志返回的命中数与样本不符，请核对日志检索结果。")
        prefix = (
            f"告警 {self.alert_id} 期间（北京时间 {self.start:%Y-%m-%d %H:%M:%S} 至 {self.end:%Y-%m-%d %H:%M:%S}），"
            f"在关联索引中按服务名 `{self.service}` 和 ERROR、FATAL 级别筛选。"
        )
        if not rows:
            if total or data.get("done") is not True:
                raise LogScopeError("日志查询没有返回可核实的样本，暂时无法确认是否存在异常日志。")
            return LogSummary(prefix + "本次未命中，不能排除其他级别或来源的异常。", [], Counter(), 0, True)

        # 独立验证返回的每条记录。字段缺失、越界或条件未生效时，不把宽泛查询的 total 用于发卡。
        traces = Counter()
        samples = []
        counts = dict.fromkeys(_LEVELS, 0)
        for row in rows:
            if not isinstance(row, dict) or row.get(_SERVICE) != self.service or row.get(_LEVEL) not in _LEVELS:
                raise LogScopeError("返回样本与告警服务或级别不符，已停止展示。请核对索引过滤条件。")
            try:
                stamp = datetime.fromisoformat(row[_TIME].replace("Z", "+00:00"))
                if stamp.tzinfo is None or not self.start <= stamp < self.end:
                    raise ValueError
                stamp = stamp.astimezone(_LOCAL)
            except (KeyError, AttributeError, ValueError, TypeError, OverflowError):
                raise LogScopeError("日志时间缺失或超出告警时段，已停止展示。请核对时间字段。") from None
            counts[row[_LEVEL]] += 1
            trace = row.get("trace_id")
            key = _trace_id(trace)
            if key:
                traces[key] += 1
            if trace_only:
                continue
            body = row.get("body")
            if not isinstance(body, str) or not body.strip():
                raise LogScopeError("未取得有效的日志正文，请核对索引的正文字段。")
            if key:
                if traces[key] > 1:
                    continue
                body = body.removeprefix(f"{trace} | ")
            else:
                trace = ""
            if len(samples) < 5:
                header = f"{stamp:%Y-%m-%d %H:%M:%S} · {row[_LEVEL]}"
                if trace:
                    header += f" · trace_id={trace}"
                samples.append(header + "\n" + sanitize_value(body))
        levels = "、".join(f"{count} 条 {level}" for level, count in counts.items() if count)
        answer = f"{prefix}\n\n上游报告命中 {total} 条，本次核对 {len(rows)} 条样本，其中 {levels}。"
        if traces:
            answer += f"样本中有 {len(traces)} 个不同的 Trace ID，同一 Trace 只展示一条。"
        query_complete = data.get("done") is True
        if not query_complete:
            answer += "上游未确认查询完成，仅统计已返回的样本。"
        elif total > len(rows):
            answer += "仅统计已返回的样本。"
        answer += "日志命中数不等于独立故障数，时间重合也不能证明因果关系。"
        return LogSummary(answer, samples, traces, len(rows), query_complete)

    def match_traces(self, logs: LogSummary, data: dict, *, compact: bool = False) -> str:
        """只对照告警详情页的 Trace 抽样，不从日志正文猜测 ID。"""
        rows, config = data.get("list"), data.get("query_config")
        prefix = f"告警 {self.alert_id} 的日志与 Trace"
        if rows == []:
            if compact:
                raise LogScopeError("告警没有返回关联 Trace 样本。")
            return prefix + " 暂时无法核对，告警没有返回关联 Trace 样本。"
        if not isinstance(rows, list) or not isinstance(config, dict):
            raise LogScopeError("未取得完整的关联 Trace 样本，请核对告警详情。")
        filters = config.get("where")
        if not isinstance(filters, list) or not all(isinstance(item, dict) for item in filters):
            raise LogScopeError("无法核实关联 Trace 的查询条件，请核对告警详情。")
        services = [item for item in filters if item.get("key") == _SERVICE]
        if (
            config.get("app_name") != self.app
            or len(services) != 1
            or services[0].get("operator") != "equal"
            or services[0].get("value") != [self.service]
        ):
            raise LogScopeError("关联 Trace 的应用或服务与告警不一致，已停止核对。")

        # 告警详情页会扩展查询时间，并限制采样窗口。配置为毫秒，链路开始时间可能为微秒。
        start, end = int(self.start.timestamp()) * 1000, int(self.end.timestamp()) * 1000
        low, high = config.get("start_time"), config.get("end_time")
        if type(low) is not int or type(high) is not int or not 0 < low < high or high <= start or low >= end:
            raise LogScopeError("关联 Trace 的时间范围与告警不符，已停止核对。")
        records = {}
        for row in rows:
            if not isinstance(row, dict) or row.get("app_name") != self.app or type(row.get("error")) is not bool:
                raise LogScopeError("关联 Trace 的应用或错误状态无法核实，已停止核对。")
            key, stamp = _trace_id(row.get("trace_id")), row.get("min_start_time")
            if not key or type(stamp) is not int or stamp <= 0:
                raise LogScopeError("关联 Trace 缺少有效的标识或开始时间，已停止核对。")
            stamp_us = stamp * 1000 if stamp < 10**14 else stamp
            if not low * 1000 <= stamp_us < high * 1000:
                raise LogScopeError("关联 Trace 开始时间超出查询范围，已停止核对。")
            record = (stamp_us, row["error"])
            if key in records and records[key] != record:
                raise LogScopeError("同一 Trace 的时间或状态存在冲突，已停止核对。")
            records[key] = record

        eligible = {key: error for key, (stamp, error) in records.items() if start * 1000 <= stamp < end * 1000}
        matched = [key for key, _ in logs.trace_counts.most_common() if key in eligible]
        hits = sum(logs.trace_counts[key] for key in matched)
        errors = sum(eligible[key] for key in matched)
        # 关联查询的窗口可能更宽。区分标识确实不同与相同标识因开始时间被排除。
        outside = (logs.trace_counts.keys() & records.keys()) - eligible.keys()
        answer = f"{prefix} 样本"
        if matched:
            answer += (
                f"在告警时段内有 {len(matched)} 个相同的 Trace ID，对应 {hits} 条错误日志，"
                f"其中 {errors} 条链路标记为错误。"
            )
        elif not outside:
            answer += "中没有找到相同的 Trace ID。"
        if outside:
            excluded = sum(logs.trace_counts[key] for key in outside)
            answer += "另有" if matched else "有"
            answer += (
                f" {len(outside)} 个相同的 Trace ID 涉及 {excluded} 条日志，"
                "对应链路在告警时段外开始，未计入时段内匹配。"
            )
        valid = logs.trace_counts.total()
        if compact:
            answer += (
                f"核实的 {logs.size} 条错误日志样本中，{valid} 条带有效 Trace ID（去重后 {len(logs.trace_counts)} 个）。"
                f"时段内可比对的链路有 {len(eligible)} 条。"
            )
        else:
            answer += (
                f"\n\n按服务 `{self.service}` 核对了 {logs.size} 条 ERROR、FATAL 日志样本，"
                f"{valid} 条带有效 ID（去重后 {len(logs.trace_counts)} 个），{logs.size - valid} 条缺少有效 ID。"
                f"关联接口抽取了 {len(records)} 条链路，{len(eligible)} 条在告警时段内开始。"
            )
        if not logs.query_complete:
            answer += "上游未确认日志查询完成。"
        if low > start or high < end:
            answer += "关联查询只覆盖部分告警时段。"
        if compact:
            return answer + "样本匹配仅供排查，不能据此判定根因。" if matched else answer + "未匹配不能排除关联。"
        if matched:
            answer += "\n\n匹配示例（按日志条数排序）" + "".join(
                f"\n- `{key}` · {logs.trace_counts[key]} 条日志 · {'链路报错' if eligible[key] else '链路未标记错误'}"
                for key in matched[:3]
            )
        return answer + "\n\n仅核对本次返回的样本。未匹配不能排除关联，同一链路也不能证明日志是告警根因。"
