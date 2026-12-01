#!/usr/bin/env python3
# Tencent is pleased to support the open source community by making
# 蓝鲸智云PaaS平台 (BlueKing PaaS) available.
# Copyright (C) 2021 THL A29 Limited, a Tencent company.  All rights reserved.
# 蓝鲸智云PaaS平台 (BlueKing PaaS) is licensed under the MIT License.
# License for 蓝鲸智云PaaS平台 (BlueKing PaaS):
# ---------------------------------------------------
# Permission is hereby granted, free of charge, to any person obtaining a copy of this software and associated
# documentation files (the "Software"), to deal in the Software without restriction, including without limitation
# the rights to use, copy, modify, merge, publish, distribute, sublicense, and/or sell copies of the Software, and
# to permit persons to whom the Software is furnished to do so, subject to the following conditions:
# The above copyright notice and this permission notice shall be included in all copies or substantial portions of
# the Software.
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED TO
# THE WARRANTIES OF MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY, WHETHER IN AN ACTION OF
# CONTRACT, TORT OR OTHERWISE, ARISING FROM, OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS
# IN THE SOFTWARE.

"""把说明文档中的人工用例转成 aafe e2e 可编译 YAML。"""
from __future__ import annotations

import json
import re
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT.parents[1]
CASES_DIR = ROOT / "cases"
CASE_ID = re.compile(r"^[A-Z][A-Z0-9_-]*-[0-9]{3}$")
PARAM = re.compile(r"/:[A-Za-z0-9_?]+\??")
HASH_PREFIX = re.compile(r"^/#")
RESERVED_PREFIXES = ("CHG-", "PR-", "SMOKE-")

LICENSE = """# Tencent is pleased to support the open source community by making
# 蓝鲸智云PaaS平台 (BlueKing PaaS) available.
# Copyright (C) 2021 THL A29 Limited, a Tencent company.  All rights reserved.
# 蓝鲸智云PaaS平台 (BlueKing PaaS) is licensed under the MIT License.
# License for 蓝鲸智云PaaS平台 (BlueKing PaaS):
# ---------------------------------------------------
# Permission is hereby granted, free of charge, to any person obtaining a copy of this software and associated
# documentation files (the "Software"), to deal in the Software without restriction, including without limitation
# the rights to use, copy, modify, merge, publish, distribute, sublicense, and/or sell copies of the Software, and
# to permit persons to whom the Software is furnished to do so, subject to the following conditions:
# The above copyright notice and this permission notice shall be included in all copies or substantial portions of
# the Software.
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED TO
# THE WARRANTIES OF MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY, WHETHER IN AN ACTION OF
# CONTRACT, TORT OR OTHERWISE, ARISING FROM, OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS
# IN THE SOFTWARE.
"""

MODULE_ENTRY = {
    "APP": "/retrieve",
    "QUERY": "/retrieve",
    "SCENE": "/retrieve",
    "RESULT": "/retrieve",
    "FIELDS": "/retrieve",
    "RELATED": "/retrieve",
    "GREP": "/retrieve?tab=grep",
    "CLUSTER": "/retrieve?tab=clustering",
    "GRAPH": "/retrieve?tab=graph_analysis",
    "FAVORITE": "/retrieve",
    "EXPORT": "/retrieve",
    "COLLECT": "/manage/log-collection/collection-item/list",
    "INDEX": "/manage/log-collection/log-index-set/list",
    "CLEAN": "/manage/clean-list/list",
    "MASK": "/manage/log-desensitize/list",
    "ARCHIVE": "/manage/archive-repository",
    "EXTRACT": "/manage/log-extract-task",
    "SOURCE": "/manage/es-cluster-manage",
    "CLIENT": "/manage/tgpa-task/list",
    "DASH": "/dashboard/home",
    "AUTH": "/external-auth",
    "REPORT": "/manage/report-manage",
    "INTEGRATION": "/retrieve",
    "SHARED": "/retrieve",
}

