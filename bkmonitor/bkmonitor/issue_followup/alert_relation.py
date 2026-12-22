"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

import logging
import time
from typing import Any

from elasticsearch_dsl import Q
from elasticsearch_dsl.utils import AttrDict, AttrList

logger = logging.getLogger("fta_action.issue")

_APPEND_ISSUE_IDS_PAINLESS_SCRIPT = (
    "if (ctx._source.issue_id == null || ctx._source.issue_id == '') {"
    " ctx._source.issue_id = params.primary_issue_id;"
    " }"
    " if (ctx._source.issue_ids == null) {"
    " ctx._source.issue_ids = new ArrayList();"
    " }"
    " if (ctx._source.issue_id != null && ctx._source.issue_id != ''"
    " && !ctx._source.issue_ids.contains(ctx._source.issue_id)) {"
    " ctx._source.issue_ids.add(ctx._source.issue_id);"
    " }"
    " for (def iid : params.issue_ids) {"
    " if (iid != null && iid != '' && !ctx._source.issue_ids.contains(iid)) {"
    " ctx._source.issue_ids.add(iid);"
    " }"
    " }"
)


def _extract_alert_bk_biz_id(alert: Any) -> int | None:
    if alert is None:
        return None
    raw = getattr(getattr(alert, "event", None), "bk_biz_id", None)
    if raw is None and hasattr(alert, "to_dict"):
        alert_dict = alert.to_dict()
        raw = alert_dict.get("bk_biz_id") or (alert_dict.get("event") or {}).get("bk_biz_id")
    if raw is None:
        return None
    try:
        return int(raw)
    except (TypeError, ValueError):
        return None


def _resolve_alert_live_doc(alert_id: str) -> tuple[str | None, Any, Any, int | None]:
    """查找告警当前真实所在 ES ``_index`` 与现有 issue 字段（覆盖跨天 reindex 场景）。

    Returns:
        ``(target_index, existing_issue_id, existing_issue_ids, bk_biz_id)``
    """
    from bkmonitor.documents.alert import AlertDocument

    try:
        ts = AlertDocument.parse_timestamp_by_id(alert_id)
    except Exception:
        ts = None

    search = (
        AlertDocument.search(start_time=ts, end_time=int(time.time()))
        if ts is not None
        else AlertDocument.search(all_indices=True)
    )
    hits = (
        search.filter("term", id=str(alert_id))
        .sort("-update_time")
        .source(["issue_id", "issue_ids", "event.bk_biz_id"])
        .params(size=2)
        .execute()
        .hits
    )
    if not hits:
        return None, None, None, None
    hit = hits[0]
    target_index = getattr(getattr(hit, "meta", None), "index", None)
    existing_issue_id = getattr(hit, "issue_id", None)
    existing_issue_ids = getattr(hit, "issue_ids", None)
    biz_id = _extract_alert_bk_biz_id(hit)
    return target_index, existing_issue_id, existing_issue_ids, biz_id


def build_alert_issue_append_doc(
    alert_id: str,
    primary_issue_id: str,
    issue_ids: list[str],
    target_index: str | None = None,
):
    """构造带原子 painless script 与真实 ``_index`` 的 AlertDocument 更新对象。"""
    from bkmonitor.documents.alert import AlertDocument

    dedup_ids = list(dict.fromkeys(str(i).strip() for i in issue_ids if i and str(i).strip()))
    if not dedup_ids and primary_issue_id:
        dedup_ids = [str(primary_issue_id).strip()]
    doc = AlertDocument(id=str(alert_id), issue_id=str(primary_issue_id), issue_ids=dedup_ids)
    if target_index:
        doc._es_index_override = target_index
    doc._es_update_script = {
        "lang": "painless",
        "source": _APPEND_ISSUE_IDS_PAINLESS_SCRIPT,
        "params": {
            "primary_issue_id": str(primary_issue_id),
            "issue_ids": dedup_ids,
        },
    }
    doc._es_retry_on_conflict = 3
    return doc


def normalize_alert_issue_ids(raw_issue_id: Any = None, raw_issue_ids: Any = None) -> list[str]:
    """将 ES 告警文档中的 issue_id / issue_ids 归一化为去重保序的字符串列表。

    向前/向后兼容：
    - 存量告警仅有单值 ``issue_id``；
    - 新版多关联告警同时有单值 ``issue_id``（首个关联）和数组 ``issue_ids``（全量关联）；
    - 防御性兼容 ``issue_id`` 意外为列表的情况。
    """
    result: list[str] = []
    for raw in (raw_issue_id, raw_issue_ids):
        if raw is None:
            continue
        if isinstance(raw, str):
            val = raw.strip()
            if val and val not in result:
                result.append(val)
        elif isinstance(raw, list | tuple | set | AttrList) or (
            hasattr(raw, "__iter__") and not isinstance(raw, bytes | bytearray | dict | AttrDict)
        ):
            for item in raw:
                val = str(item).strip() if item is not None else ""
                if val and val not in result:
                    result.append(val)
        else:
            val = str(raw).strip()
            if val and val not in result:
                result.append(val)
    return result


