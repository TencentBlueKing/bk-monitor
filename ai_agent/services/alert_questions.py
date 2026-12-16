"""统一告警问法匹配和追问去重规则，保留会话原文。"""

import re

_SPACES = re.compile(r"[ \t\u3000]+")
_SPLIT_NUMBER = re.compile(r"[0-9][ \t\u3000]+[0-9]")
_ID_LABEL = re.compile(r"告警id(?:为|[:：])?(?=[0-9])")


def is_diagnosis_scope_reply(content):
    """识别已写入会话的固定范围说明，兼容卡片引用丢失的旧记录。"""
    return isinstance(content, str) and bool(
        re.match(r"^(?:已复用\[?关联故障 #\d+|(?:本次共分析|本次为聚合分析，已核验) \d+ 条告警，当前告警 )", content)
    )


def _normalize(question):
    """统一空格、大小写、标点和常用前缀，具体意图仍须全文匹配。"""
    if not isinstance(question, str) or len(question) > 128:
        return ""
    # 不能把两个数字或多行要求拼成另一个告警 ID。
    text = question.strip()
    if "\n" in text or "\r" in text or _SPLIT_NUMBER.search(text):
        return ""
    text = _SPACES.sub("", text).lower()
    text = text.removeprefix("请问") if text.startswith("请问") else text.removeprefix("请")
    if text.endswith(("。", "？", "?")):
        text = text[:-1]
    return _ID_LABEL.sub("告警", text)


def start_alert_id(question):
    match = re.fullmatch(
        r"(?:帮我)?(?:重新分析|手动分析|发起分析)告警([0-9]{1,32})(?:的告警事件)?", alert_question_key(question)
    )
    return match[1] if match else None


def progress_alert_id(question):
    match = re.fullmatch(r"查看告警([0-9]{1,32})的分析进度", alert_question_key(question))
    return match[1] if match else None


def alert_question_key(question):
    return _normalize(question) if isinstance(question, str) and "告警" in question else ""


_SHORT_FORMS = {
    "查看告警 {} 的时间线": (
        "查看时间线",
        "看看时间线",
        "什么时候触发的",
        "什么时候恢复的",
        "什么时候恢复",
        "恢复了吗",
        "持续了多久",
    ),
    "查看告警 {} 的指标趋势": ("看看指标趋势", "查看指标趋势"),
    "告警 {} 期间有哪些异常日志？": ("看看日志", "看看异常日志", "有哪些异常日志", "期间有哪些异常日志"),
    "告警 {} 影响了哪些实例？": ("影响了哪些实例", "哪些实例受影响"),
    "告警 {} 的错误日志能和 Trace 对上吗？": ("错误日志能和trace对上吗",),
    "告警 {} 的峰值和触发阈值相差多少？": ("峰值和触发阈值相差多少",),
}
_BY_PHRASE = {phrase: template for template, phrases in _SHORT_FORMS.items() for phrase in phrases}


def short_question_template(question):
    if not isinstance(question, str) or len(question) > 60:
        return None
    text = _normalize(question).removeprefix("这条告警")
    return _BY_PHRASE.get(text)


def suggestion_question(question, answer):
    """只用于生成和去重推荐问题，执行查询时禁止从答复文本提取目标。"""
    if (match := re.match(r"告警 ([0-9]{1,32}) ", answer)) and (template := short_question_template(question)):
        return template.format(match[1])
    return question


def record_recent_question(recent, row):
    content = row.get("content")
    if row.get("role") == "user":
        recent.append(content.strip() if isinstance(content, str) and len(content) <= 60 else "")
    elif (
        recent
        and row.get("role") in ("ai", "assistant")
        and row.get("status") == "complete"
        and isinstance(content, str)
    ):
        recent[-1] = suggestion_question(recent[-1], content)
