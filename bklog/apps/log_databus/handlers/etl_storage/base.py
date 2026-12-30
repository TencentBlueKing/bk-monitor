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

import copy
import hashlib
import re
from typing import Any

from django.conf import settings
from django.utils.module_loading import import_string
from django.utils.translation import gettext_lazy as _

from apps.api import TransferApi
from apps.exceptions import ApiResultError, ValidationError
from apps.feature_toggle.handlers.toggle import FeatureToggleObject
from apps.log_databus.constants import (
    BKDATA_ES_TYPE_MAP,
    DEFAULT_ES_INDEX_IGNORE_ABOVE,
    DORIS_CLUSTER_TYPE,
    FIELD_TEMPLATE,
    MIN_FLATTENED_SUPPORT_VERSION,
    MIN_INDEX_IGNORE_ABOVE_SUPPORT_VERSION,
    PARSE_FAILURE_FIELD,
    STORAGE_CLUSTER_TYPE,
    V4_RESERVED_FIELD_NAMES,
    EtlConfig,
    MetadataTypeEnum,
)
from apps.log_databus.exceptions import (
    ClusteringSourceTimeMismatch,
    EtlParseTimeFieldException,
    HotColdCheckException,
)
from apps.log_databus.handlers.collector_scenario import CollectorScenario
from apps.log_databus.models import CollectorConfig, CollectorPlugin, CollectorStartRecovery
from apps.log_databus.utils.es_config import get_es_config, is_version_less_than
from apps.log_databus.utils.storage_config import build_storage_retention_config, get_storage_retention
from apps.log_search.constants import (
    DEFAULT_TIME_FIELD,
    FieldBuiltInEnum,
    FieldDataTypeEnum,
    FieldDateFormatEnum,
    TimeFieldTypeEnum,
    TimeFieldUnitEnum,
)
from apps.log_search.models import Scenario
from apps.utils import is_match_variate
from apps.utils.codecs import unicode_str_decode, unicode_str_decode_keep_non_ascii
from apps.utils.db import array_group


