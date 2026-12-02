from django.conf import settings

from api.bkdata.default import QueryProfileDataResource


def test_profile_query_uses_configured_full_url(monkeypatch):
    profile_query_url = "https://bkapi.example.com/api/bkbase-query/prod/v3/queryengine/profiling/query_sync/"
    monkeypatch.setattr(settings, "BKDATA_PROFILE_QUERY_API_URL", profile_query_url)

    assert QueryProfileDataResource().get_request_url({}) == profile_query_url


def test_profile_query_falls_back_to_legacy_base_url(monkeypatch):
    monkeypatch.setattr(settings, "BKDATA_PROFILE_QUERY_API_URL", "")
    monkeypatch.setattr(QueryProfileDataResource, "base_url", "https://bkdata.example.com/prod/")

    assert (
        QueryProfileDataResource().get_request_url({}) == "https://bkdata.example.com/prod/v3/queryengine/query_sync/"
    )