MODULE_LANDMARK = {
    "APP": ".v3-bklog-root",
    "QUERY": ".search-bar-row",
    "SCENE": ".v3-bklog-root",
    "RESULT": ".v3-bklog-body",
    "FIELDS": ".field-filter-box",
    "RELATED": ".v3-bklog-body",
    "GREP": ".grep-view",
    "CLUSTER": ".v3-bklog-body",
    "GRAPH": ".v3-bklog-body",
    "FAVORITE": ".v3-bklog-toolbar",
    "EXPORT": ".retrieve2-tab",
    "COLLECT": ".v2-log-collection-main",
    "INDEX": ".manage-container",
    "CLEAN": ".manage-container",
    "MASK": ".manage-container",
    "ARCHIVE": ".manage-container",
    "EXTRACT": ".manage-container",
    "SOURCE": ".es-cluster-list-container",
    "CLIENT": ".manage-container",
    "DASH": ".biz-menu-select",
    "AUTH": ".authorization-list-page",
    "REPORT": ".manage-container",
    "INTEGRATION": ".v3-bklog-root",
    "SHARED": ".v3-bklog-root",
}

MANAGE_SHELL = ".manage-container"
SPACE_SELECT = ".biz-menu-select .menu-select-name"
SEARCH_BTN = ".search-btn .bk-button"

ROUTE_FIRST = {
    "retrieve": "/retrieve",
    "un-authorized": "/un-authorized",
    "template-manage": "/template-manage",
    "share": "/share",
    "client-log-search": "/client-log-search",
    "dashboard/home": "/dashboard/home",
    "dashboard/default-dashboard": "/dashboard/default-dashboard",
    "manage/log-collection/collection-item/list": "/manage/log-collection/collection-item/list",
    "manage/log-collection/collection-item/add": "/manage/log-collection/collection-item/add",
    "manage/clean-list/list": "/manage/clean-list/list",
    "manage/clean-templates/list": "/manage/clean-templates/list",
    "manage/grok-manage": "/manage/grok-manage",
    "manage/log-desensitize/list": "/manage/log-desensitize/list",
    "manage/archive-repository": "/manage/archive-repository",
    "manage/archive-list": "/manage/archive-list",
    "manage/archive-restore": "/manage/archive-restore",
    "manage/manage-log-extract": "/manage/manage-log-extract",
    "manage/log-extract-task": "/manage/log-extract-task",
    "manage/extract-link-manage/list": "/manage/extract-link-manage/list",
    "manage/es-cluster-manage": "/manage/es-cluster-manage",
    "manage/manage-data-link-conf": "/manage/manage-data-link-conf",
    "manage/tgpa-task/list": "/manage/tgpa-task/list",
    "manage/log-collection/log-index-set/list": "/manage/log-collection/log-index-set/list",
    "manage/bk-data-collection/list": "/manage/bk-data-collection/list",
    "manage/es-collection/list": "/manage/es-collection/list",
    "manage/report-manage": "/manage/report-manage",
    "external-auth": "/external-auth",
}

DETAIL_PREFIX = {
    "APP": "APPD",
    "QUERY": "QUERYD",
    "SCENE": "SCENED",
    "RESULT": "RESULTD",
    "FIELDS": "FIELDSD",
    "RELATED": "RELATEDD",
    "GREP": "GREPD",
    "CLUSTER": "CLUSTERD",
    "GRAPH": "GRAPHD",
    "FAVORITE": "FAVORITED",
    "EXPORT": "EXPORTD",
    "COLLECT": "COLLECTD",
    "INDEX": "INDEXD",
    "CLEAN": "CLEAND",
    "MASK": "MASKD",
    "ARCHIVE": "ARCHIVED",
    "EXTRACT": "EXTRACTD",
    "SOURCE": "SOURCED",
    "CLIENT": "CLIENTD",
    "DASH": "DASHD",
    "AUTH": "AUTHD",
    "REPORT": "REPORTD",
    "INTEGRATION": "INTEGRATIOND",
    "SHARED": "SHAREDD",
}


