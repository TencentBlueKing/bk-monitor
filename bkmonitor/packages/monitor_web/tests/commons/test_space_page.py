from types import SimpleNamespace
from unittest.mock import Mock
import re

import pytest
from django.urls import resolve
from rest_framework.exceptions import ValidationError
from rest_framework.test import APIRequestFactory, force_authenticate

from bkmonitor.iam.space_page import SpacePageAccess, prepare_space_page_access
from bkmonitor.space import space_api
from bkmonitor.space.pinyin import pinyin_search_patterns
from iam_engine.core.config import AuthMode
from iam_engine.core.types import AuthorizedResourceScope
from iam_engine.exceptions import ProviderUnavailable
from monitor_web.commons.biz import resources
from monitor_web.commons.biz import space_page
from monitor_web.commons.biz.space_page import search_space_page


def space(pk, name):
    return dict(
        id=pk,
        space_type_id="bkci",
        space_id=f"project-{pk}",
        space_name=name,
        space_code="",
        type_name="研发项目",
        bk_biz_id=-pk,
        space_uid=f"bkci__project-{pk}",
    )


@pytest.fixture
def directory(mocker):
    rows = {}
    mocker.patch.object(resources.SpaceApi, "read_space_page_types", return_value={"bkci": "研发项目"})

    def selected(tenant, ids, kind, after, uids):
        return [
            r
            for r in rows.values()
            if r["id"] > after and (ids is None or str(r["bk_biz_id"]) in ids) and (not uids or r["space_uid"] in uids)
        ]

    def keys(tenant, ids, kind, after, *, type_names, space_uids=None, text_filter="", search_pinyin=False, **kwargs):
        for row in selected(tenant, ids, kind, after, space_uids):
            yield tuple(row[k] for k in ("id", "space_type_id", "space_id", "space_name", "space_code", "type_name"))

    def page(tenant, ids, kind, after, limit, *, type_names, space_uids=None, row_ids=None):
        return [r for r in selected(tenant, ids, kind, after, space_uids) if row_ids is None or r["id"] in row_ids][
            :limit
        ]

    search = mocker.patch.object(resources.SpaceApi, "iter_space_search_keys", side_effect=keys)
    hydrate = mocker.patch.object(resources.SpaceApi, "read_space_page_candidates", side_effect=page)
    return rows, search, hydrate


def query(access=None, *, username="alice", **options):
    return search_space_page(
        "tenant", username, {"query": "", "type": "", "page_size": 2, **options}, access or SpacePageAccess(None)
    )


@pytest.mark.parametrize("term", ["蓝鲸", "lanjing", "lj"])
def test_exact_then_partial_order_cursor_and_search_projections(directory, term):
    rows, keys, hydrate = directory
    rows.update({i: r for i, r in enumerate([space(1, "蓝鲸平台"), space(2, "蓝鲸"), space(3, "蓝鲸服务")], 1)})
    first = query(query=term, page_size=1)
    second = query(query=term, page_size=1, cursor=first["next_cursor"])
    third = query(query=term, page_size=1, cursor=second["next_cursor"])
    assert [p["items"][0]["id"] for p in [first, second, third]] == [2, 1, 3]
    assert third["next_cursor"] is None
    assert [call.kwargs["exact"] for call in keys.call_args_list] == [True, False]
    assert all(c.kwargs["row_ids"] for c in hydrate.call_args_list)


@pytest.mark.parametrize(
    "term,expected",
    [
        ("100", [100, 1001, -5, -9]),
        ("#100", [100, -5, -9]),
        ("10", [10, 1001, 100, -5, -9]),
        ("#10", [10, -5, -9]),
        ("-71", []),
        ("-7100", [-7100]),
        ("bkci__identifier", [-7]),
        ("bkci__ident", []),
        ("public-fallback", [-8]),
        ("hidden-code", []),
    ],
)
def test_search_only_matches_visible_identifiers_or_explicit_directory_ids(directory, term, expected):
    rows, _, _ = directory
    # The directory primary key and the number shown in a business selector are independent.
    for pk, biz_id in ((1, 1001), (2, 100), (3, 10), (100, 61)):
        rows[pk] = dict(space(pk, "业务"), space_type_id="bkcc", space_id=str(biz_id), bk_biz_id=biz_id)
    rows[5] = space(5, "工单 #100")
    rows[7] = dict(space(7, "研发"), space_id="identifier", space_code="hidden-code")
    rows[8] = dict(space(8, "研发"), space_id="", space_code="public-fallback")
    rows[9] = dict(space(9, "集成"), space_id="release-#100")
    rows[7100] = dict(space(7100, "构建"), space_id="build")
    result = query(query=term, page_size=20)
    assert [row["bk_biz_id"] for row in result["items"]] == expected
    assert result["next_cursor"] is None


