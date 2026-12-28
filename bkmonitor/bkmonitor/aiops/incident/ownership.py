"""Host ownership validation and presentation for incidents."""

import re
from ipaddress import ip_address

HOST_OWNER_PREFIX = "主机负责人："


def format_host_reason(reason):
    """仅替换末行主机归属的标题，保留正文中同名的手写说明。"""
    if not isinstance(reason, str):
        return reason
    body, newline, annotation = reason.rpartition("\n")
    if not annotation.startswith(HOST_OWNER_PREFIX):
        return reason
    mapping = annotation[len(HOST_OWNER_PREFIX) :]
    host, separator, owners = mapping.partition("（")
    if not separator or not owners:
        return reason
    if not (host.isascii() and host.isdecimal()):
        try:
            ip_address(host)
        except ValueError:
            return reason
    return f"{body}{newline}主机：{mapping}"


def restore_host_annotation(original, submitted):
    """编辑或关闭故障时，只还原未改动的归属行，供短信提取。"""
    if not isinstance(original, str) or not isinstance(submitted, str):
        return submitted
    annotation = original.rpartition("\n")[2]
    body, newline, last_line = submitted.rpartition("\n")
    if last_line != annotation and last_line == format_host_reason(annotation):
        return f"{body}{newline}{annotation}"
    return submitted


def format_host_detail(incident):
    """只格式化详情响应，保留存档和短信模板使用的原始归属行。"""
    if "incident_reason" in incident:
        incident["incident_reason"] = format_host_reason(incident["incident_reason"])

    # 拓扑模式的根因文案来自模板第二项，第一项是根节点链接。
    snapshot = incident.get("current_snapshot")
    content = snapshot.get("content") if isinstance(snapshot, dict) else None
    template = content.get("incident_name_template") if isinstance(content, dict) else None
    elements = template.get("elements") if isinstance(template, dict) else None
    if isinstance(elements, list) and len(elements) > 1:
        reason = format_host_reason(elements[1])
        if reason != elements[1]:
            # current_snapshot 与 snapshots 的末项共用对象，不能修改历史快照。
            display = {**template, "elements": [elements[0], reason, *elements[2:]]}
            incident["current_snapshot"] = {**snapshot, "content": {**content, "incident_name_template": display}}


def normalize_host_owners(value):
    if not isinstance(value, list) or not value:
        return []
    owners = []
    for item in value:
        if not isinstance(item, str) or len(item.strip()) > 255 or not re.fullmatch(r"[\w.@+-]+", item.strip()):
            return []
        if item.strip() not in owners:
            owners.append(item.strip())
    return owners