def y(value: str) -> str:
    return json.dumps(value, ensure_ascii=False)


def load_json(relative: str):
    return json.loads((ROOT / relative).read_text(encoding="utf-8"))


def collect_cases():
    cases = []
    for path in sorted((ROOT / "测试用例").glob("*.json")):
        payload = json.loads(path.read_text(encoding="utf-8"))
        is_detail = path.name.endswith("-DETAIL.json")
        for item in payload:
            item = dict(item)
            item["_source_json"] = f".docs/architecture-chema/测试用例/{path.name}"
            item["_is_detail"] = is_detail
            cases.append(item)
    return cases


def first_real_route(raw: str, module: str, blob: str) -> str:
    intent = blob
    text = f"{raw} {intent}"
    if "不存在的 spaceUid" in intent or "空间解析失败" in intent or ("spaceUid" in intent and "异常" in intent):
        return "/retrieve?spaceUid=invalid-space-uid-e2e"
    if "未知地址" in intent or "不存在的路由" in intent:
        return "/e2e-unknown-route"
    if "未授权视图" in intent or (module == "APP" and ("权限检查" in intent or "未授权" in intent)):
        return "/un-authorized"
    if module == "GREP" or "tab=grep" in text:
        return "/retrieve?tab=grep"
    if module == "CLUSTER":
        if "模板" in intent or "template-manage" in text:
            return "/template-manage"
        return "/retrieve?tab=clustering"
    if module == "GRAPH" or "tab=graph_analysis" in text or "图表分析" in intent:
        return "/retrieve?tab=graph_analysis"
    if module == "FAVORITE" and ("分享" in intent or "/share" in text) and "收藏" not in intent:
        return "/share"
    if module == "CLIENT":
        if "检索" in intent or "日志详情" in intent or "client-log-search" in intent:
            return "/client-log-search"
        return "/manage/tgpa-task/list"
    if module == "COLLECT":
        if "custom-report" in text or "自定义上报" in intent:
            return "/manage/custom-report/list"
        if "创建采集" in intent or "接入向导" in intent or "collection-item/add" in text:
            return "/manage/log-collection/collection-item/add"
        return "/manage/log-collection/collection-item/list"
    if module == "CLEAN":
        if "Grok" in intent or "grok-manage" in text:
            return "/manage/grok-manage"
        if "模板" in intent or "clean-templates" in text:
            return "/manage/clean-templates/list"
        return "/manage/clean-list/list"
    if module == "ARCHIVE":
        if "回溯" in intent:
            return "/manage/archive-restore"
        if "生命周期" in intent or "归档配置" in intent or "归档列表" in intent:
            return "/manage/archive-list"
        return "/manage/archive-repository"
    if module == "EXTRACT":
        if "链路" in intent or "extract-link-manage" in text:
            return "/manage/extract-link-manage/list"
        if "提取配置" in intent or "策略" in intent or "manage-log-extract" in text:
            return "/manage/manage-log-extract"
        if "创建" in intent or "extract-create" in text or "extract-task/create" in text:
            return "/manage/log-extract-task/extract-create"
        return "/manage/log-extract-task"
    if module == "INDEX":
        if "bk-data" in text or "计算平台" in intent:
            return "/manage/bk-data-collection/list"
        if "es-collection" in text or "第三方 ES" in intent or "第三方ES" in intent:
            return "/manage/es-collection/list"
        if "创建" in intent or "新建" in intent:
            return "/manage/log-collection/log-index-set/create"
        return "/manage/log-collection/log-index-set/list"
    if module == "SOURCE":
        if "采集链路" in intent or "manage-data-link" in text:
            return "/manage/manage-data-link-conf"
        return "/manage/es-cluster-manage"
    if module == "DASH":
        if "导入" in intent:
            return "/dashboard/import-dashboard"
        if "文件夹" in intent or "新建目录" in intent:
            return "/dashboard/create-folder"
        if "新建" in intent or "创建仪表盘" in intent:
            return "/dashboard/create-dashboard"
        if "默认" in intent:
            return "/dashboard/default-dashboard"
        return "/dashboard/home"
    if module == "AUTH":
        return "/external-auth"
    if module == "REPORT":
        return "/manage/report-manage"
    if module == "MASK":
        return "/manage/log-desensitize/list"
    if module == "SCENE":
        return "/retrieve"
    if module == "RESULT":
        return "/retrieve"
    if module == "FIELDS":
        return "/retrieve"
    if module == "RELATED":
        return "/retrieve"
    if module == "EXPORT":
        return "/retrieve"
    if module == "INTEGRATION":
        return "/retrieve"
    if module == "SHARED":
        return "/retrieve"
    if module == "QUERY":
        return "/retrieve"
    if module == "APP":
        return "/retrieve"
    if module == "FAVORITE":
        return "/retrieve"

    candidate = HASH_PREFIX.sub("/", str(raw or "").strip())
    if candidate.startswith("/"):
        candidate = candidate.split("、")[0].split("及")[0].split("→")[0].split()[0]
        candidate = PARAM.sub("", candidate)
        candidate = re.sub(r"//+", "/", candidate).rstrip("?")
        if candidate.startswith("/") and ":" not in candidate and not re.search(r"[\u4e00-\u9fff]", candidate):
            path_only = candidate.split("?")[0]
            if path_only not in {"/", "/*", "*"}:
                return candidate
    return MODULE_ENTRY[module]


