from api.bkdata.default import QueryDataResource, QueryProfileDataResource


def test_profile_query_uses_dedicated_action():
    assert QueryDataResource.action == "/v3/queryengine/query_sync/"
    assert QueryProfileDataResource.action == "/v3/queryengine/profiling/query_sync/"


def test_profile_query_reuses_query_base_url(monkeypatch):
    monkeypatch.setattr(QueryDataResource, "base_url", "https://bkdata.example.com/prod/")

    assert "base_url" not in QueryProfileDataResource.__dict__
    assert (
        QueryProfileDataResource().get_request_url({})
        == "https://bkdata.example.com/prod/v3/queryengine/profiling/query_sync/"
    )
