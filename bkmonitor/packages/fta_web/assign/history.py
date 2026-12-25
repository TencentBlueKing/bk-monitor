"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at https://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

import json
import time

from django.conf import settings

from bkmonitor.action.alert_assign import rule_additional_tags
from bkmonitor.action.serializers.assign import split_dispatch_actions
from bkmonitor.documents import AlertDocument
from bkmonitor.utils.request import get_request_tenant_id

SCAN_LIMIT = 1000
SOURCE_FIELDS = [
    "id",
    "begin_time",
    "create_time",
    "alert_name",
    "severity",
    "shield_end_close",
    "event.description",
    "extra_info.dispatch_evaluation",
    "extra_info.matched_rule_info",
]


def _alert_time(alert):
    return int(alert.get("begin_time") or alert["create_time"])


def _search_alerts(bk_biz_id, start_time, end_time, reasons):
    # 未恢复告警会被搬到后续日期的索引。限制索引跨度，时间过滤仍严格采用请求窗口。
    now = int(time.time())
    oldest = now - (settings.FTA_ES_RETENTION or 365) * 86400
    if start_time < oldest:
        reasons.add("index_retention")
    search = AlertDocument.search(start_time=max(start_time, oldest), end_time=max(now, end_time))
    search = search.filter("term", **{"event.bk_biz_id": bk_biz_id}).source(SOURCE_FIELDS)
    if settings.ENABLE_MULTI_TENANT_MODE:
        search = search.filter("term", bk_tenant_id=get_request_tenant_id())

    # 旧数据可能没有 begin_time。分别取两个互斥集合的前 N+1 条，合并后才应用上限。
    alerts = {}
    window = {"gte": start_time, "lt": end_time}
    for field, query in (
        ("begin_time", search),
        ("create_time", search.exclude("exists", field="begin_time")),
    ):
        query = query.filter("range", **{field: window}).sort(f"-{field}", "-id", "-update_time")
        response = query.extra(size=SCAN_LIMIT + 1, collapse={"field": "id"}, timeout="5s").execute().to_dict()
        if response.get("timed_out") or response.get("_shards", {}).get("failed"):
            reasons.add("search_partial")
        hits = response["hits"]["hits"]
        # 跨日搬运期间同 ID 可能同时存在于两个索引，优先读取最后更新的副本。
        for hit in hits:
            alert = hit["_source"]
            alerts.setdefault(str(alert["id"]), alert)
    ordered = sorted(alerts.values(), key=lambda alert: (_alert_time(alert), str(alert["id"])), reverse=True)
    if len(ordered) > SCAN_LIMIT:
        reasons.add("scan_limit")
    return ordered[:SCAN_LIMIT]


def _rule_snapshot(row, snapshots, bk_biz_id):
    rule_id = row["rule_id"]
    rule = {"id": rule_id, "assign_group_id": row["group_id"]}
    snap = snapshots.get(str(rule_id))
    if (
        not snap
        or snap.get("bk_biz_id") not in (None, 0, bk_biz_id)
        or snap.get("assign_group_id", row["group_id"]) != row["group_id"]
        or snap.get("id", rule_id) != rule_id
    ):
        return {**rule, "history_missing": True}
    for key in ("bk_biz_id", "is_enabled", "user_groups", "user_type", "alert_severity", "additional_tags"):
        if key in snap:
            rule[key] = snap[key]
    # 动态分组只展示当时配置的条件，不返回已展开的主机全集或通知升级进度。
    if "configured_conditions" in snap or "conditions" in snap:
        rule["conditions"] = snap.get("configured_conditions", snap.get("conditions"))
    if "actions" in snap:
        rule["actions"], rule["dispatch_config"] = split_dispatch_actions(snap["actions"])
    return rule


def _sample(alert, matched, evaluation):
    sample = {
        "id": str(alert["id"]),
        "alert_name": alert.get("alert_name") or "",
        "content": (alert.get("event") or {}).get("description") or "",
        "time": _alert_time(alert),
        "history_complete": matched.get("history_complete") is True,
    }
    if "severity" in alert:
        sample["severity"] = alert["severity"]
    if evaluation:
        sample["dispatch_evaluation"] = evaluation
    for key in ("notice_appointees", "follow_groups", "itsm_actions", "dispatch_result"):
        if key in matched:
            sample[key] = matched[key]
    # 与详情一致，分方向快照中 noise 只是旧执行端使用的兼容位。
    result = matched.get("dispatch_result") or {}
    if result.get("noise_scopes") and result.get("noise"):
        sample["dispatch_result"] = {**result, "noise": False}
    return sample