def build_issue_alert_es_query(issue_ids: list[str] | str) -> Q:
    """构造同时命中旧单值 ``issue_id`` 与新多值 ``issue_ids`` 的 ES 查询条件。"""
    if isinstance(issue_ids, str):
        ids = [issue_ids] if issue_ids else []
    else:
        ids = list(dict.fromkeys(str(i) for i in issue_ids if i))
    if not ids:
        return Q("bool", must_not=[Q("match_all")])
    if len(ids) == 1:
        iid = ids[0]
        return Q("bool", should=[Q("term", issue_id=iid), Q("term", issue_ids=iid)], minimum_should_match=1)
    return Q("bool", should=[Q("terms", issue_id=ids), Q("terms", issue_ids=ids)], minimum_should_match=1)


def append_issue_id_to_alert_doc(
    alert_id: str,
    issue_id: str,
    alert=None,
    bk_biz_id: int | None = None,
    alert_index: str | None = None,
) -> list[str]:
    """向 AlertDocument 原子追加关联 Issue ID（定位真实 ``_index`` + painless script UPDATE）。

    策略：
    - 绝不使用 ``UPSERT`` 写由 ``alert_id[:10]`` 推导的创建日索引，防止跨天 reindex 的告警在旧索引
      制造残缺幽灵文档；总是定位真实 ``_index`` 执行带 ``retry_on_conflict=3`` 的 scripted UPDATE；
    - ``issue_id`` 始终保持为单个字符串（已有值则保留不覆盖，无值则写入当前 ``issue_id``），
      保证滚动发布或回滚时旧版代码 / 旧前端读取 ``alert.issue_id`` 不发生类型变化；
    - ``issue_ids`` 在 ES 服务端原子去重追加，并发多路跟进不会丢关联。
    """
    from bkmonitor.documents.alert import AlertDocument
    from bkmonitor.documents.base import BulkActionType

    existing_issue_id = None
    existing_issue_ids = None
    target_index = alert_index or getattr(getattr(alert, "meta", None), "index", None)
    resolved_biz_id = bk_biz_id if bk_biz_id is not None else _extract_alert_bk_biz_id(alert)

    if alert is not None:
        existing_issue_id = getattr(alert, "issue_id", None)
        existing_issue_ids = getattr(alert, "issue_ids", None)

    # 若尚未定位真实 _index，则查 ES 获取最新副本的 _index（跨天 reindex 告警必在今日/结束日索引）
    if not target_index:
        try:
            fetched_index, fetched_iid, fetched_iids, fetched_biz = _resolve_alert_live_doc(str(alert_id))
            target_index = fetched_index
            if existing_issue_id is None:
                existing_issue_id = fetched_iid
            if existing_issue_ids is None:
                existing_issue_ids = fetched_iids
            if resolved_biz_id is None:
                resolved_biz_id = fetched_biz
        except Exception as exc:
            logger.warning(
                "[issue-followup] resolve alert index before append_issue_id failed, alert(%s) issue(%s): %s",
                alert_id,
                issue_id,
                exc,
            )

    existing_list = normalize_alert_issue_ids(existing_issue_id, existing_issue_ids)
    # 同步并入 MySQL 权威关系表（带 bk_biz_id 前导索引列，避免全表扫描）
    if resolved_biz_id is not None:
        try:
            from bkmonitor.models.issue import IssueAlertRelation

            db_issue_ids = list(
                IssueAlertRelation.objects.filter(
                    bk_biz_id=int(resolved_biz_id),
                    alert_id=str(alert_id),
                )
                .order_by("id")
                .values_list("issue_id", flat=True)
            )
            for db_iid in db_issue_ids:
                if db_iid and db_iid not in existing_list:
                    existing_list.append(db_iid)
        except Exception:
            # fail-open：DB 不可用或单测未启 DB 时仍可完成 ES 追加
            pass

    merged_ids = list(existing_list)
    if issue_id not in merged_ids:
        merged_ids.append(issue_id)

    # 保持 issue_id 为单个字符串（首个有效关联 ID），确保旧版代码向前兼容
    primary_issue_id = (
        existing_issue_id.strip()
        if isinstance(existing_issue_id, str) and existing_issue_id.strip()
        else (merged_ids[0] if merged_ids else issue_id)
    )

    if alert is not None:
        alert.issue_id = primary_issue_id
        alert.issue_ids = merged_ids

    # 若 ES 中未找到该告警且无明确 _index，严禁盲目 UPSERT 造幽灵文档
    if not target_index and alert is None:
        logger.warning(
            "[issue-followup] skip ES append because live alert index not found, alert(%s) issue(%s)",
            alert_id,
            issue_id,
        )
        return merged_ids

    update_doc = build_alert_issue_append_doc(
        alert_id=str(alert_id),
        primary_issue_id=primary_issue_id,
        issue_ids=merged_ids,
        target_index=target_index,
    )
    try:
        AlertDocument.bulk_create([update_doc], action=BulkActionType.UPDATE)
    except Exception as exc:
        logger.warning(
            "[issue-followup] alert issue_ids ES scripted update failed (retry), alert(%s) issue(%s): %s",
            alert_id,
            issue_id,
            exc,
        )
        AlertDocument.bulk_create([update_doc], action=BulkActionType.UPDATE)

    return merged_ids


