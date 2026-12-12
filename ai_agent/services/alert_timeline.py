"""从本轮已授权的告警详情提取时间线，不推断状态变化。"""

from datetime import datetime, timedelta, timezone
import re

from ai_agent.services.alert_questions import alert_question_key

_QUESTION = re.compile(r"查看告警([0-9]{1,32})的时间线")
_LOCAL = timezone(timedelta(hours=8))
_STATUS = {"ABNORMAL": "未恢复", "RECOVERING": "恢复中", "RECOVERED": "已恢复", "CLOSED": "已失效"}


def timeline_alert_id(question):
    if match := _QUESTION.fullmatch(alert_question_key(question)):
        return match[1]
    return None


def alert_timeline(data, *, alert_id, bk_biz_id):
    if (
        not isinstance(data, dict)
        or str(data.get("id")) != alert_id
        or str(data.get("bk_biz_id")) != str(bk_biz_id)
        or data.get("is_partial")
        or data.get("truncated")
    ):
        return None
    status = data.get("status")
    if not isinstance(status, str) or status not in _STATUS:
        return None
    extra = data.get("extra_info")
    if status == "ABNORMAL" and isinstance(extra, dict) and extra.get("is_recovering") is True:
        status = "RECOVERING"

    def seconds(key):
        value = data.get(key)
        # 告警详情使用秒级时间戳，不把缺省值、毫秒或布尔值当作事件时间。
        return value if type(value) is int and 0 < value < 10**11 else None

    start, end = seconds("begin_time"), seconds("end_time")
    if not start:
        return None
    events = {}
    for key, label in (
        ("first_anomaly_time", "首次异常"),
        ("begin_time", "告警开始"),
        ("create_time", "创建告警"),
        ("latest_time", "最近一次事件"),
    ):
        if stamp := seconds(key):
            events.setdefault(stamp, []).append(label)
    header = f"告警 {alert_id} {_STATUS[status]}（北京时间）"
    if status in ("RECOVERED", "CLOSED"):
        if end and end >= start:
            events.setdefault(end, []).append("告警恢复" if status == "RECOVERED" else "告警失效")
            minutes, seconds_left = divmod(end - start, 60)
            header += f"，持续 {minutes} 分 {seconds_left} 秒"
        else:
            header += "，无法确认结束时间"
    lines = [header + "。", ""]
    for stamp, labels in sorted(events.items()):
        local = datetime.fromtimestamp(stamp, _LOCAL)
        lines.append(f"- {local:%Y-%m-%d %H:%M:%S}　{'、'.join(labels)}")
    return "\n".join(lines)