def _sample_bucket(row, rule):
    if row.get("action_types") or row.get("noise_scopes") or row.get("attributes_selected") is True:
        return "alerts"
    # 旧建档端可能选中了本行的级别或标签，但只记录了 AI 等动作被压制。
    if "attributes_selected" not in row and (
        rule.get("alert_severity") or rule_additional_tags(rule) or rule.get("history_missing")
    ):
        return "unknown_alerts"
    if row.get("suppressed_actions") or row.get("suppressed_noise_scopes") or row.get("attributes_selected") is False:
        return "suppressed_alerts"
    # 空动作和缺失的旧字段都不能证明是否生效。
    return "unknown_alerts"


def match_history(bk_biz_id, start_time, end_time, assign_group_ids, max_alert_count):
    """extra_info 不建索引，在有界候选集里按历史组过滤，始终保留同一告警的全部匹配行。"""
    reasons = set()
    alerts = _search_alerts(bk_biz_id, start_time, end_time, reasons)
    group_ids = set(assign_group_ids)
    groups = {}
    returned = 0
    for alert in alerts:
        extra = alert.get("extra_info") or {}
        matched = extra.get("matched_rule_info") or {}
        evaluation = extra.get("dispatch_evaluation") or {}
        rows = matched.get("matched_rules") or []
        if not evaluation and alert.get("shield_end_close") and not rows:
            # 与详情一致，屏蔽托管告警在进入分派前已跳过。
            continue
        if evaluation.get("status") == "failed":
            reasons.add("evaluation_failed")
        elif matched.get("history_complete") is False:
            reasons.add("snapshot_incomplete")
        elif evaluation.get("status") != "not_executed" and matched.get("history_complete") is not True:
            reasons.add("old_snapshot_missing")
        if not rows and evaluation.get("status") == "matched":
            reasons.add("snapshot_incomplete")
        hits = []
        for row in rows:
            if row.get("group_id") is None or row.get("rule_id") is None:
                reasons.add("snapshot_incomplete")
            elif not group_ids or row["group_id"] in group_ids:
                hits.append(row)
        if not hits:
            continue
        if returned == max_alert_count:
            reasons.add("alert_limit")
            break
        returned += 1
        sample = _sample(alert, matched, evaluation)
        for row in hits:
            key = (row["group_id"], row.get("group_name"), row.get("priority"))
            group = groups.setdefault(
                key,
                {"group_id": key[0], "group_name": key[1], "priority": key[2], "alerts_count": 0, "rules": {}},
            )
            rule = _rule_snapshot(row, matched.get("rule_snaps") or {}, bk_biz_id)
            # 同 ID 的规则在查询窗口中可能被编辑，按展示配置分开，避免新配置覆盖旧命中。
            version = json.dumps(rule, sort_keys=True, ensure_ascii=False)
            target = group["rules"].setdefault(
                version, {**rule, "alerts": [], "suppressed_alerts": [], "unknown_alerts": []}
            )
            item = {**sample, **{k: row[k] for k in ("matched_at", "attributes_selected") if k in row}}
            for field, default in (
                ("action_types", []),
                ("suppressed_actions", {}),
                ("noise_scopes", []),
                ("suppressed_noise_scopes", {}),
            ):
                item[field] = row.get(field, default)
            bucket = _sample_bucket(row, rule)
            if rule.get("history_missing") or bucket == "unknown_alerts":
                item["history_complete"] = False
                reasons.add("snapshot_incomplete")
            target[bucket].append(item)
            if bucket == "alerts":
                group["alerts_count"] += 1

    for group in groups.values():
        group["rules"] = sorted(group["rules"].values(), key=lambda rule: rule["id"])
    return {
        "groups": sorted(groups.values(), key=lambda g: (g["priority"] is None, -(g["priority"] or 0), g["group_id"])),
        "meta": {
            "start_time": start_time,
            "end_time": end_time,
            "returned_alert_count": returned,
            "scanned_alert_count": len(alerts),
            "truncated": bool(reasons & {"alert_limit", "scan_limit"}),
            "history_complete": not reasons,
            "partial_reasons": sorted(reasons),
        },
    }
