from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("metadata", "0287_merge_doris_job_log_clustering"),
    ]

    operations = [
        migrations.CreateModel(
            name="FlowConfig",
            fields=[
                ("id", models.AutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("name", models.CharField(max_length=64, verbose_name="实例名称")),
                ("namespace", models.CharField(default="bkmonitor", max_length=64, verbose_name="命名空间")),
                ("create_time", models.DateTimeField(auto_now_add=True, verbose_name="创建时间")),
                ("last_modify_time", models.DateTimeField(auto_now=True, verbose_name="最后更新时间")),
                ("status", models.CharField(max_length=64, verbose_name="状态")),
                ("data_link_name", models.CharField(blank=True, max_length=64, verbose_name="数据链路名称")),
                ("bk_biz_id", models.BigIntegerField(verbose_name="业务ID")),
                ("bk_tenant_id", models.CharField(default="system", max_length=256, null=True, verbose_name="租户ID")),
                ("alias", models.CharField(blank=True, default="", max_length=100, verbose_name="Flow 别名")),
                (
                    "input_result_tables",
                    models.JSONField(blank=True, default=list, verbose_name="输入 BKBase 结果表引用"),
                ),
                (
                    "output_table_ids",
                    models.JSONField(blank=True, default=list, verbose_name="计算节点输出的 BKBase 结果表 ID"),
                ),
            ],
            options={
                "verbose_name": "Flow配置",
                "verbose_name_plural": "Flow配置",
                "unique_together": {("bk_tenant_id", "namespace", "name")},
            },
        ),
        migrations.AlterField(
            model_name="datalink",
            name="data_link_strategy",
            field=models.CharField(
                choices=[
                    ("bk_standard_v2_event", "标准自定义事件链路"),
                    ("bk_standard_v2_time_series", "标准单指标单表时序数据链路"),
                    ("bk_exporter_time_series", "采集插件时序数据链路"),
                    ("bk_standard_time_series", "STANDARD采集插件时序数据链路"),
                    ("bcs_federal_proxy_time_series", "联邦代理时序数据链路"),
                    ("bcs_federal_subset_time_series", "联邦子集时序数据链路"),
                    ("basereport_time_series_v1", "主机基础采集时序数据链路"),
                    ("graph_relation_time_series", "图关系时序数据链路"),
                    ("base_event_v1", "基础事件链路"),
                    ("system_proc_perf", "系统进程性能链路"),
                    ("system_proc_port", "系统进程端口链路"),
                    ("bk_log", "日志链路"),
                    ("bk_apm_tail_sampling", "APM 尾部采样链路"),
                    ("custom_format_vm", "自定义格式 VM 链路"),
                    ("custom_format_es", "自定义格式 Elasticsearch 链路"),
                    ("custom_format_doris", "自定义格式 Doris 链路"),
                ],
                max_length=255,
                verbose_name="链路策略",
            ),
        ),
    ]
