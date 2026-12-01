#!/usr/bin/env python3
"""只读校验文档关联、源码证据与图源同步；不执行产品测试。"""
import hashlib
import itertools
import json
import re
import sys
from pathlib import Path
from urllib.parse import unquote

ROOT = Path(__file__).resolve().parents[1]
WEB = next(p for p in Path(__file__).resolve().parents if (p / "src" / "router").is_dir())
errors = []


def check(condition, message):
    if not condition:
        errors.append(message)


def read_json(relative):
    return json.loads((ROOT / relative).read_text(encoding="utf-8"))


def unique(items, kind):
    ids = [item["id"] for item in items]
    check(len(ids) == len(set(ids)), f"{kind} ID 重复")
    return set(ids)


def source_check(ref):
    path = ref["path"]
    check(not path.startswith("packages/web-v1"), f"引用了封版目录：{path}")
    target = WEB / path
    check(target.is_file(), f"源码不存在：{path}")
    if target.is_file():
        lines = target.read_text(encoding="utf-8").splitlines()
        check(1 <= ref["line"] <= len(lines), f"源码行号越界：{path}:{ref['line']}")
        if ref.get("symbol") and 1 <= ref["line"] <= len(lines):
            check(ref["symbol"] in lines[ref["line"] - 1], f"源码符号与行号不匹配：{path}:{ref['line']}")
        check(hashlib.sha256(target.read_bytes()).hexdigest() == ref["sha256"],
              f"源码已变化，需复核并更新引用/用例/图：{path}")