@pytest.mark.parametrize(
    "term,scope,expected",
    [
        ("#100", SpacePageAccess(None), [100, 61, -2, -3]),
        ("#100", SpacePageAccess(frozenset({"61", "-2", "-3"})), [61, -2, -3]),
        ("#100", SpacePageAccess(matches_policy=lambda key: key in {"100", "-3"}), [100, -3]),
        ("100", SpacePageAccess(None), [100, 61, -2, -3]),
        ("单号", SpacePageAccess(None), [-3]),
    ],
)
def test_formatted_id_precedes_literal_matches_across_pages(directory, term, scope, expected):
    rows, _, hydrate = directory
    rows[1] = dict(space(1, "#100"), space_type_id="bkcc", space_id="61", bk_biz_id=61)
    rows[2] = dict(space(2, "研发"), space_id="#100")
    rows[3] = space(3, "单号 #100")
    rows[200] = dict(space(200, "业务"), space_type_id="bkcc", space_id="100", bk_biz_id=100)
    result = query(scope, query=term, page_size=1)
    for i, biz_id in enumerate(expected):
        assert [row["bk_biz_id"] for row in result["items"]] == [biz_id]
        if i + 1 < len(expected):
            assert result["next_cursor"]
            result = query(scope, query=term, page_size=1, cursor=result["next_cursor"])
    assert result["next_cursor"] is None
    point_reads = [call.args[1] for call in hydrate.call_args_list if "row_ids" not in call.kwargs]
    assert point_reads == ([{"100"}] if term == "#100" and scope.allows("100") else [])


def test_resume_exact_homonyms_from_before_and_after_formatted_id_promotion(directory):
    rows, _, _ = directory
    rows.update({i: space(i, "#100") for i in range(1, 13)})
    rows[200] = dict(space(200, "业务"), space_type_id="bkcc", space_id="100", bk_biz_id=100)
    first = query(query="#100", page_size=1)
    assert [row["bk_biz_id"] for row in first["items"]] == [100]
    owner, _, _ = space_page.signing.loads(first["next_cursor"], salt=space_page.CURSOR_SALT)
    # The previous reader emitted pk=1, buffered the other three exact matches and stopped before pk=5.
    previous_cursor = space_page.signing.dumps([owner, [(0, 2), (0, 3), (0, 4)], (0, 4)], salt=space_page.CURSOR_SALT)
    for cursor, expected in (
        (first["next_cursor"], list(range(-1, -13, -1))),
        (previous_cursor, [*range(-2, -13, -1), 100]),
    ):
        returned = []
        while cursor:
            page = query(query="#100", page_size=1, cursor=cursor)
            returned.extend(row["bk_biz_id"] for row in page["items"])
            cursor = page["next_cursor"]
        assert returned == expected


def test_cursor_rechecks_current_access_and_names_and_is_query_bound(directory):
    rows, _, _ = directory
    rows.update({i: space(i, "目标") for i in range(1, 5)})
    first = query(query="目标", page_size=1)
    rows[3]["space_name"] = "已更名"
    answer = query(SpacePageAccess(frozenset({"-1", "-3", "-4"})), query="目标", cursor=first["next_cursor"])
    assert [r["id"] for r in answer["items"]] == [4]
    assert answer["next_cursor"] is None
    for changes in [{"username": "bob"}, {"query": "已更名"}, {"type": "bkci"}, {"bk_biz_ids": {"-1"}}]:
        with pytest.raises(ValidationError):
            query(**{"query": "目标", **changes}, cursor=first["next_cursor"])
    with pytest.raises(ValidationError):
        query(cursor=first["next_cursor"] + "x")


