"""
Tencent is pleased to support the open source community by making BK-LOG 蓝鲸日志平台 available.
Copyright (C) 2021 THL A29 Limited, a Tencent company.  All rights reserved.
BK-LOG 蓝鲸日志平台 is licensed under the MIT License.
License for BK-LOG 蓝鲸日志平台:
--------------------------------------------------------------------
Permission is hereby granted, free of charge, to any person obtaining a copy of this software and associated
documentation files (the "Software"), to deal in the Software without restriction, including without limitation
the rights to use, copy, modify, merge, publish, distribute, sublicense, and/or sell copies of the Software,
and to permit persons to whom the Software is furnished to do so, subject to the following conditions:
The above copyright notice and this permission notice shall be included in all copies or substantial
portions of the Software.
THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED, INCLUDING BUT NOT
LIMITED TO THE WARRANTIES OF MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN
NO EVENT SHALL THE AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY,
WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM, OUT OF OR IN CONNECTION WITH THE
SOFTWARE OR THE USE OR OTHER DEALINGS IN THE SOFTWARE.
We undertake not to change the open source license (MIT license) applicable to the current version of
the project delivered to anyone in the future.
"""

import json
from dataclasses import dataclass
from typing import Any

from django.conf import settings
from django.http import Http404
from django.shortcuts import get_object_or_404
from rest_framework.exceptions import PermissionDenied

from apps.api import BkDataMetaApi, BkDataQueryApi
from apps.api.modules.utils import result_table_id_to_bk_biz_id, update_bkdata_auth_info
from apps.constants import ApiTokenAuthType
from apps.feature_toggle.handlers.toggle import FeatureToggleObject
from apps.feature_toggle.models import FeatureToggle
from apps.feature_toggle.plugins.constants import GRAFANA_CUSTOM_ES_DATASOURCE
from apps.log_commons.models import ApiAuthToken
from apps.log_esquery.esquery.client.QueryClient import QueryClient
from apps.log_esquery.esquery.client.QueryClientBkData import QueryClientBkData
from apps.log_esquery.esquery.client.QueryClientEs import QueryClientEs
from apps.log_esquery.esquery.client.QueryClientLog import QueryClientLog
from apps.log_esquery.utils.es_client import (
    adapt_es_query_body,
    needs_es_query_body_adaptation,
    normalize_calendar_only_fixed_intervals,
    parse_es_version,
)
from apps.log_search.constants import DEFAULT_TIME_FIELD
from apps.log_search.models import LogIndexSet, Scenario, Space
from apps.utils.cache import cache_five_minute
from apps.utils.log import logger
from apps.utils.thread import MultiExecuteFunc
from bk_dataview.grafana.provisioning import Datasource
from bkm_space.utils import bk_biz_id_to_space_uid
import builtins


@dataclass
class CustomIndexSetESDataSource:
    """可以转换成Grafana DataSource的索引集"""

    space_uid: str = ""
    index_set_id: int = 0
    index_set_name: str = ""
    time_field: str = DEFAULT_TIME_FIELD
    token: str = ""

    @classmethod
    def get_token(cls, space_uid: str):
        """获取token"""
        token_obj, __ = ApiAuthToken.objects.get_or_create(
            space_uid=space_uid, type=ApiTokenAuthType.GRAFANA.value, params={}
        )
        return token_obj.token

    @classmethod
    def list(cls, space_uid: str) -> list["CustomIndexSetESDataSource"]:
        """获取列表"""
        token = cls.get_token(space_uid=space_uid)
        index_sets: list[CustomIndexSetESDataSource] = []
        index_set_objs = LogIndexSet.objects.filter(space_uid=space_uid).iterator()
        for index_set_obj in index_set_objs:
            indexes: list[dict[str, Any]] = index_set_obj.indexes
            if not indexes:
                continue
            result_table_id = indexes[0].get("result_table_id", "")
            if not result_table_id:
                continue
            index_sets.append(
                cls(
                    space_uid=space_uid,
                    index_set_id=index_set_obj.index_set_id,
                    index_set_name=cls.generate_datasource_name(
                        scenario_id=index_set_obj.scenario_id, index_set_name=index_set_obj.index_set_name
                    ),
                    time_field=index_set_obj.time_field,
                    token=token,
                )
            )
        return index_sets

    @staticmethod
    def generate_datasource_name(scenario_id: str, index_set_name: str) -> str:
        """给数据源添加前缀"""
        prefix = {
            Scenario.BKDATA: "BK-Data-ES",
            Scenario.ES: "Third-Party-ES",
            Scenario.LOG: "BKLOG-ES",
        }.get(scenario_id, "BKLOG-ES")
        return f"{prefix}({index_set_name})"

    def to_datasource(self) -> Datasource:
        """索引 -> Grafana ES数据源"""
        json_data = {
            "timeField": self.time_field,
            # 因为监控的Grafana版本已经到10, 默认支持的ES版本是7.10+, 但是日志的Grafana是8, 兼容两边将自定义ES数据源的版本固定住7.10
            "esVersion": "7.10.0",
            "tlsSkipVerify": True,
            "httpHeaderName1": "X-BKLOG-SPACE-UID",
            "httpHeaderName2": "X-BKLOG-TOKEN",
        }
        return Datasource(
            name=self.index_set_name,
            database=str(self.index_set_id),
            access="proxy",
            type="elasticsearch",
            url=f"{settings.BK_IAM_RESOURCE_API_HOST}/grafana/custom_es_datasource",
            jsonData=json_data,
            secureJsonData={
                "httpHeaderValue1": self.space_uid,
                "httpHeaderValue2": self.token,
            },
        )

    @classmethod
    def list_datasource(cls, bk_biz_id: int) -> builtins.list[Datasource]:
        """Grafana ES数据源"""
        if not FeatureToggleObject.switch(name=GRAFANA_CUSTOM_ES_DATASOURCE, biz_id=bk_biz_id):
            return []
        space_uid = bk_biz_id_to_space_uid(bk_biz_id)
        return [i.to_datasource() for i in cls.list(space_uid=space_uid)]

    @classmethod
    def get_or_create_feature_config(cls) -> FeatureToggle:
        obj, __ = FeatureToggle.objects.get_or_create(
            name=GRAFANA_CUSTOM_ES_DATASOURCE,
            defaults={
                "status": "debug",
                "is_viewed": False,
                "feature_config": {},
                "biz_id_white_list": [],
                "biz_id_black_list": [],
            },
        )
        return obj

    @classmethod
    def enable_biz(cls, bk_biz_id: int):
        """启用空间, 在特性开关里biz_id_white_list塞入业务"""
        feature_toggle_obj: FeatureToggle = cls.get_or_create_feature_config()
        feature_toggle_obj.biz_id_white_list.append(bk_biz_id)
        feature_toggle_obj.save()

    @classmethod
    def disable_space(cls, bk_biz_id: int):
        """禁用空间, 在特性开关里移除业务"""
        feature_toggle_obj: FeatureToggle = cls.get_or_create_feature_config()
        if bk_biz_id in feature_toggle_obj.biz_id_white_list:
            feature_toggle_obj.biz_id_white_list.remove(bk_biz_id)
            feature_toggle_obj.save()


