"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

import json

BINDING_TYPES = {
    "DorisBinding": "doris",
    "MysqlBinding": "mysql",
    "VmStorageBinding": "vm",
    "GreptimeDBBinding": "greptimedb",
    "ElasticSearchBinding": "es",
    "RedisBinding": "redis",
    "QueueBinding": "queue",
    "TspiderBinding": "tspider",
    "HdfsBinding": "hdfs",
    "SurrealDBBinding": "surrealdb",
}
DEFAULT_FIELDS = {
    "metric": {"time": "long", "value": "double", "dimensions": "string", "metric": "string"},
    "graph": {"id": "string", "operation": "string", "label": "string", "properties": "string"},
}
RESERVED_FIELDS = {
    "__time",
    "dteventtimestamp",
    "dteventtime",
    "localtime",
    "thedate",
    "now",
    "dt_year",
    "dt_month",
    "dt_day",
    "dt_hour",
}


def _fields(spec, namespace):
    # 与 BKBase ResultTable.fields / v3_fields 保持一致。显式空数组不补默认列。
    fields = spec.get("fields")
    if fields is None:
        fields = [
            {"field_name": name, "field_type": field_type}
            for name, field_type in DEFAULT_FIELDS.get(spec.get("dataType"), {}).items()
        ]
    result = []
    seen = set()
    for field in fields:
        name = field["field_name"]
        if name.strip().lower() in RESERVED_FIELDS:
            if namespace != "bklog":
                continue
            name += "_r"
        key = name.strip().lower()
        if key in seen:
            continue
        seen.add(key)
        field_type = field["field_type"]
        if field_type in {"list", "dict", "nested", "null", "object", "boolean"}:
            field_type = "string"
        elif field_type == "float":
            field_type = "double"
        result.append(
            {
                **field,
                "field_name": name,
                "field_type": field_type,
                "field_alias": field.get("field_alias") or name,
                "is_dimension": field.get("is_dimension", False),
                "field_index": len(result),
            }
        )
    return result


def table_info(resource, rt_id=None):
    metadata, spec = resource["metadata"], resource["spec"]
    if not rt_id:
        # 未补齐标签的历史资源沿用 BKBase ResultTable.result_table_id 的命名规则。
        rt_id = metadata["labels"].get("result_table_id") or spec.get("predefiendResultTableId")
        if not rt_id:
            name = metadata["name"]
            prefix = f"{spec['bizId']}_"
            rt_id = name if name.startswith(prefix) else prefix + name.replace("-", "_")
    return {
        "result_table_id": rt_id,
        "result_table_name": rt_id.removeprefix(f"{spec['bizId']}_"),
        "result_table_name_alias": spec.get("alias") or metadata["name"],
        "result_table_type": None,
        "bk_biz_id": spec["bizId"],
        "fields": _fields(spec, metadata["namespace"]),
    }


def detail_storages(resource):
    # 只取监控使用的字段，不能将 related 下的集群连接配置透传给调用方。
    storages = {}
    for binding in resource["status"]["related"]:
        kind = BINDING_TYPES.get(binding["kind"])
        if not kind:
            continue
        spec = binding["spec"]
        name = spec["storage"]["name"]
        # APM 的 v4 链路以集群名标识集群，旧 VM 展示逻辑从 list_expire 读取保留周期。
        cluster = {"cluster_name": name, "storage_cluster_config_id": name}
        expires = spec.get("expires") or ""
        if kind == "doris":
            expires = spec["storage_config"]["expires"]
        elif kind == "vm" and expires:
            cluster["expires"] = json.dumps({"list_expire": [{"value": expires, "name": expires}]})
        storages[kind] = {
            "storage_cluster": cluster,
            "expires": expires,
            "created_by": binding["metadata"].get("creator", ""),
            "created_at": binding["status"].get("start_time"),
        }
    return storages
