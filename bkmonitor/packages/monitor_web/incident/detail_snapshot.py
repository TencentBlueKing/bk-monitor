"""Display compatibility for historical incident snapshots."""


def current_snapshot_for_display(snapshot: dict, incident_reason: str | None) -> dict:
    """补齐详情页当前快照的根因文字，不改写历史快照列表或图谱。"""
    content = snapshot.get("content")
    if not isinstance(content, dict) or not isinstance(incident_reason, str) or not incident_reason.strip():
        return snapshot

    template = content.get("incident_name_template")
    if isinstance(template, dict) and template.get("template") and template.get("elements"):
        return snapshot

    # 顶部标签和反馈弹窗把 {0} 绑定到首个根节点。历史文字只放入 {1}，避免误关联或解析正文中的花括号。
    fallback = {"template": "{1}", "elements": [["", ""], incident_reason.strip()], "affected_types": [[]]}
    return {**snapshot, "content": {**content, "incident_name_template": fallback}}
