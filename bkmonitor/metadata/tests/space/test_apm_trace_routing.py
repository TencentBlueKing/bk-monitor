import ast
import datetime
import sys
import types
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch


ROOT = Path(__file__).resolve().parents[3]


class DatabaseError(Exception):
    pass


def _load_method_from_class(path, class_name, method_name, namespace):
    tree = ast.parse((ROOT / path).read_text())
    for node in tree.body:
        if isinstance(node, ast.ClassDef) and node.name == class_name:
            for item in node.body:
                if isinstance(item, ast.FunctionDef) and item.name == method_name:
                    exec(compile(ast.Module(body=[item], type_ignores=[]), str(path), "exec"), namespace)
                    return namespace[method_name]
    raise AssertionError(f"method {class_name}.{method_name} not found in {path}")


def _load_top_level_function(path, func_name, namespace):
    tree = ast.parse((ROOT / path).read_text())
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name == func_name:
            exec(compile(ast.Module(body=[node], type_ignores=[]), str(path), "exec"), namespace)
            return namespace[func_name]
    raise AssertionError(f"function {func_name} not found in {path}")


def _model(rows, *, error=None):
    def filter_rows(**filters):
        if error is not None:
            raise error
        selected = [
            row
            for row in rows
            if all(
                row.get(key[:-4]) in value if key.endswith("__in") else row.get(key) == value
                for key, value in filters.items()
            )
        ]
        query = Mock()
        query.values.side_effect = lambda *fields: [{field: row[field] for field in fields} for row in selected]
        return query

    manager = Mock()
    manager.filter.side_effect = filter_rows
    return SimpleNamespace(objects=manager)


