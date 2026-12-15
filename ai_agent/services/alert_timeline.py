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
    from bkmonitor.utils.time_tools import hms_string

    header = f"告警 {alert_id} {_STATUS[status]}（北京时间）"
    # 保留平台的持续时间。普通告警有最短时长，关联告警另有计算规则，均不能用恢复时间反推。
    duration = data.get("duration")
    if type(duration) is int and 0 <= duration < 10**11:
        duration = hms_string(duration)
    if not isinstance(duration, str) or not re.fullmatch(r"[0-9]{1,7}[dhms](?: [0-9]{1,2}[hms])?", duration):
        duration = None
    if duration:
        header += f"，告警持续时间 {duration}"
    first, latest = seconds("first_anomaly_time"), seconds("latest_time")
    ended = status in ("RECOVERED", "CLOSED")
    # 仅用顺序可信的时间点计算间隔。详情里的 duration 可能已省略秒数，不用它做减法。
    valid_latest = (
        latest is not None
        and start <= latest
        and (first is None or first <= latest)
        and (not ended or (end is not None and latest <= end))
    )
    if valid_latest and first and first < latest:
        span = hms_string(latest - first, display_num=4)
        if span == duration:
            header += "（首次异常至最近一次事件）"
        else:
            header += f"，首次异常至最近一次事件相隔 {span}"
    if ended:
        if end and end >= start:
            action = "恢复" if status == "RECOVERED" else "失效"
            events.setdefault(end, []).append(f"告警{action}")
            header += f"。从告警开始到{action}用时 {hms_string(end - start, display_num=4)}"
            if valid_latest and start < latest < end:
                header += f"，最近一次事件到{action}相隔 {hms_string(end - latest, display_num=4)}"
        else:
            header += "，无法确认结束时间"
    lines = [header + "。", ""]
    for stamp, labels in sorted(events.items()):
        local = datetime.fromtimestamp(stamp, _LOCAL)
        lines.append(f"- {local:%Y-%m-%d %H:%M:%S}　{'、'.join(labels)}")
    return "\n".join(lines)
