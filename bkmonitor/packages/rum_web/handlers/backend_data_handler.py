"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

import copy
import logging
from collections import defaultdict

from django.conf import settings
from django.core.exceptions import ObjectDoesNotExist
from django.utils.functional import cached_property
from django.utils.translation import gettext_lazy as _

from bkmonitor.utils.time_tools import time_interval_align
from constants.data_source import DATA_LINK_V3_VERSION_NAME, DATA_LINK_V4_VERSION_NAME, DataSourceLabel, DataTypeLabel
from core.drf_resource import api
from rum_web.models.application import Application, RumAppConfig

logger = logging.getLogger("rum")


def handler_name(handler_cls: type):
    return str(handler_cls.__name__).split("BackendHandler")[0].lower()


class BackendRegistry:
    """后端适配器注册表"""

    def __init__(self):
        self.registry = {}

    def register(self, adapter_cls):
        adapter_name = handler_name(adapter_cls)
        if adapter_name:
            self.registry[adapter_name] = adapter_cls
            return self.registry[adapter_name]
        return None

    def __call__(self, adapter_name, **kwargs):
        adapter_cls = self.registry[adapter_name]
        return adapter_cls(**kwargs)


class TelemetryBackendHandler:
    """后台数据适配器基类，对齐 apm_web TelemetryBackendHandler"""

    CALL_BACK_PARAMS_FRAME = {
        "id": 1,
        "title": "title",
        "type": "graph",
        "gridPos": {"x": 0, "y": 0, "w": 12, "h": 6},
        "targets": [],
        "options": {"time_series": {}},
    }

    GRAIN_MAPPING = {
        "1m": 60,
        "1d": 60 * 60 * 24,
    }

    def __init__(self, app, *args, **kwargs):
        self.app = app

    @classmethod
    def build_call_back_target(cls, data_type_label, data_source_label, **kwargs) -> dict:
        """构建 unify_query 查询 target"""
        table_name = kwargs.get("table_name", "__default__")
        metric_field = kwargs.get("metric_field", "bk_rum_count")
        method_method = kwargs.get("method_method", "SUM")
        grain = kwargs.pop("grain", "1m")
        query_config_kwargs = kwargs.pop("query_config_kwargs", {})

        target = {
            "data_type": "time_series",
            "datasource": "time_series",
            "api": "grafana.graphUnifyQuery",
            "data": {
                "expression": "A",
                "query_configs": [
                    {
                        "data_source_label": data_source_label,
                        "data_type_label": data_type_label,
                        "table": table_name,
                        "metrics": [{"field": metric_field, "method": method_method, "alias": "A"}],
                        "group_by": [],
                        "display": True,
                        "where": [],
                        "interval": cls.GRAIN_MAPPING[grain],
                        "interval_unit": "s",
                        "time_field": "time",
                        "filter_dict": {},
                        "functions": [],
                    }
                ],
            },
        }
        if query_config_kwargs:
            for query_config in target["data"]["query_configs"]:
                query_config.update(query_config_kwargs)
        target["data"].update(kwargs)
        return target

    @classmethod
    def build_data_count_query(cls, **kwargs):
        """构建数据量查询面板配置（分钟 + 日两个面板）"""
        templates = []
        for idx, grain_config in enumerate([(_("分钟数据量"), "1m", None, 0, 0), (_("日数据量"), "1d", "bar", 12, 0)]):
            title, grain, display_type, x_pos, y_pos = grain_config
            kwargs["grain"] = grain
            _id = idx + 1
            template = copy.deepcopy(cls.CALL_BACK_PARAMS_FRAME)
            template["id"] = _id
            template["title"] = title
            template["gridPos"]["x"] = x_pos
            template["gridPos"]["y"] = y_pos
            template["options"]["collect_interval_display"] = grain
            if display_type:
                template["options"]["time_series"]["type"] = display_type
            target = cls.build_call_back_target(**kwargs)
            template["targets"] = [target]
            templates.append(template)
        return templates

    @classmethod
    def format_v4_metrics_msgs_stat(cls, resp, grain="1m"):
        """将 BKBase DataId 消息统计结果转换为数据视图通用格式。"""
        if not resp:
            return []

        if isinstance(resp, dict):
            series = resp.get("result") or resp.get("series") or resp.get("data") or resp.get("results") or []
        else:
            series = resp

        interval = cls.GRAIN_MAPPING.get(grain, 0)
        timestamp_to_count = defaultdict(int)
        for serie in series:
            if not isinstance(serie, dict):
                continue
            datapoints = serie.get("values") or serie.get("datapoints") or serie.get("series") or []
            if datapoints:
                for datapoint in datapoints:
                    if isinstance(datapoint, dict):
                        timestamp = datapoint.get("time") or datapoint.get("timestamp")
                        count = datapoint.get("output_count") or datapoint.get("value") or datapoint.get("count") or 0
                    else:
                        if len(datapoint) < 2:
                            continue
                        timestamp, count = datapoint[0], datapoint[1]
                    if timestamp is None:
                        continue
                    timestamp_to_count[int(timestamp) - interval] += int(float(count or 0))
                continue

            timestamp = serie.get("time") or serie.get("timestamp")
            count = serie.get("output_count") or serie.get("value") or serie.get("count") or 0
            if timestamp is not None:
                timestamp_to_count[int(timestamp) - interval] += int(float(count or 0))

        return [
            {
                "series": [
                    {"output_count": count, "time": timestamp}
                    for timestamp, count in sorted(timestamp_to_count.items())
                ]
            }
        ]