def landmark_for(module: str, entry: str, blob: str) -> str:
    if entry.startswith("/un-authorized") or entry.startswith("/e2e-unknown-route"):
        return ".bk-exception"
    if entry.startswith("/template-manage"):
        return ".retrieve-template-manage-page"
    if entry.startswith("/client-log-search"):
        return ".client-log-search-root"
    if entry.startswith("/share"):
        return ".biz-menu-select"
    if entry.startswith("/external-auth"):
        return ".authorization-list-page"
    if entry.startswith("/dashboard"):
        return ".biz-menu-select"
    if entry.startswith("/manage/archive-repository"):
        return ".log-archive-repository"
    if entry.startswith("/manage/archive-list"):
        return ".log-archive-list"
    if entry.startswith("/manage/archive-restore"):
        return ".log-archive-restore"
    if entry.startswith("/manage/log-extract-task"):
        return ".log-extract-container"
    if entry.startswith("/manage/log-desensitize"):
        return MANAGE_SHELL
    if entry.startswith("/manage/clean-list"):
        return MANAGE_SHELL
    if entry.startswith("/manage/es-cluster-manage"):
        return ".es-cluster-list-container"
    if entry.startswith("/manage/log-collection/collection-item"):
        return ".v2-log-collection-main" if entry.endswith("/list") else MANAGE_SHELL
    if entry.startswith("/manage/"):
        return MANAGE_SHELL
    if module == "SCENE" and "场景" in blob:
        return ".v3-bklog-root"
    if module == "FAVORITE" and "收藏" in blob:
        return ".v3-bklog-toolbar"
    return MODULE_LANDMARK[module]


def wait_visible(selector: str) -> dict:
    return {"action": "wait", "target": "visible", "value": selector}


def tap(selector: str) -> dict:
    return {"action": "tap", "target": selector}


