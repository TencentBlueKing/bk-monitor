"""
Tencent is pleased to support the open source community by making BK-LOG 蓝鲸日志平台 available.
Copyright (C) 2021 THL A29 Limited, a Tencent company.  All rights reserved.
License for BK-LOG 蓝鲸日志平台:
--------------------------------------------------------------------
Permission is hereby granted, free of charge, to any person obtaining a copy of this software and associated
documentation files (the "Software"), to deal in the Software without restriction, including without limitation
the rights to use, copy, modify, merge, publish, distribute, sublicense, and/or sell copies of the Software, and to
permit persons to whom the Software is furnished to do so, subject to the following conditions:
The above copyright notice and this permission notice shall be included in all copies or substantial portions of
the Software.
THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED TO
THE WARRANTIES OF MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY, WHETHER IN AN ACTION OF CONTRACT,
TORT OR OTHERWISE, ARISING FROM, OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
"""

import json
from unittest.mock import patch

from django.test import SimpleTestCase, TestCase, override_settings
from rest_framework.test import APIRequestFactory

from apps.iam import ActionEnum
from apps.tgpa.exceptions import TGPAFileOwnershipLookupError
from apps.tgpa.handlers.report import TGPAReportHandler
from apps.tgpa.models import TGPAReport
from apps.tgpa.views import TGPATaskViewSet


class TestTGPAReportHandler(SimpleTestCase):
    def test_keyword_matches_extend_info_without_changing_existing_prefix_filters(self):
        query = TGPAReportHandler._build_es_query(
            bk_biz_id=100231,
            keyword="PeopleUnVisible",
            start_time=1716000000000,
            end_time=1716600000000,
        )

        keyword_query = query["bool"]["must"][1]["bool"]

        self.assertEqual(keyword_query["minimum_should_match"], 1)
        self.assertEqual(
            keyword_query["should"],
            [
                {"prefix": {"openid": "PeopleUnVisible"}},
                {"prefix": {"file_name": "PeopleUnVisible"}},
                {
                    "wildcard": {
                        "extend_info": {
                            "value": "*PeopleUnVisible*",
                        }
                    }
                },
            ],
        )

    def test_keyword_escapes_wildcard_operators(self):
        query = TGPAReportHandler._build_es_query(
            bk_biz_id=100231,
            keyword=r"foo*bar?",
            start_time=1716000000000,
            end_time=1716600000000,
        )

        wildcard_query = query["bool"]["must"][1]["bool"]["should"][2]
        self.assertEqual(wildcard_query["wildcard"]["extend_info"]["value"], r"*foo\*bar\?*")

    def test_extend_info_uses_wildcard_match(self):
        """extend_info 参数使用包含匹配"""
        query = TGPAReportHandler._build_es_query(
            bk_biz_id=100231,
            extend_info="PeopleUnVisible",
            start_time=1716000000000,
            end_time=1716600000000,
        )

        self.assertEqual(
            query["bool"]["must"][1],
            {"wildcard": {"extend_info": {"value": "*PeopleUnVisible*"}}},
        )

    def test_extend_info_escapes_wildcard_operators(self):
        """extend_info 参数的 wildcard 做转义"""
        query = TGPAReportHandler._build_es_query(
            bk_biz_id=100231,
            extend_info=r"foo*bar?",
            start_time=1716000000000,
            end_time=1716600000000,
        )

        self.assertEqual(
            query["bool"]["must"][1],
            {"wildcard": {"extend_info": {"value": r"*foo\*bar\?*"}}},
        )


class TestTGPAReportDownloadOwnership(TestCase):
    def test_stored_report_ownership_needs_no_catalog_query(self):
        TGPAReport.objects.create(bk_biz_id=42, file_name="synthetic.zip", record_id=1)
        with patch("apps.tgpa.handlers.report.QueryClientBkData") as catalog:
            self.assertTrue(TGPAReportHandler.has_file_in_business(42, "synthetic.zip"))
        catalog.assert_not_called()

    @patch.object(TGPAReportHandler, "_get_result_table_id", return_value="synthetic")
    @patch("apps.tgpa.handlers.report.QueryClientBkData")
    def test_exact_catalog_lookup_is_independent_of_dashboard_period(self, catalog, _table):
        query = catalog.return_value.query
        query.return_value = {"hits": {"total": 1, "hits": [{"_source": {"cc_id": 42, "file_name": "synthetic.zip"}}]}}
        self.assertTrue(TGPAReportHandler.has_file_in_business(42, "synthetic.zip"))
        self.assertEqual(query.call_args.kwargs["index"], "synthetic_*")
        self.assertEqual(
            query.call_args.kwargs["body"]["query"],
            {"bool": {"filter": [{"term": {"cc_id": 42}}, {"term": {"file_name": "synthetic.zip"}}]}},
        )
        query.return_value = {"hits": {"total": 0, "hits": []}}
        self.assertFalse(TGPAReportHandler.has_file_in_business(42, "synthetic.zip"))

    @patch.object(TGPAReportHandler, "_get_result_table_id", return_value="synthetic")
    @patch("apps.tgpa.handlers.report.QueryClientBkData")
    def test_incomplete_catalog_lookup_is_distinct_from_absence(self, catalog, _table):
        catalog.return_value.query.return_value = {"timed_out": True, "hits": {"hits": []}}
        with self.assertRaises(TGPAFileOwnershipLookupError):
            TGPAReportHandler.has_file_in_business(42, "synthetic.zip")

    @patch("apps.iam.handlers.drf.Permission")
    @patch.object(TGPAReportHandler, "_get_result_table_id", return_value="synthetic")
    @patch("apps.tgpa.handlers.report.QueryClientBkData")
    @patch("apps.tgpa.handlers.task.TGPATaskHandler.stream_download_file")
    @override_settings(IGNORE_IAM_PERMISSION=False)
    def test_download_route_checks_business_and_streams_retained_reports(self, stream, catalog, _table, iam):
        stream.return_value = (iter([b"demo"]), "synthetic.zip", 4)
        query = catalog.return_value.query
        query.return_value = {"hits": {"total": 1, "hits": [{"_source": {"cc_id": 42, "file_name": "synthetic.zip"}}]}}
        view = TGPATaskViewSet.as_view({"get": "download_file"})

        response = view(APIRequestFactory().get("/", {"bk_biz_id": 42, "file_name": "synthetic.zip"}))

        self.assertTrue(response.streaming)
        self.assertEqual(b"".join(response.streaming_content), b"demo")
        self.assertEqual(query.call_args.kwargs["index"], "synthetic_*")
        self.assertEqual(
            query.call_args.kwargs["body"]["query"],
            {"bool": {"filter": [{"term": {"cc_id": 42}}, {"term": {"file_name": "synthetic.zip"}}]}},
        )
        self.assertEqual(iam.return_value.is_allowed.call_args.kwargs["action"], ActionEnum.DOWNLOAD_CLIENT_LOG)
        stream.assert_called_once_with(bk_biz_id=42, file_name="synthetic.zip")

        query.return_value = {"hits": {"total": 0, "hits": []}}
        denied = view(APIRequestFactory().get("/", {"bk_biz_id": 43, "file_name": "synthetic.zip"}))
        self.assertFalse(json.loads(denied.content)["result"])
        self.assertFalse(denied.streaming)
        self.assertEqual(stream.call_count, 1)