class EtlStorage:
    """
    清洗入库
    """

    ETL_REVISION_OPTION = "bklog_etl_revision"

    # 子类需重载
    etl_config = None
    separator_node_name = "bk_separator_object"
    path_separator_node_name = "bk_separator_object_path"
    separator_key_is_index = False

    # 会被清洗引擎写成 JSON 容器的用户字段类型，Doris 需要把它们声明为 JSON 列。
    # 取值走 _get_output_type 换算：object / flattened -> dict，nested -> nested。
    V4_JSON_FIELD_TYPES = ("object", "flattened", "nested")

    @classmethod
    def get_instance(cls, etl_config=None):
        mapping = {
            EtlConfig.BK_LOG_TEXT: "BkLogTextEtlStorage",
            EtlConfig.BK_LOG_JSON: "BkLogJsonEtlStorage",
            EtlConfig.BK_LOG_DELIMITER: "BkLogDelimiterEtlStorage",
            EtlConfig.BK_LOG_REGEXP: "BkLogRegexpEtlStorage",
        }
        try:
            etl_storage = import_string(f"apps.log_databus.handlers.etl_storage.{etl_config}.{mapping.get(etl_config)}")
            return etl_storage()
        except ImportError as error:
            raise NotImplementedError(f"{etl_config} not implement, error: {error}")

    @classmethod
    def read_bound_result_table(cls, instance):
        """只从原表读取自定义上报配置。读取失败不能退回建表或套用缓存。"""
        table = TransferApi.get_result_table_uncached({"table_id": instance.table_id}) or {}
        if (
            table.get("table_id") != instance.table_id
            or table.get("bk_data_id") is None
            or str(table["bk_data_id"]) != str(instance.bk_data_id)
            or not isinstance(table.get("option"), dict)
        ):
            raise ValidationError(_("无法确认已有结果表的归属或清洗配置，请刷新后重试"))
        return table

    @classmethod
    def get_etl_config(cls, result_table_config, default="bk_log_text"):
        """
        根据RT表配置返回etl_config类型
        """
        separator_node_action = result_table_config.get("option", {}).get("separator_node_action")
        return {"regexp": "bk_log_regexp", "delimiter": "bk_log_delimiter", "json": "bk_log_json"}.get(
            separator_node_action, default
        )

    def etl_preview(self, data, etl_params) -> list:
        """
        字段提取预览
        :param data: 日志原文
        :param etl_params: 字段提取参数
        :return: 字段列表 list
        """
        raise NotImplementedError(_("功能暂未实现"))

    def etl_preview_v4(self, data, etl_params) -> list:
        """
        V4版本字段提取预览，直接调用BkDataDatabusApi.databus_clean_debug方法
        :param data: 日志原文
        :param etl_params: 字段提取参数
        :return: 字段列表 list
        """
        raise NotImplementedError(_("V4版本功能暂未实现"))

    def get_bkdata_etl_config(self, fields, etl_params, built_in_config):
        raise NotImplementedError(_("功能暂未实现"))

    def get_result_table_config(
        self,
        fields,
        etl_params,
        built_in_config,
        es_version="5.X",
        enable_v4=False,
        storage_cluster_type=STORAGE_CLUSTER_TYPE,
    ):
        """
        配置清洗入库策略，需兼容新增、编辑
        """
        raise NotImplementedError(_("功能暂未实现"))

    def build_log_v4_data_link(self, fields: list, etl_params: dict, built_in_config: dict) -> dict:
        """
        构建V4版本的clean_rules配置
        :param fields: 字段列表
        :param etl_params: 清洗参数
        :param built_in_config: 内置配置，包含fields和time_field
        :return: clean_rules配置字典
        """
        raise NotImplementedError(_("V4版本clean_rules构建功能暂未实现"))

    def customize_result_table_config(
        self,
        params: dict,
        etl_params: dict,
        current_result_table_config: dict,
        es_version: str,
        storage_cluster_type: str,
    ) -> None:
        """在通用结果表参数组装完成后，允许具体清洗类型追加字段或 mapping 配置。"""

    @staticmethod
    def _is_v4_reserved_field(field_name: str) -> bool:
        return field_name.lower() in V4_RESERVED_FIELD_NAMES

    @classmethod
    def _validate_v4_reserved_fields(cls, fields: list):
        for field in fields:
            if field.get("is_delete"):
                continue
            field_name = field.get("alias_name") or field["field_name"]
            if cls._is_v4_reserved_field(field_name):
                raise ValidationError(_("字段名与保留字段冲突，请更换字段名") + f"：{field_name}")

    @staticmethod
    def _get_path_regexp(etl_params: dict, built_in_config: dict) -> str:
        """
        获取路径正则：优先从 etl_params["path_regexp"] 取（真实调用链），
        built_in_config["option"]["separator_configs"] 作为 fallback。
        """
        path_regexp = etl_params.get("path_regexp", "")
        if path_regexp:
            return path_regexp
        separator_configs = built_in_config.get("option", {}).get("separator_configs", [])
        if separator_configs:
            return separator_configs[0].get("separator_regexp", "")
        return ""

    def _build_path_regex_rules_v4(self, etl_params: dict, built_in_config: dict) -> list:
        """构建 path regex 提取规则"""
        path_regexp = self._get_path_regexp(etl_params, built_in_config)
        if not path_regexp:
            return []

        rules = [
            {
                "input_id": "json_data",
                "output_id": "path",
                "operator": {
                    "type": "get",
                    "key_index": [{"type": "key", "value": "filename"}],
                    "missing_strategy": None,
                },
            },
            {
                "input_id": "path",
                "output_id": "bk_separator_object_path",
                "operator": {"type": "regex", "regex": path_regexp},
            },
        ]

        pattern = re.compile(path_regexp)
        for field_name in pattern.groupindex.keys():
            rules.append(
                {
                    "input_id": "bk_separator_object_path",
                    "output_id": field_name,
                    "operator": {
                        "type": "assign",
                        "key_index": field_name,
                        "alias": field_name,
                        "output_type": "string",
                        "default_value": None,
                    },
                }
            )
        return rules

    @staticmethod
    def get_es_field_type(field):
        es_type = field.get("option", {}).get("es_type")
        if not es_type:
            es_type = FieldDataTypeEnum.get_es_field_type(field["field_type"], is_analyzed=field["is_analyzed"])
        return BKDATA_ES_TYPE_MAP.get(es_type, "string")

    @staticmethod
    def _get_output_type(field_type: str) -> str:
        """
        将字段类型转换为V4 clean_rules的output_type
        """
        type_mapping = {
            "string": "string",
            "int": "long",
            "integer": "long",
            "long": "long",
            "float": "double",
            "double": "double",
            "object": "dict",
            "nested": "nested",
            "flattened": "dict",
            "bool": "boolean",
            "boolean": "boolean",
            "keyword": "string",
            "text": "string",
        }
        return type_mapping.get(field_type, "string")

    @staticmethod
    def _convert_v3_to_v4_time_format(
        v3_time_format: str, time_zone: int = None, storage_cluster_type: str = STORAGE_CLUSTER_TYPE
    ) -> dict:
        """
        将V3时间格式转换为V4 in_place_time_parsing配置
        :param v3_time_format: V3版本的时间格式字符串
        :param time_zone: 用户配置的时区偏移（如8表示UTC+8），仅对不含内嵌时区的格式生效；
                          None时保持mapping默认值（zone=0即UTC）
        :return: V4版本的in_place_time_parsing配置字典
        """
        # V3到V4时间格式映射表
        time_format_mapping = {
            # 标准日期时间格式
            "yyyy-MM-dd HH:mm:ss": {"format": "%Y-%m-%d %H:%M:%S", "zone": 0},
            "yyyy-MM-dd HH:mm:ss,SSS": {"format": "%Y-%m-%d %H:%M:%S,%3f", "zone": 0},
            "yyyy-MM-dd HH:mm:ss.SSS": {"format": "%Y-%m-%d %H:%M:%S.%3f", "zone": 0},
            "yyyy-MM-dd HH:mm:ss.SSSSSS": {"format": "%Y-%m-%d %H:%M:%S.%6f", "zone": 0},
            "yy-MM-dd HH:mm:ss.SSSSSS": {"format": "%y-%m-%d %H:%M:%S.%6f", "zone": 0},
            "yyyy-MM-ddTHH:mm:ss.SSSSSS": {"format": "%Y-%m-%dT%H:%M:%S.%6f", "zone": 0},
            "yyyy-MM-dd+HH:mm:ss": {"format": "%Y-%m-%d+%H:%M:%S", "zone": 0},
            "MM/dd/yyyy HH:mm:ss": {"format": "%m/%d/%Y %H:%M:%S", "zone": 0},
            "yyyyMMddHHmmss": {"format": "%Y%m%d%H%M%S", "zone": 0},
            "yyyyMMdd HHmmss": {"format": "%Y%m%d %H%M%S", "zone": 0},
            "yyyyMMdd HHmmss.SSS": {"format": "%Y%m%d %H%M%S.%3f", "zone": 0},
            "yyyyMMdd HH:mm:ss.SSSSSS": {"format": "%Y%m%d %H:%M:%S.%6f", "zone": 0},
            "YYYYMMdd HH:mm:ss.SSSSSS": {"format": "%Y%m%d %H:%M:%S.%6f", "zone": 0},
            "dd/MMM/yyyy:HH:mm:ss": {"format": "%d/%b/%Y:%H:%M:%S", "zone": 0},
            "dd/MMM/yyyy:HH:mm:ssZ": {"format": "%d/%b/%Y:%H:%M:%S%:z", "zone": None},
            "dd/MMM/yyyy:HH:mm:ss Z": {"format": "%d/%b/%Y:%H:%M:%S %:z", "zone": None},
            "dd/MMM/yyyy:HH:mm:ssZZ": {"format": "%d/%b/%Y:%H:%M:%S%:z", "zone": None},
            "dd/MMM/yyyy:HH:mm:ss ZZ": {"format": "%d/%b/%Y:%H:%M:%S %:z", "zone": None},
            "rfc3339": {"format": "%+", "zone": None},
            "yyyy-MM-ddTHH:mm:ss": {"format": "%Y-%m-%dT%H:%M:%S", "zone": 0},
            "yyyy-MM-ddTHH:mm:ss.SSS": {"format": "%Y-%m-%dT%H:%M:%S.%3f", "zone": 0},
            "yyyyMMddTHHmmssZ": {"format": "%Y%m%dT%H%M%S%:z", "zone": None},
            "yyyyMMddTHHmmss.SSSSSSZ": {"format": "%Y%m%dT%H%M%S.%6f%:z", "zone": None},
            "yyyy-MM-ddTHH:mm:ss.SSSZ": {"format": "%Y-%m-%dT%H:%M:%S.%3f%:z", "zone": None},
            # 这两条的 format 以字面量 Z 结尾（不是 %z/%:z 时区占位），bkbase 无从推断时区，
            # zone 必须给值，否则 zone=None 会被判解析失败：ES 侧静默回退 utctime（时间全错），
            # doris 侧 time_fallback 不生效直接零入库
            "yyyy-MM-ddTHH:mm:ss.SSSSSSZ": {"format": "%Y-%m-%dT%H:%M:%S.%6fZ", "zone": 0},
            "YYYY-MM-DDTHH:mm:ss.SSSSSSZ": {"format": "%Y-%m-%dT%H:%M:%S.%6fZ", "zone": 0},
            "ISO8601": {"format": "%+", "zone": None},
            "yyyy-MM-ddTHH:mm:ssZ": {"format": "%Y-%m-%dT%H:%M:%S%:z", "zone": None},
            "yyyy-MM-ddTHH:mm:ss.SSSSSSZZ": {"format": "%Y-%m-%dT%H:%M:%S.%6f%:z", "zone": None},
            "yyyy.MM.dd-HH.mm.ss:SSS": {"format": "%Y.%m.%d-%H.%M.%S:%3f", "zone": 0},
            "YYYY.MM.dd-HH.mm.ss:SSS": {"format": "%Y.%m.%d-%H.%M.%S:%3f", "zone": 0},
            "date_hour_minute_second": {"format": "%Y-%m-%dT%H:%M:%S", "zone": 0},
            "date_hour_minute_second_millis": {"format": "%Y-%m-%dT%H:%M:%S.%3f", "zone": 0},
            "basic_date_time": {"format": "%Y%m%dT%H%M%S.%3f%z", "zone": None},
            "basic_date_time_no_millis": {"format": "%Y%m%dT%H%M%S%z", "zone": None},
            "basic_date_time_micros": {"format": "%Y%m%dT%H%M%S.%6f%z", "zone": None},
            "strict_date_time": {"format": "%Y-%m-%dT%H:%M:%S.%3f%:z", "zone": None},
            "strict_date_time_no_millis": {"format": "%Y-%m-%dT%H:%M:%S%:z", "zone": None},
            "strict_date_time_micros": {"format": "%Y-%m-%dT%H:%M:%S.%6f%:z", "zone": None},
            # Unix时间戳格式
            "epoch_micros": {"format": "Unix Timestamp", "zone": None},
            "Unix Time Stamp(milliseconds)": {"format": "Unix Timestamp", "zone": None},
            "epoch_millis": {"format": "Unix Timestamp", "zone": None},
            "epoch_second": {"format": "Unix Timestamp", "zone": None},
        }

        # 获取映射配置
        format_config = time_format_mapping.get(v3_time_format)
        if not format_config:
            # 如果找不到映射，使用默认配置
            zone = time_zone if time_zone is not None else 0
            if storage_cluster_type == DORIS_CLUSTER_TYPE:
                return {"format": "%Y-%m-%d %H:%M:%S", "zone": zone}
            return {
                "from": {"format": "%Y-%m-%d %H:%M:%S", "zone": zone},
                "interval_format": None,
                "to": "millis",
                "now_if_parse_failed": True,
            }

        # zone=None表示格式本身内嵌了时区信息（如%z、%:z），此时忽略用户time_zone
        # zone=0表示格式不含时区信息，可被用户time_zone覆盖
        # 注意 zone 一旦给了非 None 值就会覆盖串内偏移，所以真时区占位格式必须保持 None
        zone = format_config["zone"]
        if zone is not None and time_zone is not None:
            zone = time_zone

        if storage_cluster_type == DORIS_CLUSTER_TYPE:
            return {"format": format_config["format"], "zone": zone}
        else:
            return {
                "from": {"format": format_config["format"], "zone": zone},
                "interval_format": None,
                "to": "millis",
                "now_if_parse_failed": True,
            }

    @staticmethod
    def _has_user_time_field(built_in_config: dict) -> bool:
        """
        用户是否自定义了时间字段
        有real_path说明时间来源于bk_separator_object（用户指定字段）而非json_data（采集器默认上报）
        """
        time_field = built_in_config.get("time_field") or {}
        return "real_path" in time_field.get("option", {})

    @staticmethod
    def _build_utctime_fallback() -> dict:
        """
        用户自定义时间字段解析失败时的兜底配置
        回退到采集器（GSE）上报的utctime（UTC时间），全部失败再使用当前时间
        """
        return {
            "fallback_fields": [
                {
                    "field": "utctime",
                    "time_format": {"format": "%Y-%m-%d %H:%M:%S", "zone": 0},
                }
            ],
            "now_if_parse_failed": True,
        }

    def _build_utctime_extract_v4(self, built_in_config: dict) -> list:
        """
        仅当用户自定义时间字段时，从json_data提取utctime为输出字段，供time_fallback引用
        默认时间字段路径直接取json_data.utctime，无需额外声明
        """
        if not self._has_user_time_field(built_in_config):
            return []
        return [
            {
                "input_id": "json_data",
                "output_id": "utctime",
                "operator": {"type": "get", "key_index": [{"type": "key", "value": "utctime"}]},
            }
        ]

    def _build_built_in_fields_v4(self, built_in_config: dict, storage_cluster_type=STORAGE_CLUSTER_TYPE) -> list:
        """
        构建V4版本的内置字段规则
        :param built_in_config: 内置配置，包含fields和time_field
        :return: 内置字段规则列表
        """
        rules = []

        # 处理内置字段
        built_in_fields = built_in_config.get("fields", [])
        for field in built_in_fields:
            field_name = field["field_name"]
            alias_name = field.get("alias_name", field_name)
            # 优先使用es_type确定output_type
            field_type = field.get("option", {}).get("es_type") or field.get("field_type")

            # 跳过 flat_field=True 的字段和 log 字段，会在后面单独处理
            if field.get("flat_field", False) or field_name in ["log"]:
                continue

            rules.append(
                {
                    "input_id": "json_data",
                    "output_id": field_name,
                    "operator": {
                        "type": "assign",
                        "key_index": alias_name,
                        "alias": field_name,
                        "desc": field.get("description"),
                        "input_type": None,
                        "output_type": self._get_output_type(field_type),
                        "fixed_value": None,
                        "is_time_field": None,
                        "time_format": None,
                        "in_place_time_parsing": None,
                        "default_value": None,
                    },
                }
            )

        # 处理时间字段
        time_field = built_in_config.get("time_field")
        if time_field:
            time_field_name = time_field["field_name"]
            time_alias_name = time_field.get("alias_name", time_field_name)
            time_field_type = time_field["field_type"]

            # 获取V3时间格式并转换为V4格式
            v3_time_format = time_field.get("option", {}).get("time_format", "yyyy-MM-dd HH:mm:ss")
            v4_time_parsing = self._convert_v3_to_v4_time_format(
                v3_time_format, storage_cluster_type=storage_cluster_type
            )

            # 检查是否为纳秒级时间格式，参考transfer清洗的dtEventTimeStampNanos处理逻辑
            time_fmts = array_group(FieldDateFormatEnum.get_choices_list_dict(), "id", True)
            time_fmt = time_fmts.get(v3_time_format, {})
            is_nanos = time_fmt.get("es_format", "epoch_millis") == "strict_date_optional_time_nanos"

            # 判断是否为用户指定的时间字段：有real_path说明时间来源于bk_separator_object而非json_data
            has_user_time_field = self._has_user_time_field(built_in_config)

            # 读取用户配置的时区偏移
            user_time_zone = time_field.get("option", {}).get("time_zone")
            if user_time_zone is not None:
                user_time_zone = int(user_time_zone)

            if has_user_time_field:
                # 用户指定了时间字段，dtEventTimeStamp需要从bk_separator_object提取
                # 与dtEventTimeStampNanos同理，延迟到bk_separator_object之后生成
                built_in_config["_user_time_field"] = {
                    "time_field_name": time_field_name,
                    "time_alias_name": time_alias_name,
                    "time_field_type": time_field_type,
                    "description": time_field.get("description"),
                    "v3_time_format": v3_time_format,
                    "time_zone": user_time_zone,
                    "field_index": time_field.get("option", {}).get("field_index"),
                }
            else:
                # 默认：从json_data.utctime提取（GSE上报的采集时间）
                main_time_rules = {
                    "input_id": "json_data",
                    "output_id": time_field_name,
                    "operator": {
                        "type": "assign",
                        "key_index": time_alias_name,
                        "alias": time_field_name,
                        "desc": time_field.get("description"),
                        "input_type": None,
                        "fixed_value": None,
                        "default_value": None,
                    },
                }

                # doris 采集项自动生成 dtEventTimeStamp 字段, 无需配置
                if storage_cluster_type == STORAGE_CLUSTER_TYPE:
                    main_time_rules["operator"]["output_type"] = self._get_output_type(time_field_type)
                    main_time_rules["operator"]["is_time_field"] = None
                    main_time_rules["operator"]["time_format"] = None
                    main_time_rules["operator"]["in_place_time_parsing"] = v4_time_parsing
                    rules.append(main_time_rules)

                # 从同源生成 time 字段，Legacy 路径下 Transfer 自动生成，V4 需显式声明
                second_time_rules = {
                    "input_id": "json_data",
                    "output_id": "time",
                    "operator": {
                        "type": "assign",
                        "key_index": time_alias_name,
                        "alias": "time",
                        "desc": "data timestamp in epoch second",
                        "input_type": None,
                        "fixed_value": None,
                        "default_value": None,
                    },
                }

                if storage_cluster_type == STORAGE_CLUSTER_TYPE:
                    second_time_rules["operator"]["is_time_field"] = None
                    second_time_rules["operator"]["output_type"] = "long"
                    second_time_rules["operator"]["time_format"] = None
                    second_time_rules["operator"]["in_place_time_parsing"] = v4_time_parsing
                elif storage_cluster_type == DORIS_CLUSTER_TYPE:
                    second_time_rules["operator"]["is_time_field"] = True
                    second_time_rules["operator"]["output_type"] = "string"
                    second_time_rules["operator"]["time_format"] = v4_time_parsing
                    second_time_rules["operator"]["in_place_time_parsing"] = None

                rules.append(second_time_rules)

            # 如果是纳秒级时间格式，记录需要生成dtEventTimeStampNanos字段
            # 注意：dtEventTimeStampNanos规则需要在bk_separator_object之后生成，因为用户指定的时间字段在bk_separator_object中
            # 这里只记录is_nanos状态，实际的规则生成在_build_nanos_time_field_v4方法中
            if is_nanos:
                # 将纳秒时间字段信息存储到built_in_config中，供后续使用
                built_in_config["_nanos_time_field"] = {
                    "time_alias_name": time_alias_name,
                    "v3_time_format": v3_time_format,
                    "time_zone": user_time_zone,
                    "field_index": time_field.get("option", {}).get("field_index"),
                }

        return rules

    def _build_flat_built_in_fields_v4(self, built_in_config: dict) -> list:
        """
        构建V4版本的 flat_field=True 内置字段规则（从 iter_item 提取）
        :param built_in_config: 内置配置，包含fields
        :return: flat_field 字段规则列表
        """
        rules = []
        built_in_fields = built_in_config.get("fields", [])

        for field in built_in_fields:
            if not field.get("flat_field", False):
                continue

            field_name = field["field_name"]
            alias_name = field.get("alias_name", field_name)
            # 优先使用es_type确定output_type
            field_type = field.get("option", {}).get("es_type") or field.get("field_type")

            rules.append(
                {
                    "input_id": "iter_item",
                    "output_id": field_name,
                    "operator": {
                        "type": "assign",
                        "key_index": alias_name,
                        "alias": field_name,
                        "desc": field.get("description"),
                        "input_type": None,
                        "output_type": self._get_output_type(field_type),
                        "fixed_value": None,
                        "is_time_field": None,
                        "time_format": None,
                        "in_place_time_parsing": None,
                        "default_value": None,
                    },
                }
            )

        return rules

    def _build_user_dt_event_time_field_v4(
        self, built_in_config: dict, storage_cluster_type: str = STORAGE_CLUSTER_TYPE
    ) -> list:
        """
        构建V4版本的dtEventTimeStamp字段规则（当用户指定了时间字段时，从bk_separator_object提取）
        :param built_in_config: 内置配置，包含_user_time_field信息
        :return: dtEventTimeStamp字段规则列表；若无用户时间字段则返回空列表
        """
        rules = []
        user_time_field = built_in_config.get("_user_time_field")
        if user_time_field:
            v4_time_parsing = self._convert_v3_to_v4_time_format(
                user_time_field["v3_time_format"],
                time_zone=user_time_field.get("time_zone"),
                storage_cluster_type=storage_cluster_type,
            )

            # 用户自定义时间字段：解析失败按序回退到采集器上报的utctime，全部失败再由now_if_parse_failed收口
            time_fallback = self._build_utctime_fallback()

            field_index = user_time_field.get("field_index")
            if self.separator_key_is_index and field_index is not None:
                key_index = str(field_index - 1)
            else:
                key_index = user_time_field["time_alias_name"]

            user_time_rules = {
                "input_id": self.separator_node_name,
                "output_id": user_time_field["time_field_name"],
                "operator": {
                    "type": "assign",
                    "key_index": key_index,
                    "alias": user_time_field["time_field_name"],
                    "desc": user_time_field.get("description"),
                    "input_type": None,
                    "fixed_value": None,
                    "default_value": None,
                    "time_fallback": time_fallback,
                },
            }

            # doris 采集项自动生成 dtEventTimeStamp 字段, 无需配置
            if storage_cluster_type == STORAGE_CLUSTER_TYPE:
                user_time_rules["operator"]["output_type"] = self._get_output_type(user_time_field["time_field_type"])
                user_time_rules["operator"]["is_time_field"] = None
                user_time_rules["operator"]["time_format"] = None
                user_time_rules["operator"]["in_place_time_parsing"] = v4_time_parsing
                rules.append(user_time_rules)

            # 从同源生成time字段，Legacy路径下Transfer自动生成，V4需显式声明
            second_time_rules = {
                "input_id": self.separator_node_name,
                "output_id": "time",
                "operator": {
                    "type": "assign",
                    "key_index": key_index,
                    "alias": "time",
                    "desc": "data timestamp in epoch second",
                    "input_type": None,
                    "fixed_value": None,
                    "default_value": None,
                    "time_fallback": time_fallback,
                },
            }

            if storage_cluster_type == STORAGE_CLUSTER_TYPE:
                second_time_rules["operator"]["output_type"] = "long"
                second_time_rules["operator"]["is_time_field"] = None
                second_time_rules["operator"]["time_format"] = None
                second_time_rules["operator"]["in_place_time_parsing"] = v4_time_parsing
            elif storage_cluster_type == DORIS_CLUSTER_TYPE:
                second_time_rules["operator"]["output_type"] = "string"
                second_time_rules["operator"]["is_time_field"] = True
                second_time_rules["operator"]["time_format"] = v4_time_parsing
                second_time_rules["operator"]["in_place_time_parsing"] = None

            rules.append(second_time_rules)
        return rules

    def _build_nanos_time_field_v4(
        self, built_in_config: dict, storage_cluster_type: str = STORAGE_CLUSTER_TYPE
    ) -> list:
        """
        构建V4版本的dtEventTimeStampNanos字段规则（从bk_separator_object提取用户指定的时间字段）

        doris 同样产出该字段：bkbase 依据 is_time_field 规则自动生成的 dtEventTimeStamp 是 long 列、
        按 millis 截断，亚秒精度存不住；dtEventTimeStampNanos 落成 string 列原样保留微秒，
        是 doris 上微秒精度的唯一载体，检索侧再通过别名让 dtEventTimeStamp 透明取到它。
        :param built_in_config: 内置配置，包含_nanos_time_field信息
        :return: dtEventTimeStampNanos字段规则列表
        """
        rules = []
        nanos_time_field = built_in_config.get("_nanos_time_field")
        if nanos_time_field:
            time_alias_name = nanos_time_field["time_alias_name"]
            v3_time_format = nanos_time_field["v3_time_format"]

            # 获取纳秒级时间格式的V4配置
            nanos_v4_time_parsing = self._convert_v3_to_v4_time_format(
                v3_time_format, time_zone=nanos_time_field.get("time_zone"), storage_cluster_type=storage_cluster_type
            )

            # 用户自定义时间字段（纳秒级）解析失败时，同样按序回退到采集器utctime
            time_fallback = self._build_utctime_fallback()

            field_index = nanos_time_field.get("field_index")
            if self.separator_key_is_index and field_index is not None:
                key_index = str(field_index - 1)
            else:
                key_index = time_alias_name

            nanos_time_rules = {
                "input_id": self.separator_node_name,
                "output_id": "dtEventTimeStampNanos",
                "operator": {
                    "type": "assign",
                    "key_index": key_index,
                    "alias": "dtEventTimeStampNanos",
                    "desc": "纳秒级时间戳",
                    "input_type": None,
                    "output_type": "string",
                    "fixed_value": None,
                    "is_time_field": None,
                    "default_value": None,
                    "time_fallback": time_fallback,
                },
            }

            if storage_cluster_type == STORAGE_CLUSTER_TYPE:
                # to 是 in_place_time_parsing 专有键，纳秒输出需与 ES mapping 的
                # strict_date_optional_time_nanos 保持一致
                nanos_v4_time_parsing["to"] = "strict_date_optional_time_nanos"
                nanos_time_rules["operator"]["time_format"] = None
                nanos_time_rules["operator"]["in_place_time_parsing"] = nanos_v4_time_parsing
            elif storage_cluster_type == DORIS_CLUSTER_TYPE:
                # doris 只认扁平 time_format，带 to 会被 bkbase 拒绝；
                # 该结构在清洗阶段不做解析，原样透传，微秒得以完整保留
                nanos_time_rules["operator"]["time_format"] = nanos_v4_time_parsing
                nanos_time_rules["operator"]["in_place_time_parsing"] = None

            rules.append(nanos_time_rules)
        return rules

    def _build_extra_json_field_v4(self, etl_params: dict, fields: list) -> list:
        """
        构建V4版本的ext_json字段规则
        :param etl_params: 清洗参数
        :param fields: 字段列表
        :return: ext_json字段规则列表
        """
        rules = []
        if etl_params.get("retain_extra_json"):
            # 1. 创建临时对象，通过 delete 算子排除已定义的字段
            exclude_keys = []
            for field in fields:
                if field.get("is_delete"):
                    continue
                # 只有从 separator_node 提取的字段才需要排除
                source_field = field.get("alias_name") or field["field_name"]
                exclude_keys.append({"type": "key", "value": source_field})

            temp_output_id = f"__ext_json_temp_{self.separator_node_name}"

            # bkbase 缺省 error_strategy 为 drop：保留清洗失败日志时 separator_node 可能为 null 或非对象，
            # delete 会因输入类型不符整条丢弃，需与上游 json_de 的策略保持一致
            delete_error_strategy = "null" if self.is_retain_content_enabled(etl_params) else "drop"
            rules.append(
                {
                    "input_id": self.separator_node_name,
                    "output_id": temp_output_id,
                    "operator": {
                        "type": "delete",
                        "key_index": exclude_keys,
                        "error_strategy": delete_error_strategy,
                    },
                }
            )

            # 2. 将排除后的结果赋值给 __ext_json
            rules.append(
                {
                    "input_id": temp_output_id,
                    "output_id": "__ext_json",
                    "operator": {
                        "type": "assign",
                        "key_index": None,
                        "alias": "ext_json",
                        "desc": None,
                        "input_type": None,
                        "output_type": "dict",
                        "fixed_value": None,
                        "is_time_field": None,
                        "time_format": None,
                        "in_place_time_parsing": None,
                        "default_value": None,
                    },
                }
            )
        return rules

    def _build_storage_config_v4(
        self,
        rules: list,
        field_list: list,
        built_in_config: dict,
        storage_cluster_type: str = STORAGE_CLUSTER_TYPE,
        fields: list | None = None,
        etl_params: dict | None = None,
    ) -> dict:
        """
        构建V4数据链路的存储配置，ES与Doris二选一
        :param rules: 已生成的clean_rules
        :param field_list: 结果表字段列表
        :param built_in_config: 内置配置
        :param storage_cluster_type: 存储类型
        :param fields: 用户配置的清洗字段，用于提取 Doris 字段自定义分词符
        :param etl_params: 清洗参数，用于提取原文自定义分词符
        :return: 待合入log_v4_data_link的存储配置；非ES/Doris时返回空字典
        """
        if storage_cluster_type == STORAGE_CLUSTER_TYPE:
            return {
                "es_storage_config": {
                    "unique_field_list": built_in_config["option"]["es_unique_field_list"],
                    "timezone": 8,
                }
            }

        if storage_cluster_type != DORIS_CLUSTER_TYPE:
            return {}

        json_output_types = {self._get_output_type(field_type) for field_type in self.V4_JSON_FIELD_TYPES}
        json_fields = {rule["output_id"] for rule in rules if rule["operator"].get("output_type") in json_output_types}

        # 聚类场景（etl_flat）的字段是原样透传的，option 里没有 es_type，不能直接下标取值
        need_analysis_fields = {
            field["field_name"] for field in field_list if (field.get("option") or {}).get("es_type") == "text"
        }

        doris_storage_config = {
            "storage_keys": built_in_config["option"]["es_unique_field_list"],
            # 集合迭代顺序随进程变化，排序后下发避免同一份配置在bkbase侧反复产生无意义变更
            "json_fields": sorted(json_fields),
            "field_config_group": {"search_zh": sorted(need_analysis_fields)},
            # "flush_timeout": None
        }
        tokenizers = self._build_doris_tokenizers_v4(fields or [], etl_params or {}, need_analysis_fields)
        # 未配置自定义分词时不下发该键，避免存量采集项的 DorisBinding 产生变更
        if tokenizers:
            doris_storage_config["tokenizers"] = tokenizers

        return {"doris_storage_config": doris_storage_config}

    def _build_doris_tokenizers_v4(self, fields: list, etl_params: dict, analyzed_fields: set) -> dict:
        """
        构建 Doris 字段自定义分词规则，格式为 {字段名: 分词字符串}，如 {"log": "._=:,"}
        :param fields: 用户配置的清洗字段
        :param etl_params: 清洗参数
        :param analyzed_fields: 入库为分词类型的字段名，自定义分词只对这些字段生效
        """
        tokenizers = {"log": etl_params.get("original_text_tokenize_on_chars", "")}
        for field in fields:
            if field.get("is_delete") or not field.get("is_analyzed"):
                continue
            target_field = field["field_name"]
            if field.get("alias_name") and self.etl_config in [EtlConfig.BK_LOG_JSON]:
                target_field = field["alias_name"]
            tokenizers[target_field] = field.get("tokenize_on_chars", "")

        return {
            field_name: unicode_str_decode_keep_non_ascii(tokenize_on_chars)
            for field_name, tokenize_on_chars in sorted(tokenizers.items())
            if tokenize_on_chars and field_name in analyzed_fields
        }

    @staticmethod
    def is_retain_content_enabled(etl_params: dict) -> bool:
        """
        是否保留清洗失败日志。仅用于 V4 清洗链路：未保留原文时，清洗失败的数据没有可读内容，
        留在库里只占存储，因此在 V4 里把 enable_retain_content 收敛为 retain_original_text 的子开关。

        仅限 V4：V3（Transfer）侧 option 的取值不走这里，保持原样下发。V3 的分隔符/正则 transformer
        并不读取该 option（`TransformMapBySeparator` / `TransformMapByRegexp` 恒返回 nil error），
        改动 V3 取值既无法带来丢弃效果，又会让存量采集项行为漂移。
        :param etl_params: 清洗参数
        """
        if not etl_params.get("retain_original_text"):
            return False
        return bool(etl_params.get("enable_retain_content"))

    @classmethod
    def get_v4_parse_error_strategy(cls, etl_params: dict) -> str:
        """获取 V4 业务解析算子的失败策略。"""
        return "null" if cls.is_retain_content_enabled(etl_params) else "drop"

    def _build_parse_failure_field_v4(self, etl_params: dict) -> list:
        """
        构建V4版本的清洗失败标记字段规则
        :param etl_params: 清洗参数
        :return: 清洗失败标记字段规则列表
        """
        rules = []
        # 仅由 record_parse_failure 决定，不与 retain_original_text 联动：分隔符/正则在两条链路上
        # 都没有丢弃失败记录的能力，若此时抹掉 __parse_failure，失败记录会退化成「字段全空且无法
        # 判断失败原因」的数据，比保留标记更糟。须与 get_result_table_fields 的判定保持一致。
        if etl_params.get("record_parse_failure"):
            rules.append(
                {
                    "input_id": self.separator_node_name,
                    "output_id": PARSE_FAILURE_FIELD,
                    "operator": {
                        "type": "assign",
                        "key_index": PARSE_FAILURE_FIELD,
                        "alias": PARSE_FAILURE_FIELD,
                        "desc": _("清洗失败标记"),
                        "input_type": None,
                        "output_type": "boolean",
                        "fixed_value": None,
                        "is_time_field": None,
                        "time_format": None,
                        "in_place_time_parsing": None,
                        "default_value": None,
                    },
                }
            )
        return rules

    @staticmethod
    def generate_hash_str(
        type: str, field_name: str, field_alias: str, is_case_sensitive: bool, tokenize_on_chars: str, length: int = 8
    ) -> str:
        """
        根据字段的配置生成简化的hash值
        因为监控的索引分裂的判断条件只对比了option的es_analyzer, 当参数变动的时候, 利用生成新的hash值来触发分裂索引
        """
        data = {
            "field_name": field_name,
            "field_alias": field_alias,
            "is_case_sensitive": is_case_sensitive,
            "tokenize_on_chars": tokenize_on_chars,
        }
        # 将字典按照key的顺序转换为字符串, 防止顺序不固定导致的hash值不一致
        data_str = "".join([f"{k}{v}" for k, v in sorted(data.items())])
        # 使用SHA256算法生成hash值
        hash_obj = hashlib.sha256(data_str.encode("utf-8"))
        hash_str = hash_obj.hexdigest()[:length]
        # 截取指定长度的子串作为hash值
        return f"{type}_{hash_str}"

    def generate_field_analyzer_name(
        self, field_name: str, field_alias: str, is_case_sensitive: bool, tokenize_on_chars: str
    ) -> str:
        """
        生成analyzer名称
        """
        # 当大小写敏感和自定义分词器都为空时, 不使用自定义analyzer
        if not is_case_sensitive and not tokenize_on_chars:
            return ""
        if tokenize_on_chars:
            # 将unicode编码的字符串转换为正常字符串
            tokenize_on_chars = unicode_str_decode(tokenize_on_chars)
        return self.generate_hash_str("analyzer", field_name, field_alias, is_case_sensitive, tokenize_on_chars)

    @staticmethod
    def generate_field_tokenizer_name(field_name: str, field_alias: str, tokenize_on_chars: str) -> str:
        """
        生成tokenizer名称, 因为analyzer和tokenizer的名称是一一对应的, 所以不用特别的hash值
        """
        if not tokenize_on_chars:
            return ""
        return f"tokenizer_{field_name}_{field_alias}"

    def generate_fields_analysis(self, fields: list[dict[str, Any]], etl_params: dict[str, Any]) -> dict[str, Any]:
        """
        构建各个字段的分词器
        """
        result = {
            "analyzer": {},
            "tokenizer": {},
        }
        # 保留原文, 处理原文分词器
        if etl_params.get("retain_original_text", False):
            analyzer_name = self.generate_field_analyzer_name(
                field_name="log",
                field_alias="data",
                is_case_sensitive=etl_params.get("original_text_is_case_sensitive", False),
                tokenize_on_chars=etl_params.get("original_text_tokenize_on_chars", ""),
            )
            if analyzer_name:
                tokenizer_name = self.generate_field_tokenizer_name(
                    field_name="log",
                    field_alias="data",
                    tokenize_on_chars=etl_params.get("original_text_tokenize_on_chars", ""),
                )
                result["analyzer"][analyzer_name] = {
                    "type": "custom",
                    "filter": [],
                }
                # 大小写不敏感的时候，需要加入lowercase
                if not etl_params.get("original_text_is_case_sensitive", False):
                    result["analyzer"][analyzer_name]["filter"].append("lowercase")
                if tokenizer_name:
                    result["analyzer"][analyzer_name]["tokenizer"] = tokenizer_name
                    original_text_tokenize_on_chars = etl_params.get("original_text_tokenize_on_chars", "")
                    if original_text_tokenize_on_chars:
                        original_text_tokenize_on_chars = unicode_str_decode(original_text_tokenize_on_chars)
                    result["tokenizer"][tokenizer_name] = {
                        "type": "char_group",
                        "tokenize_on_chars": [x for x in original_text_tokenize_on_chars],
                    }
                else:
                    # 自定义分词器为空时, 使用standard分词器, 不传es会报错
                    result["analyzer"][analyzer_name]["tokenizer"] = "standard"
        # 处理用户配置的清洗字段
        for field in fields:
            if not field.get("is_analyzed", False):
                continue
            analyzer_name = self.generate_field_analyzer_name(
                field_name=field.get("field_name", ""),
                field_alias=field.get("alias_name", ""),
                is_case_sensitive=field.get("is_case_sensitive", False),
                tokenize_on_chars=field.get("tokenize_on_chars", ""),
            )
            if not analyzer_name:
                continue
            tokenizer_name = self.generate_field_tokenizer_name(
                field_name=field.get("field_name", ""),
                field_alias=field.get("alias_name", ""),
                tokenize_on_chars=field.get("tokenize_on_chars", ""),
            )
            result["analyzer"][analyzer_name] = {
                "type": "custom",
                "filter": [],
            }
            # 大小写不敏感的时候，需要加入lowercase
            if not field.get("is_case_sensitive", False):
                result["analyzer"][analyzer_name]["filter"].append("lowercase")
            if tokenizer_name:
                result["analyzer"][analyzer_name]["tokenizer"] = tokenizer_name
                tokenize_on_chars = field.get("tokenize_on_chars", "")
                if tokenize_on_chars:
                    tokenize_on_chars = unicode_str_decode(tokenize_on_chars)
                result["tokenizer"][tokenizer_name] = {
                    "type": "char_group",
                    "tokenize_on_chars": [x for x in tokenize_on_chars],
                }
            else:
                result["analyzer"][analyzer_name]["tokenizer"] = "standard"
        return result

    def get_result_table_fields(
        self, fields, etl_params, built_in_config, es_version="5.X", storage_cluster_type=STORAGE_CLUSTER_TYPE
    ):
        """
        META
        """
        # field_list
        field_list = copy.deepcopy(built_in_config.get("fields", []))
        etl_flat = etl_params.get("etl_flat", False)

        # 是否保留原文
        if etl_params.get("retain_original_text"):
            # 保留原文默认text类型大小写敏感
            es_analyzer = self.generate_field_analyzer_name(
                field_name="log",
                field_alias="data",
                is_case_sensitive=etl_params.get("original_text_is_case_sensitive", False),
                tokenize_on_chars=etl_params.get("original_text_tokenize_on_chars", ""),
            )
            original_text_field = {
                "field_name": "log",
                "field_type": "string",
                "tag": "metric",
                "alias_name": "data",
                "description": "original_text",
                "option": {"es_type": "text", "es_include_in_all": True}
                if es_version.startswith("5.")
                else {"es_type": "text"},
            }
            if es_analyzer:
                original_text_field["option"]["es_analyzer"] = es_analyzer
            field_list.append(original_text_field)

        # 是否保留用户未定义字段
        if etl_params.get("retain_extra_json"):
            field_list.append(
                {
                    "field_name": "__ext_json",
                    "field_type": "object",
                    "tag": "dimension",
                    "alias_name": "ext_json",
                    "description": _("用户未定义JSON字段"),
                    "option": {
                        "es_type": "object",
                        "es_doc_values": True,
                        "es_include_in_all": False,
                        "real_path": f"{self.separator_node_name}.ext_json",
                    }
                    if es_version.startswith("5.")
                    else {
                        "es_type": "object",
                        "es_doc_values": True,
                        "real_path": f"{self.separator_node_name}.ext_json",
                    },
                },
            )

        # 增加清洗失败标记（结果表字段为 V3/V4 共用，不随 retain_original_text 联动）
        if etl_params.get("record_parse_failure"):
            field_list.append(
                {
                    "field_name": PARSE_FAILURE_FIELD,
                    "field_type": "boolean",
                    "tag": "dimension",
                    "alias_name": PARSE_FAILURE_FIELD,
                    "description": _("清洗失败标记"),
                    "option": {
                        "es_type": "boolean",
                        "es_doc_values": True,
                        "es_include_in_all": False,
                        "real_path": f"{self.separator_node_name}.{PARSE_FAILURE_FIELD}",
                    }
                    if es_version.startswith("5.")
                    else {
                        "es_type": "boolean",
                        "es_doc_values": True,
                        "real_path": f"{self.separator_node_name}.{PARSE_FAILURE_FIELD}",
                    },
                },
            )

        # 默认使用上报时间做为数据时间
        time_field = built_in_config["time_field"]
        nano_time_field = None
        built_in_keys = FieldBuiltInEnum.get_choices()

        etl_field_index = 1
        clustering_default_fields = self._get_log_clustering_default_fields()
        is_nanos = False
        for field in fields:
            # 当在聚类场景的时候 不做下面的format操作
            if etl_flat and field["field_name"] in clustering_default_fields:
                field_list.append(field)
                continue
            # 过滤掉删除的字段
            if field["is_delete"]:
                continue

            # 设置字段的来源与目标存储
            source_field = field["field_name"]
            target_field = field["field_name"]
            if field.get("alias_name") and self.etl_config in [EtlConfig.BK_LOG_JSON]:
                target_field = field["alias_name"]

            if target_field.lower() in built_in_keys:
                raise ValidationError(_("字段不能与标准字段重复") + f":{target_field}")

            if not is_match_variate(target_field):
                raise ValidationError(_("字段名不符合变量规则"))

            if (
                storage_cluster_type == STORAGE_CLUSTER_TYPE
                and field["field_type"] == FieldDataTypeEnum.FLATTENED.value
                and is_version_less_than(es_version, MIN_FLATTENED_SUPPORT_VERSION)
            ):
                raise ValidationError(_(f"ES版本{es_version}不支持 flattened 字段类型"))

            option = field.get("option") or {}

            # option, 非时间字段的option里的time_zone和time_format都为"", 不需要入库
            field_option = {k: v for k, v in option.items() if k not in ["time_zone", "time_format", "es_format"]}
            field_option["field_index"] = etl_field_index
            etl_field_index += 1

            # ES_TYPE
            field_option["es_type"] = FieldDataTypeEnum.get_es_field_type(
                field["field_type"], is_analyzed=field["is_analyzed"]
            )
            # 分词场景下, 自定义分词器
            if field["is_analyzed"]:
                analyzer_name = self.generate_field_analyzer_name(
                    field_name=field["field_name"],
                    field_alias=field.get("alias_name", ""),
                    is_case_sensitive=field.get("is_case_sensitive", False),
                    tokenize_on_chars=field.get("tokenize_on_chars", ""),
                )
                if analyzer_name:
                    field_option["es_analyzer"] = analyzer_name

            # ES_INCLUDE_IN_ALL
            if field["is_analyzed"] and es_version.startswith("5."):
                field_option["es_include_in_all"] = True

            # ES_DOC_VALUES
            field_option["es_doc_values"] = field["is_dimension"]

            if not etl_flat:
                # REAL_PATH
                field_option["real_path"] = f"{self.separator_node_name}.{source_field}"

            # 时间字段处理
            if field["is_time"]:
                time_field["alias_name"] = source_field
                if field_option.get("real_path"):
                    time_field["option"]["real_path"] = field_option["real_path"]
                time_field["option"]["time_zone"] = field["option"]["time_zone"]
                time_field["option"]["time_format"] = field["option"]["time_format"]
                time_field["option"]["field_index"] = field_option["field_index"]

                # 时间精度设置
                time_fmts = array_group(FieldDateFormatEnum.get_choices_list_dict(), "id", True)
                time_fmt = time_fmts.get(field["option"]["time_format"], {})
                if time_fmt.get("es_format", "epoch_millis") == "strict_date_optional_time_nanos":
                    time_field["option"]["es_format"] = "epoch_millis"
                    time_field["option"]["es_type"] = "date"
                    time_field["option"]["timestamp_unit"] = "ms"
                    is_nanos = True
                else:
                    time_field["option"]["es_format"] = time_fmt.get("es_format", "epoch_millis")
                    time_field["option"]["es_type"] = time_fmt.get("es_type", "date")
                    time_field["option"]["timestamp_unit"] = time_fmt.get("timestamp_unit", "ms")
                if time_fmt.get("is_custom"):
                    # 如果是自定义时间格式,加入time_layout字段
                    time_field["option"]["time_layout"] = time_fmt.get("description", "")

                # 注入默认值
                time_field["option"]["default_function"] = "fn:timestamp_from_utctime"

                # 删除原时间字段配置
                field_option["es_doc_values"] = False

                nano_time_field = copy.deepcopy(time_field)
                nano_time_field["field_name"] = "dtEventTimeStampNanos"
                nano_time_field["option"]["es_format"] = time_fmt.get("es_format", "epoch_millis")
                nano_time_field["option"]["es_type"] = time_fmt.get("es_type", "date")
                nano_time_field["option"]["timestamp_unit"] = time_fmt.get("timestamp_unit", "ms")

            # 加入字段列表
            field_list.append(
                {
                    "field_name": target_field,
                    "field_type": FieldDataTypeEnum.get_meta_field_type(field_option["es_type"]),
                    "tag": "dimension" if field_option.get("es_doc_values", True) else "metric",
                    "description": field.get("description"),
                    "option": field_option,
                }
            )

        field_list.append(time_field)
        if is_nanos:
            field_list.append(nano_time_field)
        return {"fields": field_list, "time_field": time_field}

    def _build_save_config(
        self, fields, etl_params, builtin, es_version, enable_v4, storage_cluster_type, table, source=None
    ):
        # 聚类重存复用已生效的字段映射。普通保存按表单选择重新生成取值规则。
        inherit = (
            source is not None
            and enable_v4
            and storage_cluster_type == STORAGE_CLUSTER_TYPE
            and table.get("field_list")
            and self.get_etl_config(table, default=EtlConfig.BK_LOG_TEXT) == self.etl_config
        )
        source_keys = {}
        if inherit:
            source_keys = {f["field_name"]: f.get("alias_name") or f["field_name"] for f in table["field_list"]}
            for field in [*builtin["fields"], builtin["time_field"]]:
                if field["field_name"] in source_keys:
                    field["alias_name"] = source_keys[field["field_name"]]
        if source is not None:
            keys = source["result_table"]["option"].get("es_unique_field_list")
            if "es_storage_config" in source:
                keys = source["es_storage_config"]["unique_field_list"]
            if keys is not None:
                builtin["option"]["es_unique_field_list"] = keys
        generated = self.get_result_table_config(
            fields,
            etl_params,
            builtin,
            es_version=es_version,
            enable_v4=enable_v4,
            storage_cluster_type=storage_cluster_type,
        )
        self.add_metadata_path_configs(etl_params.get("path_regexp", ""), generated)
        if source is not None:
            original = source["result_table"]
            if (generated["option"].get("separator_configs") or []) != (
                original["option"].get("separator_configs") or []
            ):
                raise ValidationError(_("清洗路径提取配置已变化"))
            self._validate_clustering_source_time(original, generated)
            # Transfer 首次切换时还没有 V4 ES Binding，沿用正常保存生成的存储配置。
            if "es_storage_config" in source:
                generated["option"]["log_v4_data_link"]["es_storage_config"] = source["es_storage_config"]

        if not inherit or not generated["option"].get("log_v4_data_link"):
            return generated
        option = generated["option"]["log_v4_data_link"]
        if self.etl_config in (EtlConfig.BK_LOG_JSON, EtlConfig.BK_LOG_REGEXP, EtlConfig.BK_LOG_DELIMITER):
            source_key = table["option"].get("separator_node_source", "data")
            if not isinstance(source_key, str) or not source_key:
                raise ValidationError("Active separator_node_source must be a non-empty string")
            parser_inputs = [
                rule["operator"]
                for rule in option["clean_rules"]
                if rule["input_id"] == "iter_item"
                and rule["output_id"] == "iter_string"
                and rule["operator"]["type"] == "get"
            ]
            if len(parser_inputs) != 1:
                raise ValidationError("Clean parser input could not be uniquely identified")
            generated["option"]["separator_node_source"] = source_key
            parser_inputs[0]["key_index"] = [{"type": "key", "value": source_key}]

        if source_keys.get("log", "data") != "data":
            for field in generated["field_list"]:
                if field["field_name"] == "log":
                    field["alias_name"] = source_keys["log"]
            for rule in option["clean_rules"]:
                if (
                    rule.get("input_id") == "iter_item"
                    and rule.get("output_id") == "log"
                    and rule["operator"]["type"] == "assign"
                ):
                    rule["operator"]["key_index"] = source_keys["log"]
        return generated

    def _validate_clustering_source_time(self, original, generated):
        previous = self._time_extraction(original["field_list"])
        current = self._time_extraction(generated["field_list"])
        old_time = next((field for field in original["field_list"] if field["field_name"] == "time"), None)
        if (
            old_time
            and (
                "time" in previous
                or old_time.get("alias_name")
                or old_time.get("default_value")
                or old_time.get("is_disabled")
            )
            and not any(field["field_name"] == "time" for field in generated["field_list"])
        ):
            primary_time = next(
                (field for field in original["field_list"] if field["field_name"] == "dtEventTimeStamp"), {}
            )
            legacy_option = old_time.get("option") or {}
            primary_option = primary_time.get("option") or {}
            # 旧表可能显式登记 time，V4 则用与 dtEventTimeStamp 同源的 Clean 规则产出。
            time_rules = [
                (
                    rule["input_id"],
                    {k: v for k, v in rule["operator"].items() if k not in {"alias", "desc", "output_type"}},
                )
                for rule in generated["option"].get("log_v4_data_link", {}).get("clean_rules", [])
                if rule["output_id"] in {"time", "dtEventTimeStamp"}
            ]
            if (
                not previous.get("time")
                or previous["time"] != previous.get("dtEventTimeStamp")
                or (old_time.get("alias_name") or "time") != (primary_time.get("alias_name") or "dtEventTimeStamp")
                or any(
                    legacy_option.get(key) != primary_option.get(key) for key in ("field_index", "es_type", "es_format")
                )
                or (old_time.get("default_value") or "") != (primary_time.get("default_value") or "")
                or old_time.get("is_disabled")
                or len(time_rules) != 2
                or time_rules[0] != time_rules[1]
            ):
                raise ClusteringSourceTimeMismatch(_("清洗字段 time 的取值或时间配置已变化"))
            previous.pop("time")
        if previous != current:
            raise ClusteringSourceTimeMismatch(_("清洗字段取值或时间配置已变化"))

    @staticmethod
    def _time_extraction(fields):
        keys = ("real_path", "time_zone", "time_format", "time_layout", "timestamp_unit", "default_function")
        result = {}
        for field in fields:
            option = dict(field.get("option") or {})
            # metadata 比较 Consul 方向字段，此处比较 RT 方向的输出名。
            if (
                field["field_name"] in {"dtEventTimeStamp", "time"}
                and not option.get("real_path")
                and not option.get("default_function")
                and option.get("es_type") == "date"
                and option.get("time_format") == "yyyy-MM-dd HH:mm:ss"
                and option.get("time_zone") == 0
                and option.get("timestamp_unit") is None
            ):
                option["timestamp_unit"] = "s"
            if any(option.get(key) is not None for key in keys):
                result[field["field_name"]] = tuple(option.get(key) for key in keys)
        return result

    def update_or_create_result_table(
        self,
        instance: CollectorConfig | CollectorPlugin,
        table_id: str,
        storage_cluster_id: int,
        retention: int,
        allocation_min_days: int,
        storage_replies: int,
        fields: list = None,
        etl_params: dict = None,
        es_version: str = "5.X",
        hot_warm_config: dict = None,
        es_shards: int = settings.ES_SHARDS,
        index_settings: dict = None,
        sort_fields: list = None,
        target_fields: list = None,
        total_shards_per_node: int = None,
        labels: dict = None,
        storage_cluster_type=STORAGE_CLUSTER_TYPE,
        resave_v4_source=None,
        *,
        sync_result_table=False,
        etl_revision=None,
        approved_ticket_sn=None,
        before_write=None,
        current_table=None,
    ):
        """
        创建或更新结果表
        :param instance: 采集项配置/采集插件
        :param table_id: 结果表ID
        :param storage_cluster_id: 存储集群id
        :param retention: 数据保留时间
        :param allocation_min_days: 执行分配的等待天数
        :param storage_replies: 存储副本数量
        :param fields: 字段列表
        :param etl_params: 清洗配置
        :param es_version: es
        :param hot_warm_config: 冷热数据配置
        :param es_shards: es分片数
        :param index_settings: 索引配置
        :param sort_fields: 排序字段
        :param target_fields: 定位字段
        :param total_shards_per_node: 每个节点的分片总数
        :param storage_cluster_type: 存储集群类型
        """
        from apps.log_databus.handlers.collector import CollectorHandler

        # ES 配置
        es_config = get_es_config(instance.get_bk_biz_id())

        # 时间格式
        date_format = es_config["ES_DATE_FORMAT"]

        # ES-分片数
        instance.storage_shards_nums = es_shards

        # ES-副本数
        instance.storage_replies = storage_replies

        # 需要切分的大小阈值，单位（GB）
        if not instance.storage_shards_size:
            instance.storage_shards_size = es_config["ES_SHARDS_SIZE"]
        slice_size = instance.storage_shards_nums * instance.storage_shards_size

        # index分片时间间隔，单位（分钟）
        slice_gap = es_config["ES_SLICE_GAP"]

        # 自定义analysis配置
        analysis = self.generate_fields_analysis(fields=fields, etl_params=etl_params)
        # ES兼容—mapping设置
        param_mapping = {
            "dynamic_templates": [
                {
                    "strings_as_keywords": {
                        "match_mapping_type": "string",
                        "mapping": {"norms": "false", "type": "keyword"},
                    }
                }
            ],
        }
        if es_version.startswith("5."):
            param_mapping["_all"] = {"enabled": True}
            param_mapping["include_in_all"] = False

        params = {
            "bk_data_id": instance.bk_data_id,
            # 必须为 库名.表名
            "table_id": CollectorHandler.build_result_table_id(instance.get_bk_biz_id(), table_id),
            "table_name_zh": instance.get_name(),
            "is_custom_table": True,
            "schema_type": "free",
            "default_storage": storage_cluster_type,
            "default_storage_config": {
                "cluster_id": storage_cluster_id,
                "storage_cluster_id": storage_cluster_id,
                **build_storage_retention_config(storage_cluster_type, retention),
                "date_format": date_format,
                "slice_size": slice_size,
                "slice_gap": slice_gap,
                "mapping_settings": param_mapping,
                "index_settings": {
                    "number_of_shards": instance.storage_shards_nums,
                    "number_of_replicas": instance.storage_replies,
                    "analysis": analysis,
                },
            },
            "is_time_field_only": True,
            "bk_biz_id": instance.get_bk_biz_id(),
            "label": instance.category_id,
            "option": {},
            "field_list": [],
        }
        if labels is not None:
            params["labels"] = labels
        index_settings = copy.deepcopy(index_settings or {})
        if (
            storage_cluster_type == STORAGE_CLUSTER_TYPE
            and es_version.split(".", 1)[0] in {"8", "9"}
            and "codec" not in index_settings
            and "codec" not in index_settings.get("index", {})
        ):
            index_settings.setdefault("index.codec", "best_compression")
        # ES 8.16+ 支持索引级 index.mapping.ignore_above，避免超长 keyword/flattened 在 DocumentParser 阶段整条拒写丢数。
        if (
            storage_cluster_type == STORAGE_CLUSTER_TYPE
            and not is_version_less_than(es_version, MIN_INDEX_IGNORE_ABOVE_SUPPORT_VERSION)
            and not self._has_index_mapping_ignore_above(index_settings)
        ):
            index_settings.setdefault("index.mapping.ignore_above", DEFAULT_ES_INDEX_IGNORE_ABOVE)
        if total_shards_per_node is not None and total_shards_per_node > 0:
            index_settings.update({"index.routing.allocation.total_shards_per_node": total_shards_per_node})
        params["default_storage_config"]["index_settings"].update(index_settings)

        # 增加冷热集群配置参数
        params = self._deal_hot_warm_config(allocation_min_days, hot_warm_config, params)

        previous_revision = None
        # 聚类重存使用本次回读的字段与清洗配置，metadata 持锁校验同一版本。
        if resave_v4_source is not None:
            current_result_table_config = resave_v4_source["result_table"]
            table_id = current_result_table_config["table_id"]
            if not table_id or table_id != instance.table_id or table_id != params["table_id"]:
                raise ValidationError(_("原结果表不存在或已变更"))
        elif before_write and instance.table_id:
            # 已有关联的自定义上报只能修改原表。读失败时不能退回建表，也不能用缓存推断写前版本。
            table_id = params["table_id"] = instance.table_id
            current_result_table_config = current_table or self.read_bound_result_table(instance)
            previous_revision = current_result_table_config["option"].get(self.ETL_REVISION_OPTION)
        else:
            table_id = ""
            current_result_table_config = {}
            # 首次建表可能已在远端成功、本地回滚。重试必须读取本次生效的表，不能用旧缓存。
            initial_write = bool(etl_revision) and not instance.table_id
            read_table = TransferApi.get_result_table_uncached if initial_write else TransferApi.get_result_table
            try:
                current_result_table_config = read_table({"table_id": params["table_id"]})
                table_id = current_result_table_config.get("table_id")
            except ApiResultError:
                pass
            if initial_write and current_result_table_config:
                options = current_result_table_config.get("option")
                if (
                    table_id != params["table_id"].lower()
                    or current_result_table_config.get("bk_data_id") is None
                    or str(current_result_table_config["bk_data_id"]) != str(instance.bk_data_id)
                    or not isinstance(options, dict)
                    or current_result_table_config.get("is_enable") is None
                ):
                    raise ValidationError(_("无法确认已有结果表的归属或清洗配置，请刷新后重试"))
                previous_revision = options.get(self.ETL_REVISION_OPTION)
                if not current_result_table_config["is_enable"]:
                    # 只允许复用本采集项因工单替换而补停的同一版本，和新规则一起同步启用。
                    stopped = CollectorStartRecovery.unbound_tables(instance, table_id)
                    if (
                        not approved_ticket_sn
                        or approved_ticket_sn != instance.itsm_ticket_sn
                        or not previous_revision
                        or not stopped.filter(payload__etl_revision=previous_revision).exists()
                    ):
                        raise ValidationError(_("已有结果表已停用，请核对采集项状态"))
                    params["is_enable"] = True
                # 本地 V4 开关随事务回滚时，按远端版本重新生成本次请求的清洗规则。
                if options.get("enable_log_v4_data_link", bool(options.get("log_v4_data_link"))):
                    instance.enable_v4 = True

        if not table_id and (
            storage_cluster_type == DORIS_CLUSTER_TYPE
            or FeatureToggleObject.switch("log_v4_data_link", instance.get_bk_biz_id())
        ):
            if hasattr(instance, "enable_v4"):
                instance.enable_v4 = True
                # 带版本的首次建表由 TransferEtlHandler 统一保存，避免提前提交 V4 和分片配置。
                if not etl_revision:
                    instance.save()

        # 获取清洗配置
        collector_scenario = CollectorScenario.get_instance(collector_scenario_id=instance.collector_scenario_id)
        built_in_config = collector_scenario.get_built_in_config(
            es_version,
            self.etl_config,
            storage_cluster_type=storage_cluster_type,
            sort_fields=sort_fields,
            target_fields=target_fields,
        )
        enable_v4 = getattr(instance, "enable_v4", False)

        if resave_v4_source is not None:
            enable_v4 = True

        if not enable_v4:
            # 如果将 doris 作为存储集群, 则强制开启 v4 清洗
            if storage_cluster_type == DORIS_CLUSTER_TYPE:
                enable_v4 = True

        etl_params["bk_biz_id"] = instance.get_bk_biz_id()
        result_table_config = self._build_save_config(
            fields,
            etl_params,
            built_in_config,
            es_version,
            enable_v4,
            storage_cluster_type,
            current_result_table_config,
            resave_v4_source,
        )
        is_nanos = False
        for rt_field in result_table_config["field_list"]:
            if rt_field["field_name"] == "dtEventTimeStampNanos":
                is_nanos = True
                break

        params.update(result_table_config)

        # 基类只提供扩展时机，不感知 __ext_json 等清洗类型私有语义。
        # 此处已有完整 field_list 和 mapping_settings，子类可以在异步下发前做最终定制。
        self.customize_result_table_config(
            params=params,
            etl_params=etl_params,
            current_result_table_config=current_result_table_config,
            es_version=es_version,
            storage_cluster_type=storage_cluster_type,
        )

        # 用户清洗字段可能与内置 scenario 字段同名（如 Windows 事件采集的 winEventProviderName），
        # field_list 重复会导致下发 metadata 时 table_id+field_name 唯一键冲突，modify_result_table 整体失败。
        # built_in 字段在 field_list 中位于用户字段之前，按出现顺序去重即可保证内置定义优先生效。
        seen_field_names = set()
        deduped_field_list = []
        for rt_field in params["field_list"]:
            field_name = rt_field.get("field_name")
            if field_name in seen_field_names:
                continue
            seen_field_names.add(field_name)
            deduped_field_list.append(rt_field)
        params["field_list"] = deduped_field_list

        # IaaS 兼容：创建/修改 RT 时传入与 router 一致的 index_set 和查询选项
        params["default_storage_config"]["index_set"] = params["table_id"].replace(".", "_")

        index_set_obj = None
        if hasattr(instance, "index_set_id") and instance.index_set_id:
            from apps.log_search.models import LogIndexSet

            index_set_obj = LogIndexSet.objects.filter(index_set_id=instance.index_set_id).first()

        tf_name = index_set_obj.time_field if index_set_obj and index_set_obj.time_field else DEFAULT_TIME_FIELD
        tf_type = (
            index_set_obj.time_field_type
            if index_set_obj and index_set_obj.time_field_type
            else TimeFieldTypeEnum.DATE.value
        )
        tf_unit = (
            index_set_obj.time_field_unit
            if index_set_obj and index_set_obj.time_field_unit
            else TimeFieldUnitEnum.MILLISECOND.value
        )
        params["option"]["need_add_time"] = instance.collector_scenario_id != Scenario.ES
        params["option"]["time_field"] = {"name": tf_name, "type": tf_type, "unit": tf_unit}

        # 字段mapping优化
        for field in params["field_list"]:
            # 如果datetype不支持doc_values，则不设置doc_values，避免meta判断类型不一致创建新的index
            if "es_doc_values" in field.get("option", {}):
                if field["option"]["es_doc_values"] or field["option"]["es_type"] in ["date", "text"]:
                    del field["option"]["es_doc_values"]
            # 移除计分
            if "es_type" in field.get("option", {}) and field["option"]["es_type"] in ["text"]:
                field["option"]["es_norms"] = False

        # 时间默认为维度
        if "time_option" in params and "es_doc_values" in params["time_option"]:
            del params["time_option"]["es_doc_values"]

        # 版本与结果表一起提交，区分同一集群上先后成功的两次写入。
        if etl_revision:
            params["option"][self.ETL_REVISION_OPTION] = etl_revision

        # 创建与修改都可能在响应超时后才提交。建表时 metadata 会将完整表名转为小写。
        if before_write:
            before_write(
                table_id or params["table_id"].lower(),
                is_nanos,
                {"creating": not table_id, "previous_revision": previous_revision},
            )

        # 兼容插件与采集项
        if not table_id:
            # 创建结果表
            params["is_enable"] = True
            table_id = TransferApi.create_result_table(params)["table_id"]
        else:
            # 更新结果表
            params["table_id"] = table_id
            from apps.log_databus.tasks.collector import modify_result_table, modify_result_table_sync

            if resave_v4_source is None:
                # 首次本地关联时远端可能已建表。带版本的恢复任务只对应已同步提交的结果表。
                if sync_result_table or etl_revision:
                    modify_result_table_sync(params)
                else:
                    modify_result_table.delay(params)
            else:
                params["clustering_source"] = {
                    "data_id": instance.bk_data_id,
                    "revision": resave_v4_source["source_revision"],
                }
                modify_result_table_sync(params)

        # 带版本的提交由 TransferEtlHandler 在可对账的范围内落库，包括首次保存 table_id。
        changed_fields = []
        if resave_v4_source is not None and not instance.enable_v4:
            instance.enable_v4 = True
            changed_fields.append("enable_v4")
        if hasattr(instance, "is_nanos") and instance.is_nanos != is_nanos:
            instance.is_nanos = is_nanos
            changed_fields.append("is_nanos")

        if not instance.table_id:
            instance.table_id = table_id
            if not etl_revision:
                instance.save()
        elif changed_fields and not etl_revision:
            instance.save(update_fields=changed_fields)

        return {"table_id": instance.table_id, "params": params}

    @staticmethod
    def get_max_fields_index(field_list: list[dict]):
        """
        得到field_list中最大的field_index
        """
        field_index_list = [0]
        for item in field_list:
            field_option = item.get("option")
            if not field_option:
                continue
            field_index = field_option.get("field_index")
            if field_index:
                field_index_list.append(field_index)
        return max(field_index_list)

    def add_metadata_path_configs(self, etl_path_regexp: str, result_table_config: dict):
        """
        往结果表中添加元数据的路径配置
        :param etl_path_regexp: 采集路径分割正则
        :param result_table_config: 需要更新的结果表配置
        :return:
        """
        if not etl_path_regexp:
            return

        # 加入路径的清洗配置
        result_table_config["option"]["separator_configs"] = [
            {
                "separator_node_name": self.path_separator_node_name,
                "separator_node_action": "regexp",
                "separator_node_source": "filename",
                "separator_regexp": etl_path_regexp,
            }
        ]

        field_list = result_table_config["field_list"]
        etl_field_index = self.get_max_fields_index(field_list) + 1

        pattern = re.compile(etl_path_regexp)
        match_fields = list(pattern.groupindex.keys())
        for field_name in match_fields:
            result_table_config["field_list"].append(
                {
                    "description": "",
                    "field_name": field_name,
                    "field_type": "string",
                    "option": {
                        "metadata_type": MetadataTypeEnum.PATH.value,
                        "es_doc_values": True,
                        "es_type": "keyword",
                        "field_index": etl_field_index,
                        "real_path": f"{self.path_separator_node_name}.{field_name}",
                    },
                    "tag": "dimension",
                }
            )
            etl_field_index += 1

    @classmethod
    def switch_result_table(cls, collector_config: CollectorConfig, is_enable=True):
        """
        起停result_table
        :param collector_config: 采集项
        :param is_enable: 是否有效
        :return:
        """
        params = {
            "bk_data_id": collector_config.bk_data_id,
            # 必须为 库名.表名
            "table_id": f"{collector_config.table_id}",
            "is_enable": is_enable,
            "bk_biz_id": collector_config.bk_biz_id,
        }
        TransferApi.switch_result_table(params)
        return True

    @classmethod
    def parse_result_table_config(cls, result_table_config, result_table_storage=None, fields_dict=None):
        """
        根据meta配置返回前端格式
        :param result_table_config metadata_get_result_table
        :param result_table_storage metadata_get_result_table_storage
        :param 从mappings拉取的的字段信息
        """
        fields_dict = fields_dict or {}

        # 存储配置 && 清洗配置
        # 对账版本仅供内部核对，不属于可编辑的清洗参数。保留原始结果表选项。
        etl_params = (result_table_config.get("option") or {}).copy()
        etl_params.pop(cls.ETL_REVISION_OPTION, None)
        collector_config = {"etl_params": etl_params}
        if result_table_storage:
            collector_config["storage_cluster_id"] = result_table_storage["cluster_config"]["cluster_id"]
            collector_config["storage_cluster_name"] = result_table_storage["cluster_config"].get("cluster_name", "")
            collector_config["storage_display_name"] = result_table_storage["cluster_config"].get("display_name", "")
            collector_config["retention"] = get_storage_retention(result_table_storage["storage_config"])
            collector_config["allocation_min_days"] = result_table_storage["storage_config"].get("warm_phase_days")

        # 字段
        built_in_fields = FieldBuiltInEnum.get_choices()
        field_list = []
        time_fields = [item for item in result_table_config["field_list"] if item["field_name"] == "dtEventTimeStamp"]
        if not time_fields:
            raise EtlParseTimeFieldException()
        time_field = copy.deepcopy(time_fields[0])

        # log clustering fields
        log_clustering_fields = cls._get_log_clustering_default_fields()
        for field in result_table_config["field_list"]:
            # 加入大小写敏感和分词配置
            final_field_dict = fields_dict.get(field["field_name"])
            if final_field_dict:
                field.update(
                    {
                        "is_case_sensitive": final_field_dict.get("is_case_sensitive", False),
                        "tokenize_on_chars": final_field_dict.get("tokenize_on_chars", ""),
                    }
                )

            # 判断是不是标准字段
            if not field.get("is_built_in", False):
                field["is_built_in"] = True if field["field_name"].lower() in built_in_fields else False

            # 聚类保留字段
            if field["field_name"] in log_clustering_fields:
                continue

            # 如果有指定别名，则需要调转位置(field_name：ES入库的字段名称；alias_name：数据源的字段名称)
            field_option = field.get("option", {})
            if field_option.get("real_path"):
                if cls.path_separator_node_name in field_option["real_path"]:
                    field["alias_name"] = field_option["real_path"].replace(f"{cls.path_separator_node_name}.", "")
                else:
                    field["alias_name"] = field_option["real_path"].replace(f"{cls.separator_node_name}.", "")

            if field.get("alias_name"):
                field["field_name"], field["alias_name"] = field["alias_name"], field["field_name"]

            # 如果别名与field_name相同，则不返回
            if field["field_name"] == field["alias_name"]:
                field["alias_name"] = ""

            # 时间字段处理
            field["is_time"] = False
            if field["field_name"] == time_field["alias_name"]:
                field["is_time"] = True
                field["is_dimension"] = True
                # option
                field_es_type = field["option"]["es_type"]
                field["option"] = time_field["option"]
                field["option"]["time_zone"] = int(time_field["option"]["time_zone"])
                field["option"]["es_type"] = field_es_type

            es_type = field_option.get("es_type", "keyword")

            # 字段类型
            field["field_type"] = FieldDataTypeEnum.get_field_type(es_type)

            # 分词字段设置
            field["is_analyzed"] = False
            if es_type == "text":
                field["is_analyzed"] = True
                field["is_dimension"] = False
            field["is_delete"] = field.get("is_delete", False)

            # 如果未设置维度，则获取es_doc_values的值
            if "is_dimension" not in field:
                field["is_dimension"] = field_option.get("es_doc_values", True)
                if field_option.get("es_type") == "text":
                    field["is_dimension"] = False

            field_list.append(field)

        # 添加删除字段
        if result_table_config["option"].get("separator_fields_remove"):
            fields_remove = result_table_config["option"]["separator_fields_remove"].split(",")
            for field_name in fields_remove:
                field_name = field_name.strip()
                if field_name == "":
                    continue

                field_info = copy.deepcopy(FIELD_TEMPLATE)
                field_info["field_name"] = field_name
                field_list.append(field_info)

        collector_config["fields"] = sorted(field_list, key=lambda x: x.get("option", {}).get("field_index", 0))
        return collector_config

    def _to_bkdata_assign(self, field):
        key = field.get("alias_name")
        if not key:
            key = field.get("field_name")
        return {
            "key": key,
            "assign_to": key,
            "type": self.get_es_field_type(field),
        }

    def _to_bkdata_assign_obj(self, field):
        key = field.get("alias_name")
        if not key:
            key = field.get("field_name")
        return {
            "key": key,
            "assign_to": key,
            "type": self.get_es_field_type(field),
        }

    def _get_built_in_fields_type_fields(self, built_in_fields):
        built_in_fields_type_object = [field for field in built_in_fields if field["field_type"] == "object"]
        built_in_fields_no_type_object = [field for field in built_in_fields if field["field_type"] != "object"]
        if len(built_in_fields_no_type_object) == 0:
            access_built_in_fields_type_object = []
        else:
            access_built_in_fields_type_object = [
                {
                    "type": "assign",
                    "subtype": "assign_json",
                    "label": "label2af98b",
                    "assign": [self._to_bkdata_assign_obj(field)],
                    "next": None,
                }
                for field in built_in_fields_type_object
            ]
        return built_in_fields_type_object, built_in_fields_no_type_object, access_built_in_fields_type_object

    def _to_bkdata_conf(self, time_field):
        return {
            "output_field_name": "timestamp",
            "time_format": time_field["option"]["time_format"].replace("YY", "yy").replace("DD", "dd"),
            "timezone": time_field["option"]["time_zone"],
            "encoding": "UTF-8",
            "timestamp_len": 0,
            "time_field_name": time_field.get("alias_name"),
        }

    def _get_bkdata_default_fields(self, built_in_fields, time_field):
        result = [
            self._to_bkdata_assign(built_in_field)
            for built_in_field in built_in_fields
            if not built_in_field.get("flat_field", False)
        ]
        if not time_field.get("option", {}).get("real_path"):
            result.append(self._to_bkdata_assign(time_field))
        result.append(
            self._to_bkdata_assign({"field_name": "time", "alias_name": "time", "option": {"es_type": "long"}})
        )
        return result

    @classmethod
    def _get_log_clustering_default_fields(cls):
        return {field["field_name"] for field in CollectorScenario.log_clustering_fields()}

    def get_path_field_configs(self, etl_path_regexp: str, field_list: list[dict]):
        """
        获取路径清洗配置
        """
        if not etl_path_regexp:
            return []

        etl_field_index = self.get_max_fields_index(field_list) + 1
        path_field_config_list = []
        pattern = re.compile(etl_path_regexp)
        match_fields = list(pattern.groupindex.keys())
        for field_name in match_fields:
            path_field_config_list.append(
                {
                    "description": "",
                    "field_name": field_name,
                    "field_type": "string",
                    "option": {
                        "metadata_type": MetadataTypeEnum.PATH.value,
                        "es_doc_values": True,
                        "es_type": "keyword",
                        "field_index": etl_field_index,
                        "real_path": f"{self.path_separator_node_name}.{field_name}",
                    },
                    "tag": "dimension",
                }
            )
            etl_field_index += 1
        return path_field_config_list

    def separate_fields_config(self, field_list: list[dict]):
        """
        把log和path的字段配置分开
        """
        log_fields = []
        path_fields = []
        for item in field_list:
            field_option = item.get("option") or {}
            if self.path_separator_node_name in field_option.get("real_path", ""):
                path_fields.append(item)
            else:
                log_fields.append(item)
        return log_fields, path_fields

    def add_path_configs(self, path_fields: list[dict], etl_path_regexp: str, bkdata_json_config):
        """
        把路径配置添加到bkdata_json_config中
        """
        if not etl_path_regexp or not path_fields:
            return
        path_config = {
            "type": "access",
            "subtype": "access_obj",
            "label": "labeld3fa8a",
            "key": "filename",
            "result": "filename",
            "default_type": "null",
            "default_value": "",
            "next": {
                "type": "fun",
                "method": "regex_extract",
                "label": "label533df5",
                "args": [
                    {
                        "result": "filename_item",
                        "keys": [
                            field["alias_name"] if field["alias_name"] else field["field_name"] for field in path_fields
                        ],
                        "regexp": etl_path_regexp.replace("(?P<", "(?<"),
                    }
                ],
                "next": {
                    "type": "assign",
                    "subtype": "assign_obj",
                    "label": "label04104e",
                    "assign": [self._to_bkdata_assign(field) for field in path_fields],
                    "next": None,
                },
            },
        }
        bkdata_json_config["extract"]["next"]["next"].append(path_config)

    @staticmethod
    def _has_index_mapping_ignore_above(index_settings: dict) -> bool:
        """检查 index_settings 是否已通过任意 ES 写法显式配置 ignore_above"""
        if "index.mapping.ignore_above" in index_settings or "mapping.ignore_above" in index_settings:
            return True
        index_mapping = index_settings.get("index.mapping")
        if isinstance(index_mapping, dict) and "ignore_above" in index_mapping:
            return True
        mapping = index_settings.get("mapping")
        if isinstance(mapping, dict) and "ignore_above" in mapping:
            return True
        index_cfg = index_settings.get("index")
        if isinstance(index_cfg, dict):
            if "mapping.ignore_above" in index_cfg:
                return True
            nested_mapping = index_cfg.get("mapping")
            if isinstance(nested_mapping, dict) and "ignore_above" in nested_mapping:
                return True
        return False

    @classmethod
    def _deal_hot_warm_config(cls, allocation_min_days: int, hot_warm_config: dict, params: dict) -> dict:
        if not allocation_min_days:
            # 更新请求只将 default_storage_config 转为 external_storage。ES 必须显式清除旧分层规则。
            if allocation_min_days == 0 and params.get("default_storage") == STORAGE_CLUSTER_TYPE:
                params["default_storage_config"].update(warm_phase_days=0, warm_phase_settings={})
            return params

        if not hot_warm_config or not hot_warm_config.get("is_enabled"):
            # 检查集群是否支持冷热数据功能
            raise HotColdCheckException()

        # 对于新数据，路由到热节点
        params["default_storage_config"]["index_settings"].update(
            {
                f"index.routing.allocation.include.{hot_warm_config['hot_attr_name']}": hot_warm_config[
                    "hot_attr_value"
                ],
            }
        )
        # n天后的数据，路由到冷节点
        params["default_storage_config"].update(
            {
                "warm_phase_days": allocation_min_days,
                "warm_phase_settings": {
                    "allocation_attr_name": hot_warm_config["warm_attr_name"],
                    "allocation_attr_value": hot_warm_config["warm_attr_value"],
                    "allocation_type": "include",
                },
            }
        )
        return params
