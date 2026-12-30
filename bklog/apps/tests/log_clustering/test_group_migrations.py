from types import SimpleNamespace
from unittest.mock import patch

import pymysql
from django.db.backends.mysql.base import DatabaseWrapper
from django.db.migrations.loader import MigrationLoader
from django.test import SimpleTestCase


class GroupMigrationTest(SimpleTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.loader = MigrationLoader(None)

    def setUp(self):
        # 测试环境使用 SQLite，离线收集 MySQL 实际生成的 DDL。
        self.db = DatabaseWrapper({})
        self.db.mysql_server_data = {"version": "8.0.41", "default_storage_engine": "InnoDB"}
        self.db.connection = pymysql.connect(defer_connect=True)

    def test_add_columns_keeps_defaults_throughout_upgrade(self):
        state = self.loader.project_state([("log_clustering", "0043_clustering_runtime_source")])
        migration = self.loader.get_migration("log_clustering", "0044_group_clustering")
        with (
            patch.object(self.db.introspection, "get_storage_engine", return_value="InnoDB"),
            self.db.schema_editor(collect_sql=True) as editor,
        ):
            migration.apply(state, editor)
        sql = "\n".join(editor.collected_sql)
        for name in ("is_group", "remark_id", "notice_group_id"):
            self.assertRegex(sql, rf"ADD COLUMN `{name}` \w+ DEFAULT 0 NOT NULL")
        self.assertNotIn("DROP DEFAULT", sql)
        self.assertIn("clustering_group_strategy", sql)

    def test_repair_only_missing_defaults(self):
        state = self.loader.project_state([("log_clustering", "0044_group_clustering")])
        migration = self.loader.get_migration("log_clustering", "0045_restore_group_column_defaults")
        self.assertIs(migration.operations[0].atomic, False)  # MySQL DDL 不能在事务中执行。
        columns = [
            [SimpleNamespace(name="is_group", default=None)],
            [SimpleNamespace(name="remark_id", default="0"), SimpleNamespace(name="notice_group_id", default=None)],
        ]
        with (
            patch.object(self.db, "cursor"),
            patch.object(self.db.introspection, "get_table_description", side_effect=columns),
            self.db.schema_editor(collect_sql=True) as editor,
        ):
            migration.apply(state, editor)
        sql = "\n".join(editor.collected_sql)
        self.assertIn("ALTER COLUMN `is_group` SET DEFAULT 0", sql)
        self.assertIn("ALTER COLUMN `notice_group_id` SET DEFAULT 0", sql)
        self.assertNotIn("ALTER COLUMN `remark_id`", sql)