class TestApmTraceRouting(unittest.TestCase):
    def _run_compose(
        self,
        *,
        bk_tenant_id,
        candidate_table_ids,
        es_map,
        doris_map,
        trace_rows,
        app_rows,
        trace_error=None,
    ):
        logger = Mock()
        namespace = {
            "Any": object,
            "DEFAULT_TENANT_ID": "system",
            "logger": logger,
        }
        compose_fn = _load_method_from_class(
            "metadata/models/space/space_table_id_redis.py",
            "SpaceTableIDRedis",
            "_compose_apm_trace_sources",
            namespace,
        )
        fake_apm_models = types.ModuleType("apm.models")
        fake_apm_models.TraceDataSource = _model(trace_rows, error=trace_error)
        fake_apm_models.ApmApplication = _model(app_rows)
        fake_apm = types.ModuleType("apm")
        fake_apm.models = fake_apm_models
        with patch.dict(sys.modules, {"apm": fake_apm, "apm.models": fake_apm_models}):
            return compose_fn(
                bk_tenant_id=bk_tenant_id,
                candidate_table_ids=candidate_table_ids,
                es_map=es_map,
                doris_map=doris_map,
            )

    def test_compose_apm_trace_sources_table_driven(self):
        ts_dt = datetime.datetime(2026, 12, 7, 10, 0, 0, tzinfo=datetime.timezone.utc)
        expected_ts = int(ts_dt.timestamp())

        cases = [
            (
                "普通租户应用接入 system 共享表并保留历史独享表路由租户",
                {
                    "bk_tenant_id": "system",
                    "candidate_table_ids": ["apm_global.shared_trace_0001"],
                    "es_map": {"apm_global.shared_trace_0001": {"retention": 7}},
                    "doris_map": {},
                    "trace_rows": [
                        {
                            "result_table_id": "apm_global.shared_trace_0001",
                            "bk_biz_id": 100,
                            "app_name": "shop",
                            "history_link_info": [
                                {
                                    "table_id": "100_bkapm.trace_shop",
                                    "switched_at": 1796608800,
                                    "retention": 14,
                                }
                            ],
                        },
                        {
                            "result_table_id": "apm_global.shared_trace_0001",
                            "bk_biz_id": 2,
                            "app_name": "pay",
                            "history_link_info": [],
                        },
                    ],
                    "app_rows": [
                        {
                            "bk_tenant_id": "tenant_a",
                            "bk_biz_id": 100,
                            "app_name": "shop",
                            "is_enabled": True,
                            "is_enabled_trace": True,
                            "is_deleted": False,
                            "update_time": ts_dt,
                        },
                        {
                            "bk_tenant_id": "system",
                            "bk_biz_id": 2,
                            "app_name": "pay",
                            "is_enabled": True,
                            "is_enabled_trace": True,
                            "is_deleted": False,
                            "update_time": ts_dt,
                        },
                    ],
                },
                {
                    "apm_global.shared_trace_0001": (
                        True,
                        [
                            {
                                "bk_tenant_id": "system",
                                "bk_biz_id": 2,
                                "app_name": "pay",
                                "is_active": True,
                                "updated_at": expected_ts,
                                "retention": 7,
                                "history_link_info": [],
                            },
                            {
                                "bk_tenant_id": "tenant_a",
                                "bk_biz_id": 100,
                                "app_name": "shop",
                                "is_active": True,
                                "updated_at": expected_ts,
                                "retention": 7,
                                "history_link_info": [
                                    {
                                        "table_id": "100_bkapm.trace_shop",
                                        "route_tenant": "tenant_a",
                                        "is_shared": False,
                                        "switched_at": 1796608800,
                                        "retention": 14,
                                    }
                                ],
                            },
                        ],
                    )
                },
            ),
            (
                "共享表全部应用迁出后仍保留 is_shared=True 且 trace_sources 为空列表",
                {
                    "bk_tenant_id": "system",
                    "candidate_table_ids": ["apm_global.shared_trace_0002"],
                    "es_map": {"apm_global.shared_trace_0002": {"retention": 7}},
                    "doris_map": {},
                    "trace_rows": [],
                    "app_rows": [],
                },
                {"apm_global.shared_trace_0002": (True, [])},
            ),
            (
                "停用应用保留并标 is_active=False，逻辑删除应用移除，独享表过滤跨租户并回退 Doris expire_days",
                {
                    "bk_tenant_id": "tenant_a",
                    "candidate_table_ids": ["100_bkapm.trace_shop", "normal.logs"],
                    "es_map": {},
                    "doris_map": {"100_bkapm.trace_shop": {"expire_days": 15}},
                    "trace_rows": [
                        {
                            "result_table_id": "100_bkapm.trace_shop",
                            "bk_biz_id": 100,
                            "app_name": "shop",
                            "history_link_info": [
                                {
                                    "table_id": "apm_global.shared_trace_0001",
                                    "switched_at": 1796605200,
                                    "retention": 7,
                                }
                            ],
                        },
                        {
                            "result_table_id": "100_bkapm.trace_shop",
                            "bk_biz_id": 101,
                            "app_name": "deleted_app",
                            "history_link_info": [],
                        },
                        {
                            "result_table_id": "100_bkapm.trace_shop",
                            "bk_biz_id": 102,
                            "app_name": "other_tenant_app",
                            "history_link_info": [],
                        },
                    ],
                    "app_rows": [
                        {
                            "bk_tenant_id": "tenant_a",
                            "bk_biz_id": 100,
                            "app_name": "shop",
                            "is_enabled": True,
                            "is_enabled_trace": False,
                            "is_deleted": False,
                            "update_time": ts_dt,
                        },
                        {
                            "bk_tenant_id": "tenant_a",
                            "bk_biz_id": 101,
                            "app_name": "deleted_app",
                            "is_enabled": True,
                            "is_enabled_trace": True,
                            "is_deleted": True,
                            "update_time": ts_dt,
                        },
                        {
                            "bk_tenant_id": "tenant_b",
                            "bk_biz_id": 102,
                            "app_name": "other_tenant_app",
                            "is_enabled": True,
                            "is_enabled_trace": True,
                            "is_deleted": False,
                            "update_time": ts_dt,
                        },
                    ],
                },
                {
                    "100_bkapm.trace_shop": (
                        False,
                        [
                            {
                                "bk_tenant_id": "tenant_a",
                                "bk_biz_id": 100,
                                "app_name": "shop",
                                "is_active": False,
                                "updated_at": expected_ts,
                                "retention": 15,
                                "history_link_info": [
                                    {
                                        "table_id": "apm_global.shared_trace_0001",
                                        "route_tenant": "system",
                                        "is_shared": True,
                                        "switched_at": 1796605200,
                                        "retention": 7,
                                    }
                                ],
                            }
                        ],
                    )
                },
            ),
        ]

        for name, kwargs, expected in cases:
            with self.subTest(name=name):
                got = self._run_compose(**kwargs)
                self.assertEqual(got, expected)

    def test_apm_query_error_propagates(self):
        with self.assertRaises(DatabaseError):
            self._run_compose(
                bk_tenant_id="system",
                candidate_table_ids=["apm_global.shared_trace_0001"],
                es_map={},
                doris_map={},
                trace_rows=[],
                app_rows=[],
                trace_error=DatabaseError("apm db unavailable"),
            )

    def test_refresh_trace_result_table_detail_groups_by_route_tenant_on_commit(self):
        callbacks = []
        fake_transaction = SimpleNamespace(on_commit=lambda fn, using=None: callbacks.append((fn, using)))
        namespace = {
            "transaction": fake_transaction,
            "DATABASE_CONNECTION_NAME": "monitor_api",
        }
        refresh_fn = _load_top_level_function(
            "apm/models/datasource.py",
            "refresh_trace_result_table_detail",
            namespace,
        )

        mock_router = Mock()
        fake_redis_module = types.ModuleType("metadata.models.space.space_table_id_redis")
        fake_redis_module.SpaceTableIDRedis = Mock(return_value=mock_router)

        refresh_fn(
            [
                ("100_bkapm.trace_shop", "tenant_a"),
                ("apm_global.shared_trace_0001", "system"),
                ("100_bkapm.trace_shop", "tenant_a"),
                ("", "tenant_a"),
            ]
        )
        self.assertEqual(len(callbacks), 1)
        callback, using = callbacks[0]
        self.assertEqual(using, "monitor_api")
        mock_router.push_table_id_detail.assert_not_called()

        with patch.dict(
            sys.modules,
            {
                "metadata": types.ModuleType("metadata"),
                "metadata.models": types.ModuleType("metadata.models"),
                "metadata.models.space": types.ModuleType("metadata.models.space"),
                "metadata.models.space.space_table_id_redis": fake_redis_module,
            },
        ):
            callback()

        self.assertEqual(mock_router.push_table_id_detail.call_count, 2)
        mock_router.push_table_id_detail.assert_any_call(
            table_id_list=["100_bkapm.trace_shop"],
            bk_tenant_id="tenant_a",
            is_publish=True,
        )
        mock_router.push_table_id_detail.assert_any_call(
            table_id_list=["apm_global.shared_trace_0001"],
            bk_tenant_id="system",
            is_publish=True,
        )


if __name__ == "__main__":
    unittest.main()
