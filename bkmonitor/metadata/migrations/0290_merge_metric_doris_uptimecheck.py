from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("metadata", "0288_metric_doris_pipeline"),
        ("metadata", "0289_uptimecheck_time_series"),
    ]

    operations = [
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
                    ("uptimecheck_time_series", "共享拨测时序链路"),
                    ("custom_format_es", "自定义格式 Elasticsearch 链路"),
                    ("custom_format_doris", "自定义格式 Doris 链路"),
                    ("metric_doris_raw", "指标明细 Doris 链路"),
                    ("metric_doris_aggregate", "指标汇总 Doris 链路"),
                ],
                max_length=255,
                verbose_name="链路策略",
            ),
        ),
    ]
