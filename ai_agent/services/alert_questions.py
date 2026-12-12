"""统一告警问法匹配和追问去重规则，保留会话原文。"""

import re

_SPACES = re.compile(r"[ \t\u3000]+")
_SPLIT_NUMBER = re.compile(r"[0-9][ \t\u3000]+[0-9]")
_ID_LABEL = re.compile(r"告警id(?:为|[:：])?(?=[0-9])")


def alert_question_key(question):
    """统一空格、大小写、标点和常用前缀，具体意图仍须全文匹配。"""
    if not isinstance(question, str) or len(question) > 128 or "告警" not in question:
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