try:
    features = read_json("清单/功能清单.json")["features"]
    routes = read_json("清单/路由清单.json")["routes"]
    apis = read_json("清单/接口声明.json")["apis"]
    relations = read_json("清单/关系清单.json")["relations"]
    datasets = read_json("验证方案/数据集.json")
    cases = []
    for path in sorted((ROOT / "测试用例").glob("*.json")):
        cases.extend(json.loads(path.read_text(encoding="utf-8")))
    fids = unique(features, "功能")
    cids = unique(cases, "用例")
    dids = unique(datasets, "数据集")
    dataset_map = {item["id"]: item for item in datasets}
    unique(routes, "路由")
    unique(apis, "接口")
    unique(relations, "关系")
    fmap = {x["id"]: x for x in features}
    cmap = {x["id"]: x for x in cases}
    modules = {x["module"] for x in features}
    for feat in features:
        if feat.get("coverage_role") == "atomic":
            check(feat.get("refines") in fids, f"细项缺少总览关联：{feat['id']}")
            check(bool(feat.get("state_key")), f"细项缺少状态/分支：{feat['id']}")
            check(all(ref.get("symbol") for ref in feat["source_refs"]),
                  f"细项缺少具体源码符号：{feat['id']}")
        check(bool(feat["cases"]), f"功能无用例：{feat['id']}")
        for cid in feat["cases"]:
            check(cid in cids, f"功能关联不存在的用例：{feat['id']} -> {cid}")
            if cid in cmap:
                check(feat["id"] in cmap[cid]["feature_ids"], f"关联不是双向：{cid}")
        for key in ("document", "diagram"):
            check((ROOT / feat[key]).is_file(), f"功能缺失{key}：{feat['id']}")
        for ref in feat["source_refs"]:
            source_check(ref)
    for case in cases:
        check(case["dataset_id"] in dids, f"未知数据集：{case['id']}")
        check(case["execution_status"] in ("not-run", "blocked", "passed", "failed"),
              f"用例执行状态无效：{case['id']}")
        check(case["automation_status"] == "not-implemented", f"需核实新增自动化证据：{case['id']}")
        for fid in case["feature_ids"]:
            check(fid in fids, f"未知功能：{case['id']} -> {fid}")
            if fid in fmap:
                check(case["id"] in fmap[fid]["cases"], f"缺少反向关联：{case['id']}")
        for key in ("preconditions", "steps", "expected", "cleanup", "source_refs"):
            check(bool(case.get(key)), f"用例缺少 {key}：{case['id']}")
        readable_path = case.get("document", "测试用例/" + case["module"] + ".md")
        readable = (ROOT / readable_path).read_text(encoding="utf-8")
        check(case["id"] in readable, f"可读用例未同步：{case['id']}")
        for expected in case["expected"]:
            check(expected in readable, f"可读用例预期未同步：{case['id']}")
        if case.get("document"):
            for step in case["steps"]:
                check(step in readable, f"可读用例步骤未同步：{case['id']}")
        if case["dataset_id"].startswith("DATA-DETAIL-"):
            samples = dataset_map[case["dataset_id"]]["samples"]
            sample = next((x for x in samples if x["id"] == case.get("sample_id")), None)
            check(sample is not None, f"数据集缺少样本：{case['id']}")
            if sample:
                check(sample["case_id"] == case["id"], f"样本用例归属不符：{case['id']}")
                check(sample["parameter_sets"] == case.get("parameter_sets", []),
                      f"样本参数与用例不同步：{case['id']}")
        parameter_sets = case.get("parameter_sets", [])
        unique(parameter_sets, f"{case['id']} 参数")
        for variant in parameter_sets:
            check(bool(variant.get("parameters")), f"参数集合为空：{variant['id']}")
            check(variant["id"] in readable, f"可读参数集合未同步：{variant['id']}")
        for ref in case["source_refs"]:
            source_check(ref)
    for route in routes:
        check(route["module"] in modules, f"路由未归属：{route['id']}")
        check(bool(route["feature_ids"]) and set(route["feature_ids"]) <= fids,
              f"路由功能关联缺失：{route['id']}")
    for relation in relations:
        if relation["kind"] == "feature-to-cases":
            check(relation["from"] in fids and set(relation["to"]) <= cids,
                  f"关系节点不存在：{relation['id']}")
        else:
            check((ROOT / relation["diagram"]).is_file(), f"关系图不存在：{relation['id']}")
    for ref in read_json("清单/源码基线.json")["sources"]:
        source_check(ref)
    matrix = read_json("验证方案/结果组合矩阵.json")
    unique(matrix, "结果组合")
    dimensions = ("mode", "wrap", "json_parse", "expand_long", "format_date")
    actual = [tuple(item[key] for key in dimensions) for item in matrix]
    required = set(itertools.product(("original", "table"), (False, True),
                                     (False, True), (False, True), (False, True)))
    check(len(actual) == 32 and set(actual) == required, "结果组合矩阵缺项或重复")
    detail_modules = {f["module"] for f in features if f.get("coverage_role") == "atomic"}
    check(detail_modules == modules, "存在没有控件/状态细项的业务模块")
    overview_links = read_json("清单/细节追溯.json")["overviews"]
    check({r["overview_id"] for r in overview_links} ==
          {f["id"] for f in features if f.get("coverage_role") == "overview"},
          "总览到细节追溯有缺项")
    for item in overview_links:
        expected_details = {f["id"] for f in features if f.get("refines") == item["overview_id"]}
        check(bool(expected_details) and set(item["detail_ids"]) == expected_details,
              f"细节追溯不一致：{item['overview_id']}")
    for item in routes + apis:
        target = WEB / item["source"]
        check(target.is_file(), f"清单源码不存在：{item['source']}")
        if target.is_file():
            check(item["line"] <= len(target.read_text().splitlines()), f"清单源码行号无效：{item['id']}")

    markdown_files = list(ROOT.rglob("*.md"))
    combined_md = "\n".join(p.read_text(encoding="utf-8") for p in markdown_files)
    for path in markdown_files:
        contents = path.read_text(encoding="utf-8")
        for target in re.findall(r"(?<!!)\[[^\]]+\]\(([^)]+)\)", contents):
            if re.match(r"[a-zA-Z][a-zA-Z0-9+.-]*:", target):
                continue
            dest, _, anchor = unquote(target).partition("#")
            resolved = (path.parent / dest).resolve() if dest else path
            if dest and not resolved.is_file():
                rest = dest.lstrip("./")
                while rest.startswith("../"):
                    rest = rest[3:]
                alt = (WEB / rest).resolve()
                if alt.is_file():
                    resolved = alt
            check(resolved.is_file(), f"失效链接：{path.relative_to(ROOT)} -> {target}")
            if resolved.is_file() and anchor.startswith("tc-"):
                check(f'id="{anchor}"' in resolved.read_text(), f"用例锚点不存在：{target}")
        check(not any(line.rstrip() != line for line in contents.splitlines()),
              f"行尾空白：{path.relative_to(ROOT)}")
    diagrams = list((ROOT / "流程图").glob("*.mmd"))
    for path in diagrams:
        graph = path.read_text(encoding="utf-8").strip()
        check(graph in combined_md, f"图源与可读 Markdown 不同步：{path.name}")
        check(graph.startswith(("flowchart ", "sequenceDiagram")), f"未知图类型：{path.name}")
except (OSError, ValueError, KeyError, TypeError) as error:
    errors.append(f"读取或结构错误：{error}")

if errors:
    for error in dict.fromkeys(errors):
        print("ERROR:", error)
    sys.exit(1)
print(f"文档校验通过：{len(modules)} 模块、{len(features)} 功能、{len(cases)} 用例、"
      f"{len(routes)} 路由、{len(apis)} 接口声明、{len(diagrams)} 图源。")
print("此结果只证明文档结构与引用校验通过，不代表 Mermaid 渲染或产品功能测试通过。")
print(f"粒度：{sum(f.get('coverage_role') == 'overview' for f in features)} 个总览项、"
      f"{sum(f.get('coverage_role') == 'atomic' for f in features)} 个细项、"
      f"{sum(f.get('coverage_role') == 'boundary' for f in features)} 个占位边界；32 个结果区指定维度组合。")
