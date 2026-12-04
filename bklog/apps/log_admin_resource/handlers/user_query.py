"""按请求租户、显式业务和日志 IAM 实例权限查询采集项及索引集。"""

from itertools import islice

from django.db.models import CharField, Q
from django.db.models.functions import Cast

from apps.exceptions import ValidationError
from apps.iam.handlers.actions import ActionEnum
from apps.iam.handlers.permission import Permission
from apps.iam.handlers.resources import ResourceEnum
from apps.log_admin_resource.handlers import log_query
from apps.log_admin_resource.schema import validate_params
from apps.utils.local import del_local_param, get_request, set_local_param
from apps.utils.thread import generate_request
from apps.log_admin_resource.handlers.iam_decision import _evaluate_one
from apps.log_admin_resource.handlers.inspection import request_tenant_spaces, require_request_tenant_id
from apps.log_databus.models import CollectorConfig
from apps.log_search.constants import IndexSetDataType
from apps.log_search.models import LogIndexSet, LogIndexSetData

NAME = "bklog.user_query"
OPERATIONS = ("bklog.collector.list", "bklog.collector.detail", "bklog.index_set.list", "bklog.index_set.detail")
LOG_QUERIES = {
    "bklog.log.fields": ("fields", "common_fields"),
    "bklog.log.search": ("items", "total", "pagination", "truncation"),
    "bklog.log.aggregate": ("aggregation", "buckets", "stats"),
    "bklog.log.context": ("items", "anchor_index", "pagination", "truncation"),
    "bklog.clustering.pattern.search": ("items", "enrichment"),
}
COLLECTOR_FIELDS = (
    "collector_config_id",
    "bk_biz_id",
    "collector_config_name",
    "collector_scenario_id",
    "bk_data_id",
    "table_id",
    "target_object_type",
    "is_active",
)
INDEX_FIELDS = ("index_set_id", "index_set_name", "space_uid", "scenario_id", "is_active")


def visible_rows(permission, action, resource, rows, key, title, biz):
    # 仅传业务内候选 ID 给 IAM，先取可见集合，再计算 total 及分页。
    visible = []
    ids = rows.order_by(key).values_list(key, title).iterator(chunk_size=200)
    while batch := list(islice(ids, 200)):
        resources = [
            [
                resource.create_simple_instance(
                    str(i), {"id": str(i), "name": name, "bk_biz_id": str(biz), "_bk_iam_path_": f"/space,{biz}/"}
                )
            ]
            for i, name in batch
        ]
        request = permission.make_engine_batch_request([action], resources)
        decision = permission.mode_router.batch_is_allowed(request)
        if any(item.decision.degraded for item in decision.items):
            raise ValidationError("日志 IAM 暂不可用")
        allowed = decision.as_allowed_dict()
        visible.extend(i for i, _ in batch if allowed[str(i)][action.id])
    return rows.filter(**{key + "__in": visible})


def read_index_logs(name, query, space, permission, username, tenant):
    validate_params(query, log_query.FUNCTIONS[name]["params_schema"])
    source = query["source"]
    expected_type = "clustering" if name == "bklog.clustering.pattern.search" else "index_set"
    if source["type"] != expected_type:
        raise ValidationError("用户态查询仅支持指定索引集")
    rows = LogIndexSet.objects.filter(space_uid=space.space_uid, index_set_id=source["index_set_id"])
    index_set = visible_rows(
        permission, ActionEnum.SEARCH_LOG, ResourceEnum.INDICES, rows, "index_set_id", "index_set_name", space.bk_biz_id
    ).first()
    if index_set is None:
        return {"allowed": False, "result": None}
    if name == "bklog.log.context":
        anchor = query["context_anchor"]
        if anchor["index_set_id"] != index_set.index_set_id:
            raise ValidationError("上下文锚点必须属于本次索引集")
        sort_fields = set(log_query.context_sort_fields(index_set, index_set.scenario_id))
        if anchor["sort_values"].keys() - sort_fields or anchor["identity"].keys() - set(
            log_query.CONTEXT_IDENTITY_FIELDS
        ):
            raise ValidationError("上下文锚点仅允许该索引集的排序字段和来源标识")
    # BK-LOG 的检索偏好和业务脱敏策略从当前请求读取用户名。
    previous = get_request(peaceful=True)
    request = generate_request(username)
    request.META["HTTP_X_BK_TENANT_ID"] = tenant
    set_local_param("request", request)
    try:
        target = log_query.index_set_source(expected_type, index_set, space.bk_biz_id)
        data = log_query.HANDLERS[name](query, source=target)
    finally:
        if previous is None:
            del_local_param("request")
        else:
            set_local_param("request", previous)
    fields = (*LOG_QUERIES[name], "status", "warnings")
    return {"allowed": True, "result": {key: data[key] for key in fields if key in data}}