def test_no_query_paginates_after_permission_and_filters_restore_ids(directory):
    rows, keys, _ = directory
    rows.update({i: space(i, "名字") for i in range(1, 305)})
    scope = SpacePageAccess(matches_policy=lambda key: int(key) % 100 == 0)
    first = query(scope)
    second = query(scope, cursor=first["next_cursor"])
    assert [r["bk_biz_id"] for r in first["items"] + second["items"]] == [-100, -200, -300]
    assert second["next_cursor"] is None
    keys.assert_not_called()
    assert [r["id"] for r in query(scope, bk_biz_ids={"-200", "-201"})["items"]] == [200]
    assert [r["id"] for r in query(scope, space_uids={"bkci__project-200", "bkci__project-201"})["items"]] == [200]


def test_many_matches_continue_across_window_boundary_without_duplicates(directory):
    rows, _, _ = directory
    rows.update({i: space(i, "蓝鲸" if i % 3 == 0 else "蓝鲸项目") for i in range(1, 194)})
    ids, cursor = [], None
    while True:
        page = query(query="蓝鲸", page_size=16, cursor=cursor)
        ids.extend(row["id"] for row in page["items"])
        cursor = page["next_cursor"]
        if cursor is None:
            break
    assert ids == sorted(rows, key=lambda pk: (pk % 3 != 0, pk))


def test_large_partial_range_reads_one_small_window_after_tail_exact_match(mocker):
    total = 132_338
    yielded = []
    calls = []
    mocker.patch.object(resources.SpaceApi, "read_space_page_types", return_value={"bkci": "项目"})

    def row(pk):
        return space(pk, "匹配" if pk == total else f"匹配项目-{pk}")

    def keys(tenant, ids, kind, after, *, exact, window, **kwargs):
        calls.append((exact, after, window))
        candidates = [total] if exact else range(after + 1, total + 1)
        for pk in candidates:
            if pk > after:
                yielded.append(pk)
                yield (pk, "bkci", f"project-{pk}", row(pk)["space_name"], "", "项目")

    mocker.patch.object(resources.SpaceApi, "iter_space_search_keys", side_effect=keys)
    mocker.patch.object(
        resources.SpaceApi,
        "read_space_page_candidates",
        side_effect=lambda *args, row_ids, **kwargs: [row(pk) for pk in row_ids],
    )
    cursor = None
    found = []
    for _ in range(5):
        page = query(query="匹配", page_size=20, cursor=cursor)
        found.extend(r["id"] for r in page["items"])
        cursor = page["next_cursor"]
    assert found == [total, *range(1, 100)]
    assert calls[0] == (True, 0, 81)
    assert calls[1] == (False, 0, 81)
    assert len(calls) == 3 and calls[2][0] is False and calls[2][1] > 0
    assert len(yielded) <= 164


def test_scan_limit_keeps_cursor_before_releasing_partial_matches(directory, monkeypatch):
    monkeypatch.setattr(space_page, "SEARCH_CANDIDATE_LIMIT", 4)
    rows, _, _ = directory
    rows.update({i: space(i, "目标" if i >= 10 else "目标项目") for i in range(1, 13)})
    access = SpacePageAccess(matches_policy=lambda key: key != "-11")
    page = query(access, query="目标", page_size=2)
    assert page["items"] == [] and page["next_cursor"]
    ids = []
    while page["next_cursor"]:
        page = query(access, query="目标", page_size=2, cursor=page["next_cursor"])
        ids.extend(row["id"] for row in page["items"])
    assert ids == [10, 12, *range(1, 10)]


@pytest.mark.parametrize(
    "params",
    [
        {"page_size": 101},
        {"bk_biz_ids": "1,not-numeric"},
        {"space_uids": "bad"},
        {"bk_biz_ids": "1", "space_uids": "bkci__a"},
        {"show_all": True},
        {"bk_biz_ids": ",".join(map(str, range(101)))},
    ],
)
def test_page_parameters_reject_invalid_inputs(params):
    serial = resources.ListSpacesResource.RequestSerializer(data={"bk_tenant_id": "tenant", "mode": "page", **params})
    assert not serial.is_valid()


