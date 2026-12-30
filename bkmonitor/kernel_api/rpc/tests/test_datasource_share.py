"""DataSource 共享的 Admin RPC 契约。"""

import pytest
from rest_framework.exceptions import ValidationError

from core.drf_resource.exceptions import CustomException
from kernel_api.resource.kernel_rpc import KernelRPCResource
from kernel_api.rpc.functions.admin import datasource
from metadata.models import DataSource


def call(operation, **params):
    return KernelRPCResource().perform_request({"func_name": f"admin.datasource.{operation}", "params": params})[
        "result"
    ]


def test_namespace_list(mocker):
    projects = [
        {"metadata": {"name": name}, "spec": {field: biz}}
        for name, field, biz in [
            ("z", "bkBizId", 1),
            ("a", "bk_biz_id", "1"),
            ("a", "bkBizId", 1),
            ("other", "bkBizId", 2),
            ("bkmonitor", "bkBizId", 1),
            ("bklog", "bkBizId", 1),
        ]
    ]
    fetch = mocker.patch.object(datasource, "list_bkbase_namespaces", return_value=projects)
    result = call("namespace_list", bk_tenant_id="demo", bk_biz_id=1, page=2, page_size=1)
    fetch.assert_called_once_with("demo")
    assert result["meta"]["safety_level"] == "read"
    assert result["data"] == {"items": [{"namespace": "z", "bk_biz_id": 1}], "page": 2, "page_size": 1, "total": 2}


@pytest.fixture
def params():
    return dict(bk_tenant_id="demo", bk_data_id=1, bk_biz_id=2, target_namespace="shared")


def test_share(mocker, params):
    project = mocker.patch.object(datasource.api.bkdata, "get_namespace", return_value={"spec": {"bkBizId": "2"}})
    source = DataSource(bk_data_id=1, bk_tenant_id="demo")
    get = mocker.patch.object(DataSource.objects, "get", return_value=source)
    expected = {"bk_data_id": 1, "name": "src", "target_namespace": "shared"}
    apply = mocker.patch.object(source, "apply_to_namespace", return_value=expected)
    result = call("share", **params)
    project.assert_called_once_with(bk_tenant_id="demo", name="shared")
    get.assert_called_once_with(bk_tenant_id="demo", bk_data_id=1)
    apply.assert_called_once_with(target_namespace="shared", bk_biz_id=2, alias=None, description=None)
    assert result["data"] == expected
    assert result["meta"]["safety_level"] == "write"


@pytest.mark.parametrize("project", [None, {"spec": {}}, {"spec": {"bk_biz_id": 3}}])
def test_reject_wrong_business(mocker, params, project):
    mocker.patch.object(datasource.api.bkdata, "get_namespace", return_value=project)
    apply = mocker.patch.object(DataSource, "apply_to_namespace")
    with pytest.raises(CustomException, match="不属于"):
        call("share", **params)
    apply.assert_not_called()


@pytest.mark.parametrize(
    "field,value",
    [
        ("bk_data_id", 0),
        ("bk_biz_id", -1),
        ("bk_biz_id", None),
        ("bk_biz_id", "x"),
        ("target_namespace", 1),
        ("target_namespace", " "),
        ("target_namespace", "x" * 65),
        ("target_namespace", "bklog"),
        ("target_namespace", "bkmonitor"),
        ("target_namespace", "../x"),
    ],
)
def test_invalid_params(mocker, params, field, value):
    get = mocker.patch.object(datasource.api.bkdata, "get_namespace")
    params[field] = value
    with pytest.raises(ValidationError):
        call("share", **params)
    get.assert_not_called()


@pytest.mark.django_db(databases="__all__")
def test_share_only_uses_source_in_target_tenant(mocker, params):
    mocker.patch.object(datasource.api.bkdata, "get_namespace", return_value={"spec": {"bk_biz_id": 2}})
    source = DataSource.objects.create(
        bk_tenant_id="other", data_name="synthetic", mq_cluster_id=1, mq_config_id=1, is_custom_source=True
    )
    params["bk_data_id"] = source.pk
    apply = mocker.patch.object(DataSource, "apply_to_namespace")
    with pytest.raises(CustomException, match="数据源不存在"):
        call("share", **params)
    apply.assert_not_called()


@pytest.mark.parametrize("biz_id", [None, 0, "bad"])
def test_invalid_namespace_list_business(mocker, biz_id):
    fetch = mocker.patch.object(datasource, "list_bkbase_namespaces")
    with pytest.raises(ValidationError):
        call("namespace_list", bk_tenant_id="demo", bk_biz_id=biz_id)
    fetch.assert_not_called()
