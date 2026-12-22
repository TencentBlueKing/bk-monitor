"""从告警原图约束还原错误 Span 查询，按实际返回的实例统计样本。"""

from collections import Counter
from dataclasses import dataclass
import re

from ai_agent.services.alert_log_query import AlertLogScope
from ai_agent.services.alert_metric_query import alert_metric_query
from ai_agent.services.alert_questions import alert_question_key

_QUESTION = re.compile(r"告警([0-9]{1,32})影响了哪些实例")
_INSTANCE = "resource.bk.instance.id"
_POD = "resource.k8s.pod.name"
_SERVICE = "resource.service.name"
_LIMIT = 100
_FIELDS = ("trace_id", "span_id", "start_time", "kind", "status.code", _SERVICE, _INSTANCE, _POD)


def instance_alert_id(question):
    if match := _QUESTION.fullmatch(alert_question_key(question)):
        return match[1]
    return None


def project_spans(data):
    """直接统计只需要标识、时间及过滤字段，不保留 Span 正文和其他属性。"""
    if not isinstance(data, dict) or not isinstance(data.get("data"), list) or len(data["data"]) > _LIMIT:
        return {"is_partial": True}
    return {
        **{k: data[k] for k in ("is_partial", "truncated", "partial_reasons") if k in data},
        "data": [{key: row.get(key) for key in _FIELDS} if isinstance(row, dict) else None for row in data["data"]],
    }


@dataclass(frozen=True)
class InstanceSummary:
    answer: str
    instance_count: int
    span_count: int
    pod_count: int = 0
    item_kind: str = ""
    top_items: tuple[tuple[str, int], ...] = ()


@dataclass(frozen=True)
class InstanceQuery:
    scope: AlertLogScope
    kind: str

    @classmethod
    def from_alert(cls, alert, alert_id, biz_id):
        scope = AlertLogScope.from_alert(alert, alert_id, biz_id)
        if not scope or not re.fullmatch(r"[a-zA-Z0-9_.-]{1,128}", scope.app):
            return None
        # 复用原图对业务、单指标、时间范围、表达式及唯一等值条件的校验。
        if not alert_metric_query(alert, alert_id=alert_id, bk_biz_id=biz_id):
            return None
        config = alert["graph_panel"]["targets"][0]["data"]["query_configs"][0]
        labels = {item["key"]: item["value"][0] for item in config["where"]}
        kind = labels.get("kind")
        if (
            config["metrics"][0]["field"] != "bk_apm_count"
            or config["metrics"][0]["method"] != "SUM"
            or set(config["group_by"]) != {"kind", "service_name"}
            or kind not in ("2", "3")
            or labels != {"service_name": scope.service, "status_code": "2", "kind": kind}
        ):
            return None
        for key, expected in (("app_name", scope.app), ("tags.kind", kind)):
            values = [d.get("value") for d in alert["dimensions"] if isinstance(d, dict) and d.get("key") == key]
            if values != [expected]:
                return None
        return cls(scope, kind)

    def query(self):
        filters = {_SERVICE: self.scope.service, "kind": self.kind, "status.code": "2"}
        return {
            "tool_name": "search_spans",
            "time_range": {"start": self.scope.start.isoformat(), "end": self.scope.end.isoformat()},
            "tool_args": {
                "app_name": self.scope.app,
                "filters": [{"key": k, "operator": "equal", "value": [v]} for k, v in filters.items()],
                "sort": ["-elapsed_time"],
                "limit": _LIMIT,
            },
        }

    def summarize(self, data):
        summary = self.summarize_with_counts(data)
        return summary.answer if summary else None

    def summarize_with_counts(self, data) -> InstanceSummary | None:
        # Span 列表未计算总数时可能同时返回非空 data 和 total=0。
        rows = data.get("data") if isinstance(data, dict) else None
        if not isinstance(rows, list) or len(rows) > _LIMIT or data.get("is_partial") or data.get("truncated"):
            return None
        scope = self.scope
        low, high = int(scope.start.timestamp()) * 10**6, int(scope.end.timestamp()) * 10**6
        spans = {}
        for row in rows:
            if not isinstance(row, dict):
                return None
            trace, span, stamp = row.get("trace_id"), row.get("span_id"), row.get("start_time")
            if (
                row.get(_SERVICE) != scope.service
                or str(row.get("kind")) != self.kind
                or str(row.get("status.code")) != "2"
                or type(stamp) is not int
                or not low <= stamp < high
                or not isinstance(trace, str)
                or not re.fullmatch("[a-fA-F0-9]{32}", trace)
                or trace == "0" * 32
                or not isinstance(span, str)
                or not re.fullmatch("[a-fA-F0-9]{16}", span)
                or span == "0" * 16
            ):
                return None
            key = (trace.lower(), span.lower())
            record = (stamp, row.get(_INSTANCE), row.get(_POD))
            if key in spans and spans[key] != record:
                return None
            spans[key] = record

        role = "主调" if self.kind == "3" else "被调"
        prefix = f"告警 {scope.alert_id} 的服务 `{scope.service}`（{role}）"
        if not spans:
            return InstanceSummary(prefix + "在告警时段内未返回错误 Span 样本，无法确认受影响实例。", 0, 0)
        instances, pods = Counter(), Counter()
        for _, instance, pod in spans.values():
            if isinstance(instance, str) and re.fullmatch(r"[a-zA-Z0-9_.:-]{1,256}", instance) and instance.strip(":"):
                instances[instance] += 1
            if isinstance(pod, str) and re.fullmatch(r"[a-z0-9][a-z0-9.-]{0,252}", pod):
                pods[pod] += 1
        # 相同 Pod 名可能出现在不同命名空间，不能将名称数当成实例总数。
        counts, label, item_kind = (pods, "Pod 名", "pod") if pods else (instances, "实例 ID", "instance")
        if not counts:
            return InstanceSummary(
                prefix + f"有 {len(spans)} 个错误 Span，但缺少可核实的实例标识，无法确认影响范围。", 0, len(spans)
            )
        top_items = tuple(counts.most_common(10))
        answer = (
            f"{prefix}的报错样本涉及 {len(counts)} 个不同的 {label}。"
            f"按耗时降序取样，去重后有 {len(spans)} 个错误 Span，来自 {len({key[0] for key in spans})} 条 Trace。"
        )
        if pods and instances and len(instances) != len(pods):
            answer += f"按实例 ID 去重后可识别 {len(instances)} 个实例。"
        if missing := len(spans) - counts.total():
            answer += f"其中 {missing} 个 Span 缺少有效的 {label}，未计入分布。"
        answer += "\n" + "".join(f"\n- `{name}` · {count} 个错误 Span" for name, count in top_items)
        if len(counts) > 10:
            answer += f"\n\n仅列出样本数最多的 10 个 {label}。"
        answer += (
            f"\n\n北京时间 {scope.start:%Y-%m-%d %H:%M:%S} 至 {scope.end:%Y-%m-%d %H:%M:%S}。"
            "仅统计返回的报错样本，不能据此确定全部受影响实例或根因。"
        )
        return InstanceSummary(answer, len(instances), len(spans), len(pods), item_kind, top_items)