"""
RUM 观测数据后端适配器注册表
"""
telemetry_handler_registry = BackendRegistry()


@telemetry_handler_registry.register
class RumBackendHandler(TelemetryBackendHandler):
    """
    RUM Span 数据后端适配器，对齐 apm_web RumBackendHandler。
    操作 span 数据源（ES），对应 Application.span_result_table_id。
    """

    TIME_FORMAT_LEN = 11
    DATA_COUNT_METRIC = "view_count"

    @cached_property
    def bk_base_data_info(self) -> dict:
        """获取 V3 BKBase/VM 接入信息。"""
        from metadata import models

        vm_record = models.AccessVMRecord.objects.filter(
            bk_tenant_id=self.app.bk_tenant_id,
            result_table_id=self.app.metric_result_table_id,
        ).first()
        if not vm_record:
            return {}
        return {
            "data_id": vm_record.bk_base_data_id,
            "vm_result_table_id": vm_record.vm_result_table_id,
        }

    @property
    def bk_vm_result_table_id(self):
        return self.bk_base_data_info.get("vm_result_table_id")

    @cached_property
    def v4_data_id_resource(self) -> dict:
        """获取 RUM 指标链路使用的 BKBase DataId 资源。"""
        from metadata import models
        from metadata.models.data_link.constants import BKBASE_NAMESPACE_BK_MONITOR, DataLinkKind

        bkbase_result_table = (
            models.BkBaseResultTable.objects.filter(
                bk_tenant_id=self.app.bk_tenant_id,
                monitor_table_id=self.app.metric_result_table_id,
            )
            .order_by("-last_modify_time")
            .first()
        )
        if not bkbase_result_table or not bkbase_result_table.data_link_name:
            return {}

        databus_configs = models.DataBusConfig.objects.filter(
            bk_tenant_id=self.app.bk_tenant_id,
            data_link_name=bkbase_result_table.data_link_name,
            source_kind=DataLinkKind.DATAID.value,
        ).order_by("-last_modify_time", "-id")
        data_id_name = bkbase_result_table.bkbase_data_name
        databus_config = (
            databus_configs.filter(data_id_name=data_id_name).first() if data_id_name else databus_configs.first()
        )
        data_id_name = data_id_name or (databus_config.data_id_name if databus_config else "")
        if not data_id_name:
            return {}

        return {
            "kind": "DataId",
            "namespace": (databus_config.namespace if databus_config else "") or BKBASE_NAMESPACE_BK_MONITOR,
            "name": data_id_name,
        }

    @cached_property
    def datalink_version(self):
        """优先使用结果表关联的数据链路版本，缺失关联时按现存链路资源兜底。"""
        from metadata import models

        result_table = models.ResultTable.objects.filter(
            bk_tenant_id=self.app.bk_tenant_id,
            table_id=self.app.metric_result_table_id,
        ).first()
        if result_table:
            try:
                return result_table.data_source.datalink_version
            except ObjectDoesNotExist:
                logger.warning(
                    "RUM metric result table has no data source relation, app_name=%s, result_table_id=%s",
                    self.app.app_name,
                    self.app.metric_result_table_id,
                )

        if self.v4_data_id_resource:
            return DATA_LINK_V4_VERSION_NAME
        if self.bk_vm_result_table_id:
            return DATA_LINK_V3_VERSION_NAME
        return DATA_LINK_V4_VERSION_NAME

    def storage_info(self):
        """查询存储配置信息"""
        config = RumAppConfig.get_application_config_value(
            self.app.application_id, Application.APPLICATION_DATASOURCE_CONFIG_KEY
        )
        if config and config.config_value:
            datasource_config = config.config_value
            # 若配置中无 es_shards，从索引信息补充
            if "es_shards" not in datasource_config:
                try:
                    indices_data = self.indices_info()
                    if indices_data:
                        datasource_config = {**datasource_config, "es_shards": indices_data[0]["pri"]}
                except Exception:
                    pass
            return datasource_config

        # 无配置时返回默认值
        return {
            "es_number_of_replicas": settings.RUM_APP_DEFAULT_ES_REPLICAS,
            "es_retention": settings.RUM_APP_DEFAULT_ES_RETENTION,
            "es_shards": settings.RUM_APP_DEFAULT_ES_SHARDS,
            "es_slice_size": settings.RUM_APP_DEFAULT_ES_SLICE_LIMIT,
            "es_storage_cluster": settings.RUM_APP_DEFAULT_ES_STORAGE_CLUSTER,
        }

    def _get_es_storage_cluster(self) -> int:
        """获取 ES 存储集群 ID"""
        config = RumAppConfig.get_application_config_value(
            self.app.application_id, Application.APPLICATION_DATASOURCE_CONFIG_KEY
        )
        if config and config.config_value:
            cluster_id = config.config_value.get("es_storage_cluster")
            if cluster_id and cluster_id != -1:
                return cluster_id
        return settings.RUM_APP_DEFAULT_ES_STORAGE_CLUSTER

    def indices_info(self):
        """
        查询 ES 索引信息。
        参考 apm_web RumBackendHandler.indices_info()
        """
        if not self.app.span_result_table_id:
            return []

        es_index_name = self.app.span_result_table_id.replace(".", "_")
        es_storage_cluster = self._get_es_storage_cluster()
        try:
            data = api.metadata.es_route(
                {
                    "es_storage_cluster": es_storage_cluster,
                    "url": f"_cat/indices/{es_index_name}_*_*?bytes=b&format=json",
                }
            )
        except Exception as e:
            logger.warning(f"[RumBackendHandler] indices_info failed: {e}")
            return []

        result = []
        for item in data:
            index_name = item.get("index", "")
            # 提取时间后缀部分，过滤非标准索引
            parts = index_name.split(es_index_name)
            if len(parts) > 1 and len(parts[-1]) == self.TIME_FORMAT_LEN:
                result.append({k.replace(".", "_"): v for k, v in item.items()})
        return result

    def data_sampling(self, size: int = 10, **kwargs):
        """
        获取采样数据。
        参考 apm_web RumBackendHandler.data_sampling()
        """
        if not self.app.span_result_table_id:
            return []

        try:
            resp = api.metadata.kafka_tail({"table_id": self.app.span_result_table_id, "size": size})
        except Exception as e:
            logger.warning(f"[RumBackendHandler] data_sampling failed: {e}")
            return []
        return [{"raw_log": log, "sampling_time": log.get("datetime", "")} for log in resp]

    def storage_field_info(self):
        """
        获取存储字段信息。
        参考 apm_web TraceBackendHandler.storage_field_info()（简化版）
        """
        if not self.app.span_result_table_id:
            return []

        try:
            table_data = api.metadata.get_result_table({"table_id": self.app.span_result_table_id})
            field_list = table_data.get("field_list", [])
        except Exception as e:
            logger.warning(f"[RumBackendHandler] storage_field_info failed: {e}")
            return []

        return [
            {
                "field_name": field["field_name"],
                "ch_field_name": field.get("description", ""),
                "analysis_field": field.get("type") == "text",
                "field_type": field.get("type", ""),
                "time_field": field.get("type") == "date",
            }
            for field in field_list
        ]

    def get_data_view_config(self, **kwargs):
        """获取通过 RUM 数据直方图接口查询的分钟、日数据量面板。"""
        if not self.app.metric_result_table_id:
            return []

        view_params = {
            "bk_biz_id": self.app.bk_biz_id,
            "app_name": self.app.app_name,
        }
        kwargs.update(view_params)
        return self.build_data_count_query(**kwargs)

    @classmethod
    def build_call_back_target(cls, bk_biz_id, app_name, **kwargs) -> dict:
        grain = kwargs.pop("grain", "1m")
        target = {
            "data_type": "data_type_label",
            "datasource": "data_source_label",
            "api": "rum_meta.dataHistogram",
            "data": {
                "bk_biz_id": bk_biz_id,
                "app_name": app_name,
                "data_view_config": {"grain": grain},
            },
        }
        if kwargs:
            target["data"]["data_view_config"].update(kwargs)
        return target

    def _get_data_view(self, start_time: int, end_time: int, **kwargs):
        if self.datalink_version != DATA_LINK_V4_VERSION_NAME:
            return (
                api.bkdata.get_storage_metrics_data_count(
                    data_set_ids=[self.bk_vm_result_table_id],
                    storages=["vm"],
                    start_time=start_time,
                    end_time=end_time,
                    **kwargs,
                )
                if self.bk_vm_result_table_id
                else []
            )

        resource_info = self.v4_data_id_resource
        if not resource_info:
            return []

        grain = kwargs.get("time_grain", "1m")
        interval = self.GRAIN_MAPPING.get(grain)
        if interval:
            start_time = time_interval_align(timestamp=start_time, interval=interval)
            end_time = time_interval_align(timestamp=end_time, interval=interval)

        resource_info = dict(resource_info)
        if settings.ENABLE_MULTI_TENANT_MODE:
            resource_info["tenant"] = self.app.bk_tenant_id

        try:
            resp = api.bkdata.get_v4_metrics_msgs_stat(
                resource=resource_info,
                start=start_time,
                end=end_time,
                step=grain,
            )
        except Exception as e:  # pylint: disable=broad-except
            logger.warning(
                "get RUM v4 metrics msgs stat failed, app_name=%s, data_id_name=%s, error=%s",
                self.app.app_name,
                resource_info["name"],
                e,
            )
            return []
        return self.format_v4_metrics_msgs_stat(resp, grain=grain)

    def get_data_count(self, start_time: int, end_time: int, **kwargs):
        resp = self._get_data_view(start_time, end_time, **kwargs)
        count = 0
        for data in resp:
            for point in data["series"]:
                point_count = point.get("output_count")
                if isinstance(point_count, int):
                    count += point_count
        return count

    def get_data_histogram(self, start_time, end_time, grain="1d"):
        resp = self._get_data_view(start_time, end_time, time_grain=grain)
        datapoints = (
            [[view_series["output_count"], view_series["time"] * 1000] for view_series in resp[0]["series"]]
            if resp
            else []
        )
        return {
            "metrics": [],
            "series": [
                {
                    "target": "COUNT(rawdata)",
                    "metric_field": "_result",
                    "alias": "_result_",
                    "type": "bar",
                    "unit": "",
                    "dimensions": {},
                    "dimensions_translation": {},
                    "datapoints": datapoints,
                }
            ]
            if datapoints
            else [],
        }

    def get_no_data_strategy_config(self, **kwargs):
        promql = (
            f'sum(sum_over_time({{__name__="custom:{self.app.metric_result_table_id}:{self.DATA_COUNT_METRIC}"}}[1m])) '
            f"or vector(0)"
        )
        return {
            "result_table_id": self.app.span_result_table_id,
            "metric_id": promql,
            "metric_field": self.DATA_COUNT_METRIC,
            "name": f"BKRUM-{_('无数据告警')}-{self.app.app_name}",
            "data_source_label": DataSourceLabel.PROMETHEUS,
            "data_type_label": DataTypeLabel.TIME_SERIES,
            "query_configs": [
                {
                    "data_source_label": DataSourceLabel.PROMETHEUS,
                    "data_type_label": DataTypeLabel.TIME_SERIES,
                    "promql": promql,
                    "agg_interval": 60,
                    "alias": "a",
                }
            ],
        }