DATAID_RELATED = "bklog.datasource.related"
RELATED_QUERY_SCHEMA = {
    "type": "object",
    "required": ["bk_data_id", "table_ids", "page", "page_size"],
    "properties": {
        "bk_data_id": {"type": "integer", "minimum": 1},
        "table_ids": {"type": "array", "maxItems": 100, "items": {"type": "string"}},
        "page": {"type": "integer", "minimum": 1},
        "page_size": {"type": "integer", "minimum": 1, "maximum": 100},
    },
    "additionalProperties": False,
}


def dataid_related(query, space, permission):
    validate_params(query, RELATED_QUERY_SCHEMA)
    tables, data_id = query["table_ids"], query["bk_data_id"]
    cols = CollectorConfig.objects.filter(bk_biz_id=space.bk_biz_id).filter(
        Q(bk_data_id=data_id) | Q(table_id__in=tables)
    )
    cols = visible_rows(
        permission,
        ActionEnum.VIEW_COLLECTION,
        ResourceEnum.COLLECTION,
        cols,
        "collector_config_id",
        "collector_config_name",
        space.bk_biz_id,
    )
    direct = LogIndexSetData.objects.filter(
        type=IndexSetDataType.RESULT_TABLE.value, apply_status=LogIndexSetData.Status.NORMAL, result_table_id__in=tables
    ).values("index_set_id")
    indices = LogIndexSet.objects.filter(space_uid=space.space_uid, scenario_id="log")
    matched = indices.filter(Q(index_set_id__in=direct) | Q(collector_config_id__in=cols.values("collector_config_id")))
    # 组对外是独立的检索实例，只基于本业务命中的成员寻找候选，再对结果逐实例鉴权。

    member_ids = matched.annotate(member=Cast("index_set_id", CharField())).values("member")
    groups = LogIndexSetData.objects.filter(
        type=IndexSetDataType.INDEX_SET.value,
        apply_status=LogIndexSetData.Status.NORMAL,
        result_table_id__in=member_ids,
    ).values("index_set_id")
    indices = indices.filter(Q(index_set_id__in=matched.values("index_set_id")) | Q(index_set_id__in=groups))
    indices = visible_rows(
        permission,
        ActionEnum.SEARCH_LOG,
        ResourceEnum.INDICES,
        indices,
        "index_set_id",
        "index_set_name",
        space.bk_biz_id,
    )
    number, size = query["page"], query["page_size"]
    start = (number - 1) * size

    def batch(rows, key, fields):
        items = list(rows.order_by(key).values(*fields)[start : start + size + 1])
        return {"items": items[:size], "page": number, "page_size": size, "has_more": len(items) > size}

    return {
        "collectors": batch(cols, "collector_config_id", ("collector_config_id", "collector_config_name", "is_active")),
        "index_sets": batch(indices, "index_set_id", ("index_set_id", "index_set_name", "is_active", "is_group")),
    }


CONFIG_QUERY_SCHEMA = {
    "type": "object",
    "properties": {
        "page": {"type": "integer", "minimum": 1},
        "page_size": {"type": "integer", "minimum": 1, "maximum": 100},
        "collector_config_id": {"type": "integer"},
        "index_set_id": {"type": "integer"},
        "keyword": {"type": "string"},
    },
    "additionalProperties": False,
}


