"""Reconcile a BKFara link without replaying the incident, alerts or notifications."""

import logging
import re

logger = logging.getLogger("action")


def receipt_identity(notice):
    if (
        not isinstance(notice, dict)
        or notice.get("notice_source") != "bkfara"
        or notice.get("sync_type") not in ("create", "update", "diagnosis")
    ):
        return None
    if notice.get("destination", "bkfara_internal") not in ("incident_lifecycle", "bkfara_internal"):
        return None
    if notice.get("incident_stage") == "stage_exp" and notice.get("incident_actions"):
        return None
    tenant, scope = notice.get("bk_tenant_id"), notice.get("scope_id")
    info = notice.get("incident_info")
    if not isinstance(tenant, str) or not tenant.strip() or not isinstance(info, dict):
        return None
    if not isinstance(scope, str) or not re.fullmatch(r"bkcc_[1-9][0-9]{0,9}", scope):
        return None
    biz = scope[5:]
    incident = str(notice.get("incident_id"))
    if (
        info.get("scope_id", scope) != scope
        or str(info.get("bk_biz_id", biz)) != biz
        or not re.fullmatch(r"[1-9][0-9]{0,9}", incident)
    ):
        return None
    return tenant, int(biz), int(incident)


class DocumentNotReady(Exception):
    """A search-visible, unambiguous owning document is not yet available."""


def send_confirmed_receipt(tenant, biz, incident):
    from bkm_space.api import SpaceApi
    from bkmonitor.documents.incident import IncidentDocument
    from core.drf_resource import api

    space = SpaceApi.get_space_detail(bk_biz_id=biz)
    if not space or space.bk_biz_id != biz or space.bk_tenant_id != tenant:
        raise DocumentNotReady("business does not resolve to the requested tenant")
    # Read only main documents; rollover may leave two copies of the SAME ID.
    # Do not let Document.__init__ synthesize an id from incomplete _source.
    response = (
        IncidentDocument.search(all_indices=True)
        .filter("term", incident_id=incident)
        .filter("term", bk_biz_id=biz)
        .source(
            [
                "id",
                "incident_id",
                "bk_biz_id",
                "extra_info.notice_source",
                "extra_info.scope_id",
                "extra_info.bk_tenant_id",
            ]
        )
        .extra(collapse={"field": "id"})
        .sort("-update_time")
        .params(size=2, allow_partial_search_results=False)
        .execute()
        .to_dict()
    )
    hits = response["hits"]["hits"]
    if response.get("timed_out") or response.get("_shards", {}).get("failed") or len(hits) != 1:
        raise DocumentNotReady("missing, ambiguous or incomplete monitor document result")
    row = hits[0]["_source"]
    doc_id = row.get("id")
    if (
        not isinstance(doc_id, str)
        or re.fullmatch(r"[1-9][0-9]{9}" + str(incident), doc_id) is None
        or hits[0]["_id"] != doc_id
    ):
        raise DocumentNotReady("monitor document identity mismatch")
    # Detail navigation reads by long id, not by short id + business. Verify that
    # exact reader as well; do not enrich it with a remote BKFara detail call.
    for data in (row, IncidentDocument.get(doc_id, fetch_remote=False).to_dict()):
        extra = data.get("extra_info") or {}
        if (
            data.get("id") != doc_id
            or str(data.get("incident_id")) != str(incident)
            or str(data.get("bk_biz_id")) != str(biz)
            or extra.get("notice_source") != "bkfara"
            or extra.get("scope_id", f"bkcc_{biz}") != f"bkcc_{biz}"
            or extra.get("bk_tenant_id", tenant) != tenant
        ):
            raise DocumentNotReady("monitor detail ownership mismatch")
    api.bk_incident.update_incident_detail(
        bk_tenant_id=tenant, bk_biz_id=biz, incident_id=incident, monitor_document_id=doc_id
    )


def reconcile_after_notice(notice):
    identity = receipt_identity(notice)
    if identity is None:
        return
    try:
        send_confirmed_receipt(*identity)
    except Exception:
        # ES refresh and remote delivery are independent of prior business effects.
        # Retry only this read + idempotent write, never the original notice.
        try:
            from alarm_backends.service.access.tasks import retry_incident_document_receipt

            retry_incident_document_receipt.apply_async(args=identity, countdown=5)
        except Exception:
            logger.exception(
                "Could not enqueue incident document reconciliation: tenant=%s biz=%s incident=%s", *identity
            )
