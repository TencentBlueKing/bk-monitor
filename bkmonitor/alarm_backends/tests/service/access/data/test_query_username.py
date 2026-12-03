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
def test_pull_binds_one_identity_and_cleans_up_on_query_error(mocker, settings, multi_tenant, tenants, expected):
    settings.ENABLE_MULTI_TENANT_MODE = multi_tenant
    process = AccessDataProcess("query-group")
    process.items = [
        SimpleNamespace(strategy=SimpleNamespace(id=index, config={"bk_tenant_id": tenant} if tenant else {}))
        for index, tenant in enumerate(tenants, 1)
    ]
    process.from_timestamp, process.until_timestamp = 0, 60
    mocker.patch.object(process, "_check_circuit_breaking_before_pull", return_value=False)
    mocker.patch.object(process, "get_query_time_range")

    def query(_):
        assert local.strategy_id == ",".join(str(i) for i in range(1, len(tenants) + 1))
        assert local.strategy_tenant_id == expected
        raise ValueError("query failed")

    call = mocker.patch.object(process, "query_data", side_effect=query)
    with pytest.raises(ValueError, match="query failed"):
        process.pull()
    call.assert_called_once()
    assert not hasattr(local, "strategy_tenant_id")
    assert not hasattr(local, "strategy_id")


def test_refresh_targets_only_tenants_with_strategies(mocker):
    from alarm_backends.core.cache.strategy import StrategyCacheManager
    from api.unify_query.query_user import _strategy_tenants
    from bkm_space.api import SpaceApi

    mocker.patch.object(StrategyCacheManager, "get_all_bk_biz_ids", return_value=[1, -2, 3])
    mocker.patch.object(
        SpaceApi,
        "list_spaces_dict",
        return_value=[
            {"bk_biz_id": 1, "bk_tenant_id": "tenant-a"},
            {"bk_biz_id": -2, "bk_tenant_id": "tenant-a"},
            {"bk_biz_id": 3, "bk_tenant_id": None},
            {"bk_biz_id": 4, "bk_tenant_id": "unused"},
        ],
    )
    assert _strategy_tenants() == {"tenant-a"}