def extra_steps(module: str, entry: str, blob: str, landmark: str) -> list[dict]:
    steps: list[dict] = []
    if "spaceUid=invalid" in entry:
        return steps

    retrieve = entry.startswith("/retrieve")
    manage = entry.startswith("/manage/")

    if retrieve:
        if landmark != ".v3-bklog-root":
            steps.append(wait_visible(".v3-bklog-root"))
        if module in {"QUERY", "RESULT", "FIELDS", "SCENE", "RELATED", "EXPORT", "APP", "SHARED", "INTEGRATION"}:
            steps.append(wait_visible(".search-bar-row"))
        if module in {"QUERY", "RESULT", "FIELDS", "SCENE", "RELATED", "EXPORT"} and (
            "查询" in blob or "搜索" in blob or "刷新" in blob
        ):
            steps.append(wait_visible(SEARCH_BTN))
            steps.append(tap(SEARCH_BTN))
        if module == "QUERY" and ("索引" in blob or "联合" in blob):
            steps.append(wait_visible(".bklog-v3-indexset-container"))
            steps.append(tap(".bklog-v3-indexset-container"))
        if module == "QUERY" and ("时间" in blob or "时区" in blob):
            steps.append(wait_visible(".bklog-date-picker"))
        if module == "QUERY" and "历史" in blob:
            steps.append(wait_visible(".search-bar-row"))
        if module == "SCENE":
            steps.append(wait_visible(".search-bar-row"))
        if module == "FIELDS":
            steps.append(wait_visible(".field-filter-container-new"))
        if module == "RESULT":
            steps.append(wait_visible(".retrieve2-tab"))
        if module == "GREP":
            steps.append(wait_visible(".grep-cli-container"))
        if module == "CLUSTER":
            steps.append(wait_visible(".retrieve2-tab"))
        if module == "GRAPH":
            steps.append(wait_visible(".retrieve2-tab"))
        if module == "FAVORITE" and "收藏" in blob:
            steps.append(wait_visible(".collection-box"))
            steps.append(tap(".collection-box"))
        if module == "EXPORT":
            steps.append(wait_visible(".retrieve2-tab"))
        if module == "RELATED":
            steps.append(wait_visible(".retrieve2-tab"))
        if module == "INTEGRATION" and ("AI" in blob or "助手" in blob):
            steps.append(wait_visible(".v3-bklog-body"))
    if module == "APP" and "空间" in blob and "选择" in blob and "spaceUid=invalid" not in entry:
        steps.append(wait_visible(SPACE_SELECT))
        steps.append(tap(SPACE_SELECT))
    if module == "COLLECT" and entry.endswith("/list"):
        steps.append(wait_visible(".v2-log-collection-right"))
    if manage and landmark != MANAGE_SHELL:
        steps.append(wait_visible(MANAGE_SHELL))
    if entry.startswith("/template-manage"):
        steps.append(wait_visible(".template-list-main, .index-set-list-main, .retrieve-template-manage-page"))
    if entry.startswith("/client-log-search"):
        steps.append(wait_visible(".client-log-search-root"))
    if entry.startswith("/manage/tgpa-task"):
        steps.append(wait_visible(".client-log-main, .manage-container"))
    return steps


def extra_assertions(module: str, entry: str, blob: str, landmark: str) -> list[tuple[str, str]]:
    items: list[tuple[str, str]] = []
    if "spaceUid=invalid" in entry:
        items.append((SPACE_SELECT, "空间选择器仍可操作"))
        return items
    if landmark != SPACE_SELECT:
        items.append((SPACE_SELECT, "顶栏空间选择器可见"))
    if entry.startswith("/retrieve"):
        if landmark != ".v3-bklog-root":
            items.append((".v3-bklog-root", "检索页已挂载"))
        items.append((".search-bar-row", "检索条件栏可见"))
        items.append((".v3-bklog-toolbar", "检索工具栏可见"))
    if module == "RESULT":
        items.append((".retrieve2-tab", "结果页签可见"))
    if module == "FIELDS":
        items.append((".field-filter-box", "字段栏可见"))
    if module == "SCENE":
        items.append((".v3-bklog-root", "场景检索页已挂载"))
    if module == "FAVORITE" and entry.startswith("/retrieve"):
        items.append((".collection-box", "收藏入口可见"))
    if module == "GREP":
        items.append((".grep-cli-container", "Grep 命令行可见"))
    if module == "CLUSTER" and entry.startswith("/retrieve"):
        items.append((".retrieve2-tab", "聚类页签容器可见"))
    if module == "GRAPH":
        items.append((".retrieve2-tab", "图表页签容器可见"))
    if module == "COLLECT" and "list" in entry:
        items.append((".v2-log-collection-main", "采集列表主区域可见"))
    if module == "SOURCE" and entry.startswith("/manage/es-cluster-manage"):
        items.append((".king-table", "集群表格可见"))
    if entry.startswith("/manage/"):
        items.append((MANAGE_SHELL, "管理页容器可见"))
        items.append((".bk-log-navigation", "管理导航可见"))
    if entry.startswith("/template-manage"):
        items.append((".retrieve-template-manage-page", "聚类模板页可见"))
    if entry.startswith("/client-log-search"):
        items.append((".client-log-search-root", "客户端检索页可见"))
    if entry.startswith("/external-auth"):
        items.append((".authorization-list-page", "授权列表页可见"))
    if module == "QUERY" and ("索引" in blob or "联合" in blob):
        items.append((".bklog-v3-indexset-container", "索引集选择器可见"))
    return items


