"""独立 DataSource 登记不参与采集链路同步或空链路迁移。"""

import pytest

from metadata import models
from metadata.models.data_link.constants import DataLinkKind
from metadata.task.bkbase import _reconcile_data_link_components


@pytest.mark.django_db(databases="__all__")
def test_sync_only_managed_dataid_namespaces(mocker):
    for namespace in ("bkmonitor", "bklog", "shared"):
        models.DataIdConfig.objects.create(
            namespace=namespace, name=f"source_{namespace}", bk_biz_id=2, bk_data_id=960001
        )
    models.DataBusConfig.objects.create(namespace="shared", name="shared_bus", bk_biz_id=2)
    mocker.patch(
        "metadata.task.bkbase.COMPONENT_CLASS_MAP",
        {
            DataLinkKind.DATAID.value: models.DataIdConfig,
            DataLinkKind.DATABUS.value: models.DataBusConfig,
        },
    )
    mocker.patch("metadata.task.bkbase._get_data_link_discovery_tenant_ids", return_value=set())
    request = mocker.patch("metadata.task.bkbase.api.bkdata.list_data_link", return_value=[])
    mocker.patch("metadata.task.bkbase.api.bkdata.list_databus_for_refresh", new=request)
    _reconcile_data_link_components()
    assert {(c.kwargs["kind"], c.kwargs["namespace"]) for c in request.call_args_list} == {
        ("dataids", "bkmonitor"),
        ("dataids", "bklog"),
        ("databuses", "shared"),
    }
