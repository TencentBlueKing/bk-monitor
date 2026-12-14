"""Validation shared by the clustering API and both filter compilers."""

import re

FILTER_OP_TO_METHOD = {
    "=": "eq",
    "!=": "neq",
    "contains": "include",
    "not contains": "exclude",
    "starts_with": "starts_with",
    "not_starts_with": "not_starts_with",
    "ends_with": "ends_with",
    "not_ends_with": "not_ends_with",
    "exists": "exists",
    "not_exists": "not_exists",
    "is_true": "is_true",
    "is_false": "is_false",
    ">": "gt",
    ">=": "gte",
    "<": "lt",
    "<=": "lte",
    "wildcard": "wildcard",
    "not_wildcard": "not_wildcard",
}
OP_ALIASES = {
    "gt": ">",
    "gte": ">=",
    "lt": "<",
    "lte": "<=",
    "=~": "wildcard",
    "!=~": "not_wildcard",
    "<>": "!=",
    "does not exists": "not_exists",
    "does not exist": "not_exists",
    "not exists": "not_exists",
    "is true": "is_true",
    "is false": "is_false",
}
LEGACY_NEGATIVE_OPS = {"!=", "not contains", "not_starts_with", "not_ends_with", "NOT LIKE"}
NEGATIVE_OPS = LEGACY_NEGATIVE_OPS | {"not_wildcard"}
UNARY_OPS = {"exists", "not_exists", "is_true", "is_false"}
NUMERIC_OPS = {">", ">=", "<", "<="}
WILDCARD_OPS = {"wildcard", "not_wildcard"}
EXTENDED_OPS = UNARY_OPS | NUMERIC_OPS | WILDCARD_OPS
NUMBER = re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE](?P<exponent>[+-]?[0-9]+))?")


def normalize_op(op):
    return OP_ALIASES.get(op, op)


def match_missing(rule, op, nested):
    return rule.get("match_missing", nested and op in LEGACY_NEGATIVE_OPS)


def wildcard_to_like(pattern):
    """Translate glob syntax to a SQL LIKE pattern with ! as the escape character."""
    escaped = False
    result = []
    for char in pattern:
        if not escaped and char == "\\":
            escaped = True
            continue
        if not escaped and char in "*?":
            result.append("%" if char == "*" else "_")
        else:
            result.append("!" + char if char in "!%_" else char)
        escaped = False
    if escaped:
        raise ValueError("wildcard cannot end with an unpaired escape")
    return "".join(result)


def validate_filter_rule(rule):
    key = rule.get("fields_name")
    if not isinstance(key, str) or not all(key.split(".")) or len(key.encode("utf-8")) > 512:
        raise ValueError("invalid fields_name")
    raw_op = rule.get("op")
    op = normalize_op(raw_op) if isinstance(raw_op, str) else None
    if op not in FILTER_OP_TO_METHOD and op not in {"LIKE", "NOT LIKE"}:
        raise ValueError("unsupported operator")
    condition = rule.get("logic_operator")
    if condition not in (None, "") and (not isinstance(condition, str) or condition.lower() not in ("and", "or")):
        raise ValueError("logic_operator must be and or or")
    if "match_missing" in rule and (op not in NEGATIVE_OPS or type(rule["match_missing"]) is not bool):
        raise ValueError("match_missing is only supported on negative operators and must be a boolean")

    value = rule.get("value")
    if op in UNARY_OPS:
        if value is not None and value != []:
            raise ValueError("this operator does not accept a value")
        return op, []

    values = value if isinstance(value, list) else [value]
    if not 1 <= len(values) <= 100 or any(not isinstance(item, str) for item in values):
        raise ValueError("value must contain between 1 and 100 strings")
    if any(len(item.encode("utf-8")) > 1024 for item in values):
        raise ValueError("each value must be at most 1024 UTF-8 bytes")
    if op in NUMERIC_OPS:
        number = NUMBER.fullmatch(values[0]) if len(values) == 1 else None
        if not number or abs(int(number["exponent"] or 0)) > 1024:
            raise ValueError(
                "numeric comparison requires one finite decimal value with exponent between -1024 and 1024"
            )
    if op in WILDCARD_OPS:
        for pattern in values:
            wildcard_to_like(pattern)
    return op, values
