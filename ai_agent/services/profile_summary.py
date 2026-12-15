"""从已授权的 Grafana 火焰图中提取热点，避免大图被截成无意义的列片段。"""

from collections import Counter
import math

_TOP_LABELS = 8
_MAX_LABEL_CHARS = 120


def compact_profile(data) -> dict | None:
    """按 GrafanaFlameDiagrammer 的枚举表解码所有帧，仅累加节点自身开销。"""
    if not isinstance(data, dict) or data.get("status", "success") != "success":
        return None
    if any(data.get(flag) for flag in ("error", "isError", "truncated", "is_partial")):
        return None
    try:
        fields = data["schema"]["fields"]
        values = data["data"]["values"]
        if not isinstance(fields, list) or not isinstance(values, list) or len(fields) != 4 or len(values) != 4:
            return None
        columns = {field["name"]: column for field, column in zip(fields, values)}
        if set(columns) != {"level", "value", "self", "label"}:
            return None
        if any(not isinstance(column, list) for column in values) or len({len(column) for column in values}) != 1:
            return None
        config = {field["name"]: field.get("config", {}) for field in fields}
        labels = config["label"]["type"]["enum"]["text"]
        unit = config["self"].get("unit")
    except (KeyError, TypeError, AttributeError):
        return None
    if not isinstance(labels, list) or (unit is not None and (not isinstance(unit, str) or len(unit) > 32)):
        return None

    totals = Counter()
    previous_level = -1
    for level, value, own, index in zip(columns["level"], columns["value"], columns["self"], columns["label"]):
        if type(level) is not int or not 0 <= level <= previous_level + 1 or (level == 0 and previous_level >= 0):
            return None
        previous_level = level
        if type(index) is not int or not 0 <= index < len(labels):
            return None
        label = labels[index]
        if not isinstance(label, str) or not label:
            return None
        if type(own) not in (int, float) or type(value) not in (int, float) or not 0 <= own <= value < math.inf:
            return None
        if own > 0:
            totals[label] += own

    # value 包含子调用，不能跨层求和。保留原始单位，不能由图节点数反推采样次数。
    total = sum(totals.values())
    if not 0 < total < math.inf:
        return None
    return {
        "frame_count": len(columns["level"]),
        "self_total": total,
        "unit": unit,
        "hotspot_count": len(totals),
        "hotspots": [
            {
                "label": label if len(label) <= _MAX_LABEL_CHARS else "…" + label[-(_MAX_LABEL_CHARS - 1) :],
                "self": own,
                "share_pct": round(own / total * 100, 2),
            }
            for label, own in totals.most_common(_TOP_LABELS)
        ],
        "scope": "按本次返回图中全部节点的 self 总量计算占比。节点数不代表采样次数，无法确认上游采样覆盖率。",
    }
