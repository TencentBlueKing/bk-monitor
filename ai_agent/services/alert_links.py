"""告警详情链接跟随当前监控站点。"""

import re

from django.conf import settings

from ai_agent.services.alert_questions import is_diagnosis_scope_reply


def alert_detail_path(biz: int, alert_id: str) -> str:
    from ai_agent.services.card_interactions import build_alert_detail_hash_link

    return build_alert_detail_hash_link(alert_id=alert_id, bk_biz_id=biz)


def restore_group_links(text: str, biz: int | None) -> str:
    """仅修正旧版聚合回复中本站配置的完整链接，不改写会话原文。"""
    if type(biz) is not int or biz in (0, -1, -2) or not text.startswith("本次") or not is_diagnosis_scope_reply(text):
        return text
    host = getattr(settings, "BK_MONITOR_HOST", "").rstrip("/")
    if not host:
        return text
    prefix = re.escape(f"{host}/?bizId={biz}#/trace/alarm-center/detail/")
    return re.sub(rf"\[([0-9]{{1,32}})\]\({prefix}\1\)", lambda m: f"[{m[1]}]({alert_detail_path(biz, m[1])})", text)
