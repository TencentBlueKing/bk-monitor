from iam.contrib.iam_migration.migrator import IAMMigrator

from bkmonitor.migrate import BaseMigration


def add_profiling_collect_mcp_permission(*args, **kwargs):
    # Profiling 主动采集会在主机上执行作业、下发计划，单独拆出管理权限点，不复用查看类的 using_apm_mcp。
    IAMMigrator("0020_profiling_collect_mcp.json").migrate()


class Migration(BaseMigration):
    dependencies = ["0019_uptime_check_metric_collection_mcp"]
    operations = [add_profiling_collect_mcp_permission]