@pytest.mark.parametrize("mode", [AuthMode.V3, AuthMode.V4, AuthMode.UNION])
def test_finite_grants_use_each_selected_provider_once(mode):
    perm = Mock(username="alice", bk_tenant_id="tenant")
    perm.mode_provider.get_mode.return_value = mode
    v3, v4 = Mock(), Mock()
    v3.query_policy.return_value = {"op": "in", "field": "space.id", "value": ["4", "-5", 8]}
    v4.list_authorized_resources.return_value = AuthorizedResourceScope.concrete("space", {"9"}, provider_name="v4")
    perm.get_provider.side_effect = lambda k: {"v3": v3, "v4": v4}[k]
    access = prepare_space_page_access(perm)
    assert access.ids == {"v3": {"4", "-5"}, "v4": {"9"}, "union": {"4", "-5", "9"}}[mode.value]
    assert not access.allows("8")
    assert v3.query_policy.call_count == int(mode is not AuthMode.V4)
    assert v4.list_authorized_resources.call_count == int(mode is not AuthMode.V3)


def test_complex_policy_uses_sdk_once_and_union_failures_remain_visible(directory):
    rows, _, _ = directory
    rows.update({i: space(i, "x") for i in range(1, 6)})
    perm = Mock(username="alice", bk_tenant_id="tenant")
    perm.mode_provider.get_mode.return_value = AuthMode.UNION
    v3, v4 = Mock(), Mock()
    perm.get_provider.side_effect = lambda k: {"v3": v3, "v4": v4}[k]
    v3.query_policy.return_value = {
        "op": "OR",
        "content": [{"op": "eq", "field": "space.id", "value": "-2"}, {"op": "eq", "field": "space.id", "value": "-4"}],
    }
    v4.list_authorized_resources.side_effect = RuntimeError("unavailable")
    access = prepare_space_page_access(perm)
    assert [r["id"] for r in query(access)["items"]] == [2, 4]
    assert query(access)["partial"] is True
    v3.query_policy.assert_called_once()
    with pytest.raises(ProviderUnavailable):
        query(access, bk_biz_ids={"-5"})
    v3.query_policy.side_effect = RuntimeError("unavailable")
    with pytest.raises(ProviderUnavailable):
        prepare_space_page_access(perm)


@pytest.mark.parametrize("external", [False, True])
def test_public_get_restores_only_visible_rows_with_the_request_identity(directory, mocker, external):
    rows, _, _ = directory
    rows.update({i: space(i, "业务") for i in range(1, 5)})
    mocker.patch.object(
        resources, "get_request", return_value=SimpleNamespace(external_user="guest" if external else None)
    )
    mocker.patch.object(resources, "get_request_username", return_value="signed-in")
    mocker.patch("bkmonitor.utils.serializers.get_request_tenant_id", return_value="tenant")
    permission = mocker.patch.object(resources, "Permission")
    access = mocker.patch.object(
        resources, "prepare_space_page_access", return_value=SpacePageAccess(frozenset({"-2"}))
    )
    grants = mocker.patch.object(resources.ListSpacesResource, "external_permissions")
    grants.return_value.values_list.return_value.distinct.return_value = [-4]
    route = "/rest/v2/commons/list_spaces/"
    request = APIRequestFactory().get(route, {"mode": "page", "bk_biz_ids": "-1,-2,-4", "bk_tenant_id": "other"})
    force_authenticate(request, user=mocker.Mock(is_authenticated=True))
    response = resolve(route).func(request)
    response.render()
    assert response.status_code == 200
    assert response.data == {"items": [rows[4 if external else 2]], "next_cursor": None}
    if external:
        access.assert_not_called()
        grants.assert_called_once_with("guest")
    else:
        permission.assert_called_once_with(username="signed-in", bk_tenant_id="tenant")
        grants.assert_not_called()


@pytest.mark.parametrize("name,term", [("重庆", "chongqing"), ("重庆", "cq"), ("银行", "yinhang"), ("A蓝鲸", "alj")])
def test_phonetic_prefilter_keeps_polyphones_initials_and_mixed_names(name, term):
    assert all(re.search(pattern, name, re.I) for pattern in pinyin_search_patterns(term))


@pytest.mark.parametrize(
    "name,terms",
    [
        ("重庆", ["zhongqing", "zq", "chongqing", "cq"]),
        ("银行", ["yinxing", "yx", "yinhang", "yh"]),
        ("音乐", ["yinlao", "yl", "yinyue", "yy"]),
        ("ABC蓝鲸2026", ["abclanjing2026", "abclj2026"]),
    ],
)
def test_search_accepts_original_selector_and_contextual_readings(directory, name, terms):
    rows, _, _ = directory
    rows[1] = space(1, name)
    for term in terms:
        assert all(re.search(pattern, name, re.I) for pattern in pinyin_search_patterns(term))
        assert query(query=term)["items"] == [rows[1]]


