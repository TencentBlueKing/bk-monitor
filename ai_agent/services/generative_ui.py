"""Server-side validation, fence isolation, DB+Redis publication storage, and read-time hydration for Generative UI."""

import hashlib
import json
import logging
import math
import re
from contextlib import nullcontext
from copy import deepcopy
from functools import lru_cache
from pathlib import Path
from threading import Lock
from uuid import uuid4

from django.conf import settings
from django.core.cache import cache
from django.db import close_old_connections, router, transaction

from ai_agent.services.alert_links import restore_group_links
from ai_agent.services.alert_questions import is_diagnosis_scope_reply
from ai_agent.services.incident_card_replay import PANELS, IncidentCardReplay

try:
    from jsonschema import Draft202012Validator
    from jsonschema import ValidationError as JsonSchemaError
    from jsonschema import validators as _jsonschema_validators
except ImportError:  # pragma: no cover
    Draft202012Validator = None
    JsonSchemaError = ValueError
    _jsonschema_validators = None

logger = logging.getLogger("ai_whale")

GENERATIVE_UI_FENCE = "generative_ui"
GENERATIVE_UI_EXTRA_KEY = "generative_ui_publications"
GENERATIVE_UI_PUBLICATION_MARKER = "__generative_ui_publication__"
CONTRACT_VERSION = "0.1.4"
MAX_CARDS_PER_TURN = 5
UNAUTHORIZED_PLACEHOLDER = "展示内容不存在或当前无权查看。"

_CONTRACT_DIR = Path(__file__).resolve().parent / "contracts" / "generative_ui"
_MAX_ELEMENTS = 128
_MAX_TREE_DEPTH = 24
_MAX_JSON_NODES = 16384
_MAX_UTF16_UNITS = 131072
_MAX_JSON_DEPTH = 32
_DEFAULT_PUBLICATION_TTL = 30 * 24 * 3600
_ASCII_WS = " \t"

# Exact ES2015 String.prototype.trim() character set matching @blueking/chat-x token.info.trim().
_JS_TRIM_WS = (
    " \t\n\r\v\f\u00a0\u1680\u2000\u2001\u2002\u2003\u2004\u2005\u2006"
    "\u2007\u2008\u2009\u200a\u2028\u2029\u202f\u205f\u3000\ufeff"
)

# Exact match with @blueking/chat-x safeKey & safeDataKey rules.
_SAFE_KEY_FORBIDDEN = re.compile(
    r"^(?:\$|(?:__proto__|prototype|constructor|toString|toLocaleString|"
    r"hasOwnProperty|valueOf|isPrototypeOf|propertyIsEnumerable|"
    r"__defineGetter__|__defineSetter__|__lookupGetter__|__lookupSetter__)$)"
)
_SAFE_DATA_KEY_FORBIDDEN = re.compile(
    r"^(?!onText$)(?:__v_|[.\^]|[oO][nN](?![lL][yY])|"
    r"(?:[iI][nN][nN][eE][rR][hH][tT][mM][lL]|"
    r"[oO][uU][tT][eE][rR][hH][tT][mM][lL]|"
    r"[sS][rR][cC][dD][oO][cC])$)"
)
_FENCE_LINE = re.compile(r"^( {0,3})(`{3,}|~{3,})(.*)$")
_ANY_INDENT_FENCE_PREFIX = re.compile(r"^([ \t]*)(`{3,}|~{3,})(.*)$")
_LINE_BREAK = re.compile(r"\r\n|\n|\r")

# Canonical card types aligned with @blueking/ai-whale-cards (9 alert.* + 6 incident.*)
# plus legacy whale.* aliases for backward compatibility before frontend upgrade.
CARD_COMPONENT_MAP = {
    "alert_conclusion": {
        "whale": "whale.AlertConclusionCard",
        "alert": "alert.conclusion",
        "catalog_key": "alert.conclusion",
        "title": "告警结论",
        "family": "alert",
    },
    "alert_dimension": {
        "whale": "whale.AlertDimensionCard",
        "alert": "alert.dimension",
        "catalog_key": "alert.dimension",
        "title": "异常维度分析",
        "family": "alert",
    },
    "alert_trace": {
        "whale": "whale.AlertTraceCard",
        "alert": "alert.trace",
        "catalog_key": "alert.trace",
        "title": "Trace 分析",
        "family": "alert",
    },
    "alert_log": {
        "whale": "whale.AlertLogCard",
        "alert": "alert.log",
        "catalog_key": "alert.log",
        "title": "日志聚类分析",
        "family": "alert",
    },
    "alert_event": {
        "whale": "whale.AlertEventCard",
        "alert": "alert.event",
        "catalog_key": "alert.event",
        "title": "事件分析",
        "family": "alert",
    },
    "metric_series": {
        "whale": "whale.MetricSeriesCard",
        "alert": "alert.metric_series",
        "catalog_key": "alert.metric_series",
        "title": "指标趋势",
        "family": "alert",
    },
    "alert_list": {
        "whale": "whale.AlertListCard",
        "alert": "alert.alert_list",
        "catalog_key": "alert.alert_list",
        "title": "告警列表",
        "family": "alert",
    },
    "log_records": {
        "whale": "whale.LogRecordsCard",
        "alert": "alert.log_records",
        "catalog_key": "alert.log_records",
        "title": "日志明细",
        "family": "alert",
    },
    "event_records": {
        "whale": "whale.EventRecordsCard",
        "alert": "alert.event_records",
        "catalog_key": "alert.event_records",
        "title": "事件明细",
        "family": "alert",
    },
    "incident_hypothesis": {
        "whale": "incident.hypothesis",
        "alert": "incident.hypothesis",
        "catalog_key": "incident.hypothesis",
        "title": "故障假设",
        "family": "incident",
    },
    "incident_execution": {
        "whale": "incident.execution",
        "alert": "incident.execution",
        "catalog_key": "incident.execution",
        "title": "任务执行汇总",
        "family": "incident",
    },
    "incident_conclusion": {
        "whale": "incident.conclusion",
        "alert": "incident.conclusion",
        "catalog_key": "incident.conclusion",
        "title": "任务结论",
        "family": "incident",
    },
    "incident_tool": {
        "whale": "incident.tool",
        "alert": "incident.tool",
        "catalog_key": "incident.tool",
        "title": "工具调用明细",
        "family": "incident",
    },
    "incident_value": {
        "whale": "incident.value",
        "alert": "incident.value",
        "catalog_key": "incident.value",
        "title": "工具输出详情",
        "family": "incident",
    },
    "incident_stopped": {
        "whale": "incident.stopped",
        "alert": "incident.stopped",
        "catalog_key": "incident.stopped",
        "title": "分析已停止",
        "family": "incident",
    },
}

_ALIAS_TO_CANONICAL: dict[str, str] = {}
_COMPONENT_TO_CATALOG_KEY: dict[str, str] = {}
for _canonical, _meta in CARD_COMPONENT_MAP.items():
    _ALIAS_TO_CANONICAL[_canonical] = _canonical
    _ALIAS_TO_CANONICAL[_meta["whale"]] = _canonical
    _ALIAS_TO_CANONICAL[_meta["alert"]] = _canonical
    _COMPONENT_TO_CATALOG_KEY[_meta["whale"]] = _meta["catalog_key"]
    _COMPONENT_TO_CATALOG_KEY[_meta["alert"]] = _meta["catalog_key"]


class PublicationStorageError(RuntimeError):
    """Raised when publication persistence fails under strict DB requirements."""


def generative_ui_enabled() -> bool:
    return bool(getattr(settings, "AI_WHALE_GENERATIVE_UI_ENABLED", False))


def component_prefix() -> str:
    prefix = str(getattr(settings, "AI_WHALE_GENERATIVE_UI_COMPONENT_PREFIX", "alert") or "alert").strip()
    return prefix if prefix in ("whale", "alert") else "alert"


