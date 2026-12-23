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

import arrow
from django.utils.module_loading import import_string
from django.utils.translation import gettext as _
from luqum.parser import lexer, parser
from luqum.tree import (
    AndOperation,
    FieldGroup,
    Group,
    Not,
    OrOperation,
    Phrase,
    Prohibit,
    Range,
    Regex,
    SearchField,
    Term,
    Word,
)
from opentelemetry import trace


from apps.log_search.constants import (
    SQL_CONDITION_MAPPINGS,
    SQL_PREFIX,
    SQL_SUFFIX,
    SearchMode,
    SQLGenerateMode,
)
from apps.log_search.exceptions import (
    BaseSearchIndexSetException,
    IndexSetDorisQueryException,
)
from apps.log_search.models import LogIndexSet
from apps.log_search.utils import add_highlight_mark
from apps.log_unifyquery.handler.chart import UnifyQueryChartHandler
from apps.log_unifyquery.handler.mapping import UnifyQueryMappingHandler
from apps.utils.grep_syntax_parse import grep_parser
from apps.utils.log import logger
from apps.utils.local import get_request_username
from apps.utils.lucene import EnhanceLuceneAdapter


class ChartHandler:
    AND = "AND"
    OR = "OR"

    def __init__(self, index_set_id):
        self.index_set_id = index_set_id
        try:
            self.data = LogIndexSet.objects.get(index_set_id=self.index_set_id)
        except LogIndexSet.DoesNotExist:
            raise BaseSearchIndexSetException(
                BaseSearchIndexSetException.MESSAGE.format(index_set_id=self.index_set_id)
            )
        self.is_support_sql_and_grep = LogIndexSet.is_support_sql_and_grep(self.index_set_id, self.data)
        native_doris_map = LogIndexSet.batch_get_is_native_doris([self.index_set_id])
        is_native_doris = native_doris_map.get(self.index_set_id, False)
        self.grep_query_data_label = LogIndexSet.resolve_sql_query_data_label(
            self.data,
            is_native_doris=is_native_doris,
        )
        is_manual_connect_doris = bool(self.data.support_doris and self.data.doris_table_id)
        self.pagination_order_disabled = (
            self.is_support_sql_and_grep
            and not is_manual_connect_doris
            and is_native_doris != self.is_support_sql_and_grep
        )

    @classmethod
    def get_instance(cls, index_set_id, mode):
        mapping = {
            SearchMode.UI.value: "UIChartHandler",
            SearchMode.SQL.value: "SQLChartHandler",
        }
        try:
            chart_instance = import_string(f"apps.log_search.handlers.search.chart_handlers.{mapping.get(mode)}")
            return chart_instance(index_set_id=index_set_id)
        except ImportError as error:
            raise NotImplementedError(f"{mode} class not implement, error: {error}")

    def get_chart_data(self, params: dict) -> dict:
        """
        获取图表相关信息
        :param params: 图表参数
        :return: 图表数据 dict
        """
        raise NotImplementedError(_("功能暂未实现"))

    @staticmethod
    def to_like_syntax(value: str):
        """
        转化为like语法
        :param value: 值
        """
        value = value.replace("*", "%").replace("?", "_")
        if not value.startswith("%"):
            value = "%" + value
        if not value.endswith("%"):
            value += "%"
        return value

    @classmethod
    def lucene_to_where_clause(cls, lucene_query, alias_mappings):
        # 解析 Lucene 查询
        query_tree = parser.parse(lucene_query, lexer=lexer.clone())

        # 递归遍历语法树并生成 SQL WHERE 子句
        def build_condition(node):
            if isinstance(node, SearchField):
                field_name = node.name
                # 使用别名替换
                if field_name in alias_mappings:
                    field_name = alias_mappings[field_name]
                # _ext.a.b的字段名需要转化为JSON_EXTRACT的形式
                field_name = cls.convert_object_field(field_name)
                expr = node.expr
                if isinstance(expr, Phrase):
                    # 处理带引号的短语
                    value = expr.value.replace("'", "''")
                    op = "MATCH_PHRASE" if field_name == "log" else "="
                    return f"{field_name} {op} {value}"
                elif isinstance(expr, Regex):
                    # 处理正则表达式
                    regex = expr.value.strip("/")
                    return f"{field_name} REGEXP '{regex}'"
                elif isinstance(expr, Range):
                    # 处理范围查询，例如 year:[2020 TO 2023]
                    low = expr.low
                    high = expr.high
                    return f"{field_name} BETWEEN {low} AND {high}"
                elif isinstance(expr, Term):
                    # 处理不带引号的术语,替换通配符
                    value = expr.value
                    if (
                        value.startswith(">")
                        or value.startswith(">=")
                        or value.startswith("<")
                        or value.startswith("<=")
                    ):
                        return f"{field_name} {value}"
                    value = cls.to_like_syntax(expr.value)
                    return f"LOWER({field_name}) LIKE LOWER('{value}')"
                elif isinstance(expr, AndOperation):
                    # 处理 AND 操作
                    conditions = []
                    for child in expr.children:
                        search_field = SearchField(name=f"{field_name}", expr=child)
                        conditions.append(build_condition(search_field))
                    return " AND ".join(cond for cond in conditions if cond is not None)
                elif isinstance(expr, FieldGroup):
                    # 处理 FieldGroup 节点，例如 ("a" AND b OR c)
                    op = cls.AND
                    if isinstance(expr.children[0], OrOperation):
                        op = cls.OR
                    result_list = []
                    conditions = []
                    for child in expr.children[0].children:
                        if isinstance(child, Phrase) or isinstance(child, Word):
                            # child 是短语的情况
                            search_field = SearchField(name=f"{field_name}", expr=child)
                            condition = build_condition(search_field)
                            conditions.append(condition)
                        elif hasattr(child, "children"):
                            # child 带括号和AND操作符的情况
                            search_field = SearchField(name=f"{field_name}", expr=child)
                            child_condition = build_condition(search_field)
                            result_list.append(child_condition)
                    phrase_condition = f" {op} ".join(conditions)
                    if phrase_condition:
                        result_list.append(phrase_condition if len(conditions) == 1 else f"({phrase_condition})")
                    result = f" {op} ".join(result_list)
                    return result if len(result_list) == 1 or op == cls.AND else f"({result})"
                elif isinstance(expr, Group):
                    # 处理 Group 节点
                    result_list = []
                    op = cls.AND
                    if isinstance(expr.children[0], OrOperation):
                        op = cls.OR
                    conditions = []
                    for child in expr.children[0].children:
                        if isinstance(child, Phrase) or isinstance(child, Word):
                            # child 是短语的情况
                            search_field = SearchField(name=f"{field_name}", expr=child)
                            condition = build_condition(search_field)
                            conditions.append(condition)
                        elif isinstance(child, Group):
                            # child 带括号的情况
                            search_field = SearchField(name=f"{field_name}", expr=child)
                            result = build_condition(search_field)
                            result_list.append(result)
                    phrase_condition = f" {op} ".join(conditions)
                    if phrase_condition:
                        result_list.append(phrase_condition if len(conditions) == 1 else f"({phrase_condition})")
                    result = f" {op} ".join(result_list)
                    return result if len(result_list) == 1 or op == cls.AND else f"({result})"

            elif isinstance(node, OrOperation):
                # 处理 OR 操作
                conditions = [build_condition(child) for child in node.children]
                return " OR ".join(cond for cond in conditions if cond is not None)
            elif isinstance(node, AndOperation):
                # 处理 AND 操作
                conditions = [build_condition(child) for child in node.children]
                return " AND ".join(cond for cond in conditions if cond is not None)
            elif isinstance(node, Group):
                # 处理 Group 节点，例如 (author:John OR author:Jane)
                return f"({build_condition(node.children[0])})"
            elif isinstance(node, Phrase):
                # 处理带引号的短语
                return f"log MATCH_PHRASE {node.value}"
            elif isinstance(node, Word):
                # 处理不带引号的短语
                value = cls.to_like_syntax(node.value)
                return f"LOWER(log) LIKE LOWER('{value}')"
            elif isinstance(node, Not) or isinstance(node, Prohibit):
                # 处理 NOT 操作
                return f"NOT {build_condition(node.children[0])}"

        return build_condition(query_tree)

    @classmethod
    def generate_sql(
        cls,
        addition,
        start_time,
        end_time,
        sql_param=None,
        keyword=None,
        action=SQLGenerateMode.COMPLETE.value,
        alias_mappings=None,
    ) -> dict | str:
        """
        根据过滤条件生成sql
        :param addition: 过滤条件
        :param sql_param: SQL条件
        :param start_time: 开始时间
        :param end_time: 结束时间
        :param keyword: 搜索关键字
        :param action: 生成SQL的方式
        :param alias_mappings: 别名映射
        """
        alias_mappings = alias_mappings or {}

        st = arrow.get(start_time).to("Asia/Shanghai")
        et = arrow.get(end_time).to("Asia/Shanghai")

        # 根据 bkbase 的规范，thedate 固定按东八区转换
        start_date = st.format("YYYYMMDD")
        end_date = et.format("YYYYMMDD")

        start_datetime = st.format("YYYY-MM-DD HH:mm:ss")
        end_datetime = et.shift(seconds=1).format("YYYY-MM-DD HH:mm:ss")

        additional_where_clause = (
            f"thedate >= {start_date} AND thedate <= {end_date} AND "
            f"dtEventTime >= '{start_datetime}' AND dtEventTime <= '{end_datetime}' AND "
            f"dtEventTimeStamp >= {start_time} AND dtEventTimeStamp <= {end_time}"
        )

        if keyword and keyword != "*":
            # 加上keyword的查询条件
            enhance_lucene_adapter = EnhanceLuceneAdapter(query_string=keyword)
            keyword = enhance_lucene_adapter.enhance()
            where_clause = cls.lucene_to_where_clause(keyword, alias_mappings)
            if where_clause:
                additional_where_clause += f" AND {where_clause}"

        sql = ""
        for condition in addition:
            field_name = condition["field"]
            if field_name == "*":
                # TODO: 全文检索字段需要支持动态调整
                field_name = "log"

            if field_name in alias_mappings:
                field_name = alias_mappings[field_name]
            operator = condition["operator"]
            values = condition["value"]
            # 获取sql操作符
            sql_operator = SQL_CONDITION_MAPPINGS.get(operator)
            # 异常情况,跳过
            if not sql_operator or field_name in ["__query_string__"]:
                continue

            if sql:
                sql += " AND "

            # IS TRUE和IS FALSE的逻辑
            if operator in ["is true", "is false"]:
                sql += f"{field_name} {sql_operator}"
                continue

            # values 不为空时才走后面的逻辑
            if not values:
                continue

            # _ext.a.b的字段名需要转化为JSON_EXTRACT的形式
            field_name = cls.convert_object_field(field_name)

            # 组内条件的与或关系
            condition_type = "OR"
            if operator in ["&=~", "&!=~", "all contains match phrase", "all not contains match phrase"]:
                condition_type = "AND"

            if "LIKE" in sql_operator:
                field_name = f"LOWER({field_name})"
            tmp_sql = ""
            for index, value in enumerate(values):
                if operator in ["=~", "&=~", "!=~", "&!=~"]:
                    # 替换通配符
                    value = cls.to_like_syntax(value)
                elif operator in ["contains", "not contains"]:
                    # 添加通配符
                    value = f"%{value}%"

                if index > 0:
                    tmp_sql += f" {condition_type} "
                if isinstance(value, str):
                    value = value.replace("'", "''")
                    value = f"'{value}'"
                if "LIKE" in sql_operator:
                    value = f"LOWER({value})"
                tmp_sql += f"{field_name} {sql_operator} {value}"

            # 有两个以上的值时加括号
            sql += tmp_sql if len(values) == 1 else ("(" + tmp_sql + ")")

        if sql:
            additional_where_clause += f" AND {sql}"

        if action == SQLGenerateMode.WHERE_CLAUSE.value:
            # 返回SQL条件
            return additional_where_clause

        if sql_param:
            final_sql = sql_param
        else:
            final_sql = f"{SQL_PREFIX} {SQL_SUFFIX}"
        return {"sql": final_sql, "additional_where_clause": f"WHERE {additional_where_clause}"}

    @staticmethod
    def convert_to_where_clause(grep_field, commands: list[dict]):
        """
        将解析后的grep命令转换为 doris SQL的where子句
        :param grep_field: grep查询字段
        :param commands: 解析后的grep命令列表
        :return: 查询条件
        """
        conditions = []

        for cmd in commands:
            args = cmd["args"]
            use_not = False
            ignore_case = False
            for arg in args:
                if "v" in arg:
                    use_not = True
                if "i" in arg:
                    ignore_case = True

            if cmd["command"] == "egrep":
                op = "REGEXP"
                pattern = cmd["pattern"].replace("\\", "\\\\")
            else:
                op = "LIKE"
                pattern = cmd["pattern"].replace("%", "\\%").replace("_", "\\_")
                pattern = f"%{pattern}%"

            # 作为 SQL 的 value，要对 pattern 进行转义，然后用单引号包裹
            pattern = pattern.replace("'", "''")
            pattern = f"'{pattern}'"

            if use_not:
                op = f"NOT {op}"

            field_name = grep_field
            if ignore_case:
                field_name = f"LOWER({grep_field})"
                pattern = f"LOWER({pattern})"

            # 构建条件表达式
            condition = f"{field_name} {op} {pattern}"
            conditions.append(condition)

        # 返回所有组合条件
        return " AND ".join(conditions)

    @staticmethod
    def convert_object_field(field_name):
        """
        将object字段转化为JSON_EXTRACT的形式
        """
        if "." in field_name:
            field_list = field_name.split(".")
            field_name = field_list[0] + "".join([f"['{sub_field}']" for sub_field in field_list[1:]])
            field_name = f"CAST({field_name} AS TEXT)"
        return field_name

    @classmethod
    def get_order_by_clause(cls, index_set_id, sort_list, alias_mappings, pagination_fields=None):
        """
        获取排序条件
        :param index_set_id: 索引集ID
        :param sort_list: 排序字段
        :param alias_mappings: 别名
        :param pagination_fields: 分页查询追加的稳定次级排序字段
        """
        if not sort_list:
            sort_list = UnifyQueryMappingHandler.get_sort_list_by_index_id(index_set_id)
            if not sort_list:
                sort_list = LogIndexSet.get_default_sort_list(index_set_id)
        # 构建 ORDER BY 子句
        order_by_items = []
        existing_fields = set()
        for field, direction in sort_list:
            order_field = alias_mappings.get(field, field)
            order_field_name = str(order_field)
            existing_fields.add(order_field_name.lower())
            # _ext.a.b的字段名需要转化为JSON_EXTRACT的形式
            converted_field = cls.convert_object_field(order_field_name)
            existing_fields.add(str(converted_field).lower())
            order_by_items.append(f"{converted_field} {direction.upper()}")

        if isinstance(pagination_fields, str):
            pagination_fields = [pagination_fields]
        for field in pagination_fields or []:
            if not field:
                continue
            physical_field = str(field)
            if physical_field.lower() in existing_fields:
                continue
            converted_field = cls.convert_object_field(physical_field)
            if str(converted_field).lower() in existing_fields:
                continue
            existing_fields.add(physical_field.lower())
            existing_fields.add(str(converted_field).lower())
            order_by_items.append(f"{converted_field} DESC")

        if not order_by_items:
            return ""
        return f" ORDER BY {', '.join(order_by_items)}"

    @classmethod
    def get_grep_condition(cls, grep_nodes, grep_field, alias_mappings):
        """
        获取grep查询条件
        :param grep_nodes: 解析后的grep查询节点
        :param grep_field: 查询字段
        :param alias_mappings: 别名
        """
        # 使用别名作为查询条件
        grep_field = alias_mappings.get(grep_field, grep_field)
        # _ext.a.b的字段名需要转化为JSON_EXTRACT的形式
        origin_grep_field = cls.convert_object_field(grep_field)
        grep_where_clause = cls.convert_to_where_clause(origin_grep_field, grep_nodes)
        return grep_where_clause

    def add_unify_doris_query_trace(self, sql=None, total_records=None, time_taken=None, data_label=None):
        """
        添加 unify-query 查询 doris 的 trace 记录
        :param sql: 执行的SQL语句
        :param total_records: 总条数
        :param time_taken: 总耗时
        :param data_label: 数据标签
        """
        tracer = trace.get_tracer(__name__)
        with tracer.start_as_current_span("unify_doris_query") as span:
            span.set_attribute("index_set_id", self.index_set_id)
            span.set_attribute("user.username", get_request_username())
            span.set_attribute("space_uid", self.data.space_uid)
            span.set_attribute("data_label", data_label)
            span.set_attribute("db.statement", sql)
            span.set_attribute("db.system", "doris")
            span.set_attribute("total_records", total_records)
            span.set_attribute("time_taken", time_taken)


