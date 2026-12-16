import json
from dataclasses import asdict
from unittest.mock import Mock, patch

from django.test import TestCase

from apps.log_clustering.constants import AGGS_FIELD_PREFIX, PatternEnum, StorageTypeEnum
from apps.log_clustering.exceptions import DorisStorageNotExistException
from apps.log_clustering.handlers.dataflow.constants import FlowMode
from apps.log_clustering.handlers.dataflow.data_cls import (
    DorisCls,
    ModelClusterPredictNodeCls,
    PredictDataFlowCls,
    RealTimeCls,
)
from apps.log_clustering.handlers.dataflow.dataflow_handler import DataFlowHandler
from apps.log_clustering.models import ClusteringConfig
from apps.log_search.handlers.search.mapping_handlers import MappingHandlers
from apps.log_search.models import LogIndexSet

ALL_FIELDS_DICT = {
    "time": "time",
    "__ext": "__ext",
    "bk_host_id": "bk_host_id",
    "cloudId": "cloudId",
    "iterationIndex": "iterationIndex",
    "log": "log",
    "path": "path",
    "serverIp": "serverIp",
    "__dist_05": "__dist_05",
    "__module__": "__module__",
    "__set__": "__set__",
    "__ipv6__": "__ipv6__",
    "dtEventTimeStamp": "dtEventTimeStamp",
    "gseIndex": "gseIndex",
}

# 聚类结果表在 ES 上的真实字段，注意不含 LOG_INDEX_SET_CREATE_PARAMS 里的 missingField
CLUSTERED_ES_FIELD_NAMES = {"dtEventTimeStamp", "log", "serverIp", "__dist_05"}

CLUSTERINGCONFIG_CREATE_PARAMS = {
    "id": "7",
    "created_by": "admin",
    "is_deleted": "0",
    "index_set_id": 30,
    "min_members": "1",
    "max_dist_list": "0.5",
    "predefined_varibles": "",
    "delimeter": "IlwifFxcXHUzMDAy...",
    "max_log_length": "1000",
    "is_case_sensitive": "0",
    "clustering_fields": "log",
    "filter_rules": [{"op": "LIKE", "value": ["%ERROR%", "info"], "fields_name": "log", "logic_operator": None}],
    "bk_biz_id": "2",
    "signature_enable": 1,
    "task_records": "[]",
    "depth": "100",
    "max_child": "2",
    "task_details": "0",
    "new_cls_strategy_enable": 0,
    "normal_strategy_enable": 0,
    "regex_rule_type": "template",
    "regex_template_id": 1,
}
LOG_INDEX_SET_CREATE_PARAMS = {
    "created_by": "admin",
    "updated_by": "admin",
    "is_deleted": False,
    "index_set_id": 30,
    "index_set_name": "[采集项]采集名30",
    "space_uid": "bkcc__2",
    "project_id": 0,
    "category_id": "os",
    "bkdata_project_id": None,
    "collector_config_id": 13,
    "scenario_id": "log",
    "storage_cluster_id": 6,
    "source_id": None,
    "orders": 0,
    "view_roles": [],
    "pre_check_tag": True,
    "pre_check_msg": None,
    "is_active": True,
    "fields_snapshot": {},
    "is_trace_log": False,
    "source_app_code": "bk_log_search",
    "time_field": "dtEventTimeStamp",
    "time_field_type": "date",
    "time_field_unit": "millisecond",
    "tag_ids": [],
    "bcs_project_id": "",
    "is_editable": True,
    "target_fields": [],
    "sort_fields": [],
    "result_window": 10000,
    "max_analyzed_offset": 0,
    "max_async_count": 0,
    "support_doris": True,
    "doris_table_id": None,
    "query_alias_settings": [
        {"field_name": "serverIp", "query_alias": "sip", "path_type": "string"},
        {"field_name": "log", "query_alias": "message", "path_type": "text"},
        {"field_name": "missingField", "query_alias": "ignored", "path_type": "string"},
    ],
}
RESULT = (
    "where `log` is not null and length(`log`) > 1 and ( `log` LIKE '%ERROR%' or `log` LIKE 'info' )",
    "where NOT ( `log` is not null and length(`log`) > 1 and ( `log` LIKE '%ERROR%' or `log` LIKE 'info' ) )",
)