def normalize_bk_biz_id(value) -> int | None:
    """Parse a signed business/space ID while strictly rejecting booleans and malformed values."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        if re.fullmatch(r"-?[0-9]+", text):
            return int(text)
    return None


def resolve_canonical_card_type(name: str) -> str:
    name = str(name or "").strip()
    canonical = _ALIAS_TO_CANONICAL.get(name)
    if canonical is None and name in component_catalog():
        return name
    if not canonical:
        raise ValueError(f"不支持的卡片类型: {name}")
    return canonical


def resolve_component_name(card_type: str, *, prefix: str | None = None) -> str:
    canonical = resolve_canonical_card_type(card_type)
    resolved_prefix = prefix or component_prefix()
    if resolved_prefix not in ("whale", "alert"):
        raise ValueError(f"不支持的组件命名空间: {resolved_prefix}")
    meta = CARD_COMPONENT_MAP.get(canonical)
    return meta[resolved_prefix] if meta else canonical


def registered_component_names() -> set[str]:
    names = {"common.text", *component_catalog()}
    for meta in CARD_COMPONENT_MAP.values():
        names.add(meta["whale"])
        names.add(meta["alert"])
    return names


def utf16_length(text: str) -> int:
    return len(text.encode("utf-16-le", "surrogatepass")) // 2


def is_safe_data_key(key: str) -> bool:
    return bool(
        isinstance(key, str)
        and key
        and not _SAFE_KEY_FORBIDDEN.search(key)
        and not _SAFE_DATA_KEY_FORBIDDEN.search(key)
    )


def _sanitize_single_key(key: str) -> str:
    if is_safe_data_key(key):
        return key
    candidate = f"字段：{key}"
    return candidate if is_safe_data_key(candidate) else "字段"


def sanitize_dict_keys(mapping: dict) -> tuple[dict, dict[str, str]]:
    """Collision-free normalization for dynamic dimension/attribute dicts."""
    original_keys = set(mapping.keys())
    remapped = {}
    key_map: dict[str, str] = {}
    for raw_key, val in mapping.items():
        base = _sanitize_single_key(str(raw_key))
        candidate = base
        suffix = 2
        while candidate in remapped or (candidate != raw_key and candidate in original_keys):
            candidate = f"{base} ({suffix})"
            suffix += 1
        remapped[candidate] = sanitize_nested_data_keys(val)
        key_map[str(raw_key)] = candidate
    return remapped, key_map


def sanitize_nested_data_keys(value):
    if isinstance(value, dict):
        remapped, _ = sanitize_dict_keys(value)
        return remapped
    if isinstance(value, list):
        return [sanitize_nested_data_keys(item) for item in value]
    return value


def sanitize_card_data(data: dict) -> dict:
    """Normalize dynamic keys inside card data while keeping fieldInteractions aligned."""
    copied = deepcopy(data)

    def _sanitize_item(item):
        if not isinstance(item, dict):
            return item
        dim_map: dict[str, str] = {}
        if isinstance(item.get("dimensions"), dict):
            item["dimensions"], dim_map = sanitize_dict_keys(item["dimensions"])
        if isinstance(item.get("fieldInteractions"), dict):
            raw_fi = item["fieldInteractions"]
            if not dim_map:
                item["fieldInteractions"], _ = sanitize_dict_keys(raw_fi)
            else:
                reserved = set(raw_fi.keys())
                remapped_fi = {}
                for k, v in raw_fi.items():
                    base = dim_map[k] if k in dim_map else _sanitize_single_key(str(k))
                    mapped = base
                    suffix = 2
                    while mapped in remapped_fi or (mapped != k and mapped in reserved):
                        mapped = f"{base} ({suffix})"
                        suffix += 1
                    remapped_fi[mapped] = sanitize_nested_data_keys(v)
                item["fieldInteractions"] = remapped_fi
        for key, val in list(item.items()):
            if key not in ("dimensions", "fieldInteractions"):
                item[key] = sanitize_nested_data_keys(val)
        return item

    if isinstance(copied.get("items"), list):
        copied["items"] = [_sanitize_item(it) for it in copied["items"]]
    if isinstance(copied.get("groups"), list):
        for group in copied["groups"]:
            if isinstance(group, dict) and isinstance(group.get("items"), list):
                group["items"] = [_sanitize_item(it) for it in group["items"]]
    if isinstance(copied.get("result"), dict) and isinstance(copied["result"].get("series"), list):
        copied["result"]["series"] = [_sanitize_item(it) for it in copied["result"]["series"]]
    sanitized, _ = sanitize_dict_keys(copied)
    return sanitized


if Draft202012Validator is not None and _jsonschema_validators is not None:

    def _check_max_length(validator, limit, value, schema):  # pylint: disable=unused-argument
        if isinstance(value, str) and utf16_length(value) > limit:
            yield JsonSchemaError(f"字符串超过 {limit} 个 UTF-16 码元")

    def _check_min_length(validator, limit, value, schema):  # pylint: disable=unused-argument
        if isinstance(value, str) and utf16_length(value) < limit:
            yield JsonSchemaError(f"字符串少于 {limit} 个 UTF-16 码元")

    _POINT_SCHEMA = {"type": "array", "prefixItems": [{"type": "number"}, {"type": "number"}]}

    def _numeric_pairs(value):
        return type(value) is list and all(
            type(point) is list
            and len(point) == 2
            and type(point[0]) in (int, float)
            and type(point[1]) in (int, float)
            for point in value
        )

    def _check_items(validator, items, value, schema):
        # 仅加速当前契约中的纯数字二元组。其他形状、额外约束和错误路径仍交给原校验器。
        if items == _POINT_SCHEMA and _numeric_pairs(value):
            return
        yield from Draft202012Validator.VALIDATORS["items"](validator, items, value, schema)

    _SpecValidator = _jsonschema_validators.extend(
        Draft202012Validator,
        {"maxLength": _check_max_length, "minLength": _check_min_length, "items": _check_items},
    )
else:  # pragma: no cover
    _SpecValidator = None


@lru_cache(maxsize=1)
def _load_contracts() -> tuple[dict, dict]:
    catalog = json.loads((_CONTRACT_DIR / "catalog.json").read_text(encoding="utf-8"))
    schema = json.loads((_CONTRACT_DIR / "spec.schema.json").read_text(encoding="utf-8"))
    return catalog, schema


def component_catalog() -> dict:
    return _load_contracts()[0]["components"]


@lru_cache(maxsize=1)
def sdk_component_catalog():
    """Share the exported schema snapshot, including local search terms, across turns."""
    from hermes_core.generative_ui import ComponentCatalog

    catalog, schema = _load_contracts()
    titles = {meta["catalog_key"]: meta["title"] for meta in CARD_COMPONENT_MAP.values()}
    components = {
        name: {**meta, "title": titles.get(name, meta.get("title", ""))} for name, meta in catalog["components"].items()
    }
    return ComponentCatalog({**catalog, "components": components}, schema, version=CONTRACT_VERSION)


def _literal_validator(schema, registry):
    # 通用协议的 literal 递归允许数字和 literal 数组，故纯数字二元组数组也满足该分支。
    # 仅匹配当前子协议中的这一个 items 对象，不按引用名称匹配其他作用域的同名定义。
    literal = schema.get("$defs", {}).get("literal", {})
    if not isinstance(literal, dict):
        return Draft202012Validator(schema, registry=registry)
    branches = literal.get("anyOf", [])
    array = {"type": "array", "items": {"$ref": "#/$defs/literal"}}
    if set(literal) != {"anyOf"} or {"type": "number"} not in branches or array not in branches:
        return Draft202012Validator(schema, registry=registry)
    array_items = branches[branches.index(array)]["items"]

    def check_literal_items(validator, items, value, parent):
        if items is array_items and _numeric_pairs(value):
            return
        yield from Draft202012Validator.VALIDATORS["items"](validator, items, value, parent)

    validator_cls = _jsonschema_validators.extend(Draft202012Validator, {"items": check_literal_items})
    return validator_cls(schema, registry=registry)


@lru_cache(maxsize=1)
def _compiled_validators():
    if _SpecValidator is None:
        return None, {}
    catalog, schema = _load_contracts()
    from referencing import Registry
    from referencing.jsonschema import DRAFT202012

    # 契约内含带 $id 的子资源。预先索引一次，避免校验每张卡片时反复遍历整个契约。
    registry = Registry().with_resource("", DRAFT202012.create_resource(schema)).crawl()
    # 显式编译独立声明 Draft 2020-12 的通用子协议。其他结构仍由原校验器完整处理。
    shared = schema.get("allOf", [])
    if (
        len(shared) == 1
        and isinstance(shared[0], dict)
        and shared[0].get("$id") == "urn:chat-x:generative-ui:spec"
        and shared[0].get("$schema") == Draft202012Validator.META_SCHEMA["$id"]
    ):
        root = {k: v for k, v in schema.items() if k != "allOf"}
        root_validators = (_SpecValidator(root, registry=registry), _literal_validator(shared[0], registry))
    else:
        root_validators = (_SpecValidator(schema, registry=registry),)
    comp_validators = {
        name: _SpecValidator(meta["props"])
        for name, meta in (catalog.get("components") or {}).items()
        if isinstance(meta, dict) and isinstance(meta.get("props"), dict)
    }
    return root_validators, comp_validators


def _format_schema_error(error: Exception) -> str:
    """Return a concise field-path validation error without leaking full data payloads."""
    if hasattr(error, "absolute_path"):
        path = ".".join(str(part) for part in error.absolute_path) or "<root>"
        validator_name = getattr(error, "validator", "")
        if validator_name == "required":
            return f"字段路径 {path} 缺少必填项 ({error.message})"
        if validator_name == "additionalProperties":
            return f"字段路径 {path} 包含未定义属性"
        if validator_name == "enum":
            return f"字段路径 {path} 取值不在允许范围内"
        if validator_name == "type":
            expected = getattr(error, "validator_value", "合法类型")
            return f"字段路径 {path} 类型不匹配，期望 {expected}"
        return f"字段路径 {path} 校验未通过 ({validator_name or 'schema'})"
    return str(error)


def check_spec_budget_and_keys(value, *, check_data_keys: bool = False) -> None:
    count = 0
    size = 0
    stack = [(value, 0, check_data_keys)]
    while stack:
        node, depth, enforce_keys = stack.pop()
        count += 1
        if isinstance(node, bool) or node is None:
            pass
        elif isinstance(node, dict):
            for key, child in node.items():
                if not isinstance(key, str):
                    raise ValueError("JSON 键必须为字符串")
                if _SAFE_KEY_FORBIDDEN.search(key):
                    raise ValueError(f"包含不安全键名: {key}")
                if enforce_keys and not is_safe_data_key(key):
                    raise ValueError(f"包含保留属性键名: {key}")
                size += utf16_length(key)
                stack.append((child, depth + 1, enforce_keys))
        elif isinstance(node, list):
            for child in node:
                stack.append((child, depth + 1, enforce_keys))
        elif isinstance(node, str):
            size += utf16_length(node)
        elif isinstance(node, int | float):
            if not math.isfinite(node):
                raise ValueError("JSON 数值必须有限")
        else:
            raise ValueError(f"不支持的 JSON 类型: {type(node).__name__}")
        if count + len(stack) > _MAX_JSON_NODES or size > _MAX_UTF16_UNITS or depth > _MAX_JSON_DEPTH:
            raise ValueError("spec 超出数据量或嵌套深度上限")


def validate_ui_spec(spec: dict) -> None:
    if not isinstance(spec, dict):
        raise ValueError("spec 必须是对象")
    root_validators, comp_validators = _compiled_validators()
    if root_validators is None:
        raise ValueError("缺少 jsonschema 校验器，拒绝输出未校验的 generative_ui spec")

    check_spec_budget_and_keys(spec, check_data_keys=False)
    root_id = spec.get("root")
    elements = spec.get("elements")
    if not isinstance(root_id, str) or not 1 <= utf16_length(root_id) <= 128 or _SAFE_KEY_FORBIDDEN.search(root_id):
        raise ValueError("无效的 root 节点 ID")
    if not isinstance(elements, dict) or not 1 <= len(elements) <= _MAX_ELEMENTS:
        raise ValueError("elements 数量超出范围")

    allowed_components = registered_component_names()
    has_common_text = False
    canonical_spec = deepcopy(spec)
    for node in (canonical_spec.get("elements") or {}).values():
        if isinstance(node, dict):
            comp_type = node.get("type")
            if comp_type == "common.text":
                has_common_text = True
            elif comp_type in _COMPONENT_TO_CATALOG_KEY:
                node["type"] = _COMPONENT_TO_CATALOG_KEY[comp_type]

    seen = set()
    todo = [(root_id, 1)]
    while todo:
        node_id, depth = todo.pop()
        if node_id in seen or node_id not in elements or depth > _MAX_TREE_DEPTH:
            raise ValueError(f"无效的节点引用或树深度: {node_id}")
        seen.add(node_id)
        node = elements[node_id]
        if not isinstance(node, dict):
            raise ValueError("节点必须是对象")
        comp_type = node.get("type")
        props = node.get("props")
        children = node.get("children")
        if comp_type not in allowed_components or not isinstance(props, dict) or not isinstance(children, list):
            raise ValueError(f"未注册组件或无效节点属性: {comp_type}")
        check_spec_budget_and_keys(props, check_data_keys=True)
        if comp_type == "common.text":
            if (
                set(props.keys()) != {"content"}
                or not isinstance(props.get("content"), str)
                or not props["content"].strip()
            ):
                raise ValueError("common.text 的 props 仅允许包含非空字符串 content")
        else:
            catalog_key = _COMPONENT_TO_CATALOG_KEY.get(comp_type, comp_type)
            validator = comp_validators.get(catalog_key)
            if validator is None:
                raise ValueError(f"组件缺少契约校验器: {comp_type}")
            try:
                validator.validate(props)
            except JsonSchemaError as error:
                raise ValueError(_format_schema_error(error)) from error
        next_children = list(children)
        for slot_items in (node.get("slots") or {}).values():
            if isinstance(slot_items, list):
                next_children.extend(slot_items)
        todo.extend((child_id, depth + 1) for child_id in next_children)

    if len(seen) != len(elements):
        raise ValueError("spec 存在未挂载的游离节点")

    if not has_common_text:
        try:
            for validator in root_validators:
                validator.validate(canonical_spec)
        except JsonSchemaError as error:
            raise ValueError(_format_schema_error(error)) from error
    else:
        if not set(spec.keys()) <= {"root", "elements"}:
            raise ValueError("spec 顶层包含未定义属性")
        for node in elements.values():
            if not isinstance(node, dict) or not set(node.keys()) <= {"type", "props", "children", "slots"}:
                raise ValueError("spec 节点包含未定义属性")


def build_card_spec(
    card_type: str,
    data: dict | None = None,
    *,
    props: dict | None = None,
    block_id: str | None = None,
    prefix: str | None = None,
) -> dict:
    """Build and strictly validate a single-card Generative UI spec against the current catalog."""
    if card_type == "common.text":
        text = (props or {}).get("content") if isinstance(props, dict) else (data or {}).get("content")
        if not isinstance(text, str) or not text.strip():
            raise ValueError("common.text 缺少非空 content")
        spec = {
            "root": "card",
            "elements": {
                "card": {
                    "type": "common.text",
                    "props": {"content": text.strip()},
                    "children": [],
                }
            },
        }
        validate_ui_spec(spec)
        return spec

    canonical = resolve_canonical_card_type(card_type)
    component = resolve_component_name(canonical, prefix=prefix)
    if props is not None:
        if not isinstance(props, dict):
            raise ValueError("props 必须是 JSON 对象")
        card_props = sanitize_nested_data_keys(deepcopy(props))
        if isinstance(card_props.get("data"), dict):
            card_props["data"] = sanitize_card_data(card_props["data"])
    else:
        if not isinstance(data, dict):
            raise ValueError("data 必须是 JSON 对象")
        card_props = {"data": sanitize_card_data(data)}

    if block_id and "blockId" not in card_props and CARD_COMPONENT_MAP.get(canonical, {}).get("family") == "alert":
        card_props["blockId"] = str(block_id)
    elif block_id and canonical in (
        "incident_hypothesis",
        "incident_execution",
        "incident_conclusion",
        "incident_value",
    ):
        card_props.setdefault("blockId", str(block_id))

    spec = {
        "root": "card",
        "elements": {
            "card": {
                "type": component,
                "props": card_props,
                "children": [],
            }
        },
    }
    validate_ui_spec(spec)
    return spec


def compute_spec_digest(
    card_type: str,
    spec: dict,
    *,
    source_alert_id: str = "",
    query_context: dict | None = None,
    restore_dimension_scores: bool = False,
) -> str:
    """Deterministic content digest ignoring random blockId for same-turn idempotent dedup."""
    normalized = deepcopy(spec)
    root_el = (normalized.get("elements") or {}).get(normalized.get("root"))
    if isinstance(root_el, dict) and isinstance(root_el.get("props"), dict):
        root_el["props"].pop("blockId", None)
        # 维度投影写入浮点分数，JSON 列可能把 1.0 读成 1。仅对可无损还原的分数重算原摘要。
        if restore_dimension_scores and card_type == "alert_dimension":
            data = root_el["props"].get("data")
            items = data.get("items") if isinstance(data, dict) else None
            for item in items if isinstance(items, list) else ():
                score = item.get("score") if isinstance(item, dict) else None
                if type(score) is int and abs(score) < 2**53:
                    item["score"] = float(score)
    record = {"card_type": card_type, "source_alert_id": str(source_alert_id or ""), "spec": normalized}
    if query_context:
        record["query_context"] = query_context
    payload = json.dumps(
        record,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def format_generative_ui_fence(spec: dict) -> str:
    validate_ui_spec(spec)
    return _encode_validated_fence(spec)


def _encode_validated_fence(spec: dict) -> str:
    encoded = json.dumps(spec, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    return f"```{GENERATIVE_UI_FENCE}\n{encoded}\n```"


def _is_valid_fence_opener(marker: str, rest: str) -> bool:
    return not (marker[0] == "`" and "`" in rest)


def _is_valid_fence_closer(open_marker: str, marker: str, rest: str) -> bool:
    return marker[0] == open_marker[0] and len(marker) >= len(open_marker) and rest.strip(_ASCII_WS) == ""


class GenerativeFenceStreamFilter:
    """Unconditionally neutralize any model-authored generative_ui fence line across arbitrary chunks."""

    def __init__(self):
        self._buffer = ""
        self._at_line_start = True
        self._open_marker: str | None = None
        self._saw_fence_marker = False

    @property
    def closing_fence(self) -> str:
        return self._open_marker or ""

    def _transform_line_body(self, body: str) -> str:
        if "```" in body or "~~~" in body:
            self._saw_fence_marker = True
        any_fence = _ANY_INDENT_FENCE_PREFIX.match(body)
        if any_fence and any_fence.group(3).strip(_JS_TRIM_WS) == GENERATIVE_UI_FENCE:
            body = f"{any_fence.group(1)}{any_fence.group(2)}text"
        fence = _FENCE_LINE.match(body)
        if fence:
            _, marker, rest = fence.groups()
            if self._open_marker is None and _is_valid_fence_opener(marker, rest):
                self._open_marker = marker
            elif self._open_marker is not None and _is_valid_fence_closer(self._open_marker, marker, rest):
                self._open_marker = None
        return body

    def _process_complete_line(self, body: str, ending: str) -> str:
        was_line_start = self._at_line_start
        self._at_line_start = True
        if not was_line_start:
            if "```" in body or "~~~" in body:
                self._saw_fence_marker = True
            return f"{body}{ending}"
        return f"{self._transform_line_body(body)}{ending}"

    def feed(self, chunk: str) -> str:
        if not chunk:
            return ""
        self._buffer += chunk
        out: list[str] = []
        while True:
            search_upto = len(self._buffer) - 1 if self._buffer.endswith("\r") else len(self._buffer)
            if search_upto <= 0:
                break
            match = _LINE_BREAK.search(self._buffer, 0, search_upto)
            if match is None:
                break
            body = self._buffer[: match.start()]
            ending = match.group(0)
            self._buffer = self._buffer[match.end() :]
            out.append(self._process_complete_line(body, ending))

        if self._buffer and "\r" not in self._buffer and "\n" not in self._buffer:
            if not self._at_line_start:
                if "```" in self._buffer or "~~~" in self._buffer:
                    self._saw_fence_marker = True
                out.append(self._buffer)
                self._buffer = ""
            elif not re.match(r"^[ \t]*(?:[`~]|$)", self._buffer):
                self._at_line_start = False
                if "```" in self._buffer or "~~~" in self._buffer:
                    self._saw_fence_marker = True
                out.append(self._buffer)
                self._buffer = ""
        return "".join(out)

    def flush(self) -> str:
        if not self._buffer:
            return ""
        buf, self._buffer = self._buffer, ""
        out: list[str] = []
        pos = 0
        for match in _LINE_BREAK.finditer(buf):
            out.append(self._process_complete_line(buf[pos : match.start()], match.group(0)))
            pos = match.end()
        tail = buf[pos:]
        if tail:
            if self._at_line_start:
                tail = self._transform_line_body(tail)
            elif "```" in tail or "~~~" in tail:
                self._saw_fence_marker = True
            self._at_line_start = False
            out.append(tail)
        return "".join(out)


def neutralize_generative_ui_fences(text: str) -> str:
    """Rewrite any generative_ui fence lines in untrusted text to plain text fences."""
    if not isinstance(text, str) or GENERATIVE_UI_FENCE not in text:
        return text if isinstance(text, str) else ""
    flt = GenerativeFenceStreamFilter()
    return flt.feed(text) + flt.flush()


def strip_generative_ui_fences(text: str, *, replacement: str = "") -> str:
    """Remove top-level generative_ui fenced blocks while keeping surrounding prose intact."""
    if not isinstance(text, str) or GENERATIVE_UI_FENCE not in text:
        return text if isinstance(text, str) else ""
    out: list[str] = []
    open_marker: str | None = None
    in_generative = False
    pos = 0
    lines: list[tuple[str, str]] = []
    for match in _LINE_BREAK.finditer(text):
        lines.append((text[pos : match.start()], match.group(0)))
        pos = match.end()
    if pos < len(text):
        lines.append((text[pos:], ""))

    for body, ending in lines:
        fence = _FENCE_LINE.match(body)
        if open_marker is None:
            if fence and _is_valid_fence_opener(fence.group(2), fence.group(3)):
                open_marker = fence.group(2)
                if fence.group(3).strip(_JS_TRIM_WS) == GENERATIVE_UI_FENCE:
                    in_generative = True
                    if replacement:
                        out.append(f"{replacement}{ending}")
                    continue
            out.append(f"{body}{ending}")
        else:
            if fence and _is_valid_fence_closer(open_marker, fence.group(2), fence.group(3)):
                open_marker = None
                if in_generative:
                    in_generative = False
                    continue
            if not in_generative:
                out.append(f"{body}{ending}")
    return "".join(out).strip()


def append_fences_safely(prose: str, fences: list[str]) -> str:
    """Append server-authored generative_ui fences after prose, closing any open fence first."""
    if not fences:
        return prose
    body = prose or ""
    if body:
        flt = GenerativeFenceStreamFilter()
        body = flt.feed(body) + flt.flush()
        if flt.closing_fence:
            body = f"{body}\n{flt.closing_fence}"
    joined = "\n\n".join(fences)
    return f"{body}\n\n{joined}" if body.strip() else joined


class TurnEvidenceStore:
    """Turn-scoped registry for query results referenced via opaque result_ref IDs."""

    def __init__(self, *, session_code: str, username: str, bk_biz_id=None, turn_id: str = ""):
        self.session_code = str(session_code)
        self.username = str(username)
        self.bk_biz_id = normalize_bk_biz_id(bk_biz_id)
        self.turn_id = str(turn_id or "")
        self._lock = Lock()
        self._entries: dict[str, dict] = {}

    def record(
        self,
        tool_name: str,
        raw_result,
        *,
        arguments: dict | None = None,
        time_window: dict | None = None,
        resource_scope: dict | None = None,
        is_error: bool = False,
    ) -> str:
        parsed = raw_result
        if isinstance(raw_result, str):
            try:
                parsed = json.loads(raw_result)
            except (ValueError, TypeError):
                parsed = raw_result
        with self._lock:
            # Never let a previous turn's first reference alias a new query.
            ref_id = f"ev-{uuid4().hex}"
            self._entries[ref_id] = {
                "ref_id": ref_id,
                "tool_name": str(tool_name or ""),
                "arguments": deepcopy(arguments) if isinstance(arguments, dict) else {},
                "time_window": deepcopy(time_window),
                **({"resource_scope": deepcopy(resource_scope)} if resource_scope else {}),
                "data": parsed,
                "is_error": bool(is_error),
                "bk_biz_id": self.bk_biz_id,
            }
            return ref_id

    def latest_entry(self, tool_name: str) -> dict | None:
        """同时返回本轮查询结果与引用。最近一次失败时不回退到旧证据。"""
        with self._lock:
            for entry in reversed(self._entries.values()):
                if entry["tool_name"] == tool_name:
                    return None if entry["is_error"] else deepcopy(entry)
        return None

    def get(self, ref_id: str) -> dict | None:
        if not isinstance(ref_id, str) or not ref_id.strip():
            return None
        with self._lock:
            entry = self._entries.get(ref_id.strip())
            if entry is None or entry.get("is_error"):
                return None
            return deepcopy(entry)


def _safe_close_old_connections() -> None:
    try:
        close_old_connections()
    except Exception:
        pass


def _get_publication_model():
    try:
        from ai_whale.models import AIWhaleGenerativeUIPublication

        return AIWhaleGenerativeUIPublication
    except Exception:  # pragma: no cover - isolated tests without ai_whale app loaded
        return None


def _require_db_storage() -> bool:
    return bool(getattr(settings, "AI_WHALE_GENERATIVE_UI_REQUIRE_DB", False))


class GenerativeUIPublicationStore:
    """DB-first + Redis read-through store for two-phase (staged -> bound) Generative UI publications."""

    @staticmethod
    def _cache_key(publication_id: str) -> str:
        return f"ai_agent:genui:pub:{publication_id}"

    @staticmethod
    def _latest_turn_key(username: str, session_code: str, bk_biz_id: int) -> str:
        digest = hashlib.sha256(f"{username}\0{session_code}\0{bk_biz_id}".encode()).hexdigest()
        return f"ai_agent:genui:latest_turn:{digest}"

    @staticmethod
    def _ttl() -> int:
        return int(getattr(settings, "AI_WHALE_GENERATIVE_UI_TTL_SECONDS", _DEFAULT_PUBLICATION_TTL))

    @classmethod
    def _model_to_record(cls, row) -> dict:
        return {
            "publication_id": row.publication_id,
            "tenant_id": row.tenant_id,
            "session_code": row.session_code,
            "username": row.username,
            "bk_biz_id": row.bk_biz_id,
            "turn_id": row.turn_id,
            "assistant_message_id": row.assistant_message_id,
            "sequence": row.sequence,
            "status": row.status,
            "source_alert_id": row.source_alert_id,
            "contract_version": row.contract_version,
            "card_type": row.card_type,
            "component": row.component,
            "block_id": row.block_id,
            "content_digest": row.content_digest,
            "title": row.title,
            "fallback_text": row.fallback_text,
            "query_context": row.query_context,
            "spec": row.spec,
        }

    @classmethod
    def stage(cls, *, spec: dict, **kwargs) -> dict:
        validate_ui_spec(spec)
        record = cls._prepare_record(spec=spec, **kwargs)
        cls._stage_records([record])
        return cls._ref(record)

    @classmethod
    def _prepare_record(
        cls,
        *,
        session_code: str,
        username: str,
        spec: dict,
        card_type: str,
        bk_biz_id,
        title: str = "",
        turn_id: str = "",
        source_alert_id: str = "",
        block_id: str = "",
        sequence: int = 0,
        fallback_text: str = "",
        tenant_id: str = "",
        require_biz_id: bool = True,
        query_context: dict | None = None,
    ) -> dict:
        canonical = resolve_canonical_card_type(card_type) if card_type != "common.text" else "common.text"
        biz_id = normalize_bk_biz_id(bk_biz_id)
        if require_biz_id and biz_id is None:
            raise ValueError("缺少有效的业务空间标识 (bk_biz_id)，拒绝发布业务卡片")

        publication_id = uuid4().hex
        component = spec["elements"][spec["root"]]["type"]
        digest = compute_spec_digest(canonical, spec, source_alert_id=source_alert_id, query_context=query_context)
        default_title = CARD_COMPONENT_MAP.get(canonical, {}).get("title") or component_catalog().get(
            canonical, {}
        ).get("description", "说明")
        return {
            "publication_id": publication_id,
            "tenant_id": str(tenant_id or ""),
            "session_code": str(session_code),
            "username": str(username),
            "bk_biz_id": biz_id,
            "turn_id": str(turn_id or ""),
            "assistant_message_id": "",
            "sequence": int(sequence),
            "status": "staged",
            "source_alert_id": str(source_alert_id or ""),
            "contract_version": CONTRACT_VERSION,
            "card_type": canonical,
            "component": component,
            "block_id": str(block_id or ""),
            "content_digest": digest,
            "title": str(title or default_title)[:200],
            "fallback_text": str(fallback_text or ""),
            "query_context": query_context or {},
            "spec": spec,
        }

    @staticmethod
    def _ref(record):
        return {
            key: record[key]
            for key in (
                "publication_id",
                "card_type",
                "component",
                "title",
                "block_id",
                "content_digest",
                "source_alert_id",
            )
        }

    @classmethod
    def _cache_records(cls, entries):
        try:
            if len(entries) == 1:
                key, value = next(iter(entries.items()))
                if cache.set(key, value, timeout=cls._ttl()) is False:
                    raise PublicationStorageError("卡片缓存写入失败")
            elif cache.set_many(entries, timeout=cls._ttl()):
                raise PublicationStorageError("部分卡片缓存写入失败")
        except Exception as error:
            logger.warning("GenerativeUIPublication cache write failed, error_type=%s", type(error).__name__)
            return False
        return True

    @classmethod
    def _stage_records(cls, records):
        if not records:
            return
        model = _get_publication_model()
        saved = False
        if model is not None:
            try:
                _safe_close_old_connections()
                if len(records) == 1:
                    model.objects.create(**records[0])
                else:
                    model.objects.bulk_create([model(**row) for row in records])
                saved = True
            except Exception as error:
                logger.warning("GenerativeUIPublication DB write failed, error_type=%s", type(error).__name__)
        if not saved and _require_db_storage():
            raise PublicationStorageError("卡片持久化存储不可用，请稍后重试")
        cached = cls._cache_records({cls._cache_key(row["publication_id"]): row for row in records})
        if not cached and not saved:
            raise PublicationStorageError("卡片存储不可用，请稍后重试")

    @classmethod
    def save(cls, **kwargs) -> dict:
        """Backward-compatible helper that immediately binds a single publication."""
        assistant_msg_id = str(kwargs.pop("assistant_message_id", "") or "")
        kwargs.pop("component", None)
        ref = cls.stage(**kwargs)
        cls.bind_publications(
            [ref["publication_id"]],
            session_code=str(kwargs["session_code"]),
            username=str(kwargs["username"]),
            bk_biz_id=kwargs.get("bk_biz_id"),
            turn_id=str(kwargs.get("turn_id") or ""),
            assistant_message_id=assistant_msg_id or f"msg-{ref['publication_id']}",
        )
        return ref

    @classmethod
    def bind_publications(
        cls,
        publication_ids: list[str],
        *,
        session_code: str,
        username: str,
        bk_biz_id,
        turn_id: str = "",
        assistant_message_id: str = "",
    ) -> None:
        """Mark staged publications as durably bound to a confirmed assistant history message."""
        if not publication_ids:
            return
        biz_id = normalize_bk_biz_id(bk_biz_id)
        model = _get_publication_model()
        scope = {
            "session_code": str(session_code),
            "username": str(username),
            "bk_biz_id": biz_id,
            "turn_id": str(turn_id or ""),
            "status": "staged",
        }
        updates = {"status": "bound", "assistant_message_id": str(assistant_message_id or "")}
        bound = False
        if model is not None:
            try:
                _safe_close_old_connections()
                # 顺序在登记时已经确定。同一轮的卡片要么一起绑定，要么保留待绑定状态。
                db = router.db_for_write(model)
                pending = model.objects.using(db).filter(pk__in=publication_ids, **scope)
                with transaction.atomic(using=db) if len(publication_ids) > 1 else nullcontext():
                    count = pending.update(**updates)
                    if count and count != len(publication_ids):
                        raise PublicationStorageError("卡片绑定数量不一致")
                bound = bool(count)
            except PublicationStorageError:
                raise
            except Exception as error:
                logger.warning("GenerativeUIPublication DB bind failed, error_type=%s", type(error).__name__)
        if not bound and _require_db_storage():
            raise PublicationStorageError("卡片持久化绑定失败，请稍后重试")

        keys = [cls._cache_key(str(pub_id)) for pub_id in publication_ids]
        try:
            staged = cache.get_many(keys)
        except Exception as error:
            logger.warning("GenerativeUIPublication cache read failed, error_type=%s", type(error).__name__)
            staged = {}
        entries = {}
        alert_ids = []
        for key, pub_id in zip(keys, publication_ids, strict=True):
            row = staged.get(key)
            if not isinstance(row, dict) or row.get("publication_id") != pub_id:
                continue
            if any(row.get(field) != value for field, value in scope.items()):
                continue
            entries[key] = {**row, **updates}
            if row.get("source_alert_id"):
                alert_ids.append(row["source_alert_id"])
        if len(entries) != len(keys) and not bound:
            raise PublicationStorageError("未取得本轮完整的待绑定卡片")
        if biz_id is not None and alert_ids and len(entries) == len(keys):
            entries[cls._latest_turn_key(str(username), str(session_code), biz_id)] = {
                "turn_id": str(turn_id or ""),
                "alert_ids": list(dict.fromkeys(alert_ids)),
            }
        if entries and not cls._cache_records(entries) and not bound:
            raise PublicationStorageError("卡片缓存绑定失败")

    @classmethod
    def _load_record(cls, publication_id: str) -> dict | None:
        if not publication_id:
            return None
        try:
            record = cache.get(cls._cache_key(str(publication_id)))
            # 绑定已落库但刷新缓存失败时，不能用过期的待绑定状态遮住完整历史。
            if isinstance(record, dict) and record.get("status") == "bound":
                return record
        except Exception:
            pass

        model = _get_publication_model()
        if model is None:
            return None
        try:
            _safe_close_old_connections()
            row = model.objects.filter(pk=str(publication_id)).first()
            if row is None:
                return None
            record = cls._model_to_record(row)
            try:
                cache.set(cls._cache_key(str(publication_id)), record, timeout=cls._ttl())
            except Exception:
                pass
            return record
        except Exception:
            return None

    @classmethod
    def _fork_alias_key(cls, session_code: str, username: str, source_publication_id: str) -> str:
        digest = hashlib.sha256(f"{username}\0{session_code}\0{source_publication_id}".encode()).hexdigest()
        return f"ai_agent:genui:fork_alias:{digest}"

    @classmethod
    def register_fork_alias(
        cls,
        *,
        session_code: str,
        username: str,
        source_publication_id: str,
        cloned_publication_id: str,
    ) -> None:
        if not (session_code and username and source_publication_id and cloned_publication_id):
            return
        try:
            cache.set(
                cls._fork_alias_key(str(session_code), str(username), str(source_publication_id)),
                str(cloned_publication_id),
                timeout=cls._ttl(),
            )
        except Exception:
            pass

    @classmethod
    def resolve_fork_alias(cls, *, session_code: str, username: str, publication_id: str) -> str:
        if not (session_code and username and publication_id):
            return ""
        try:
            aliased_id = cache.get(cls._fork_alias_key(str(session_code), str(username), str(publication_id)))
        except Exception:
            return ""
        return str(aliased_id) if isinstance(aliased_id, str) and aliased_id else ""

    @classmethod
    def get_authorized(
        cls, publication_id: str, *, session_code: str, username: str, bk_biz_id=None, replay=None
    ) -> dict | None:
        """Fail-closed lookup: only returns bound records matching exact (session, user, signed bk_biz_id)."""
        if not publication_id or not session_code or not username:
            return None
        req_biz = normalize_bk_biz_id(bk_biz_id)
        if req_biz is None:
            return None
        record = cls._load_record(str(publication_id))
        if not isinstance(record, dict) or str(record.get("session_code") or "") != str(session_code):
            aliased_id = cls.resolve_fork_alias(
                session_code=str(session_code),
                username=str(username),
                publication_id=str(publication_id),
            )
            if aliased_id:
                record = cls._load_record(aliased_id)
        if not isinstance(record, dict):
            return None
        if record.get("status") != "bound":
            return None
        if str(record.get("session_code") or "") != str(session_code):
            return None
        if str(record.get("username") or "") != str(username):
            return None
        stored_biz = normalize_bk_biz_id(record.get("bk_biz_id"))
        if stored_biz is None or stored_biz != req_biz:
            return None
        context = record.get("query_context")
        if record.get("card_type") in PANELS and (
            requires_incident_view(record) or (isinstance(context, dict) and "member_evidence" in context)
        ):
            return (replay or IncidentCardReplay(_can_replay_diagnosis)).verified(record)
        return record

    @classmethod
    def get_authorized_for_mcp(
        cls,
        publication_id: str,
        *,
        tenant_id: str,
        session_code: str,
        username: str,
        bk_biz_id,
        turn_id: str = "",
        assistant_message_id: str = "",
        include_resource_context: bool = False,
        web_check=None,
    ) -> dict | None:
        """Fail-closed MCP artifact lookup verifying tenant, owner, biz, turn, message, and digest."""
        if not publication_id or not tenant_id or not session_code or not username:
            return None
        if web_check is not None:
            web_check.mismatch = None
        record = cls.get_authorized(
            publication_id,
            replay=web_check,
            session_code=session_code,
            username=username,
            bk_biz_id=bk_biz_id,
        )
        stale = web_check is not None and web_check.mismatch is not None
        if stale:
            record, web_check.mismatch = web_check.mismatch, None
        if not isinstance(record, dict):
            return None
        actual_pub_id = str(record.get("publication_id") or "")
        if actual_pub_id != str(publication_id):
            aliased_id = cls.resolve_fork_alias(
                session_code=str(session_code),
                username=str(username),
                publication_id=str(publication_id),
            )
            if not aliased_id or actual_pub_id != aliased_id:
                return None
        stored_tenant = str(record.get("tenant_id") or "")
        if stored_tenant and stored_tenant != str(tenant_id):
            return None
        if getattr(settings, "ENABLE_MULTI_TENANT_MODE", False) and stored_tenant != str(tenant_id):
            return None
        if turn_id and str(record.get("turn_id") or "") != str(turn_id):
            return None
        if assistant_message_id:
            stored_msg = str(record.get("assistant_message_id") or "")
            if stored_msg != str(assistant_message_id):
                return None
        spec = record.get("spec")
        if not isinstance(spec, dict):
            return None
        card_type = str(record.get("card_type") or "")
        source_alert_id = str(record.get("source_alert_id") or "")
        query_context = record.get("query_context") if isinstance(record.get("query_context"), dict) else None
        stored_digest = str(record.get("content_digest") or "")
        expected_digest = compute_spec_digest(
            card_type,
            spec,
            source_alert_id=source_alert_id,
            query_context=query_context,
        )
        if stored_digest and expected_digest != stored_digest and card_type == "alert_dimension":
            expected_digest = compute_spec_digest(
                card_type,
                spec,
                source_alert_id=source_alert_id,
                query_context=query_context,
                restore_dimension_scores=True,
            )
        if not stored_digest or expected_digest != stored_digest:
            return None
        try:
            validate_ui_spec(spec)
        except Exception:
            return None
        artifact = {
            "publication_id": str(record.get("publication_id") or publication_id),
            "turn_id": str(record.get("turn_id") or turn_id),
            "assistant_message_id": str(record.get("assistant_message_id") or assistant_message_id),
            "sequence": int(record.get("sequence") or 0),
            "contract_version": str(record.get("contract_version") or CONTRACT_VERSION),
            "card_type": card_type,
            "component": str(record.get("component") or ""),
            "block_id": str(record.get("block_id") or ""),
            "title": str(record.get("title") or ""),
            "spec": spec,
            "fallback_text": str(record.get("fallback_text") or ""),
            "source_alert_id": source_alert_id,
        }
        if include_resource_context and query_context:
            # Only the in-process IAM check needs these identifiers. Never forward raw query text.
            artifact["query_context"] = {
                key: query_context[key]
                for key in (
                    "bk_biz_id",
                    "index_set_id",
                    "target_type",
                    "index_set_ids",
                    "app_name",
                    "service_name",
                    "table",
                    "data_source_label",
                    "data_type_label",
                    "source_tool",
                    "alert_id",
                    "id",
                    "requires_alert_view",
                    "requires_incident_view",
                )
                if key in query_context
            }
        if stale:
            # Metadata is required to recheck the original resource, never to render its contents.
            for field in ("spec", "title", "fallback_text"):
                artifact.pop(field)
            artifact["_stale_panel"] = True
        return artifact

    @classmethod
    def list_authorized_for_mcp(
        cls,
        publication_refs: list[dict] | list[str],
        *,
        tenant_id: str,
        session_code: str,
        username: str,
        bk_biz_id,
        turn_id: str = "",
        assistant_message_id: str = "",
        limit: int = MAX_CARDS_PER_TURN,
        include_resource_context: bool = False,
        web_check=None,
    ) -> list[dict]:
        """Check binding and integrity before providing optional resource identifiers for IAM."""
        if not publication_refs or limit <= 0:
            return []
        artifacts: list[dict] = []
        seen: set[str] = set()
        for item in publication_refs:
            pub_id = item.get("publication_id") if isinstance(item, dict) else item
            if not isinstance(pub_id, str) or not pub_id or pub_id in seen:
                continue
            seen.add(pub_id)
            artifact = cls.get_authorized_for_mcp(
                pub_id,
                tenant_id=tenant_id,
                session_code=session_code,
                username=username,
                bk_biz_id=bk_biz_id,
                turn_id=turn_id,
                assistant_message_id=assistant_message_id,
                include_resource_context=include_resource_context,
                web_check=web_check,
            )
            if artifact is not None:
                artifacts.append(artifact)
        artifacts.sort(key=lambda row: (row.get("sequence", 0), row.get("publication_id", "")))
        return artifacts[:limit]

    @classmethod
    def latest_bound_alert_ids(cls, *, session_code: str, username: str, bk_biz_id) -> set[str]:
        """Return distinct source_alert_id(s) from the latest confirmed bound turn for this user/session/biz."""
        req_biz = normalize_bk_biz_id(bk_biz_id)
        if not session_code or not username or req_biz is None:
            return set()

        model = _get_publication_model()
        if model is not None:
            try:
                latest_row = (
                    model.objects.filter(
                        username=str(username),
                        session_code=str(session_code),
                        bk_biz_id=req_biz,
                        status="bound",
                    )
                    .exclude(source_alert_id="")
                    .order_by("-created_at")
                    .values("turn_id", "assistant_message_id", "source_alert_id")
                    .first()
                )
                if latest_row:
                    turn_filter = {}
                    if latest_row["turn_id"]:
                        turn_filter["turn_id"] = latest_row["turn_id"]
                    elif latest_row["assistant_message_id"]:
                        turn_filter["assistant_message_id"] = latest_row["assistant_message_id"]
                    if turn_filter:
                        alert_ids = (
                            model.objects.filter(
                                username=str(username),
                                session_code=str(session_code),
                                bk_biz_id=req_biz,
                                status="bound",
                                **turn_filter,
                            )
                            .exclude(source_alert_id="")
                            .values_list("source_alert_id", flat=True)
                        )
                        return {str(aid) for aid in alert_ids if aid}
                    return {str(latest_row["source_alert_id"])}
            except Exception:
                pass

        try:
            pointer = cache.get(cls._latest_turn_key(str(username), str(session_code), req_biz))
            if isinstance(pointer, dict) and isinstance(pointer.get("alert_ids"), list):
                return {str(aid) for aid in pointer["alert_ids"] if isinstance(aid, str) and aid}
        except Exception:
            pass
        return set()


def has_diagnosis_publication(refs: list) -> bool:
    return any(isinstance(item, dict) and str(item.get("card_type")).startswith("alert_") for item in refs)


def requires_incident_view(record: dict) -> bool:
    """Older linked conclusion cards predate the stored permission flag."""
    context = record.get("query_context")
    if isinstance(context, dict) and context.get("requires_incident_view"):
        return True
    if record.get("card_type") != "alert_conclusion":
        return False
    try:
        spec = record["spec"]
        return spec["elements"][spec["root"]]["props"]["data"]["variant"] == "linked"
    except (KeyError, TypeError):
        return False


def requires_alert_view(record: dict, *, linked: bool) -> bool:
    """回放和追问共用原生告警权限，兼容只有来源告警 ID 的旧卡片。"""
    context = record.get("query_context")
    return bool(
        linked
        or (isinstance(context, dict) and context.get("requires_alert_view"))
        or (record.get("source_alert_id") and str(record.get("card_type")).startswith("alert_"))
    )


def _can_replay_diagnosis(username, biz_id, tenant_id, incident):
    from ai_agent.services.observability_tools import capture_user_context, inprocess_request_scope
    from bkmonitor.iam import ActionEnum
    from kernel_api.unified_mcp.permissions import ensure_session_monitor_business_permission, session_permission_state
    from kernel_api.unified_mcp.registry import get_tool_registry

    try:
        user = capture_user_context()
        if not user or user.username != username or (tenant_id and user.tenant_id != tenant_id):
            return False
        if not tenant_id and (incident or getattr(settings, "ENABLE_MULTI_TENANT_MODE", False)):
            return False
        with inprocess_request_scope(user, biz_id) as request:
            if incident:
                ensure_session_monitor_business_permission(request, biz_id, (ActionEnum.VIEW_BUSINESS.id,))
            tool = get_tool_registry().get("get_alert_info")
            # Web 诊断回放与手动分析共用原生告警查看权限，MCP 工具权限不能替代它。
            state = session_permission_state(tool, request, biz_id, native_only=True)
            return state.get("state") == "granted" if "state" in state else state.get("authorized") is True
    except Exception as error:
        logger.info("Diagnosis replay unavailable: %s", type(error).__name__)
        return False


def required_apm_trace_apps(record: dict) -> tuple[str, ...] | None:
    """Return APM app names that must pass get_trace_detail IAM before replaying an apm_trace_detail card."""
    context = record.get("query_context")
    if not isinstance(context, dict) or context.get("trusted_trace_source") != "apm_trace_detail":
        return None
    apps: set[str] = set()
    ctx_app = str(context.get("app_name") or "").strip()
    if ctx_app:
        apps.add(ctx_app)
    try:
        spec = record["spec"]
        items = spec["elements"][spec["root"]]["props"]["data"].get("items") or []
    except (KeyError, TypeError, AttributeError):
        items = []
    if isinstance(items, list):
        for item in items:
            if isinstance(item, dict):
                item_app = str(item.get("appName") or "").strip()
                if item_app:
                    apps.add(item_app)
    return tuple(sorted(apps))


def _can_replay_apm_trace(tenant_id: str, username: str, bk_biz_id, app_name: str) -> bool:
    """Recheck APM get_trace_detail permission for a stored apm_trace_detail card in the current Web session."""
    try:
        from ai_agent.services.observability_tools import capture_user_context, inprocess_request_scope
        from kernel_api.unified_mcp.permissions import session_permission_state
        from kernel_api.unified_mcp.registry import get_tool_registry

        user = capture_user_context()
        biz_id = normalize_bk_biz_id(bk_biz_id)
        if user is None or user.username != username or biz_id in (None, 0, -1):
            return False
        user_tenant = getattr(user, "tenant_id", "") or ""
        if getattr(settings, "ENABLE_MULTI_TENANT_MODE", False) and not tenant_id:
            return False
        if user_tenant != (tenant_id or ""):
            return False
        with inprocess_request_scope(user, biz_id) as request:
            tool = get_tool_registry().get("get_trace_detail")
            if tool is None:
                return False
            return session_permission_state(tool, request, biz_id, {"app_name": app_name})["state"] == "granted"
    except Exception as error:
        logger.warning("Skip apm_trace_detail history card after permission check: %s", type(error).__name__)
        return False


def required_apm_event_scope(record: dict) -> tuple[str, str] | None:
    """Return (app_name, service_name) when an event_records card targets APM events and must recheck IAM."""
    card_type = str(record.get("card_type") or "")
    component = str(record.get("component") or "")
    if card_type != "event_records" and component != "alert.event_records":
        return None
    context = record.get("query_context")
    if isinstance(context, dict):
        raw_app = context.get("app_name")
        raw_svc = context.get("service_name")
        if (isinstance(raw_app, str) and raw_app and not raw_app.strip()) or (
            isinstance(raw_svc, str) and raw_svc and not raw_svc.strip()
        ):
            return ("", "")
        app_name = raw_app.strip() if isinstance(raw_app, str) else ""
        service_name = raw_svc.strip() if isinstance(raw_svc, str) else ""
        if app_name and service_name:
            return (app_name, service_name)
    try:
        spec = record["spec"]
        target = spec["elements"][spec["root"]]["props"]["data"]["result"].get("interaction", {}).get("target", "")
    except (KeyError, TypeError, AttributeError):
        target = ""
    if isinstance(target, str) and "#/apm/service?" in target:
        from urllib.parse import parse_qs

        parsed = parse_qs(target.split("#/apm/service?", 1)[1])
        app_name = (parsed.get("filter-app_name") or [""])[0].strip()
        service_name = (parsed.get("filter-service_name") or [""])[0].strip()
        return (app_name, service_name)
    return None


def _can_replay_apm_event(tenant_id: str, username: str, bk_biz_id, app_name: str, service_name: str) -> bool:
    """Recheck APM search_event_log permission for a stored APM event_records card in the current Web session."""
    try:
        from ai_agent.services.observability_tools import capture_user_context, inprocess_request_scope
        from kernel_api.unified_mcp.permissions import session_permission_state
        from kernel_api.unified_mcp.registry import get_tool_registry

        user = capture_user_context()
        biz_id = normalize_bk_biz_id(bk_biz_id)
        if user is None or user.username != username or biz_id in (None, 0, -1):
            return False
        user_tenant = getattr(user, "tenant_id", "") or ""
        if getattr(settings, "ENABLE_MULTI_TENANT_MODE", False) and not tenant_id:
            return False
        if user_tenant != (tenant_id or ""):
            return False
        with inprocess_request_scope(user, biz_id) as request:
            tool = get_tool_registry().get("search_event_log")
            if tool is None:
                return False
            return (
                session_permission_state(
                    tool,
                    request,
                    biz_id,
                    {"app_name": app_name, "service_name": service_name},
                )["state"]
                == "granted"
            )
    except Exception as error:
        logger.warning("Skip APM event_records history card after permission check: %s", type(error).__name__)
        return False


class HistoryPublicationAccess:
    """页面、模型上下文和推荐问题共用绑定检查，鉴权结果仅在当前请求内复用。"""

    def __init__(self, session_code, username, bk_biz_id):
        self.scope = {"session_code": session_code, "username": username, "bk_biz_id": bk_biz_id}
        self.can_replay = lru_cache(maxsize=8)(_can_replay_diagnosis)
        self.replay = IncidentCardReplay(self.can_replay)
        self.can_replay_trace = lru_cache(maxsize=32)(_can_replay_apm_trace)
        self.can_replay_apm_event = lru_cache(maxsize=32)(_can_replay_apm_event)

    def authorized(self, refs, *, turn_id=None):
        diagnosis = has_diagnosis_publication(refs)
        if not generative_ui_enabled():
            return [], diagnosis
        records = []
        for item in refs:
            pub_id = item.get("publication_id") if isinstance(item, dict) else item
            if not isinstance(pub_id, str) or not pub_id:
                return [], diagnosis
            stored = GenerativeUIPublicationStore.get_authorized(pub_id, replay=self.replay, **self.scope)
            if stored is None or (turn_id and stored.get("turn_id") and stored["turn_id"] != turn_id):
                return [], diagnosis
            incident = requires_incident_view(stored)
            if requires_alert_view(stored, linked=incident):
                diagnosis = True
                if not self.can_replay(self.scope["username"], stored["bk_biz_id"], stored.get("tenant_id"), incident):
                    return [], True
            apps = required_apm_trace_apps(stored)
            if apps is not None:
                tenant = stored.get("tenant_id") or ""
                if not apps or not all(
                    self.can_replay_trace(tenant, self.scope["username"], stored["bk_biz_id"], app) for app in apps
                ):
                    return [], True
            apm_event = required_apm_event_scope(stored)
            if apm_event is not None:
                tenant = stored.get("tenant_id") or ""
                app_name, service_name = apm_event
                if (
                    not app_name
                    or not service_name
                    or not self.can_replay_apm_event(
                        tenant, self.scope["username"], stored["bk_biz_id"], app_name, service_name
                    )
                ):
                    return [], True
            records.append(stored)
        return records, diagnosis


def _diagnosis_turns(records):
    """无卡片的直查回执不含受保护结论。只有可核对的无卡回执才能解除缺引用保护。"""
    from ai_agent.services.agui_history import history_list
    from ai_agent.services.hermes_history import diagnosis_call_ids, no_card_call_id

    turns, protected, calls, no_cards = [], set(), set(), set()
    current = ""
    for index, record in enumerate(records):
        row = record if isinstance(record, dict) else {}
        prop = row.get("property")
        prop = prop if isinstance(prop, dict) else {}
        turn = str(prop.get("turn_id") or "")
        role = row.get("role")
        if role in ("user", "user-image", "hidden-user", "hidden"):
            current = turn or ("user", index)
        turn = turn or current
        turns.append(turn)
        if role in ("assistant", "ai", "hidden-assistant"):
            calls.update((turn, call_id) for call_id in diagnosis_call_ids(row))
            extra = prop.get("extra")
            if isinstance(extra, dict) and has_diagnosis_publication(
                history_list(extra.get(GENERATIVE_UI_EXTRA_KEY)) or []
            ):
                protected.add(turn)
        elif role == "tool" and (call_id := no_card_call_id(row)):
            no_cards.add((turn, call_id))
    protected.update(turn for turn, _ in calls - no_cards)
    return turns, protected


def hydrate_history_records(records: list[dict], *, session_code: str, username: str, bk_biz_id=None) -> list[dict]:
    """Always neutralize forged fences in assistant records, then re-attach authorized server-validated cards."""
    from ai_agent.services.agent_trace import AGENT_TRACE_ID_KEY, trace_footer
    from ai_agent.services.agui_history import history_list

    if not records:
        return records

    access = HistoryPublicationAccess(session_code, username, bk_biz_id)
    hydrated = []
    turns, protected = _diagnosis_turns(records)
    for turn, record in zip(turns, records, strict=True):
        if not isinstance(record, dict) or record.get("role") not in ("assistant", "ai"):
            hydrated.append(record)
            continue

        raw_content = record.get("content")
        safe_prose = neutralize_generative_ui_fences(raw_content) if isinstance(raw_content, str) else raw_content
        prop = record.get("property") if isinstance(record.get("property"), dict) else None
        extra = prop.get("extra") if isinstance(prop, dict) and isinstance(prop.get("extra"), dict) else None
        pubs = history_list(extra.get(GENERATIVE_UI_EXTRA_KEY)) if extra else None
        footer = trace_footer((extra or {}).get(AGENT_TRACE_ID_KEY))

        if not isinstance(pubs, list) or not pubs:
            # 兼容旧版中断记录和平台丢失 extra 的情况。范围说明没有卡片引用时无法重新鉴权。
            if is_diagnosis_scope_reply(raw_content) or (turn in protected and raw_content):
                hidden = {**record, "content": UNAUTHORIZED_PLACEHOLDER}
                if prop:
                    hidden["property"] = {key: value for key, value in prop.items() if key != "extra"}
                hydrated.append(hidden)
                continue
            if footer:
                safe_prose = append_fences_safely(safe_prose if isinstance(safe_prose, str) else "", [footer])
            if safe_prose != raw_content:
                hydrated.append({**record, "content": safe_prose})
            else:
                hydrated.append(record)
            continue

        visible_pubs, fences = [], []
        linked_conclusion = None
        diagnosis = has_diagnosis_publication(pubs)
        for item in pubs:
            authorized, sensitive = access.authorized([item], turn_id=prop.get("turn_id"))
            diagnosis |= sensitive
            if not authorized:
                continue
            try:
                if not (isinstance(item, dict) and item.get("text_only")):
                    fences.append(format_generative_ui_fence(authorized[0]["spec"]))
                visible_pubs.append(item)
                if authorized[0].get("card_type") == "alert_conclusion" and requires_incident_view(authorized[0]):
                    linked_conclusion = authorized[0]
            except ValueError as error:
                logger.warning("Skip invalid stored generative_ui publication: %s", error)

        if visible_pubs:
            base_text = strip_generative_ui_fences(raw_content) if isinstance(raw_content, str) else ""
            visible_extra = extra
            if len(visible_pubs) != len(pubs):
                # 撤权后只回放仍可见的卡片，不保留可能引用受限结论的正文和追问。
                base_text, footer = access.replay.retained_scope(linked_conclusion, base_text), ""
                visible_extra = {GENERATIVE_UI_EXTRA_KEY: visible_pubs}
            elif diagnosis:
                base_text = restore_group_links(base_text, normalize_bk_biz_id(bk_biz_id))
            if footer:
                fences.append(footer)
            hydrated.append(
                {
                    **record,
                    "property": {**prop, "extra": visible_extra},
                    "content": append_fences_safely(base_text, fences),
                }
            )
            continue

        # Fail closed: scrub unauthorized publication references and never leak titles/fallbacks.
        cleaned_extra = {k: v for k, v in (extra or {}).items() if k != GENERATIVE_UI_EXTRA_KEY}
        cleaned_content = (
            strip_generative_ui_fences(raw_content) if isinstance(raw_content, str) else ""
        ) or UNAUTHORIZED_PLACEHOLDER
        # 聚合告警 ID 和故障链接也可能出现在卡片外的回复正文。
        if diagnosis:
            cleaned_content = UNAUTHORIZED_PLACEHOLDER
            cleaned_extra = {}
        updated = {**record, "content": cleaned_content}
        if isinstance(prop, dict):
            updated_prop = dict(prop)
            if cleaned_extra:
                updated_prop["extra"] = cleaned_extra
            else:
                updated_prop.pop("extra", None)
            updated["property"] = updated_prop
        hydrated.append(updated)
    return hydrated


class TurnPublicationCollector:
    """Thread-safe collector for server-validated Generative UI publications within one chat turn."""

    def __init__(
        self,
        *,
        session_code: str,
        username: str,
        bk_biz_id=None,
        turn_id: str = "",
        tenant_id: str = "",
        prefix: str | None = None,
        max_cards: int = MAX_CARDS_PER_TURN,
        evidence_store: TurnEvidenceStore | None = None,
    ):
        self.session_code = str(session_code)
        self.username = str(username)
        self.bk_biz_id = normalize_bk_biz_id(bk_biz_id)
        self.turn_id = str(turn_id or "")
        self.tenant_id = str(tenant_id or "")
        self.prefix = prefix
        self.max_cards = max(1, int(max_cards))
        self.evidence_store = evidence_store or TurnEvidenceStore(
            session_code=self.session_code,
            username=self.username,
            bk_biz_id=self.bk_biz_id,
            turn_id=self.turn_id,
        )
        self._lock = Lock()
        self._items: list[tuple[dict, str]] = []
        self._by_digest: dict[str, dict] = {}
        self._bound = False
        self.component_turn = None

    def discard_components(self):
        if self.component_turn is not None and not self._bound:
            self.component_turn.discard()

    def publish(
        self,
        card_type: str,
        data: dict | None = None,
        *,
        props: dict | None = None,
        block_id: str | None = None,
        title: str = "",
        source_alert_id: str = "",
        fallback_text: str = "",
        require_biz_id: bool = True,
        query_context: dict | None = None,
        stage_component=None,
    ) -> dict:
        return self.publish_many(
            [
                {
                    "card_type": card_type,
                    "data": data,
                    "props": props,
                    "block_id": block_id,
                    "title": title,
                    "fallback_text": fallback_text,
                }
            ],
            source_alert_id=source_alert_id,
            query_context=query_context,
            require_biz_id=require_biz_id,
            stage_component=stage_component,
        )[0]

    def publish_many(self, cards, *, source_alert_id="", query_context=None, require_biz_id=True, stage_component=None):
        """先校验整组卡片，再一起登记。不让无效的后续卡片留下半份报告。"""
        if stage_component is not None and len(cards) != 1:
            raise ValueError("通用组件只支持逐张发布")
        if require_biz_id and self.bk_biz_id is None:
            raise ValueError("当前会话缺少有效的业务空间标识 (bk_biz_id)，无法发布业务卡片")
        with self._lock:
            if self._bound:
                raise PublicationStorageError("本轮卡片已绑定")
            refs, records, items = [], [], []
            by_digest = self._by_digest.copy()
            for card in cards:
                card_type = card["card_type"]
                block_id = card.get("block_id") or f"{card_type}-{uuid4().hex[:8]}"
                spec = build_card_spec(
                    card_type, card.get("data"), props=card.get("props"), block_id=block_id, prefix=self.prefix
                )
                record = GenerativeUIPublicationStore._prepare_record(
                    session_code=self.session_code,
                    username=self.username,
                    spec=spec,
                    card_type=card_type,
                    bk_biz_id=self.bk_biz_id,
                    title=card.get("title") or "",
                    turn_id=self.turn_id,
                    source_alert_id=source_alert_id,
                    block_id=block_id,
                    sequence=len(self._items) + len(items),
                    fallback_text=card.get("fallback_text") or "",
                    tenant_id=self.tenant_id,
                    require_biz_id=require_biz_id,
                    query_context={**(query_context or {}), **(card.get("query_context") or {})},
                )
                digest = record["content_digest"]
                if digest not in by_digest:
                    if record["sequence"] >= self.max_cards:
                        raise ValueError(f"本轮最多发布 {self.max_cards} 张卡片，请合并展示或在下一轮继续")
                    # Generic tools and dedicated shortcuts share order, quota and deduplication.
                    if stage_component is not None:
                        record["publication_id"] = stage_component(spec["elements"]["card"]["props"])
                    ref = GenerativeUIPublicationStore._ref(record)
                    by_digest[digest] = ref
                    records.append(record)
                    items.append((ref, _encode_validated_fence(spec)))
                refs.append(dict(by_digest[digest]))
            try:
                GenerativeUIPublicationStore._stage_records(records)
            except PublicationStorageError:
                if stage_component is not None:
                    self.discard_components()
                raise
            self._items.extend(items)
            self._by_digest = by_digest
            return refs

    def bind(self, *, assistant_message_id: str) -> None:
        with self._lock:
            if self._bound or not self._items:
                return
            pub_ids = [ref["publication_id"] for ref, _ in self._items]

            def persist(publications):
                if any(item.publication_id not in pub_ids for item in publications):
                    raise PublicationStorageError("组件未完成登记")
                GenerativeUIPublicationStore.bind_publications(
                    pub_ids,
                    session_code=self.session_code,
                    username=self.username,
                    bk_biz_id=self.bk_biz_id,
                    turn_id=self.turn_id,
                    assistant_message_id=assistant_message_id,
                )
                return True

            # An empty SDK batch does not call persist. Shortcuts still need their binding.
            if self.component_turn is None or not self.component_turn.commit(persist):
                persist(())
            self._bound = True

    @property
    def refs(self) -> list[dict]:
        with self._lock:
            return [
                {"publication_id": ref["publication_id"], "card_type": ref["card_type"], "component": ref["component"]}
                for ref, _ in self._items
            ]

    @property
    def fences(self) -> list[str]:
        with self._lock:
            return [fence for _, fence in self._items]

    def has_publications(self) -> bool:
        with self._lock:
            return bool(self._items)