def link_alert_to_issue(
    bk_biz_id: int,
    alert_id: str,
    issue_id: str,
    operator: str,
    source: str = "manual",
    idempotency_key: str | None = None,
    alert=None,
) -> tuple[bool, list[str]]:
    """建立告警与 Issue 的权威关联（MySQL 关系表 + ES ``issue_ids`` 双写）。

    Returns:
        ``(created, merged_issue_ids)``：``created=False`` 表示该关系已存在（幂等重入）。
    """
    from bkmonitor.models.issue import IssueAlertRelation

    relation, created = IssueAlertRelation.objects.get_or_create(
        bk_biz_id=int(bk_biz_id),
        alert_id=str(alert_id),
        issue_id=str(issue_id),
        defaults={
            "source": source,
            "idempotency_key": idempotency_key,
            "create_user": operator,
            "update_user": operator,
        },
    )
    if not created and idempotency_key and not relation.idempotency_key:
        relation.idempotency_key = idempotency_key
        relation.update_user = operator
        relation.save(update_fields=["idempotency_key", "update_user", "update_time"])

    merged_ids = append_issue_id_to_alert_doc(
        str(alert_id),
        str(issue_id),
        alert=alert,
        bk_biz_id=int(bk_biz_id),
    )
    return created, merged_ids


def get_alert_linked_issue_ids(
    bk_biz_id: int,
    alert_id: str,
    alert=None,
) -> tuple[list[str], dict[str, dict[str, Any]], bool, list[str]]:
    """读取单条告警关联的全部 Issue ID（合并 MySQL 权威关系与 ES 关系，去重保序）。

    Returns:
        ``(issue_ids, relation_meta_map, read_partial, partial_errors)``
    """
    from bkmonitor.models.issue import IssueAlertRelation

    issue_ids: list[str] = []
    meta_map: dict[str, dict[str, Any]] = {}
    read_partial = False
    partial_errors: list[str] = []

    # 1. ES 关系（含自动聚合与已同步的人工关联）
    if alert is not None:
        es_ids = normalize_alert_issue_ids(getattr(alert, "issue_id", None), getattr(alert, "issue_ids", None))
        for iid in es_ids:
            if iid not in issue_ids:
                issue_ids.append(iid)
            meta_map.setdefault(
                iid,
                {
                    "relation_source": IssueAlertRelation.SOURCE_AUTO,
                    "linked_at": None,
                    "linked_by": "",
                },
            )

    # 2. MySQL 权威关系表（0ms 写后立即可读，覆盖 ES 刷新延迟）
    try:
        rows = IssueAlertRelation.objects.filter(
            bk_biz_id=int(bk_biz_id),
            alert_id=str(alert_id),
        ).order_by("id")
        for row in rows:
            if row.issue_id not in issue_ids:
                issue_ids.append(row.issue_id)
            meta_map[row.issue_id] = {
                "relation_source": row.source or IssueAlertRelation.SOURCE_MANUAL,
                "linked_at": int(row.create_time.timestamp()) if row.create_time else None,
                "linked_by": row.create_user or "",
            }
    except Exception as exc:
        read_partial = True
        partial_errors.append(f"relation_db_error: {type(exc).__name__}")
        logger.warning(
            "[issue-followup] read IssueAlertRelation failed, bk_biz_id=%s alert_id=%s: %s",
            bk_biz_id,
            alert_id,
            exc,
        )

    return issue_ids, meta_map, read_partial, partial_errors
