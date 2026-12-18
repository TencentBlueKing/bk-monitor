import logging
from abc import ABC
from typing import Any, ClassVar, cast

import requests
from typing_extensions import override

from bk_monitor_base.infras.third_party_api.api_client import BkApiClient

logger = logging.getLogger(__name__)


class BKPAASClient(BkApiClient, ABC):
    abstract_class: ClassVar[bool] = True

    module_name: ClassVar[str] = "bk_paas"
    esb_base_url: ClassVar[str] = "api/c/compapi/v2/bk_paas"
    apigw_base_url: ClassVar[str] = ""

    @override
    def handle_response(self, response: requests.Response) -> Any:
        """直连 PaaS 网关时兼容裸数组，保留原有的 HTTP 和业务错误检查。"""
        result = super().handle_response(response)
        if not self.config.blueking.esb_enabled and isinstance(result, list):
            return cast(list[Any], result)
        return result.get("data")


class GetAppClusterNamespace(BKPAASClient):
    """获取项目下的集群信息"""

    action: ClassVar[str] = "get_app_cluster_namespace"
    method: ClassVar[str] = "GET"

    esb_path: ClassVar[str] = "system/bkapps/applications/{app_code}/cluster_namespaces/"
    apigw_path: ClassVar[str] = ""

    @override
    def _get_api_url(self, params: dict[str, Any]) -> str:
        """仅显式禁用 ESB 时切换，保留缺省开关下已有的单、多租户选路。"""
        config = self.config.blueking
        if config.esb_enabled:
            return super()._get_api_url(params)

        module = config.api_configs.get(self.module_name)
        base = (module and module.custom_api_url) or config.paasv3_apigw_base_url
        if not base:
            template = config.api_url_template or self.bk_api_url.rstrip("/") + "/api/{api_name}"
            base = template.format(api_name="bkpaas3").rstrip("/") + "/prod"
        path = self._format_path(self.esb_path, self.esb_path_keys, params)
        return f"{str(base).rstrip('/')}/{path}"


get_app_cluster_namespace_client = GetAppClusterNamespace()
