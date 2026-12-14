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

from apps.log_clustering.exceptions import QuixClusteringParamsInvalidException
from apps.log_clustering.filter_rules import (
    EXTENDED_OPS,
    FILTER_OP_TO_METHOD,
    match_missing,
    normalize_op,
    validate_filter_rule,
)
from apps.log_clustering.models import LogClusteringRuntime
from apps.log_search.models import LogIndexSet

# 首版每个索引只启用一个距离档位
DISTANCE_THRESHOLD = "0.5"

# 清洗后统一的毫秒时间字段，模型入参 timestamp 要求毫秒整数
INPUT_TIMESTAMP_FIELD = "dtEventTimeStamp"


def _invalid(detail: str) -> QuixClusteringParamsInvalidException:
    return QuixClusteringParamsInvalidException(QuixClusteringParamsInvalidException.MESSAGE.format(detail=detail))


def convert_filter_rules(filter_rules: list[dict]) -> list[dict]:
    """
    {fields_name, op, value, logic_operator} -> {key, method, value, condition}
    BKBase 按 and 组内组合、or 开新组求值，首条 condition 必须为空；空规则表示全部日志参与聚类
    过滤规则只筛选聚类候选，不能转换为原文清洗的 filter_rules
    """
    log_filter = []
    for index, rule in enumerate(filter_rules or []):
        position = index + 1
        try:
            raw_value = rule.get("value")
            raw_values = raw_value if isinstance(raw_value, list) else [raw_value]
            op_name = rule.get("op")
            if isinstance(op_name, str) and normalize_op(op_name) not in EXTENDED_OPS:
                # Stored rules can predate serializer validation. Preserve legacy conversion to strings.
                rule = {**rule, "value": [str(item) if item is not None else None for item in raw_values]}
            op, values = validate_filter_rule(rule)
        except ValueError as error:
            raise _invalid(f"filter rule #{position}: {error}") from error
        key = rule["fields_name"]
        if op in ("LIKE", "NOT LIKE"):
            methods, literals = set(), []
            for item in values:
                pattern = str(item)
                literal = pattern.strip("%")
                # 仅转换首尾单个 %；内部通配符及转义不能等价表达为 BKBase 字符串匹配。
                if (
                    not literal
                    or "%" in literal
                    or "_" in pattern
                    or "\\" in pattern
                    or pattern.startswith("%%")
                    or pattern.endswith("%%")
                ):
                    raise _invalid(f"filter rule #{position} LIKE pattern is not supported")
                if pattern.startswith("%") and pattern.endswith("%"):
                    method = "include" if op == "LIKE" else "exclude"
                elif pattern.endswith("%"):
                    method = "starts_with" if op == "LIKE" else "not_starts_with"
                elif pattern.startswith("%"):
                    method = "ends_with" if op == "LIKE" else "not_ends_with"
                else:
                    method = "eq" if op == "LIKE" else "neq"
                methods.add(method)
                literals.append(literal)
            # 同一规则的多个值共享一个 method；不拆组，避免改变 AND/OR 语义。
            if len(methods) != 1:
                raise _invalid(f"filter rule #{position} mixed LIKE patterns are not supported")
            values = literals
        else:
            method = FILTER_OP_TO_METHOD.get(op)
            if not method:
                raise _invalid(f"filter rule #{position} op({op}) is not supported")

        condition = (rule.get("logic_operator") or "and").lower() if index else ""
        leaf = {"key": key, "method": method, "value": values, "condition": condition}
        if match_missing(rule, op, nested="." in key):
            # Keep this OR inside the leaf's original AND/OR position.
            leaf = {
                "condition": condition,
                "rules": [
                    {"key": key, "method": "not_exists", "value": [], "condition": ""},
                    {**leaf, "condition": "or"},
                ],
            }
        log_filter.append(leaf)
    if sum(len(rule["rules"]) if "rules" in rule else 1 for rule in log_filter) > 50:
        raise _invalid("log_filter cannot exceed 50 conditions after expanding missing-field rules")
    return log_filter


def build_clustering_config(clustering_fields: str, filter_rules: list[dict]) -> dict:
    """运行绑定中保存的生效/待生效配置"""
    if not clustering_fields:
        raise _invalid("clustering_fields is empty")
    return {
        "log_filter": convert_filter_rules(filter_rules),
        "input_mapping": {"log": clustering_fields, "timestamp": INPUT_TIMESTAMP_FIELD},
        "distance_threshold": DISTANCE_THRESHOLD,
    }


def build_binding(runtime: LogClusteringRuntime, clustering_config: dict, max_message_bytes: int = None) -> dict:
    """
    组装 LogClusteringSink.spec.clustering.binding
    config_revision 取 BKFara input_revision，修改过滤规则不自行递增
    """
    binding = {
        "task_id": runtime.bkfara_task_id,
        "index_id": str(runtime.index_set_id),
        "generation": runtime.generation,
        "config_revision": runtime.input_revision,
        "kafka": runtime.kafka_binding,
        "log_filter": clustering_config["log_filter"],
        "input_mapping": clustering_config["input_mapping"],
        "distance_threshold": clustering_config["distance_threshold"],
    }
    if max_message_bytes:
        binding["max_message_bytes"] = max_message_bytes
    return binding


def build_store_targets(runtime: LogClusteringRuntime, result_mode: str) -> dict:
    """
    按源日志表的命名规则生成 Pattern 表与独立结果表，集群跟随索引集当前存储。
    默认回写时聚类结果即源日志表。
    """
    database = runtime.table_id.split(".", 1)[0]
    cluster_id = LogIndexSet.objects.get(index_set_id=runtime.index_set_id).storage_cluster_id

    def store(suffix):
        return {"table_id": f"{database}.index_set_{runtime.index_set_id}_{suffix}", "cluster_id": cluster_id}

    clustered = (
        store("clustered") if result_mode == "append" else {"table_id": runtime.table_id, "cluster_id": cluster_id}
    )
    return {"pattern": store("pattern"), "clustered": clustered}