class CustomESDataSourceTemplate:
    """
    自定义ES数据源模板模板, 各个Scenario的数据源都继承这个模板
    """

    def __init__(self, index_set_id: int, index_set: LogIndexSet | None = None):
        self.index_set_id = index_set_id
        self.data = index_set if index_set is not None else LogIndexSet.objects.filter(pk=index_set_id).first()
        self.scenario_id: str = self.data.scenario_id
        self.storage_cluster_id: int = self.data.storage_cluster_id
        self.index: str = self.get_index()

    def get_client(self) -> QueryClientBkData | QueryClientLog | QueryClientEs:
        return QueryClient(self.scenario_id, storage_cluster_id=self.storage_cluster_id).get_instance()

    def get_index(self):
        """构建查询的索引"""
        indexes = self.data.indexes
        if not indexes:
            return ""

        if self.scenario_id == Scenario.ES:
            return ",".join([index["result_table_id"] for index in indexes if index.get("result_table_id")])

        return ",".join(
            [
                "{result_table_id}_*".format(result_table_id=index["result_table_id"])
                for index in indexes
                if index.get("result_table_id")
            ]
        )

    @staticmethod
    def compatible_mapping(mapping: dict[str, Any]) -> dict[str, Any]:
        """
        兼容Grafana高版本只支持7.10+以上的情况, mapping结构需要调整
        """
        result = dict()
        for index, value in mapping.items():
            mapping_dict: dict = value.get("mappings", {})
            # 日志接口返回的mapping结构中有一层是索引名,
            if len(mapping_dict) == 1 and (list(mapping_dict.keys())[0] in index or "properties" not in mapping_dict):
                result[index] = {"mappings": list(mapping_dict.values())[0]}
                continue
            result[index] = value
        return result

    def mapping(self):
        """
        获取mapping
        """
        mapping = self._mapping()
        return self.compatible_mapping(mapping=mapping)

    def _mapping(self):
        """
        各个继承类如果需要自定义mapping, 重写这个方法
        """
        return self.get_client().mapping(index=self.index)

    def query(self, body: dict[str, Any]):
        body = normalize_calendar_only_fixed_intervals(body)
        return self._query(body=body)

    def _query(self, body: dict[str, Any]):
        """
        各个继承类如果需要自定义查询逻辑, 重写这个方法
        """
        return self.get_client().query(index=self.index, body=body)

    def msearch(self, sql_list: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """批量查询"""
        multi_execute_func = MultiExecuteFunc()
        for idx, body in enumerate(sql_list):
            # 奇数位为索引, 索引从外层透传
            if idx % 2 == 0:
                continue
            multi_execute_func.append(result_key=idx, func=self.query, params=body)
        result = multi_execute_func.run()
        # 按照顺序返回, 因为请求的列表是顺序的, 防止数据串位
        return [result[k] for k in sorted(result.keys())]


class LogCustomESDataSource(CustomESDataSourceTemplate):
    pass


class ESCustomESDataSource(CustomESDataSourceTemplate):
    """第三方ES数据源"""

    pass


class BkDataCustomESDataSource(CustomESDataSourceTemplate):
    def get_es_version(self) -> str | None:
        indexes = self.data.indexes
        result_table_id = indexes[0].get("result_table_id") if indexes else None
        if not result_table_id:
            return None
        try:
            bk_biz_id = result_table_id_to_bk_biz_id(result_table_id)
            bk_tenant_id = Space.get_tenant_id(bk_biz_id=bk_biz_id, is_need_default=False) if bk_biz_id else None
            if not bk_tenant_id:
                bk_tenant_id = Space.get_tenant_id(space_uid=self.data.space_uid)
            return self._get_cached_es_version(result_table_id=result_table_id, bk_tenant_id=bk_tenant_id)["version"]
        except Exception:  # pylint: disable=broad-except
            logger.warning("[grafana] get BKDATA ES version failed, result_table_id=%s", result_table_id, exc_info=True)
            return None

    @staticmethod
    @cache_five_minute("grafana_bkdata_es_version_{bk_tenant_id}_{result_table_id}", need_md5=True)
    def _get_cached_es_version(result_table_id: str, bk_tenant_id: str) -> dict:
        version = None
        try:
            storages = BkDataMetaApi.result_tables.storages(
                {"result_table_id": result_table_id, "no_request": True},
                bk_tenant_id=bk_tenant_id,
            )
            candidate = (((storages or {}).get("es") or {}).get("storage_cluster") or {}).get("version")
            if isinstance(candidate, str) and parse_es_version(candidate) is not None:
                version = candidate
        except Exception:  # pylint: disable=broad-except
            logger.warning(
                "[grafana] query BKDATA ES version failed, result_table_id=%s", result_table_id, exc_info=True
            )
        # 失败结果同样缓存，避免异常期间每个面板都重复探测。
        return {"version": version}

    def query_bkdata(self, body: dict[str, Any] = None) -> list[dict[str, Any]]:
        sql = {"index": self.index}
        if body:
            sql["body"] = body
        else:
            sql["mapping"] = True
        params = {"prefer_storage": "es", "sql": json.dumps(sql), "no_request": True}
        update_bkdata_auth_info(params)
        return BkDataQueryApi.query(params, request_cookies=False)["list"]

    def _query(self, body: dict[str, Any]):
        if needs_es_query_body_adaptation(body):
            body = adapt_es_query_body(body, self.get_es_version())
        return self.query_bkdata(body=body)

    def _mapping(self):
        return self.query_bkdata()


class CustomESDataSourceHandler:
    """自定义es数据源"""

    def __init__(self, space_uid: str, index_set_id: int = None, sql_list: list[dict[str, Any]] = None):
        if not space_uid:
            raise PermissionDenied("Grafana data source token required")
        self.index_set_id = index_set_id
        self.sql_list = sql_list or []
        # 没传index_set_id时, 从sql_list里获取
        if not self.index_set_id and self.sql_list:
            self.index_set_id = int(self.sql_list[0]["index"])
        self.data = get_object_or_404(LogIndexSet, pk=self.index_set_id)
        if self.data.space_uid != space_uid and not self._allow_cross_space(space_uid, self.data.space_uid):
            raise Http404("No LogIndexSet matches the given query.")
        self.scenario_id: str = self.data.scenario_id
        self.storage_cluster_id: int = self.data.storage_cluster_id

    @staticmethod
    def _allow_cross_space(source_uid: str, target_uid: str) -> bool:
        # 临时兼容历史 Grafana 数据源。全量开启功能不代表允许跨空间访问。
        toggle = FeatureToggleObject.toggle(name=GRAFANA_CUSTOM_ES_DATASOURCE)
        if not target_uid or not toggle or toggle.status != "debug":
            return False

        allowed_ids = toggle.biz_id_white_list
        if not isinstance(allowed_ids, list) or not allowed_ids:
            return False

        uids = {source_uid, target_uid}
        spaces = Space.objects.filter(space_uid__in=uids, bk_biz_id__in=allowed_ids)
        rows = list(spaces.values_list("space_uid", "bk_tenant_id"))
        if len(rows) != 2 or {uid for uid, _ in rows} != uids:
            return False
        return rows[0][1] == rows[1][1]

    def get_instance(self) -> LogCustomESDataSource | ESCustomESDataSource | BkDataCustomESDataSource:
        """获取处理实例"""
        return {
            Scenario.LOG: LogCustomESDataSource,
            Scenario.ES: ESCustomESDataSource,
            Scenario.BKDATA: BkDataCustomESDataSource,
        }.get(self.scenario_id, LogCustomESDataSource)(index_set_id=self.index_set_id, index_set=self.data)

    def mapping(self):
        return self.get_instance().mapping()

    def query(self, body: dict[str, Any]):
        return self.get_instance().query(body=body)

    def msearch(self) -> list[dict[str, Any]]:
        return self.get_instance().msearch(sql_list=self.sql_list)
