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
from typing import Any

from elasticsearch_dsl import Q

logger = logging.getLogger("fta_action.issue")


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
        elif isinstance(raw, (list, tuple, set)):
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


def append_issue_id_to_alert_doc(alert_id: str, issue_id: str, alert=None) -> list[str]:
    """向 AlertDocument 追加关联 Issue ID（保留单值 ``issue_id`` 向前兼容，并追加去重 ``issue_ids``）。

    策略：
    - ``issue_id`` 始终保持为单个字符串（已有值则保留不覆盖，无值则写入当前 ``issue_id``），
      保证滚动发布或回滚时旧版代码 / 旧前端读取 ``alert.issue_id`` 不发生类型变化。
    - ``issue_ids`` 保存全部关联的 Issue ID 列表（去重保序），供 M:N 查询和统计使用。
    """
    from bkmonitor.documents.alert import AlertDocument
    from bkmonitor.documents.base import BulkActionType

    existing_issue_id = None
    existing_issue_ids = None

    if alert is not None:
        existing_issue_id = getattr(alert, "issue_id", None)
        existing_issue_ids = getattr(alert, "issue_ids", None)
    else:
        try:
            fetched = AlertDocument.get(alert_id)
            if fetched is not None:
                existing_issue_id = getattr(fetched, "issue_id", None)
                existing_issue_ids = getattr(fetched, "issue_ids", None)
        except Exception as exc:
            logger.warning(
                "[issue-followup] fetch alert before append_issue_id failed, alert(%s) issue(%s): %s",
                alert_id,
                issue_id,
                exc,
            )

    existing_list = normalize_alert_issue_ids(existing_issue_id, existing_issue_ids)
    # 同步并入 MySQL 权威关系表（防并发 ES 写后读延迟导致漏掉另一条人工关联）
    try:
        from bkmonitor.models.issue import IssueAlertRelation

        db_issue_ids = list(
            IssueAlertRelation.objects.filter(alert_id=str(alert_id)).order_by("id").values_list("issue_id", flat=True)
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

    update_doc = AlertDocument(id=alert_id, issue_id=primary_issue_id, issue_ids=merged_ids)
    try:
        AlertDocument.bulk_create([update_doc], action=BulkActionType.UPSERT)
    except Exception as exc:
        logger.warning(
            "[issue-followup] alert issue_ids ES write failed (retry), alert(%s) issue(%s): %s",
            alert_id,
            issue_id,
            exc,
        )
        AlertDocument.bulk_create([update_doc], action=BulkActionType.UPSERT)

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

    merged_ids = append_issue_id_to_alert_doc(str(alert_id), str(issue_id), alert=alert)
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
