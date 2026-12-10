import sys
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from elasticsearch_dsl import Search

from bkmonitor.aiops.incident import document_receipt as receipt

DOC_ID = "1700000000123"
NOTICE = {
    "notice_source": "bkfara",
    "sync_type": "create",
    "bk_tenant_id": "t1",
    "scope_id": "bkcc_2",
    "incident_id": 123,
    "incident_info": {"bk_biz_id": 2},
}


@pytest.fixture
def upstream(monkeypatch):
    row = {
        "id": DOC_ID,
        "incident_id": 123,
        "bk_biz_id": 2,
        "extra_info": {"notice_source": "bkfara", "scope_id": "bkcc_2"},
    }
    response = {"_shards": {"failed": 0}, "hits": {"hits": [{"_id": DOC_ID, "_source": row}]}}
    space = Mock(bk_biz_id=2, bk_tenant_id="t1")
    doc = Mock()
    doc.search.return_value = Search(index="incident-main")
    doc.get.return_value.to_dict.return_value = deepcopy(row)
    queries = []

    def execute(search):
        queries.append(search.to_dict())
        return SimpleNamespace(to_dict=lambda: response)

    monkeypatch.setattr(Search, "execute", execute)
    api = Mock()
    retry = Mock()
    for name, members in (
        ("bkmonitor.documents.incident", {"IncidentDocument": doc}),
        ("core.drf_resource", {"api": api}),
        ("bkm_space.api", {"SpaceApi": SimpleNamespace(get_space_detail=lambda *, bk_biz_id: space)}),
        ("alarm_backends.service.access.tasks", {"retry_incident_document_receipt": retry}),
    ):
        monkeypatch.setitem(sys.modules, name, SimpleNamespace(**members))
    return SimpleNamespace(
        row=row,
        response=response,
        doc=doc,
        api=api.bk_incident.update_incident_detail,
        retry=retry,
        space=space,
        queries=queries,
    )


def test_confirm_exact_detail_and_safe_repeat(upstream):
    for _ in range(2):
        receipt.reconcile_after_notice(deepcopy(NOTICE))
    assert upstream.api.call_count == 2
    upstream.api.assert_called_with(bk_tenant_id="t1", bk_biz_id=2, incident_id=123, monitor_document_id=DOC_ID)
    upstream.doc.get.assert_called_with(DOC_ID, fetch_remote=False)
    filters = upstream.queries[0]["query"]["bool"]["filter"]
    assert {"term": {"incident_id": 123}} in filters and {"term": {"bk_biz_id": 2}} in filters
    upstream.retry.apply_async.assert_not_called()


@pytest.mark.parametrize(
    "key,value",
    [
        ("notice_source", "legacy"),
        ("scope_id", "bkcc_3"),
        ("scope_id", "bcs_2"),
        ("bk_tenant_id", ""),
        ("destination", "someone_else"),
        ("destination", []),
        ("incident_id", True),
        ("incident_info", {"scope_id": "bkcc_10"}),
        ("sync_type", "other"),
    ],
)
def test_old_and_foreign_notices_never_publish(upstream, key, value):
    receipt.reconcile_after_notice({**NOTICE, key: value})
    upstream.api.assert_not_called()
    upstream.doc.search.assert_not_called()
    upstream.retry.apply_async.assert_not_called()


@pytest.mark.parametrize(
    "case",
    [
        "missing",
        "ambiguous",
        "partial",
        "timeout",
        "wrong_id",
        "foreign_source",
        "route_missing",
        "route_scope",
        "route_tenant",
        "tenant",
    ],
)
def test_no_callback_without_authoritative_main_document(upstream, case):
    hits = upstream.response["hits"]["hits"]
    if case == "missing":
        hits.clear()
    elif case == "ambiguous":
        hits.append(deepcopy(hits[0]))
    elif case == "partial":
        upstream.response["_shards"]["failed"] = 1
    elif case == "timeout":
        upstream.response["timed_out"] = True
    elif case == "wrong_id":
        hits[0]["_id"] = "1700000000999"
    elif case == "foreign_source":
        upstream.row["extra_info"]["notice_source"] = "legacy"
    elif case == "route_missing":
        upstream.doc.get.side_effect = LookupError()
    elif case == "route_scope":
        upstream.doc.get.return_value.to_dict.return_value["bk_biz_id"] = 10
    elif case == "route_tenant":
        upstream.doc.get.return_value.to_dict.return_value["extra_info"]["bk_tenant_id"] = "other"
    else:
        upstream.space.bk_tenant_id = "other"
    receipt.reconcile_after_notice(NOTICE)
    upstream.api.assert_not_called()
    upstream.retry.apply_async.assert_called_once_with(args=("t1", 2, 123), countdown=5)


def test_callback_failure_retries_readback_only(upstream):
    upstream.api.side_effect = TimeoutError()
    receipt.reconcile_after_notice(NOTICE)
    upstream.retry.apply_async.assert_called_once_with(args=("t1", 2, 123), countdown=5)
    upstream.api.reset_mock(side_effect=True)
    upstream.doc.get.side_effect = LookupError("deleted before retry")
    with pytest.raises(LookupError):
        receipt.send_confirmed_receipt("t1", 2, 123)
    upstream.api.assert_not_called()
