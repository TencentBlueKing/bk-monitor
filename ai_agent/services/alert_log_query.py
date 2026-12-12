"""只在能同时限定告警时间、关联索引、服务和级别时直接查询 APM 日志。"""

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import re

_QUESTION = re.compile(r"告警 ([0-9]{1,32}) 期间有哪些异常日志[？?]?")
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
    if isinstance(question, str) and (match := _QUESTION.fullmatch(question.strip())):
        return match[1]
    return None


@dataclass(frozen=True)
class AlertLogScope:
    alert_id: str
    biz_id: int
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
            alert_id, int(biz_id), service, datetime.fromtimestamp(start, _LOCAL), datetime.fromtimestamp(end, _LOCAL)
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

    def query(self, index_id, metadata):
        fields = metadata.get("fields") if isinstance(metadata, dict) else None
        if not isinstance(fields, list) or metadata.get("time_field") != _TIME:
            raise LogScopeError("未取得关联索引的时间字段，请核对日志索引配置。")
        schema = {f["field_name"]: f for f in fields if isinstance(f, dict) and isinstance(f.get("field_name"), str)}
        if (
            schema.get(_TIME, {}).get("field_type") != "date"
            or "body" not in schema
            or any(
                schema.get(k, {}).get("field_type") != "keyword" or schema[k].get("is_analyzed")
                for k in (_SERVICE, _LEVEL)
            )
        ):
            raise LogScopeError("关联索引无法按服务名和日志级别精确筛选，请指定日志字段和过滤条件。")
        columns = [_TIME, _SERVICE, _LEVEL, "body"]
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

    def summarize(self, data):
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
            return prefix + "本次未命中，不能排除其他级别或来源的异常。", []

        # 独立验证返回的每条记录。字段缺失、越界或条件未生效时，不把宽泛查询的 total 用于发卡。
        traces = set()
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
            body = row.get("body")
            if not isinstance(body, str) or not body.strip():
                raise LogScopeError("未取得有效的日志正文，请核对索引的正文字段。")
            trace = row.get("trace_id")
            if isinstance(trace, str) and _TRACE.fullmatch(trace) and trace != "0" * 32:
                if trace.lower() in traces:
                    continue
                traces.add(trace.lower())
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
        if data.get("done") is not True:
            answer += "上游未确认查询完成，仅统计已返回的样本。"
        elif total > len(rows):
            answer += "仅统计已返回的样本。"
        return answer + "日志命中数不等于独立故障数，时间重合也不能证明因果关系。", samples
