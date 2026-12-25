from pathlib import Path


ISSUE_PACKAGE = Path(__file__).resolve().parents[2] / "issue"
BKMONITOR_ROOT = Path(__file__).resolve().parents[4]


def test_issue_trend_endpoint_contract_is_registered():
    resources = (ISSUE_PACKAGE / "resources.py").read_text()
    views = (ISSUE_PACKAGE / "views.py").read_text()

    assert "class IssueTrendResource(Resource):" in resources
    assert 'endpoint="issue/trend"' in views
    assert '"issue/trend"' in views


def test_search_can_skip_legacy_trend_query():
    resources = (ISSUE_PACKAGE / "resources.py").read_text()
    handler = (ISSUE_PACKAGE / "handlers" / "issue.py").read_text()

    assert 'show_trend = serializers.BooleanField(label="展示趋势", default=True)' in resources
    assert "if show_trend:" in handler
    assert "self.add_alert_summary(issues)" in handler


def test_trend_query_sets_bucket_size_from_expanded_ids():
    handler = (ISSUE_PACKAGE / "handlers" / "issue.py").read_text()

    assert "TREND_QUERY_BATCH_SIZE = 100" in handler
    assert "for index in range(0, len(alert_query_issue_ids), TREND_QUERY_BATCH_SIZE)" in handler
    assert "bucket_size=len(batch_issue_ids)" in handler


def test_issue_list_renders_before_trend_is_loaded():
    center = BKMONITOR_ROOT / "webpack" / "src" / "trace" / "pages" / "alarm-center"
    issues_service = (center / "services" / "issues-services.ts").read_text()
    alarm_table = (center / "composables" / "use-alarm-table.ts").read_text()
    alarm_center = (center / "alarm-center.tsx").read_text()
    issues_table = (center / "alarm-issues" / "hooks" / "use-issues-table.ts").read_text()
    enhancement = (center / "alarm-issues" / "composables" / "use-issues-table-enhancement.ts").read_text()

    list_method = issues_service.split("async getFilterTableList", 1)[1].split("async getIssueTrend", 1)[0]
    assert "issueTrend" not in list_method
    assert "show_trend: false" in list_method
    # 告警中心由增强组件监听列表变化异步回填，通用表格只等待列表请求。
    assert "getIssueTrend" not in alarm_table
    assert alarm_table.index("data.value = res.data") < alarm_table.index("loading.value = false")
    assert "useIssuesTableEnhancement({" in alarm_center
    assert "data: data as Ref<IssueItem[]>" in alarm_center
    assert "fetchTrendData(newData)" in enhancement.split("watch(data,", 1)[1].split("});", 1)[0]
    assert "getIssueTrend(issues," in enhancement
    assert "issue.trend = trendMap[issue.id]" in enhancement
    # 独立 Issue 表格在解除列表加载态后再查趋势。
    assert issues_table.index("data.value = res.data") < issues_table.index("getIssueTrend")
    assert issues_table.index("loading.value = false") < issues_table.index("getIssueTrend")


def test_trend_query_reuses_outer_authorization():
    """第二次权限计算复用外层 handler 已解析的鉴权结果。

    IssueAlertDateHistogramResultResource 无 RequestSerializer，入参原样透传给
    AlertQueryHandler，parse_biz_item 命中 authorized_bizs 分支后不再做 O(全租户空间)
    的鉴权计算（实测 1.6~2.1s/次）。
    """
    handler = (ISSUE_PACKAGE / "handlers" / "issue.py").read_text()

    assert "authorized_bizs=self.authorized_bizs" in handler
    assert "unauthorized_bizs=self.unauthorized_bizs" in handler
