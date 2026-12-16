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


def alert_status(data):
    status = data.get("status")
    extra = data.get("extra_info")
    if status == "ABNORMAL" and isinstance(extra, dict) and extra.get("is_recovering") is True:
        return "RECOVERING"
    return status if isinstance(status, str) and status in _STATUS else None


def _seconds(value):
    # 告警详情使用秒级时间戳，不把缺省值、毫秒或布尔值当作事件时间。
    return value if type(value) is int and 0 < value < 10**11 else None


def alert_event_times(data):
    """报告与时间线共用事件顺序校验，已结束的告警必须能确认最近事件落在结束前或结束时。"""
    start, end, first, latest = (
        _seconds(data.get(key)) for key in ("begin_time", "end_time", "first_anomaly_time", "latest_time")
    )
    status = alert_status(data)
    if (
        not status
        or not start
        or not latest
        or latest < start
        or (first and latest < first)
        or (status in ("RECOVERED", "CLOSED") and (not end or latest > end))
    ):
        latest = None
    return start, end, first, latest


def alert_timeline(data, *, alert_id, bk_biz_id):
    if (
        not isinstance(data, dict)
        or str(data.get("id")) != alert_id
        or str(data.get("bk_biz_id")) != str(bk_biz_id)
        or data.get("is_partial")
        or data.get("truncated")
    ):
        return None
    status = alert_status(data)
    start, end, first, latest = alert_event_times(data)
    if not status or not start:
        return None
    events = {}
    for stamp, label in (
        (first, "首次异常"),
        (start, "告警开始"),
        (_seconds(data.get("create_time")), "创建告警"),
        (latest, "最近一次事件"),
    ):
        if stamp:
            events.setdefault(stamp, []).append(label)
    from bkmonitor.utils.time_tools import hms_string

    header = f"告警 {alert_id} {_STATUS[status]}（北京时间）"
    # 保留平台的持续时间。普通告警有最短时长，关联告警另有计算规则，均不能用恢复时间反推。
    duration = data.get("duration")
    duration_seconds = duration if type(duration) is int and 0 <= duration < 10**11 else None
    if duration_seconds is not None:
        header += f"，告警持续时间 {hms_string(duration_seconds, display_num=4)}"
    elif isinstance(duration, str) and re.fullmatch(r"[0-9]{1,7}[dhms](?: [0-9]{1,2}[hms])?", duration):
        header += f"，告警持续时间 {duration}"
    if latest and first and first < latest:
        # 详情接口的格式化文本可能已截断到分钟，只有原始秒数相等才能合并。
        if latest - first == duration_seconds:
            header += "（首次异常至最近一次事件）"
        else:
            header += f"，首次异常至最近一次事件相隔 {hms_string(latest - first, display_num=4)}"
    if status in ("RECOVERED", "CLOSED"):
        if end and end >= start:
            action = "恢复" if status == "RECOVERED" else "失效"
            events.setdefault(end, []).append(f"告警{action}")
            header += f"。从告警开始到{action}用时 {hms_string(end - start, display_num=4)}"
            if latest and start < latest < end:
                header += f"，最近一次事件到{action}相隔 {hms_string(end - latest, display_num=4)}"
        else:
            header += "，无法确认结束时间"
    lines = [header + "。", ""]
    for stamp, labels in sorted(events.items()):
        local = datetime.fromtimestamp(stamp, _LOCAL)
        lines.append(f"- {local:%Y-%m-%d %H:%M:%S}　{'、'.join(labels)}")
    return "\n".join(lines)