class UIChartHandler(ChartHandler):
    def get_chart_data(self, params: dict) -> dict:
        """
        UI模式获取图表相关信息
        :param params: 图表参数
        :return: 图表数据 dict
        """
        # TODO 待实现
        return {}


class SQLChartHandler(ChartHandler):
    """
    SQL模式查询处理器，用于 grep_query / grep_query_total 入口
    """

    PAGINATION_ORDER_CANDIDATE_GROUPS = (
        ("gseIndex", "gseindex"),
        ("iterationIndex", "_iteration_idx"),
        ("serverIp", "ip"),
        ("path", "logfile"),
        ("container_id",),
    )

    @classmethod
    def _is_pagination_sortable_field(cls, field: dict) -> bool:
        """判断归一化后的字段是否可作为分页稳定排序字段。"""
        return UnifyQueryMappingHandler.is_route_sortable_field(field)

    def _get_pagination_order_fields(self) -> list[str]:
        """只读 Grep 实际路由快照，返回已逐表确认的稳定次级排序字段。"""
        if self.pagination_order_disabled:
            return []
        snapshot = self.data.get_grep_route_fields_snapshot(self.grep_query_data_label)
        if not snapshot:
            logger.debug("grep pagination order fields unavailable for index set(%s)", self.index_set_id)
            return []
        fields = snapshot.get("fields")
        if not isinstance(fields, list) or not fields:
            return []
        field_map = {}
        for field in fields:
            if not isinstance(field, dict):
                continue
            field_name = field.get("field_name")
            if isinstance(field_name, str) and field_name.strip():
                field_map.setdefault(field_name.strip().lower(), field)

        snapshot_time_field = snapshot.get("time_field")
        time_candidates = []
        if isinstance(snapshot_time_field, str) and snapshot_time_field.strip():
            time_candidates.append(snapshot_time_field.strip())
        if not any(candidate.lower() == "dteventtimestamp" for candidate in time_candidates):
            time_candidates.append("dtEventTimeStamp")

        candidate_groups = (tuple(time_candidates), *self.PAGINATION_ORDER_CANDIDATE_GROUPS)
        selected_fields = []
        selected_names = set()
        for candidates in candidate_groups:
            for candidate in candidates:
                field = field_map.get(candidate.lower())
                if not field or not self._is_pagination_sortable_field(field):
                    continue
                actual_field_name = str(field["field_name"]).strip()
                if actual_field_name.lower() in selected_names:
                    break
                selected_fields.append(actual_field_name)
                selected_names.add(actual_field_name.lower())
                break
        return selected_fields

    def generate_grep_query_sql(
        self,
        params,
        select_clause="*",
        with_order_by=True,
        with_pagination=True,
        include_pagination_order_fields=True,
    ):
        """
        生成grep查询的SQL语句
        :param params: 查询相关参数
        :param select_clause: SELECT子句内容，默认为 "*"，可传入 "COUNT(*)" 等
        :param with_order_by: 是否包含ORDER BY子句
        :param with_pagination: 是否包含分页条件（LIMIT/OFFSET）
        :param include_pagination_order_fields: 是否追加分页稳定次级排序字段
        :return: 生成的SQL语句字符串
        """
        alias_mappings = params["alias_mappings"]
        grep_field = params.get("grep_field")
        grep_query = params.get("grep_query")

        where_conditions = []
        # 将grep语句转换为WHERE子句
        if grep_query and grep_field:
            grep_nodes = grep_parser(grep_query)
            grep_where_clause = self.get_grep_condition(
                grep_nodes=grep_nodes,
                grep_field=grep_field,
                alias_mappings=alias_mappings,
            )
            where_conditions.append(grep_where_clause)

        # 生成最终的SQL语句（查询已统一走 UnifyQuery，由 UnifyQuery 自行处理查询条件、FROM 子句和表路由，此处只传递 grep 过滤条件）
        sql_str = f"SELECT {select_clause}"
        if where_conditions:
            sql_str += f" WHERE {' AND '.join(where_conditions)}"
        if with_order_by:
            pagination_fields = (
                self._get_pagination_order_fields() if with_pagination and include_pagination_order_fields else None
            )
            order_by_clause = self.get_order_by_clause(
                index_set_id=self.index_set_id,
                sort_list=params.get("sort_list", []),
                alias_mappings=alias_mappings,
                pagination_fields=pagination_fields,
            )
            sql_str += order_by_clause
        if with_pagination:
            pagination_clause = f" LIMIT {params['size']} OFFSET {params['begin']}"
            sql_str += pagination_clause

        return sql_str

    def fetch_grep_query_data(self, params):
        """
        :param params: 查询相关参数
        """
        if not self.is_support_sql_and_grep:
            raise IndexSetDorisQueryException()

        alias_mappings = params["alias_mappings"]
        grep_field = params.get("grep_field")
        grep_query = params.get("grep_query")
        grep_nodes = []
        if grep_query and grep_field:
            grep_nodes = grep_parser(grep_query)

        sql = self.generate_grep_query_sql(params)
        trace_params = {"sql": sql}
        try:
            bk_biz_id = LogIndexSet.resolve_search_bk_biz_id(self.data, params.get("bk_biz_id"))
            if self.data.is_platform_index and bk_biz_id is None:
                from rest_framework.exceptions import ValidationError

                raise ValidationError(_("平台级索引集检索必须传入 bk_biz_id"))

            params["index_set_ids"] = [self.index_set_id]
            params["bk_biz_id"] = bk_biz_id
            params["sql"] = sql

            # 执行 UnifyQuery 查询
            query_handler = UnifyQueryChartHandler(params)
            if query_handler.table_id != self.grep_query_data_label:
                logger.debug(
                    "grep query route mismatch for index set(%s), regenerate sql without order fields",
                    self.index_set_id,
                )
                sql = self.generate_grep_query_sql(params, include_pagination_order_fields=False)
                params["sql"] = sql
                trace_params["sql"] = sql
                query_handler = UnifyQueryChartHandler(params)
                if query_handler.table_id != self.grep_query_data_label:
                    logger.error(
                        "grep query route mismatch persists for index set(%s)",
                        self.index_set_id,
                    )
                    raise IndexSetDorisQueryException()
            result = query_handler.get_chart_data()

            trace_params.update(
                {
                    "total_records": result["total_records"],
                    "time_taken": result["time_taken"],
                    "data_label": query_handler.table_id,
                }
            )
        finally:
            self.add_unify_doris_query_trace(**trace_params)
        # 添加高亮标记
        log_list = add_highlight_mark(
            data_list=result["list"],
            match_field=alias_mappings.get(grep_field, grep_field),
            grep_nodes=grep_nodes,
        )
        return {"list": log_list, "total": result["total_records"], "took": result["time_taken"]}

    def fetch_grep_query_total(self, params):
        """
        查询grep匹配的总数
        :param params: 查询相关参数
        :return: dict，包含总数和耗时
        """
        if not self.is_support_sql_and_grep:
            raise IndexSetDorisQueryException()

        sql = self.generate_grep_query_sql(
            params,
            select_clause="COUNT(*) AS total",
            with_order_by=False,
            with_pagination=False,
        )
        trace_params = {"sql": sql}

        try:
            bk_biz_id = LogIndexSet.resolve_search_bk_biz_id(self.data, params.get("bk_biz_id"))
            if self.data.is_platform_index and bk_biz_id is None:
                from rest_framework.exceptions import ValidationError

                raise ValidationError(_("平台级索引集检索必须传入 bk_biz_id"))

            params["index_set_ids"] = [self.index_set_id]
            params["bk_biz_id"] = bk_biz_id
            params["sql"] = sql

            # 执行 UnifyQuery 查询
            query_handler = UnifyQueryChartHandler(params)
            result = query_handler.get_chart_data()

            total = result["list"][0]["total"] if result["list"] else 0
            time_taken = result["time_taken"]
            trace_params.update(
                {
                    "total_records": result["total_records"],
                    "time_taken": time_taken,
                    "data_label": query_handler.table_id,
                }
            )
        finally:
            self.add_unify_doris_query_trace(**trace_params)

        return {"total": total, "took": time_taken}