def read_user_query(params):
    tenant = require_request_tenant_id()
    name = params["operation"]
    query = params.get("query", {})
    if (name in LOG_QUERIES or name == DATAID_RELATED) and not params.get("bk_biz_id"):
        raise ValidationError("必须指定具体 bk_biz_id")
    spaces = request_tenant_spaces()
    if params.get("bk_biz_id") is None and not params.get("space_uid"):
        raise ValidationError("必须指定 bk_biz_id 或 space_uid")
    for field in ("bk_biz_id", "space_uid"):
        if params.get(field) is not None:
            spaces = spaces.filter(**{field: params[field]})
    space = spaces.exclude(bk_biz_id=0).first()
    denied = {"allowed": False, "result": None}
    if not space:
        return denied
    permission = Permission(username=params["username"], bk_tenant_id=tenant)
    decision = _evaluate_one(
        permission,
        {"action_id": ActionEnum.VIEW_BUSINESS.id, "resource_type": "space", "resource_id": str(space.bk_biz_id)},
        index=0,
    )
    if decision["status"] != "ok" or "iam_provider_degraded" in decision["warnings"]:
        raise ValidationError("日志 IAM 暂不可用")
    if not decision["allowed"]:
        return denied
    if name == DATAID_RELATED:
        return {"allowed": True, "result": dataid_related(query, space, permission)}
    if name in LOG_QUERIES:
        return read_index_logs(name, query, space, permission, params["username"], tenant)
    if name not in OPERATIONS:
        raise ValidationError("未知的用户态查询")
    validate_params(query, CONFIG_QUERY_SCHEMA)
    collector = name.startswith("bklog.collector.")
    if collector:
        rows = CollectorConfig.objects.filter(bk_biz_id=space.bk_biz_id)
        key, title, fields = "collector_config_id", "collector_config_name", COLLECTOR_FIELDS
        action, resource = ActionEnum.VIEW_COLLECTION, ResourceEnum.COLLECTION
    else:
        rows = LogIndexSet.objects.filter(space_uid=space.space_uid)
        key, title, fields = "index_set_id", "index_set_name", INDEX_FIELDS
        action, resource = ActionEnum.SEARCH_LOG, ResourceEnum.INDICES
    detail = name.endswith(".detail")
    if detail or key in query:
        rows = rows.filter(**{key: query[key]})
    if query.get("keyword"):
        rows = rows.filter(**{title + "__icontains": query["keyword"]})
    rows = visible_rows(permission, action, resource, rows, key, title, space.bk_biz_id).order_by(key).values(*fields)
    if detail:
        row = rows.first()
        if row is None:
            return denied
        if not collector:
            row["bk_biz_id"] = space.bk_biz_id
        result = {"collector" if collector else "index_set": row}
    else:
        page, size = query.get("page", 1), query.get("page_size", 20)
        start = (page - 1) * size
        items = list(rows[start : start + size])
        if not collector:
            for row in items:
                row["bk_biz_id"] = space.bk_biz_id
        result = {"items": items, "page": page, "page_size": size, "total": rows.count()}
    return {"allowed": True, "result": result}


FUNCTIONS = {
    NAME: {
        "func_name": NAME,
        "description": "查询用户在指定业务可查看的采集项或可检索的索引集。",
        "safety_level": "read",
        "validate_params": True,
        "params_schema": {
            "type": "object",
            "required": ["operation", "username", "query"],
            "properties": {
                "operation": {"enum": list(OPERATIONS) + list(LOG_QUERIES) + [DATAID_RELATED], "type": "string"},
                "username": {"type": "string", "minLength": 1},
                "bk_biz_id": {"type": "integer"},
                "space_uid": {"type": "string"},
                "query": {"type": "object"},
            },
            "additionalProperties": False,
        },
        "response_schema": {
            "type": "object",
            "properties": {"allowed": {"type": "boolean"}, "result": {"type": ["object", "null"]}},
            "required": ["allowed", "result"],
        },
        "examples": [
            {"params": {"operation": "bklog.collector.list", "username": "alice", "bk_biz_id": 2, "query": {"page": 1}}}
        ],
    }
}
HANDLERS = {NAME: read_user_query}
