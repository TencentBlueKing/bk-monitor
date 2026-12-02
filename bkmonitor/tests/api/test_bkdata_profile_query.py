from api.bkdata.default import QueryDataResource, QueryProfileDataResource


def test_profile_query_uses_dedicated_action():
    assert QueryDataResource.action == "/v3/queryengine/query_sync/"
    assert QueryProfileDataResource.action == "/v3/queryengine/profiling/query_sync/"


def test_profile_query_appends_action_to_base_url(monkeypatch):
    monkeypatch.setattr(QueryProfileDataResource, "base_url", "https://bkdata.example.com/prod/")

    assert (
        QueryProfileDataResource().get_request_url({})
        == "https://bkdata.example.com/prod/v3/queryengine/profiling/query_sync/"
    )