TEST_CASES = [
    {
        "filters": [{"op": "LIKE", "value": "%ERROR%", "fields_name": "log.name", "logic_operator": None}],
        "result": (
            "where `log` is not null and length(`log`) > 1 and ( JSON_VALUE(`log`, '$.name') LIKE '%ERROR%' )",
            "where NOT ( `log` is not null and length(`log`) > 1 and ( JSON_VALUE(`log`, '$.name') LIKE '%ERROR%' ) )",
        ),
    },
    {
        "filters": [{"op": "LIKE", "value": "%ERROR%", "fields_name": "log", "logic_operator": None}],
        "result": (
            "where `log` is not null and length(`log`) > 1 and ( `log` LIKE '%ERROR%' )",
            "where NOT ( `log` is not null and length(`log`) > 1 and ( `log` LIKE '%ERROR%' ) )",
        ),
    },
    {
        "filters": [{"op": "LIKE", "value": ["%ERROR%", "INFO"], "fields_name": "log.name", "logic_operator": None}],
        "result": (
            "where `log` is not null and length(`log`) > 1 and ( JSON_VALUE(`log`, '$.name') LIKE '%ERROR%' or JSON_VALUE(`log`, '$.name') LIKE 'INFO' )",
            "where NOT ( `log` is not null and length(`log`) > 1 and ( JSON_VALUE(`log`, '$.name') LIKE '%ERROR%' or JSON_VALUE(`log`, '$.name') LIKE 'INFO' ) )",
        ),
    },
    {
        "filters": [
            {"op": "LIKE", "value": "%ERROR%", "fields_name": "log", "logic_operator": None},
            {"op": "=", "value": "server_ip_a", "fields_name": "serverIp", "logic_operator": "and"},
        ],
        "result": (
            "where `log` is not null and length(`log`) > 1 and (  `serverIp` is not null  ) and ( `log` LIKE '%ERROR%' and `serverIp` = 'server_ip_a' )",
            "where NOT ( `log` is not null and length(`log`) > 1 and (  `serverIp` is not null  ) and ( `log` LIKE '%ERROR%' and `serverIp` = 'server_ip_a' ) )",
        ),
    },
    {
        "filters": [
            {"op": "LIKE", "value": ["%ERROR%", "INFO"], "fields_name": "log", "logic_operator": None},
            {"op": "=", "value": ["server_ip_a"], "fields_name": "serverIp", "logic_operator": "and"},
        ],
        "result": (
            "where `log` is not null and length(`log`) > 1 and (  `serverIp` is not null  ) and ( ( `log` LIKE '%ERROR%' or `log` LIKE 'INFO' ) and `serverIp` = 'server_ip_a' )",
            "where NOT ( `log` is not null and length(`log`) > 1 and (  `serverIp` is not null  ) and ( ( `log` LIKE '%ERROR%' or `log` LIKE 'INFO' ) and `serverIp` = 'server_ip_a' ) )",
        ),
    },
    {
        "filters": [
            {"op": "LIKE", "value": ["%ERROR%", "INFO"], "fields_name": "log", "logic_operator": None},
            {"op": "=", "value": ["server_ip_a", "server_ip_b"], "fields_name": "serverIp", "logic_operator": "and"},
        ],
        "result": (
            "where `log` is not null and length(`log`) > 1 and (  `serverIp` is not null  ) and ( ( `log` LIKE '%ERROR%' or `log` LIKE 'INFO' ) and ( `serverIp` = 'server_ip_a' or `serverIp` = 'server_ip_b' ) )",
            "where NOT ( `log` is not null and length(`log`) > 1 and (  `serverIp` is not null  ) and ( ( `log` LIKE '%ERROR%' or `log` LIKE 'INFO' ) and ( `serverIp` = 'server_ip_a' or `serverIp` = 'server_ip_b' ) ) )",
        ),
    },
    {
        "filters": [
            {"op": "not contains", "value": ["ERROR", "INFO"], "fields_name": "log", "logic_operator": None},
            {"op": "!=", "value": ["server_ip_a", "server_ip_b"], "fields_name": "serverIp", "logic_operator": "and"},
        ],
        "result": (
            "where `log` is not null and length(`log`) > 1 and (  `serverIp` is not null  ) and ( ( `log` NOT LIKE '%ERROR%' and `log` NOT LIKE '%INFO%' ) and ( `serverIp` <> 'server_ip_a' and `serverIp` <> 'server_ip_b' ) )",
            "where NOT ( `log` is not null and length(`log`) > 1 and (  `serverIp` is not null  ) and ( ( `log` NOT LIKE '%ERROR%' and `log` NOT LIKE '%INFO%' ) and ( `serverIp` <> 'server_ip_a' and `serverIp` <> 'server_ip_b' ) ) )",
        ),
    },
    # 嵌套 JSON 字段 + != (单值) -> null-safe, 缺 key 时不被误过滤
    {
        "filters": [{"op": "!=", "value": "false", "fields_name": "log.alarm", "logic_operator": None}],
        "result": (
            "where `log` is not null and length(`log`) > 1 and ( ( JSON_VALUE(`log`, '$.alarm') IS NULL OR JSON_VALUE(`log`, '$.alarm') <> 'false' ) )",
            "where NOT ( `log` is not null and length(`log`) > 1 and ( ( JSON_VALUE(`log`, '$.alarm') IS NULL OR JSON_VALUE(`log`, '$.alarm') <> 'false' ) ) )",
        ),
    },
    # 嵌套 JSON 字段 + not contains (单值) -> null-safe
    {
        "filters": [{"op": "not contains", "value": "false", "fields_name": "log.alarm", "logic_operator": None}],
        "result": (
            "where `log` is not null and length(`log`) > 1 and ( ( JSON_VALUE(`log`, '$.alarm') IS NULL OR JSON_VALUE(`log`, '$.alarm') NOT LIKE '%false%' ) )",
            "where NOT ( `log` is not null and length(`log`) > 1 and ( ( JSON_VALUE(`log`, '$.alarm') IS NULL OR JSON_VALUE(`log`, '$.alarm') NOT LIKE '%false%' ) ) )",
        ),
    },
    # 嵌套 JSON 字段 + != 多值 -> 每个值都 null-safe, 多值之间 and 连接
    {
        "filters": [{"op": "!=", "value": ["false", "off"], "fields_name": "log.alarm", "logic_operator": None}],
        "result": (
            "where `log` is not null and length(`log`) > 1 and ( ( JSON_VALUE(`log`, '$.alarm') IS NULL OR JSON_VALUE(`log`, '$.alarm') <> 'false' ) and ( JSON_VALUE(`log`, '$.alarm') IS NULL OR JSON_VALUE(`log`, '$.alarm') <> 'off' ) )",
            "where NOT ( `log` is not null and length(`log`) > 1 and ( ( JSON_VALUE(`log`, '$.alarm') IS NULL OR JSON_VALUE(`log`, '$.alarm') <> 'false' ) and ( JSON_VALUE(`log`, '$.alarm') IS NULL OR JSON_VALUE(`log`, '$.alarm') <> 'off' ) ) )",
        ),
    },
    # 嵌套 JSON 字段 + 正向 = (回归测试: 保持现状, 不加 NULL guard, key 缺失不放行)
    {
        "filters": [{"op": "=", "value": "true", "fields_name": "log.alarm", "logic_operator": None}],
        "result": (
            "where `log` is not null and length(`log`) > 1 and ( JSON_VALUE(`log`, '$.alarm') = 'true' )",
            "where NOT ( `log` is not null and length(`log`) > 1 and ( JSON_VALUE(`log`, '$.alarm') = 'true' ) )",
        ),
    },
    # 嵌套 JSON 字段 + 正向 contains (回归测试: 保持现状)
    {
        "filters": [{"op": "contains", "value": "abc", "fields_name": "log.alarm", "logic_operator": None}],
        "result": (
            "where `log` is not null and length(`log`) > 1 and ( JSON_VALUE(`log`, '$.alarm') LIKE '%abc%' )",
            "where NOT ( `log` is not null and length(`log`) > 1 and ( JSON_VALUE(`log`, '$.alarm') LIKE '%abc%' ) )",
        ),
    },
    # 嵌套字段负向 + 非嵌套字段负向混合: 仅嵌套部分加 NULL guard, 非嵌套保持原 SQL
    {
        "filters": [
            {"op": "!=", "value": "false", "fields_name": "log.alarm", "logic_operator": None},
            {"op": "!=", "value": "server_ip_a", "fields_name": "serverIp", "logic_operator": "and"},
        ],
        "result": (
            "where `log` is not null and length(`log`) > 1 and (  `serverIp` is not null  ) and ( ( JSON_VALUE(`log`, '$.alarm') IS NULL OR JSON_VALUE(`log`, '$.alarm') <> 'false' ) and `serverIp` <> 'server_ip_a' )",
            "where NOT ( `log` is not null and length(`log`) > 1 and (  `serverIp` is not null  ) and ( ( JSON_VALUE(`log`, '$.alarm') IS NULL OR JSON_VALUE(`log`, '$.alarm') <> 'false' ) and `serverIp` <> 'server_ip_a' ) )",
        ),
    },
]


