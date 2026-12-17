import json
import logging
import time

from django.conf import settings

from apps.utils.local import get_request_tenant_id
from bk_monitor.api.http import http_get, http_post
from bk_monitor.constants import ErrorEnum
from bk_monitor.exceptions import MonitorReportResultException

logger = logging.getLogger("bk_monitor")


class Client:
    """api请求client"""

    GATEWAY_TIMEOUT = (5, 60)  # 连接、读取超时（秒）

    # 网关资源与旧组件的路径不同，新增接口必须显式指定对应关系。
    GATEWAY_PATHS = {
        "metadata_get_data_id/": "metadata/get_data_id/",
        "metadata_create_data_id/": "metadata/create_data_id/",
        "metadata_modify_data_id/": "metadata/modify_data_id/",
        "metadata_create_event_group/": "metadata/create_event_group/",
        "metadata_create_time_series_group/": "metadata/create_time_series_group/",
        "time_series/unify_query/": "data_query/time_series_unify_query/",
        "get_ts_data/": "data_query/get_ts_data/",
        "save_alarm_strategy/": "alarm_strategy/save/",
        "delete_alarm_strategy/": "alarm_strategy/delete/",
        "save_notice_group/": "legacy/save_notice_group/",
        "delete_notice_group/": "legacy/delete_user_groups/",
    }

    def __init__(self, bk_app_code, bk_app_secret, bk_username, monitor_host=None, report_host=None):
        self._bk_app_code = bk_app_code
        self._bk_app_secret = bk_app_secret
        self._bk_username = bk_username
        self._operator = bk_username
        self._monitor_host = monitor_host
        self._report_host = report_host

    def _call_monitor_api(self, http_func, path, data, timeout=None):
        api_headers = {
            "bk_app_code": self._bk_app_code,
            "bk_app_secret": self._bk_app_secret,
            "bk_username": self._bk_username,
        }
        headers = {"X-Bkapi-Authorization": json.dumps(api_headers)}
        data.update(
            {
                "operator": self._operator,
            }
        )
        host = self._monitor_host
        if settings.ESB_DISABLED:
            host = settings.BK_API_URL_TMPL.format(api_name="bk-monitor").rstrip("/") + "/prod/app/"
            path = self.GATEWAY_PATHS[path]
            headers["X-Bk-Tenant-Id"] = get_request_tenant_id()
            if timeout is None:
                timeout = self.GATEWAY_TIMEOUT
        return self._call_api(http_func, host, path, data, headers, timeout=timeout)

    def _call_api(self, http_func, host, path, data, headers, timeout=None):
        url = f"{host}{path}"

        begin = time.time()

        _data = http_func(url, data, headers=headers, timeout=timeout)

        logger.debug("do http request: method=`%s`, url=`%s`, data=`%s`", http_func.__name__, url, json.dumps(data))
        logger.info(
            "http request took %s ms, method=`%s`, url=`%s`", int((time.time() - begin) * 1000), http_func.__name__, url
        )

        if not _data.get("result"):
            raise MonitorReportResultException(
                ErrorEnum.REQUEST_RESPONSE_CODE_ERROR, _data.get("message", "monitor api fail")
            )
        _d = _data.get("data")

        return _d

    def get_data_id(self, data):
        path = "metadata_get_data_id/"
        return self._call_monitor_api(http_get, path, data)

    def create_data_id(self, data):
        path = "metadata_create_data_id/"
        return self._call_monitor_api(http_post, path, data)

    def modify_data_id(self, data):
        path = "metadata_modify_data_id/"
        return self._call_monitor_api(http_post, path, data)

    def create_event_group(self, data):
        path = "metadata_create_event_group/"
        return self._call_monitor_api(http_post, path, data)

    def create_time_series_group(self, data):
        path = "metadata_create_time_series_group/"
        return self._call_monitor_api(http_post, path, data)

    def custom_report(self, data):
        path = "v2/push/"
        if not self._report_host.rstrip("/"):
            return
        return self._call_api(http_post, self._report_host, path, data, {}, timeout=None)

    def save_alarm_strategy(self, data):
        path = "save_alarm_strategy/"
        return self._call_monitor_api(http_post, path, data)

    def delete_alarm_strategy(self, data):
        path = "delete_alarm_strategy/"
        return self._call_monitor_api(http_post, path, data)

    def delete_notice_group(self, data):
        path = "delete_notice_group/"
        return self._call_monitor_api(http_post, path, data)

    def save_notice_group(self, data):
        path = "save_notice_group/"
        return self._call_monitor_api(http_post, path, data)

    def get_ts_data(self, data):
        path = "get_ts_data/"
        return self._call_monitor_api(http_post, path, data)

    def unify_query(self, data):
        path = "time_series/unify_query/"
        return self._call_monitor_api(http_post, path, data)
