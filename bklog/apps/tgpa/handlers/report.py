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

import os

import arrow
from django.utils.functional import cached_property

from apps.log_esquery.esquery.builder.query_index_optimizer import QueryIndexOptimizer
from apps.log_esquery.esquery.client.QueryClientBkData import QueryClientBkData
from apps.log_search.models import Scenario
from apps.feature_toggle.handlers.toggle import FeatureToggleObject
from apps.tgpa.constants import (
    TGPA_REPORT_EXTEND_INFO_FIELD,
    TGPA_REPORT_FILTER_FIELDS,
    TGPA_REPORT_SOURCE_FIELDS,
    FEATURE_TOGGLE_TGPA_TASK,
    TGPA_BASE_DIR,
    TGPA_REPORT_LIST_BATCH_SIZE,
    TGPA_OPENID_SUGGEST_LIMIT,
    TGPAReportSyncStatusEnum,
)
from apps.tgpa.exceptions import TGPAFileOwnershipLookupError
from apps.tgpa.handlers.base import TGPAFileHandler
from apps.tgpa.models import TGPAReport, TGPAReportSyncRecord


class TGPAReportHandler:
    """客户端日志上报"""

    def __init__(self, bk_biz_id, report_info):
        self.bk_biz_id = bk_biz_id
        self.report_info = report_info
        self.file_name = self.report_info["file_name"]
        self.temp_dir = os.path.join(TGPA_BASE_DIR, str(self.bk_biz_id), "report", self.file_name, "temp")
        self.output_dir = os.path.join(TGPA_BASE_DIR, str(self.bk_biz_id), "report", self.file_name, "output")

    @cached_property
    def meta_fields(self):
        """
        需要注入到日志中的元数据维度
        """
        return {
            "task_id": None,
            "task_name": None,
            "openid": self.report_info.get("openid"),
            "manufacturer": self.report_info.get("manufacturer"),
            "sdk_version": self.report_info.get("os_sdk"),
            "os_type": self.report_info.get("os_type"),
            "os_version": self.report_info.get("os_version"),
            "model": self.report_info.get("model"),
            "cos_file_name": self.report_info["file_name"],
        }

    def download_and_process_file(self):
        """
        下载并处理文件
        """
        file_handler = TGPAFileHandler(self.temp_dir, self.output_dir, self.meta_fields, bk_biz_id=self.bk_biz_id)
        file_handler.download_and_process_file(self.file_name)

    @classmethod
    def _get_feature_config(cls):
        """获取 TGPA 功能配置"""
        feature_toggle = FeatureToggleObject.toggle(FEATURE_TOGGLE_TGPA_TASK)
        return feature_toggle.feature_config

    @classmethod
    def _get_result_table_id(cls):
        """获取结果表ID"""
        return cls._get_feature_config().get("tgpa_report_result_table_id")

    @classmethod
    def _build_es_query(
        cls,
        bk_biz_id,
        keyword=None,
        file_name_list=None,
        openid=None,
        extend_info=None,
        start_time=None,
        end_time=None,
    ):
        """
        构建ES DSL查询条件

        :param bk_biz_id: 业务ID
        :param keyword: 搜索关键词，匹配 openid / file_name 前缀或 extend_info 包含内容
        :param file_name_list: 文件名列表，精确匹配
        :param openid: openid，精确匹配
        :param extend_info: 扩展信息，包含匹配
        :param start_time: 开始时间，默认为七天前
        :param end_time: 结束时间，默认为当前时间
        """
        must_conditions = [{"term": {"cc_id": bk_biz_id}}]

        if keyword:
            should_conditions = [{"prefix": {field: keyword}} for field in TGPA_REPORT_FILTER_FIELDS]
            wildcard_keyword = keyword.replace("\\", "\\\\").replace("*", "\\*").replace("?", "\\?")
            should_conditions.append(
                {
                    "wildcard": {
                        TGPA_REPORT_EXTEND_INFO_FIELD: {
                            "value": f"*{wildcard_keyword}*",
                        }
                    }
                }
            )
            must_conditions.append({"bool": {"should": should_conditions, "minimum_should_match": 1}})
        if extend_info:
            wildcard_extend_info = extend_info.replace("\\", "\\\\").replace("*", "\\*").replace("?", "\\?")
            must_conditions.append(
                {
                    "wildcard": {
                        TGPA_REPORT_EXTEND_INFO_FIELD: {
                            "value": f"*{wildcard_extend_info}*",
                        }
                    }
                }
            )
        if file_name_list:
            must_conditions.append({"terms": {"file_name": file_name_list}})
        if openid:
            must_conditions.append({"term": {"openid": openid}})

        # 默认时间范围：当前时间到七天前
        if not start_time:
            start_time = int(arrow.now().shift(days=-7).timestamp() * 1000)
        if not end_time:
            end_time = int(arrow.now().timestamp() * 1000)

        must_conditions.append({"range": {"dtEventTimeStamp": {"gte": start_time, "lt": end_time}}})
        return {"bool": {"must": must_conditions}}

    @classmethod
    def _get_optimized_index(cls, result_table_id, start_time=None, end_time=None):
        """
        获取经过时间优化后的索引名
        """
        if not start_time:
            start_time = int(arrow.now().shift(days=-7).timestamp() * 1000)
        if not end_time:
            end_time = int(arrow.now().timestamp() * 1000)

        optimizer = QueryIndexOptimizer(
            indices=result_table_id,
            scenario_id=Scenario.BKDATA,
            start_time=arrow.get(start_time / 1000),
            end_time=arrow.get(end_time / 1000),
        )
        return optimizer.index

    @classmethod
    def _parse_es_response(cls, es_response):
        """
        解析 bk-data ES查询返回结果
        """
        if not es_response or not isinstance(es_response, dict):
            return 0, []

        hits_wrapper = es_response.get("hits", {})

        # total 可能是数字或 {"value": N, "relation": "..."} 结构
        raw_total = hits_wrapper.get("total", 0)
        if isinstance(raw_total, dict):
            total = raw_total.get("value", 0)
        else:
            total = raw_total

        # 从每个 hit 中提取 _source 字段
        raw_hits = hits_wrapper.get("hits", [])
        items = [hit["_source"] for hit in raw_hits if "_source" in hit]

        return total, items

    @classmethod
    def has_file_in_business(cls, bk_biz_id, file_name):
        recorded_names = TGPAReport.objects.filter(bk_biz_id=bk_biz_id, file_name=file_name).values_list(
            "file_name", flat=True
        )
        if file_name in recorded_names:
            return True

        # Downloads can outlive the dashboard's default seven-day search range.
        # Check only the requested business and file across the retained indices.
        result_table_id = cls._get_result_table_id()
        if not result_table_id:
            raise TGPAFileOwnershipLookupError()
        body = {
            "query": {"bool": {"filter": [{"term": {"cc_id": bk_biz_id}}, {"term": {"file_name": file_name}}]}},
            "size": 1,
            "_source": ["cc_id", "file_name"],
        }
        result = QueryClientBkData().query(index=f"{result_table_id}_*", body=body)
        if (
            not isinstance(result, dict)
            or not isinstance(result.get("hits"), dict)
            or result.get("timed_out")
            or (result.get("_shards") or {}).get("failed")
        ):
            raise TGPAFileOwnershipLookupError()
        _, records = cls._parse_es_response(result)
        return any(
            str(record.get("cc_id")) == str(bk_biz_id) and record.get("file_name") == file_name for record in records
        )

    @classmethod
    def get_report_count(cls, bk_biz_id, openid=None, start_time=None, end_time=None):
        """
        获取客户端日志上报文件数量
        """
        result_table_id = cls._get_result_table_id()
        es_query = cls._build_es_query(bk_biz_id, openid=openid, start_time=start_time, end_time=end_time)
        body = {"query": es_query, "size": 0}
        index = cls._get_optimized_index(result_table_id, start_time=start_time, end_time=end_time)
        client = QueryClientBkData()
        es_response = client.query(index=index, body=body)
        total, _ = cls._parse_es_response(es_response)
        return total

    @classmethod
    def get_report_list(cls, params):
        """
        获取客户端日志上报文件列表
        """
        # 获取配置
        feature_config = cls._get_feature_config()
        result_table_id = feature_config.get("tgpa_report_result_table_id")
        download_url_prefix = feature_config.get("download_url_prefix", "")

        # 分页参数
        page_size = params["pagesize"]
        offset = (params["page"] - 1) * page_size

        es_query = cls._build_es_query(
            bk_biz_id=params["bk_biz_id"],
            keyword=params.get("keyword"),
            file_name_list=[params["file_name"]] if params.get("file_name") else None,
            openid=params.get("openid"),
            extend_info=params.get("extend_info"),
            start_time=params.get("start_time"),
            end_time=params.get("end_time"),
        )

        # 构建排序条件
        sort_list = []
        order_field, order_type = params.get("order_field"), params.get("order_type")
        if order_field and order_type:
            if order_field == "file_size":
                # file_size 在 ES 中是 keyword 类型，直接排序会按字典序，需要转换为数值排序
                sort_list.append(
                    {
                        "_script": {
                            "type": "number",
                            "script": {
                                "source": "Long.parseLong(doc['file_size'].value)",
                                "lang": "painless",
                            },
                            "order": order_type.lower(),
                        }
                    }
                )
            else:
                sort_list.append({order_field: {"order": order_type.lower()}})
        sort_list.append({"dtEventTimeStamp": {"order": "desc"}})

        body = {
            "query": es_query,
            "sort": sort_list,
            "from": offset,
            "size": page_size,
            "_source": TGPA_REPORT_SOURCE_FIELDS,
        }

        # 查询ES并解析响应
        index = cls._get_optimized_index(
            result_table_id, start_time=params.get("start_time"), end_time=params.get("end_time")
        )
        client = QueryClientBkData()
        es_response = client.query(index=index, body=body)
        total, items = cls._parse_es_response(es_response)

        # 格式化字段别名: real_name -> file_path, cc_id -> bk_biz_id
        for item in items:
            if "real_name" in item:
                item["file_path"] = item.pop("real_name")
            if "cc_id" in item:
                item["bk_biz_id"] = item.pop("cc_id")

        # 补充下载地址和处理状态
        file_name_list = [item["file_name"] for item in items]
        process_info_map = cls.get_file_process_info_map(params["bk_biz_id"], file_name_list)
        for item in items:
            process_info = process_info_map.get(item["file_name"], {})
            item["download_url"] = f"{download_url_prefix}{item.get('file_name', '')}"
            item["status"] = process_info.get("status", TGPAReportSyncStatusEnum.PENDING.value)
            item["processed_at"] = process_info.get("processed_at")

        return {"total": total, "list": items}

    @classmethod
    def iter_report_list(cls, bk_biz_id, file_name_list=None, start_time=None, end_time=None):
        """
        使用迭代器模式获取客户端日志上报文件列表
        """
        # 获取配置
        result_table_id = cls._get_result_table_id()
        batch_size = TGPA_REPORT_LIST_BATCH_SIZE

        # 构建ES查询条件
        es_query = cls._build_es_query(
            bk_biz_id=bk_biz_id, file_name_list=file_name_list, start_time=start_time, end_time=end_time
        )

        # search_after 分批查询数据，排序加上_id，确保排序唯一性
        index = cls._get_optimized_index(result_table_id, start_time=start_time, end_time=end_time)
        client = QueryClientBkData()
        search_after = None
        while True:
            body = {
                "query": es_query,
                "sort": [{"dtEventTimeStamp": {"order": "desc"}}, {"_id": {"order": "desc"}}],
                "size": batch_size,
                "_source": TGPA_REPORT_SOURCE_FIELDS,
            }
            if search_after is not None:
                body["search_after"] = search_after

            es_response = client.query(index=index, body=body)
            raw_hits = es_response.get("hits", {}).get("hits", []) if es_response else []
            if not raw_hits:
                break

            for hit in raw_hits:
                item = hit.get("_source", {})
                if "real_name" in item:
                    item["file_path"] = item.pop("real_name")
                if "cc_id" in item:
                    item["bk_biz_id"] = item.pop("cc_id")
                yield item
            if len(raw_hits) < batch_size:
                break

            # 使用最后一条记录的sort值作为下一页的search_after
            search_after = raw_hits[-1]["sort"]

    @classmethod
    def get_openid_list(cls, bk_biz_id, keyword=None, start_time=None, end_time=None):
        """
        获取 openid 列表
        :param bk_biz_id: 业务ID
        :param keyword: 搜索关键字，使用前缀匹配
        :param start_time: 开始时间
        :param end_time: 结束时间，默认为当前时间
        :return: 去重后的 openid 列表
        """
        result_table_id = cls._get_result_table_id()

        # 构建基础查询条件（业务ID + 时间范围）
        must_conditions = [{"term": {"cc_id": bk_biz_id}}]
        if keyword:
            must_conditions.append({"prefix": {"openid": keyword}})
        if not start_time:
            start_time = int(arrow.now().shift(days=-7).timestamp() * 1000)
        if not end_time:
            end_time = int(arrow.now().timestamp() * 1000)
        must_conditions.append({"range": {"dtEventTimeStamp": {"gte": start_time, "lt": end_time}}})

        body = {
            "query": {"bool": {"must": must_conditions}},
            "collapse": {"field": "openid"},
            "sort": [{"dtEventTimeStamp": {"order": "desc"}}],
            "size": TGPA_OPENID_SUGGEST_LIMIT,
            "_source": ["openid"],
        }

        index = cls._get_optimized_index(result_table_id, start_time=start_time, end_time=end_time)
        client = QueryClientBkData()
        es_response = client.query(index=index, body=body)

        if not es_response or not isinstance(es_response, dict):
            return []
        raw_hits = es_response.get("hits", {}).get("hits", [])
        return [hit["_source"]["openid"] for hit in raw_hits if hit.get("_source", {}).get("openid")]

    @classmethod
    def get_file_process_info_map(cls, bk_biz_id, file_name_list) -> dict:
        reports = TGPAReport.objects.filter(bk_biz_id=bk_biz_id, file_name__in=file_name_list).values(
            "file_name", "process_status", "processed_at", "error_message"
        )
        process_info_map = {}
        for report in reports:
            if report["file_name"] not in process_info_map:
                process_info_map[report["file_name"]] = {
                    "status": report["process_status"],
                    "processed_at": report["processed_at"],
                    "error_message": report["error_message"],
                }

        return process_info_map

    @classmethod
    def get_file_status(cls, bk_biz_id, file_name_list):
        """
        获取文件处理状态
        """
        process_info_map = cls.get_file_process_info_map(bk_biz_id, file_name_list)
        return [
            {
                "file_name": file_name,
                "status": process_info_map.get(file_name, {}).get("status", TGPAReportSyncStatusEnum.PENDING.value),
                "processed_at": process_info_map.get(file_name, {}).get("processed_at"),
                "error_message": process_info_map.get(file_name, {}).get("error_message", ""),
            }
            for file_name in file_name_list
        ]

    @classmethod
    def update_process_status(cls, record_id):
        """
        更新文件处理状态
        """
        record_obj = TGPAReportSyncRecord.objects.get(id=record_id)
        if record_obj.status in [TGPAReportSyncStatusEnum.SUCCESS.value, TGPAReportSyncStatusEnum.FAILED.value]:
            return

        status_list = TGPAReport.objects.filter(record_id=record_id).values_list("process_status", flat=True).distinct()
        status_set = set(status_list)

        if TGPAReportSyncStatusEnum.PENDING.value in status_set:
            record_obj.status = TGPAReportSyncStatusEnum.RUNNING.value
        elif TGPAReportSyncStatusEnum.RUNNING.value in status_set:
            record_obj.status = TGPAReportSyncStatusEnum.RUNNING.value
        elif TGPAReportSyncStatusEnum.FAILED.value in status_set:
            record_obj.status = TGPAReportSyncStatusEnum.FAILED.value
        else:
            record_obj.status = TGPAReportSyncStatusEnum.SUCCESS.value

        record_obj.save(update_fields=["status"])
