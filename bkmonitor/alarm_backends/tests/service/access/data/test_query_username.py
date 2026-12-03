from types import SimpleNamespace

import pytest

from alarm_backends.service.access.data.processor import AccessDataProcess
from bkmonitor.utils.local import local
from constants.common import DEFAULT_TENANT_ID


@pytest.mark.parametrize(
    ("multi_tenant", "tenants", "expected"),
    [
        (True, ["tenant-a"], "tenant-a"),
        (True, ["tenant-a", "tenant-a"], "tenant-a"),
        (True, ["tenant-a", "tenant-b"], None),
        (True, ["tenant-a", None], None),
        (False, [None, None], DEFAULT_TENANT_ID),
    ],
)
@pytest.mark.parametrize("query_fails", [False, True])
def test_pull_binds_one_identity_and_cleans_up(mocker, settings, multi_tenant, tenants, expected, query_fails):
    settings.ENABLE_MULTI_TENANT_MODE = multi_tenant
    process = AccessDataProcess("query-group")
    process.items = [
        SimpleNamespace(strategy=SimpleNamespace(id=index, config={"bk_tenant_id": tenant} if tenant else {}))
        for index, tenant in enumerate(tenants, 1)
    ]
    process.from_timestamp, process.until_timestamp = 0, 60
    mocker.patch.object(process, "_check_circuit_breaking_before_pull", return_value=False)
    mocker.patch.object(process, "get_query_time_range")
    mocker.patch.object(process, "filter_duplicates")

    def query(_):
        assert local.strategy_id == ",".join(str(i) for i in range(1, len(tenants) + 1))
        assert local.strategy_tenant_id == expected
        if query_fails:
            raise ValueError("query failed")
        return []

    call = mocker.patch.object(process, "query_data", side_effect=query)
    if query_fails:
        with pytest.raises(ValueError, match="query failed"):
            process.pull()
    else:
        process.pull()
    call.assert_called_once()
    assert not hasattr(local, "strategy_tenant_id")
    assert not hasattr(local, "strategy_id")