def assign_ids(cases):
    counters = defaultdict(int)
    mapping = {}
    for case in cases:
        module = case["module"]
        prefix = DETAIL_PREFIX[module] if case["_is_detail"] else module
        counters[prefix] += 1
        yaml_id = f"{prefix}-{counters[prefix]:03d}"
        if not CASE_ID.match(yaml_id):
            raise SystemExit(f"invalid id {yaml_id}")
        if yaml_id.startswith(RESERVED_PREFIXES):
            raise SystemExit(f"id collides with reserved prefix {yaml_id}")
        mapping[case["id"]] = yaml_id
        case["_yaml_id"] = yaml_id
    return mapping


def render_case(case, features) -> str:
    module = case["module"]
    raw_entry = case.get("entry", "")
    intent = " ".join(
        [
            case.get("title", ""),
            " ".join(case.get("steps") or []),
            " ".join(case.get("expected") or []),
        ]
    )
    blob = f"{raw_entry} {intent}"
    entry = first_real_route(raw_entry, module, intent)
    landmark = landmark_for(module, entry, blob)
    feature_id = (case.get("feature_ids") or [""])[0]
    feature = features.get(feature_id, {})
    source_path = ""
    if case.get("source_refs"):
        source_path = case["source_refs"][0].get("path") or ""
    doc_path = feature.get("document") or f"模块/{module}.md"
    diagram = feature.get("diagram") or f"流程图/{module}.mmd"
    expect_text = (case.get("expected") or ["页面关键区域可见"])[0]
    steps = [
        {"action": "navigate", "target": "entry"},
        {"action": "wait", "target": "load"},
    ]
    if "spaceUid=invalid" in entry:
        landmark = ".v3-bklog-root"
        steps.extend(
            [
                {"action": "wait", "target": "visible", "value": ".bk-exception"},
                {"action": "wait", "target": "visible", "value": ".biz-menu-select .menu-select-name"},
                {"action": "tap", "target": ".biz-menu-select .menu-select-name"},
                {"action": "wait", "target": "visible", "value": ".biz-list .list-item >> nth=0"},
                {"action": "tap", "target": ".biz-list .list-item >> nth=0"},
                {"action": "wait", "target": "visible", "value": ".v3-bklog-root"},
            ]
        )
    else:
        steps.append({"action": "wait", "target": "visible", "value": landmark})
        steps.extend(extra_steps(module, entry, blob, landmark))
    assertions = [
        {
            "id": "assert-landmark",
            "check": "dom-exists",
            "selector": landmark,
            "expect": expect_text,
            "policy": "primary",
        }
    ]
    for index, (selector, expect) in enumerate(extra_assertions(module, entry, blob, landmark), start=1):
        if selector == landmark:
            continue
        assertions.append(
            {
                "id": f"assert-ui-{index}",
                "check": "dom-exists",
                "selector": selector,
                "expect": expect,
                "policy": "primary",
            }
        )

    lines = [
        LICENSE.rstrip(),
        "",
        f"id: {case['_yaml_id']}",
        f"title: {y(case['id'] + ' ' + case['title'])}",
        f"priority: {case.get('priority') or 'P1'}",
        "engine: playwright",
        "sources:",
        "  - kind: authoritative-doc",
        f"    path: {y(case['_source_json'])}",
        f"    section: {case['id']}",
        "  - kind: authoritative-doc",
        f"    path: {y('.docs/architecture-chema/' + doc_path)}",
        f"    section: {feature_id or module}",
        "  - kind: authoritative-doc",
        f"    path: {y('.docs/architecture-chema/' + diagram)}",
        "    section: flowchart",
    ]
    if source_path:
        lines.extend(
            [
                "  - kind: authoritative-doc",
                f"    path: {y(source_path)}",
            ]
        )
    lines.extend(
        [
            "entry:",
            f"  path: {y(entry)}",
            "preconditions:",
            "  - type: environment",
            "    name: AAFE_E2E_BASE_URL",
            "    description: 已登录的日志前端可访问",
            "    required: false",
            "  - type: auth",
            "    name: storageState",
            "    description: 复用 e2e 登录态",
            "    required: false",
            "steps:",
        ]
    )
    for step in steps:
        lines.append(f"  - action: {step['action']}")
        if "target" in step:
            lines.append(f"    target: {y(step['target'])}")
        if "value" in step:
            lines.append(f"    value: {y(step['value'])}")
    lines.append("assertions:")
    for assertion in assertions:
        lines.extend(
            [
                f"  - id: {assertion['id']}",
                f"    check: {assertion['check']}",
                f"    selector: {y(assertion['selector'])}",
                f"    expect: {y(assertion['expect'])}",
                f"    policy: {assertion['policy']}",
            ]
        )
    text = "\n".join(lines) + "\n"
    forbidden = re.search(r"\b(REPLACE_\w+|TODO|PLACEHOLDER|待替换)\b", text)
    if forbidden:
        executable = "\n".join(
            line for line in text.splitlines() if not re.match(r"^\s*(#|title:|description:)", line)
        )
        if re.search(r"\b(REPLACE_\w+|TODO|PLACEHOLDER|待替换)\b", executable):
            raise SystemExit(f"placeholder in {case['_yaml_id']}: {forbidden.group(0)}")
    return text


