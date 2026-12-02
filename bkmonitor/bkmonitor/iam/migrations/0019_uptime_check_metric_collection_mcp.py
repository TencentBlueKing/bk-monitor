from iam.contrib.iam_migration.migrator import IAMMigrator

from bkmonitor.migrate import BaseMigration


def add_uptime_check_metric_collection_mcp_permissions(*args, **kwargs):
    # 拨测与指标采集 MCP 各自拆分为独立查询/管理权限点，便于运营统计与权限复用区分。
    IAMMigrator("0019_uptime_check_metric_collection_mcp.json").migrate()


class Migration(BaseMigration):
    dependencies = ["0018_merge_system_clients"]
    operations = [add_uptime_check_metric_collection_mcp_permissions]