@pytest.mark.parametrize(
    "query_text,ordered",
    [
        ("lanjing", [2, 3, 1]),
        ("lj", [2, 3, 1]),
        ("蓝,鲸", [2, 1, 3]),
        ("蓝，鲸", [4]),
        ("lan，jing", [4]),
        ("l，j", [4]),
        ("蓝鲸", []),
    ],
)
def test_phonetic_search_ignores_ascii_commas_only_in_the_reading(directory, query_text, ordered):
    rows, _, _ = directory
    for pk, name in enumerate(("蓝,鲸服务", "蓝,鲸", ",,蓝,鲸,", "蓝，鲸"), 1):
        rows[pk] = space(pk, name)
    result = query(query=query_text, page_size=10)
    assert [r["id"] for r in result["items"]] == ordered


def test_latin_text_with_other_unicode_punctuation_keeps_literal_search(directory):
    rows, search, _ = directory
    rows[1] = space(1, "build v1。2")
    assert query(query="v1。2")["items"] == [rows[1]]
    assert all(not call.kwargs["search_pinyin"] for call in search.call_args_list)


@pytest.mark.parametrize("version", [(5, 7), (8, 0)])
@pytest.mark.parametrize("exact", [False, True])
def test_legacy_mysql_keeps_complete_phonetic_candidates(mocker, version, exact):
    conn = mocker.MagicMock(mysql_version=version, mysql_is_mariadb=False)
    cursor = conn.cursor.return_value.__enter__.return_value
    cursor.fetchall.return_value = [(4, "bkci", "project", "蓝鲸", "")]
    mocker.patch.object(space_api, "connections", {"monitor_api": conn})
    result = list(
        space_api.InjectSpaceApi.iter_space_search_keys(
            "tenant",
            None,
            "",
            0,
            type_names={"bkci": "研发项目"},
            text_filter="lj",
            search_pinyin=True,
            exact=exact,
        )
    )
    sql, _ = cursor.execute.call_args.args
    assert "REGEXP" in sql
    assert ("REGEXP UNHEX(%s)" in sql) == (version < (8, 0))
    assert ("USING utf8mb4) COLLATE utf8mb4_bin REGEXP %s" in sql) == (version >= (8, 0))
    assert ("LOCATE" in sql) != exact
    assert ("LOWER(s.space_name) = %s" in sql) == exact
    assert ("CHAR_LENGTH(REPLACE(s.space_name, ',', ''))" in sql) == exact
    assert ("TRIM(LEADING ',' FROM s.space_name)" in sql and "TRIM(TRAILING ',' FROM s.space_name)" in sql) == exact
    assert result == [(4, "bkci", "project", "蓝鲸", "", "研发项目")]


def test_demo_bookmarks_stay_in_the_visible_id_filter(settings):
    settings.DEMO_BIZ_ID = 7
    serial = resources.ListSpacesResource.RequestSerializer(
        data={"mode": "page", "bk_tenant_id": "tenant", "bk_biz_ids": "9", "include_demo": 1}
    )
    assert serial.is_valid(), serial.errors
    assert serial.validated_data["bk_biz_ids"] == {"7", "9"}


def test_large_finite_grants_stay_in_sql_and_merge_in_global_keyset_order(mocker):
    def select(conditions, params, *, limit, type_names, seek):
        assert any("s.space_id IN" in clause for clause in conditions)
        assert not seek
        pk = sorted(int(value) for value in params if isinstance(value, str) and value.isdecimal())
        return [{"id": value, "bk_biz_id": value} for value in pk if value > params[1]][:limit]

    read = mocker.patch.object(space_api.InjectSpaceApi, "_read_space_rows", side_effect=select)
    grants = frozenset(str(i) for i in range(130001, 132002))
    options = {"type_names": {"bkcc": "业务"}}
    first = space_api.InjectSpaceApi.read_space_page_candidates("tenant", grants, "", 0, 21, **options)
    second = space_api.InjectSpaceApi.read_space_page_candidates("tenant", grants, "", first[19]["id"], 21, **options)
    assert [row["id"] for row in first] == list(range(130001, 130022))
    assert [row["id"] for row in second] == list(range(130021, 130042))
    assert read.call_count == 4