def write_cases(cases, features):
    generated = []
    CASES_DIR.mkdir(parents=True, exist_ok=True)
    for path in CASES_DIR.glob("*.yaml"):
        path.unlink()
    for case in cases:
        content = render_case(case, features)
        name = f"{case['_yaml_id']}.yaml"
        (CASES_DIR / name).write_text(content, encoding="utf-8")
        generated.append(case["_yaml_id"])
    return generated


def main():
    features = {item["id"]: item for item in load_json("清单/功能清单.json")["features"]}
    routes = load_json("清单/路由清单.json")["routes"]
    cases = collect_cases()
    mapping = assign_ids(cases)
    generated = write_cases(cases, features)

    missing_features = []
    for feature in features.values():
        for cid in feature.get("cases") or []:
            if cid not in mapping:
                missing_features.append(f"{feature['id']} -> {cid}")

    route_paths = {item.get("path") for item in routes}
    entries = sorted({first_real_route(c.get("entry", ""), c["module"], c.get("title", "")) for c in cases})
    print(
        json.dumps(
            {
                "generated": len(generated),
                "overview": sum(0 if c["_is_detail"] else 1 for c in cases),
                "detail": sum(1 if c["_is_detail"] else 0 for c in cases),
                "cases_dir": str(CASES_DIR),
                "unique_entries": entries,
                "unique_entry_count": len(entries),
                "missing_feature_links": missing_features[:20],
                "route_count": len(route_paths),
            },
            ensure_ascii=False,
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