class TestPatternSearch(TestCase):
    def test_init_filter_rule(self):
        ClusteringConfig.objects.create(**CLUSTERINGCONFIG_CREATE_PARAMS)
        clustering_config = ClusteringConfig.get_by_index_set_id(index_set_id=30)
        result = DataFlowHandler._init_filter_rule(
            clustering_config.filter_rules, ALL_FIELDS_DICT, clustering_config.clustering_fields
        )
        self.assertEqual(result, RESULT)

        for case in TEST_CASES:
            ClusteringConfig.objects.filter(index_set_id=30).update(filter_rules=case["filters"])
            clustering_config = ClusteringConfig.get_by_index_set_id(index_set_id=30)
            result = DataFlowHandler._init_filter_rule(
                clustering_config.filter_rules, ALL_FIELDS_DICT, clustering_config.clustering_fields
            )
            self.assertEqual(result, case["result"])

    def test_quote_sql_literal_escapes_special_chars(self):
        # 普通字符串: 仅加单引号
        self.assertEqual(DataFlowHandler._quote_sql_literal("simple"), "'simple'")
        # 空字符串
        self.assertEqual(DataFlowHandler._quote_sql_literal(""), "''")
        # 单引号: 使用 SQL 标准双单引号转义，兼容 DataFlow/Flink SQL 解析
        self.assertEqual(DataFlowHandler._quote_sql_literal("it's"), "'it''s'")
        self.assertEqual(
            DataFlowHandler._quote_sql_literal("Can't find CfgTaskItem by TaskType"),
            "'Can''t find CfgTaskItem by TaskType'",
        )
        # 反斜杠: 转义为 \\\\
        self.assertEqual(DataFlowHandler._quote_sql_literal("a\\b"), "'a\\\\b'")
        # 百分号 / 下划线 (LIKE 通配符) 透传, 由调用方决定语义
        self.assertEqual(DataFlowHandler._quote_sql_literal("50%"), "'50%'")
        self.assertEqual(DataFlowHandler._quote_sql_literal("a_b"), "'a_b'")

    def test_build_condition_list_quotes_single_quote_for_dataflow_sql(self):
        result = DataFlowHandler.build_condition_list(
            {"log": "log"},
            "log",
            {
                "fields_name": "log",
                "op": "not contains",
                "value": "Can't find CfgTaskItem by TaskType",
                "logic_operator": None,
            },
            [{"fields_name": "log"}],
        )

        self.assertEqual(result, ["`log`", "NOT LIKE", "'%Can''t find CfgTaskItem by TaskType%'"])

    def test_legacy_prefix_suffix_rules_quote_literal_values_and_group_negation(self):
        for op, sql_op, patterns, join in (
            ("starts_with", "LIKE", ["a.!%!_!!''%", "z%"], "or"),
            ("ends_with", "LIKE", ["%a.!%!_!!''", "%z"], "or"),
            ("not_starts_with", "NOT LIKE", ["a.!%!_!!''%", "z%"], "and"),
            ("not_ends_with", "NOT LIKE", ["%a.!%!_!!''", "%z"], "and"),
        ):
            with self.subTest(op=op):
                rule = {"fields_name": "context.path", "op": op, "value": ["a.%_!'", "z"]}
                expr = "JSON_VALUE(`context`, '$.path')"
                matches = [f"{expr} {sql_op} '{pattern}' ESCAPE '!'" for pattern in patterns]
                if join == "and":
                    matches = [f"( {expr} IS NULL OR {match} )" for match in matches]
                filters = [rule, {"fields_name": "log", "op": "=", "value": "ok", "logic_operator": "and"}]
                where, complement = DataFlowHandler._init_filter_rule(
                    filters, {"context": "context", "log": "log"}, "log"
                )
                expected = f"( {matches[0]} {join} {matches[1]} )"
                self.assertIn(expected, where)
                self.assertIn(expected, complement)

    def test_explicit_presence_does_not_add_a_global_not_null_guard(self):
        filters = [
            {"fields_name": "status", "op": "=", "value": "visible"},
            {"fields_name": "meta", "op": "not_exists", "logic_operator": "or"},
        ]
        where, complement = DataFlowHandler._init_filter_rule(
            filters, {"status": "status", "meta": "meta", "message": "message"}, "message"
        )
        self.assertIn("or COALESCE((NOT (`meta` IS NOT NULL)), FALSE)", where)
        self.assertIn("or COALESCE((NOT (`meta` IS NOT NULL)), FALSE)", complement)

    def test_compile_extended_predicates_and_escape_wildcard(self):
        for field, path, rule, expected in (
            ("meta", "flag", {"op": "is_false"}, "WITH UNCONDITIONAL ARRAY WRAPPER) = '[false]'"),
            ("score", "", {"op": ">=", "value": "9007199254740993"}, "DECIMAL(38, 18)) >= CAST('9007199254740993'"),
            ("meta", "name", {"op": "wildcard", "value": r"prefix\*?_%'!"}, "LIKE 'prefix*_!_!%''!!' ESCAPE '!'"),
            ("meta", "name", {"op": "!=", "value": "ignored", "match_missing": False}, "<> 'ignored'"),
            ("name", "", {"op": "not_wildcard", "value": "test*", "match_missing": True}, "`name` IS NULL OR"),
        ):
            with self.subTest(rule=rule):
                parts = DataFlowHandler.build_condition_list(
                    {field: field}, field, {"fields_name": field, **rule}, [rule], path
                )
                self.assertIn(expected, " ".join(parts))
                if rule.get("match_missing") is False:
                    self.assertNotIn("IS NULL OR", " ".join(parts))

    def test_build_doris_fields(self):
        all_fields = [
            {"field_name": "dtEventTimeStamp", "field_type": "timestamp"},
            {"field_name": "message", "field_type": "string"},
            {"field_name": "raw_message", "field_type": "string"},
            {"field_name": "attributes", "field_type": "object"},
            {"field_name": "serverIp", "field_type": "long"},
        ]
        is_dimension_fields_map = {
            "dtEventTimeStamp": "dtEventTimeStamp",
            "message": "log",
            "raw_message": "log",
            "attributes": "attributes",
            "serverIp": "serverIp",
        }

        result = DataFlowHandler._build_doris_fields(
            all_fields=all_fields,
            is_dimension_fields_map=is_dimension_fields_map,
            analyzed_fields=["message"],
            json_fields=["attributes"],
        )

        self.assertEqual(
            result[:2],
            [
                {"alias": "_startTime_", "field": "_startTime_", "type": "string", "config": ""},
                {"alias": "_endTime_", "field": "_endTime_", "type": "string", "config": ""},
            ],
        )
        self.assertEqual(len([field for field in result if field["field"] == "log"]), 1)
        self.assertIn({"alias": "log", "field": "log", "type": "string", "config": "search_en"}, result)
        self.assertIn({"alias": "attributes", "field": "attributes", "type": "string", "config": "json"}, result)
        self.assertIn({"alias": "serverIp", "field": "serverIp", "type": "long", "config": ""}, result)
        self.assertIn(
            {"alias": "dtEventTimeStamp", "field": "dtEventTimeStamp", "type": "string", "config": ""},
            result,
        )
        expected_dist_fields = {
            f"{AGGS_FIELD_PREFIX}_{pattern_level}" for pattern_level in PatternEnum.get_dict_choices().keys()
        }
        actual_dist_fields = {field["field"] for field in result if field["field"].startswith(f"{AGGS_FIELD_PREFIX}_")}
        self.assertSetEqual(actual_dist_fields, expected_dist_fields)

    def test_render_predict_flow_with_doris_storage(self):
        predict_flow = PredictDataFlowCls(
            table_name_no_id="bklog_30_clustered",
            result_table_id="2_bklog_30_clean",
            clustering_stream_source=RealTimeCls(
                fields="`log`, `dtEventTimeStamp`",
                table_name="bklog_30_clustering",
                result_table_id="2_bklog_30_clustering",
                filter_rule="",
            ),
            clustering_predict=ModelClusterPredictNodeCls(
                table_name="bklog_30_clustering_output",
                result_table_id="2_bklog_30_clustering_output",
                clustering_training_params={
                    "min_members": 1,
                    "st_list": "0.5",
                    "predefined_variables": "",
                    "delimeter": " ",
                    "max_log_length": 1024,
                    "is_case_sensitive": 0,
                    "depth": 100,
                    "max_child": 2,
                    "use_offline_model": 0,
                    "max_dist_list": "0.5",
                },
                model_release_id=1,
                model_id="model_id",
                input_fields="[]",
                output_fields="[]",
            ),
            format_signature=RealTimeCls(
                fields="`log`, `dtEventTimeStamp`",
                table_name="bklog_30_clustered",
                result_table_id="2_bklog_30_clustered",
                filter_rule="",
            ),
            bk_biz_id=2,
            storage_type=StorageTypeEnum.DORIS.value,
            doris=DorisCls(
                expires_dup="30d",
                fields=json.dumps(
                    [
                        {"alias": "_startTime_", "field": "_startTime_", "type": "string", "config": ""},
                        {"alias": "__dist_05", "field": "__dist_05", "type": "string", "config": ""},
                    ]
                ),
            ),
            doris_storage="test_doris_cluster",
        )

        rendered = DataFlowHandler._render_template(
            flow_mode=FlowMode.PREDICT_FLOW.value,
            render_obj={"predict": asdict(predict_flow)},
        )
        flow = json.loads(rendered)
        node_types = [node["node_type"] for node in flow]
        doris_node = next(node for node in flow if node["node_type"] == "doris")

        self.assertIn("doris", node_types)
        self.assertNotIn("elastic_storage", node_types)
        self.assertEqual(doris_node["cluster"], "test_doris_cluster")
        self.assertEqual(doris_node["custom_param_config"]["expires_dup"], "30d")

    @patch.object(
        DataFlowHandler,
        "get_fields_dict",
        return_value={
            "dtEventTimeStamp": "dtEventTimeStamp",
            "log": "log",
            "serverIp": "serverIp",
            "gseIndex": "gseIndex",
        },
    )
    @patch("apps.log_clustering.handlers.dataflow.dataflow_handler.DataAccessHandler.get_fields")
    @patch("apps.log_clustering.handlers.dataflow.dataflow_handler.TransferApi.bulk_create_or_update_log_router")
    @patch("apps.log_clustering.handlers.dataflow.dataflow_handler.DorisClusterHandler.get_cluster_id", return_value=88)
    def test_sync_clustered_route_with_doris_storage(
        self, mock_get_cluster_id, mock_bulk_create_or_update_log_router, mock_get_fields, _mock_get_fields_dict
    ):
        mock_get_fields.return_value = [
            {"field_name": "dtEventTimeStamp", "field_type": "timestamp"},
            {"field_name": "log", "field_type": "string"},
            {"field_name": "serverIp", "field_type": "long"},
            {"field_name": "gseIndex", "field_type": "long"},
        ]
        LogIndexSet.objects.create(**LOG_INDEX_SET_CREATE_PARAMS)
        ClusteringConfig.objects.create(
            **CLUSTERINGCONFIG_CREATE_PARAMS,
            storage_type=StorageTypeEnum.DORIS.value,
            clustered_rt="2_bklog_30_clustered",
            bkdata_etl_result_table_id="2_bklog_30_clean",
            doris_storage="test_doris_cluster",
            predict_flow={
                "doris": {
                    "fields": json.dumps(
                        [
                            {"alias": "staleField", "field": "staleField", "type": "string", "config": ""},
                        ]
                    )
                }
            },
        )

        result = DataFlowHandler.sync_clustered_route(index_set_id=30, raise_exception=True)

        self.assertTrue(result)
        # 聚类结果表所在的集群按 BkBase 实际存储解析，BkBase 查不到时回退到下发 flow 使用的集群名
        self.assertEqual(mock_get_cluster_id.call_args.kwargs["bkbase_table_id"], "2_bklog_30_clustered")
        self.assertEqual(mock_get_cluster_id.call_args.kwargs["fallback_cluster_name"], "test_doris_cluster")
        mock_bulk_create_or_update_log_router.assert_called_once()
        bulk_params = mock_bulk_create_or_update_log_router.call_args.args[0]
        self.assertEqual(bulk_params["data_label"], "bklog_index_set_30_clustered")
        table_info = bulk_params["table_info"][0]
        self.assertTrue(table_info["is_enable"])
        self.assertEqual(table_info["cluster_id"], 88)
        self.assertEqual(table_info["table_id"], "bklog_index_set_30_2_bklog_30_clustered.__doris__")
        # 同一物理字段会保留两条 alias：自定义 alias 和原始大小写字段名。
        self.assertEqual(
            table_info["query_alias_settings"],
            [
                {"field_name": "dteventtimestamp", "query_alias": "dtEventTimeStamp"},
                {"field_name": "__dist_05", "query_alias": "signature"},
                {"field_name": "serverip", "query_alias": "sip", "path_type": "string"},
                {"field_name": "log", "query_alias": "message", "path_type": "text"},
                {"field_name": "serverip", "query_alias": "serverIp"},
                {"field_name": "gseindex", "query_alias": "gseIndex"},
            ],
        )

    @patch.object(
        DataFlowHandler,
        "get_fields_dict",
        return_value={"dtEventTimeStamp": "dtEventTimeStamp", "log": "log"},
    )
    @patch("apps.log_clustering.handlers.dataflow.dataflow_handler.DataAccessHandler.get_fields", return_value=[])
    @patch("apps.log_clustering.handlers.dataflow.dataflow_handler.TransferApi.bulk_create_or_update_log_router")
    @patch(
        "apps.log_clustering.handlers.dataflow.dataflow_handler.DorisClusterHandler.get_cluster_id", return_value=None
    )
    def test_sync_clustered_doris_route_without_cluster_id(
        self, _mock_get_cluster_id, mock_bulk_create_or_update_log_router, _mock_get_fields, _mock_get_fields_dict
    ):
        """集群解析不出来时不能下发路由，否则 metadata 会把存储建到默认 Doris 集群上"""
        LogIndexSet.objects.create(**LOG_INDEX_SET_CREATE_PARAMS)
        ClusteringConfig.objects.create(
            **CLUSTERINGCONFIG_CREATE_PARAMS,
            storage_type=StorageTypeEnum.DORIS.value,
            clustered_rt="2_bklog_30_clustered",
            bkdata_etl_result_table_id="2_bklog_30_clean",
        )

        self.assertFalse(DataFlowHandler.sync_clustered_route(index_set_id=30))
        mock_bulk_create_or_update_log_router.assert_not_called()

        with self.assertRaises(DorisStorageNotExistException):
            DataFlowHandler.sync_clustered_route(index_set_id=30, raise_exception=True)
        mock_bulk_create_or_update_log_router.assert_not_called()

    @patch.object(MappingHandlers, "get_mapping_field_names", return_value=CLUSTERED_ES_FIELD_NAMES)
    @patch("apps.log_clustering.handlers.dataflow.dataflow_handler.TransferApi.bulk_create_or_update_log_router")
    def test_sync_clustered_es_route(self, mock_bulk_create_or_update_log_router, _mock_get_mapping_field_names):
        LogIndexSet.objects.create(**{**LOG_INDEX_SET_CREATE_PARAMS, "index_set_id": 31})
        ClusteringConfig.objects.create(
            **{
                **CLUSTERINGCONFIG_CREATE_PARAMS,
                "index_set_id": 31,
                "storage_type": StorageTypeEnum.ELASTICSEARCH.value,
                "clustered_rt": "2_bklog_31_clustered",
            }
        )

        result = DataFlowHandler.sync_clustered_route(index_set_id=31, raise_exception=True)

        self.assertTrue(result)
        mock_bulk_create_or_update_log_router.assert_called_once()
        bulk_params = mock_bulk_create_or_update_log_router.call_args.args[0]
        self.assertEqual(bulk_params["data_label"], "bklog_index_set_31_clustered")
        table_info = bulk_params["table_info"][0]
        self.assertTrue(table_info["is_enable"])
        self.assertEqual(table_info["cluster_id"], 6)
        self.assertEqual(table_info["index_set"], "2_bklog_31_clustered")
        self.assertEqual(table_info["table_id"], "bklog_index_set_31_2_bklog_31_clustered.__default__")
        # 与 Doris 路由一致：只继承物理字段在聚类结果表里真实存在的别名，missingField 那条被裁掉
        self.assertEqual(
            table_info["query_alias_settings"],
            [
                {"field_name": "__dist_05", "query_alias": "signature"},
                {"field_name": "serverIp", "query_alias": "sip", "path_type": "string"},
                {"field_name": "log", "query_alias": "message", "path_type": "text"},
            ],
        )

    @patch.object(MappingHandlers, "get_mapping_field_names", return_value={"log_level", "__dist_05"})
    @patch("apps.log_clustering.handlers.dataflow.dataflow_handler.TransferApi.bulk_create_or_update_log_router")
    def test_sync_clustered_es_route_skips_alias_missing_in_clustered_table(
        self, mock_bulk_create_or_update_log_router, _mock_get_mapping_field_names
    ):
        """
        入口索引集把 log_level 配成 level 的别名时，聚类结果表只有物理字段 log_level。
        整份继承会把 log_level 改写成聚类表里不存在的 level，检索必然空结果，因此这条别名必须裁掉。
        """
        LogIndexSet.objects.create(
            **{
                **LOG_INDEX_SET_CREATE_PARAMS,
                "index_set_id": 33,
                "query_alias_settings": [{"field_name": "level", "query_alias": "log_level", "path_type": "keyword"}],
            }
        )
        ClusteringConfig.objects.create(
            **{
                **CLUSTERINGCONFIG_CREATE_PARAMS,
                "index_set_id": 33,
                "storage_type": StorageTypeEnum.ELASTICSEARCH.value,
                "clustered_rt": "2_bklog_33_clustered",
            }
        )

        result = DataFlowHandler.sync_clustered_route(index_set_id=33, raise_exception=True)

        self.assertTrue(result)
        table_info = mock_bulk_create_or_update_log_router.call_args.args[0]["table_info"][0]
        self.assertEqual(
            table_info["query_alias_settings"],
            [{"field_name": "__dist_05", "query_alias": "signature"}],
        )

    @patch.object(MappingHandlers, "get_mapping_field_names", side_effect=RuntimeError("es unavailable"))
    @patch("apps.log_clustering.handlers.dataflow.dataflow_handler.TransferApi.bulk_create_or_update_log_router")
    def test_sync_clustered_es_route_keeps_all_aliases_when_mapping_request_fails(
        self, mock_bulk_create_or_update_log_router, _mock_get_mapping_field_names
    ):
        """
        字段查询失败时不裁剪，整份继承入口索引集的别名。
        此时判断不了别名指向的字段是否存在，裁掉配置正确的别名一样会让检索查不到数据；
        也不能放弃下发，create_predict_flow 用 raise_exception=True 调用，会中断建 flow 流程。
        """
        LogIndexSet.objects.create(**{**LOG_INDEX_SET_CREATE_PARAMS, "index_set_id": 34})
        ClusteringConfig.objects.create(
            **{
                **CLUSTERINGCONFIG_CREATE_PARAMS,
                "index_set_id": 34,
                "storage_type": StorageTypeEnum.ELASTICSEARCH.value,
                "clustered_rt": "2_bklog_34_clustered",
            }
        )

        result = DataFlowHandler.sync_clustered_route(index_set_id=34, raise_exception=True)

        self.assertTrue(result)
        table_info = mock_bulk_create_or_update_log_router.call_args.args[0]["table_info"][0]
        self.assertEqual(
            table_info["query_alias_settings"],
            [
                {"field_name": "__dist_05", "query_alias": "signature"},
                *LOG_INDEX_SET_CREATE_PARAMS["query_alias_settings"],
            ],
        )

    @patch.object(MappingHandlers, "get_mapping_field_names", return_value=set())
    @patch("apps.log_clustering.handlers.dataflow.dataflow_handler.TransferApi.bulk_create_or_update_log_router")
    def test_sync_clustered_es_route_keeps_all_aliases_when_mapping_empty(
        self, mock_bulk_create_or_update_log_router, _mock_get_mapping_field_names
    ):
        """
        mapping 返回空同样按"拿不到"处理：mapping 默认只取最近一天，
        新建聚类和数据断流都会是空，当成"字段都不存在"就会把别名全部抹掉。
        """
        LogIndexSet.objects.create(**{**LOG_INDEX_SET_CREATE_PARAMS, "index_set_id": 35})
        ClusteringConfig.objects.create(
            **{
                **CLUSTERINGCONFIG_CREATE_PARAMS,
                "index_set_id": 35,
                "storage_type": StorageTypeEnum.ELASTICSEARCH.value,
                "clustered_rt": "2_bklog_35_clustered",
            }
        )

        result = DataFlowHandler.sync_clustered_route(index_set_id=35, raise_exception=True)

        self.assertTrue(result)
        table_info = mock_bulk_create_or_update_log_router.call_args.args[0]["table_info"][0]
        self.assertEqual(
            table_info["query_alias_settings"],
            [
                {"field_name": "__dist_05", "query_alias": "signature"},
                *LOG_INDEX_SET_CREATE_PARAMS["query_alias_settings"],
            ],
        )

    @patch.object(MappingHandlers, "get_mapping_field_names", return_value=CLUSTERED_ES_FIELD_NAMES)
    @patch("apps.log_clustering.handlers.dataflow.dataflow_handler.TransferApi.bulk_create_or_update_log_router")
    def test_sync_clustered_es_route_uses_given_alias_settings(
        self, mock_bulk_create_or_update_log_router, _mock_get_mapping_field_names
    ):
        """
        显式传入别名时以它为准：带 Doris 标签的索引集不会把别名落到 LogIndexSet.query_alias_settings，
        回读数据库会拿到旧值，聚类路由会和源表路由长期不一致。
        """
        LogIndexSet.objects.create(**{**LOG_INDEX_SET_CREATE_PARAMS, "index_set_id": 36})
        ClusteringConfig.objects.create(
            **{
                **CLUSTERINGCONFIG_CREATE_PARAMS,
                "index_set_id": 36,
                "storage_type": StorageTypeEnum.ELASTICSEARCH.value,
                "clustered_rt": "2_bklog_36_clustered",
            }
        )

        result = DataFlowHandler.sync_clustered_route(
            index_set_id=36,
            raise_exception=True,
            query_alias_settings=[{"field_name": "log", "query_alias": "content", "path_type": "text"}],
        )

        self.assertTrue(result)
        table_info = mock_bulk_create_or_update_log_router.call_args.args[0]["table_info"][0]
        # 数据库里的 sip / message 都没有出现，说明用的是传入的别名而不是回读结果
        self.assertEqual(
            table_info["query_alias_settings"],
            [
                {"field_name": "__dist_05", "query_alias": "signature"},
                {"field_name": "log", "query_alias": "content", "path_type": "text"},
            ],
        )
        # 只改内存对象，不能把传入的别名落库
        self.assertEqual(
            LogIndexSet.objects.get(index_set_id=36).query_alias_settings,
            LOG_INDEX_SET_CREATE_PARAMS["query_alias_settings"],
        )

    def test_create_predict_flow_not_interrupted_when_clustered_mapping_empty(self):
        """
        新建聚类时结果表刚定义出来、数据还没写进 ES，mapping 必然为空。

        这一步不能失败：BkData 侧的 flow 已经创建、predict_flow_id 和 clustered_rt 已入库，
        中断会跳过 update_model_instance 和 create_online_task，
        留下 online_task_id 为空、与 BkData 侧不一致的半创建状态。
        """
        LogIndexSet.objects.create(**LOG_INDEX_SET_CREATE_PARAMS)
        ClusteringConfig.objects.create(
            **{
                **CLUSTERINGCONFIG_CREATE_PARAMS,
                "storage_type": StorageTypeEnum.ELASTICSEARCH.value,
                "bkdata_etl_result_table_id": "2_bklog_30_clean",
            }
        )
        predict_flow = {
            "clustering_predict": {"result_table_id": "2_bklog_30_clustering_output"},
            "format_signature": {"result_table_id": "2_bklog_30_clustered"},
        }

        with (
            patch("apps.log_clustering.handlers.aiops.base.FeatureToggleObject.switch", return_value=True),
            patch(
                "apps.log_clustering.handlers.aiops.base.FeatureToggleObject.toggle",
                return_value=Mock(feature_config={"project_id": 1001, "bk_biz_id": 2, "bk_username": "admin"}),
            ),
            patch(
                "apps.log_clustering.handlers.dataflow.dataflow_handler.get_online_clustering_config",
                return_value={"project_id": 1001, "bk_username": "admin"},
            ),
            patch.object(DataFlowHandler, "check_and_start_clean_task"),
            patch.object(DataFlowHandler, "get_fields_dict", return_value=ALL_FIELDS_DICT),
            patch.object(DataFlowHandler, "get_latest_released_id", return_value=1),
            patch.object(DataFlowHandler, "_init_predict_flow", return_value=object()),
            patch("apps.log_clustering.handlers.dataflow.dataflow_handler.asdict", return_value=predict_flow),
            patch.object(DataFlowHandler, "_render_template", return_value="[]"),
            patch.object(DataFlowHandler, "_set_bkdata_request_params", return_value={"project_id": 1001}),
            patch(
                "apps.log_clustering.handlers.dataflow.dataflow_handler.BkDataDataFlowApi.create_flow",
                return_value={"flow_id": 91},
            ),
            # 聚类结果表还没有索引，mapping 查不到任何字段
            patch.object(MappingHandlers, "get_mapping_field_names", return_value=set()),
            patch(
                "apps.log_clustering.handlers.dataflow.dataflow_handler.TransferApi.bulk_create_or_update_log_router"
            ) as mock_bulk_create_or_update_log_router,
            patch.object(DataFlowHandler, "get_serving_data_processing_id_config", return_value={"id": 1}),
            patch.object(DataFlowHandler, "update_model_instance"),
            patch.object(DataFlowHandler, "create_online_task", return_value={"ci_id": 7}) as mock_create_online_task,
        ):
            DataFlowHandler().create_predict_flow(30)

        # 路由照常下发，别名整份继承
        table_info = mock_bulk_create_or_update_log_router.call_args.args[0]["table_info"][0]
        self.assertEqual(
            table_info["query_alias_settings"],
            [
                {"field_name": "__dist_05", "query_alias": "signature"},
                *LOG_INDEX_SET_CREATE_PARAMS["query_alias_settings"],
            ],
        )
        # 建 flow 的后续步骤没有被跳过
        mock_create_online_task.assert_called_once()
        self.assertEqual(ClusteringConfig.objects.get(index_set_id=30).online_task_id, 7)

    @patch.object(MappingHandlers, "get_mapping_field_names", return_value=CLUSTERED_ES_FIELD_NAMES)
    @patch("apps.log_clustering.handlers.dataflow.dataflow_handler.TransferApi.bulk_create_or_update_log_router")
    def test_sync_clustered_route_uses_transfer_api_tenant_getter(
        self, mock_bulk_create_or_update_log_router, _mock_get_mapping_field_names
    ):
        LogIndexSet.objects.create(**{**LOG_INDEX_SET_CREATE_PARAMS, "index_set_id": 32})
        ClusteringConfig.objects.create(
            **{
                **CLUSTERINGCONFIG_CREATE_PARAMS,
                "index_set_id": 32,
                "storage_type": StorageTypeEnum.ELASTICSEARCH.value,
                "clustered_rt": "2_bklog_32_clustered",
            }
        )

        result = DataFlowHandler.sync_clustered_route(index_set_id=32, raise_exception=True)

        self.assertTrue(result)
        mock_bulk_create_or_update_log_router.assert_called_once()
        bulk_params = mock_bulk_create_or_update_log_router.call_args.args[0]
        self.assertEqual(bulk_params["space_type"], "bkcc")
        self.assertEqual(bulk_params["space_id"], "2")
        self.assertEqual(mock_bulk_create_or_update_log_router.call_args.kwargs, {})

    @patch("apps.log_clustering.handlers.dataflow.dataflow_handler.TransferApi.bulk_create_or_update_log_router")
    def test_sync_clustered_route_returns_false_when_index_set_missing(self, mock_bulk_create_or_update_log_router):
        ClusteringConfig.objects.create(
            **{
                **CLUSTERINGCONFIG_CREATE_PARAMS,
                "clustered_rt": "2_bklog_30_clustered",
            }
        )

        result = DataFlowHandler.sync_clustered_route(index_set_id=30)

        self.assertFalse(result)
        mock_bulk_create_or_update_log_router.assert_not_called()

    @patch("apps.log_clustering.handlers.dataflow.dataflow_handler.TransferApi.bulk_create_or_update_log_router")
    def test_sync_clustered_route_returns_false_when_clustering_config_missing(
        self, mock_bulk_create_or_update_log_router
    ):
        LogIndexSet.objects.create(**LOG_INDEX_SET_CREATE_PARAMS)

        result = DataFlowHandler.sync_clustered_route(index_set_id=30)

        self.assertFalse(result)
        mock_bulk_create_or_update_log_router.assert_not_called()

    @patch("apps.log_clustering.handlers.dataflow.dataflow_handler.TransferApi.bulk_create_or_update_log_router")
    def test_sync_clustered_route_returns_false_when_clustered_rt_missing(self, mock_bulk_create_or_update_log_router):
        LogIndexSet.objects.create(**LOG_INDEX_SET_CREATE_PARAMS)
        ClusteringConfig.objects.create(**CLUSTERINGCONFIG_CREATE_PARAMS, clustered_rt="")

        result = DataFlowHandler.sync_clustered_route(index_set_id=30)

        self.assertFalse(result)
        mock_bulk_create_or_update_log_router.assert_not_called()

    @patch("apps.log_clustering.handlers.dataflow.dataflow_handler.TransferApi.bulk_create_or_update_log_router")
    def test_sync_clustered_route_returns_false_when_doris_but_etl_rt_missing(
        self, mock_bulk_create_or_update_log_router
    ):
        LogIndexSet.objects.create(**LOG_INDEX_SET_CREATE_PARAMS)
        ClusteringConfig.objects.create(
            **{
                **CLUSTERINGCONFIG_CREATE_PARAMS,
                "storage_type": StorageTypeEnum.DORIS.value,
                "clustered_rt": "2_bklog_30_clustered",
                "bkdata_etl_result_table_id": "",
            }
        )

        result = DataFlowHandler.sync_clustered_route(index_set_id=30)

        self.assertFalse(result)
        mock_bulk_create_or_update_log_router.assert_not_called()

    @patch.object(MappingHandlers, "get_mapping_field_names", return_value=CLUSTERED_ES_FIELD_NAMES)
    @patch("apps.log_clustering.handlers.dataflow.dataflow_handler.TransferApi.bulk_create_or_update_log_router")
    def test_sync_clustered_route_returns_false_when_transfer_api_raise(
        self, mock_bulk_create_or_update_log_router, _mock_get_mapping_field_names
    ):
        mock_bulk_create_or_update_log_router.side_effect = RuntimeError("boom")
        LogIndexSet.objects.create(**LOG_INDEX_SET_CREATE_PARAMS)
        ClusteringConfig.objects.create(
            **{
                **CLUSTERINGCONFIG_CREATE_PARAMS,
                "clustered_rt": "2_bklog_30_clustered",
            }
        )

        result = DataFlowHandler.sync_clustered_route(index_set_id=30, raise_exception=False)

        self.assertFalse(result)
        mock_bulk_create_or_update_log_router.assert_called_once()

    @patch.object(MappingHandlers, "get_mapping_field_names", return_value=CLUSTERED_ES_FIELD_NAMES)
    @patch("apps.log_clustering.handlers.dataflow.dataflow_handler.TransferApi.bulk_create_or_update_log_router")
    def test_sync_clustered_route_raise_when_transfer_api_raise(
        self, mock_bulk_create_or_update_log_router, _mock_get_mapping_field_names
    ):
        mock_bulk_create_or_update_log_router.side_effect = RuntimeError("boom")
        LogIndexSet.objects.create(**LOG_INDEX_SET_CREATE_PARAMS)
        ClusteringConfig.objects.create(
            **{
                **CLUSTERINGCONFIG_CREATE_PARAMS,
                "clustered_rt": "2_bklog_30_clustered",
            }
        )

        with self.assertRaises(RuntimeError):
            DataFlowHandler.sync_clustered_route(index_set_id=30, raise_exception=True)

        mock_bulk_create_or_update_log_router.assert_called_once()
