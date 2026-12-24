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

from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.db import DatabaseError, transaction
from django.utils.translation import gettext_lazy as _

from apps.log_search.constants import DEFAULT_INDEX_SET_FIELDS_CONFIG_NAME
from apps.log_search.models import TAG_TYPE_INNER, IndexSetConfigRuleGroup, IndexSetTag, UserIndexSetFieldsConfig
from apps.utils.local import get_request_external_username, get_request_username
from apps.utils.log import logger


def _name(value):
    return isinstance(value, str) and bool(value.strip())


def _names(values):
    return isinstance(values, list) and values and all(_name(value) for value in values)


def validate_rule(conditions, config):
    """Admin 保存和规则加载共用同一份校验，避免非法配置影响检索。"""
    if not isinstance(conditions, dict) or set(conditions) != {"tags"} or not _names(conditions["tags"]):
        raise ValidationError({"match_conditions": _("请提供非空的 tags 字符串列表")})
    if not isinstance(config, dict) or not config:
        raise ValidationError({"config": _("请至少提供一项索引配置")})
    for key, value in config.items():
        if key in ("display_fields", "default_filter_fields"):
            valid = isinstance(value, list) and value and all(_name(item) or _names(item) for item in value)
        elif key == "field_translations":
            valid = isinstance(value, dict) and value and all(_name(k) and _name(v) for k, v in value.items())
        elif key == "sort_list":
            valid = (
                isinstance(value, list)
                and value
                and all(
                    isinstance(pair, list) and len(pair) == 2 and _name(pair[0]) and pair[1] in ("asc", "desc")
                    for pair in value
                )
                and len({pair[0] for pair in value}) == len(value)
            )
        elif key == "grade_options":
            valid = (
                isinstance(value, dict)
                and isinstance(value.get("disabled"), bool)
                and _name(value.get("field"))
                and value.get("valueType") in ("value", "regexp")
                and isinstance(value.get("settings"), list)
                and all(
                    isinstance(item, dict)
                    and _name(item.get("id"))
                    and isinstance(item.get("enable"), bool)
                    and _name(item.get("color"))
                    and _name(item.get("name"))
                    and isinstance(item.get("fieldValue"), list)
                    and isinstance(item.get("regExp"), str)
                    for item in value["settings"]
                )
            )
        else:
            valid = False
        if not valid:
            raise ValidationError({"config": _("不支持或格式错误的配置项：%(key)s") % {"key": key}})


def get_enabled_rules():
    """提交后主动失效，失效失败或并发旧读回填时最多缓存 60 秒。"""
    key = IndexSetConfigRuleGroup.CACHE_KEY
    try:
        rules = cache.get(key)
        if rules is not None:
            return rules
    except Exception:
        logger.exception("读取索引配置规则缓存失败")

    rules = []
    try:
        with transaction.atomic():
            rows = list(
                IndexSetConfigRuleGroup.objects.filter(is_enabled=True).values("code", "match_conditions", "config")
            )
    except DatabaseError:
        logger.exception("加载索引配置规则失败")
        return []
    for row in rows:
        try:
            validate_rule(row["match_conditions"], row["config"])
        except ValidationError:
            logger.warning("跳过无效索引配置规则 %s", row["code"])
            continue
        tags = {tag.strip().casefold() for tag in row["match_conditions"]["tags"]}
        rules.append((tags, row["config"]))
    transaction.on_commit(lambda: cache.set(key, rules, 60), robust=True)
    return rules


def get_matched_config(index_set):
    if not index_set.tag_ids:
        return {}
    rules = get_enabled_rules()
    if not rules:
        return {}
    names = IndexSetTag.objects.filter(
        pk__in=[pk for pk in index_set.tag_ids if str(pk).isdigit()],
        tag_type=TAG_TYPE_INNER,
        space_uid__in=["", index_set.space_uid],
    ).values_list("name", flat=True)
    tags = {name.casefold() for name in names}
    result = {}
    # 按优先级降序、主键升序，每个配置项取首个命中值。
    for expected, config in rules:
        if tags & expected:
            for key, value in config.items():
                result.setdefault(key, value)
    return result


def filter_candidates(fields):
    """仅可设置筛选操作符的普通字段能作为常驻控件。"""
    return {
        field["field_name"]: field
        for field in fields
        if isinstance(field, dict)
        and field.get("field_name") not in (None, "__ext", "__module__", "__set__", "__ipv6__")
        and field.get("field_type") != "__virtual__"
        and isinstance(field.get("field_operator"), list)
        and field["field_operator"]
    }


def _resolve_fields(items, available):
    """每个位置可以是字段名或有序候选列表，只选首个可用字段，按原顺序去重。"""
    selected = {}
    for item in items:
        options = item if isinstance(item, list) else [item]
        for name in options:
            if name in available:
                selected[name] = None
                break
    return list(selected)


def apply_config_rules(index_set, fields, personal, shared):
    """仅在单索引集检索响应中叠加默认值，绝不回写字段快照或配置模板。"""
    config = get_matched_config(index_set)
    if not config or not fields.get("fields"):
        return fields, shared

    columns = [dict(field) for field in fields["fields"]]
    result = {**fields, "fields": columns}
    shared = dict(shared)
    available = {field["field_name"]: field for field in columns}
    for name, label in config.get("field_translations", {}).items():
        field = available.get(name)
        if field and all(field.get(key) in (None, "", name) for key in ("description", "field_alias")):
            field.update(description=label, field_alias=label)

    if "default_filter_fields" in config and "default_filter_fields" not in shared:
        shared["default_filter_fields"] = _resolve_fields(config["default_filter_fields"], filter_candidates(columns))
    grade = config.get("grade_options")
    if grade and grade["field"] in available:
        shared.setdefault("grade_options", grade)

    if "display_fields" not in config and "sort_list" not in config:
        return result, shared

    # 快照可能由其他用户生成，按当前用户重新确定生效模板。
    template = UserIndexSetFieldsConfig.get_config(
        index_set_id=index_set.pk, username=get_request_external_username() or get_request_username()
    )
    if not template:
        return result, shared
    result["config_id"] = template.pk
    auto = template.name == DEFAULT_INDEX_SET_FIELDS_CONFIG_NAME and template.is_customized is False
    display = template.display_fields or []
    if auto and not personal.get("displayFields"):
        matched = _resolve_fields(config.get("display_fields", []), available)
        display = matched or display
    visible = [name for name in display if name in available]
    if visible:
        result["display_fields"] = visible
        selected = set(visible)
        for field in columns:
            field["is_display"] = field["field_name"] in selected

    if fields.get("config_id") != template.pk:
        result["sort_list"] = [pair for pair in template.sort_list or [] if pair[0] in available]
    # OTLP 的 sort_fields 同时供上下文和导出使用；这里仅决定默认检索页的排序。
    if auto and not personal.get("sortList"):
        sort = [
            pair
            for pair in config.get("sort_list", [])
            if pair[0] in available
            and available[pair[0]].get("es_doc_values", False)
            and available[pair[0]].get("field_type") not in ("object", "text", "__virtual__")
        ]
        if sort:
            result.update(sort_list=sort, default_sort_list=sort, has_rule_sort=True)
    return result, shared
