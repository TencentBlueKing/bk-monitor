"""BCS 平台导入。规则路径用于绑定，显示名只用于避免重名。"""

import hashlib
import logging
from collections import Counter, defaultdict
from copy import deepcopy
from itertools import count
from pathlib import PurePosixPath

from django.db import router, transaction
from django.db.models import Max, Q
from rest_framework.exceptions import ValidationError

from bkmonitor.models import StrategyHistoryModel, StrategyModel
from bkmonitor.models.as_code import AsCodeImportTask
from bkmonitor.strategy.new_strategy import Item, Strategy

logger = logging.getLogger(__name__)

BCS_APP = "bcs"


def rule_key(path: str) -> str:
    # path 列可能截断，完整相对路径的摘要才是稳定标识。策略名称允许变更。
    return hashlib.sha256(path.encode()).hexdigest()


def match_rules(bk_biz_id: int, paths: dict, strategies, *, incremental: bool) -> dict[str, StrategyModel]:
    """绑定优先。未绑定时只考虑本集合及旧集群导入的唯一候选。"""
    legacy_app = f"bcs-mr-bcs-cluster-auto-generate-monitor-rule-bcs-cluster-{bk_biz_id}"
    by_key = {}
    by_path = defaultdict(list)
    for strategy in strategies:
        if strategy.bcs_rule_key:
            by_key[strategy.bcs_rule_key] = strategy
        elif strategy.app in (BCS_APP, legacy_app) and strategy.path:
            by_path[strategy.path].append(strategy)

    matches = {}
    # 增量包看不到其他目录的同名规则，只有全量导入才能按唯一文件名兼容旧扁平路径。
    filenames = Counter() if incremental else Counter(PurePosixPath(path).name for path in paths)
    for path in paths:
        bound = by_key.get(rule_key(path))
        if bound:
            matches[path] = bound
            continue
        candidates = by_path.get(path, [])
        filename = PurePosixPath(path).name
        if filename != path and filenames[filename] == 1:
            candidates = candidates + by_path.get(filename, [])
        if len(candidates) == 1:
            matches[path] = candidates[0]
    return matches


def _business_content(config: dict) -> dict:
    """对齐保存前快照与数据库回读。只忽略顶层开关和系统字段，保留目标、处理套餐和通知组 ID。"""
    result = deepcopy(config)
    for field in (
        "id",
        "is_enabled",
        "app",
        "path",
        "source",
        "is_invalid",
        "invalid_type",
        "create_time",
        "update_time",
        "create_user",
        "update_user",
        "edit_allowed",
        "is_bcs_managed",
        "metric_type",
    ):
        result.pop(field, None)
    # 快照保留原始标签，回读时已去掉首尾斜杠且没有顺序保证。按保存规则剔除冗余父标签。
    if result.get("labels"):
        result["labels"] = sorted(Strategy.normalize_labels(result["labels"]))
    for item in result.get("items", []):
        item.pop("id", None)
        # 快照中的监控项名称可能是完整 PromQL，按保存规则截断名称，查询表达式仍完整比较。
        if "name" in item:
            item["name"] = Item.truncate_name(item["name"])
        for child in item.get("query_configs", []) + item.get("algorithms", []):
            child.pop("id", None)
    for child in result.get("detects", []) + result.get("actions", []):
        child.pop("id", None)
    # 每条策略自动创建一条通知配置。自愈动作的 config_id 则是用户选择的套餐。
    notice = result.get("notice") or {}
    notice.pop("id", None)
    notice.pop("config_id", None)
    # 导入时通知阶段经集合去重，不同进程的顺序可能不同。只对比较用的副本排序。
    if isinstance(notice.get("signal"), list):
        notice["signal"].sort()
    return result


def _import_snapshots(bk_biz_id: int, candidates: list[StrategyModel]) -> dict[int, dict]:
    """只取同业务同分组成功导入期间写入的最后一份系统策略快照，不能用最后修改人推断。"""
    if not candidates:
        return {}
    app_by_id = {s.id: s.app for s in candidates}
    # 每个候选只读最近一次成功的系统保存。不能把更早的导入当作当前策略的依据。
    last_ids = (
        StrategyHistoryModel.objects.filter(
            strategy_id__in=app_by_id, status=True, create_user="system", operate__in=("create", "update")
        )
        .values("strategy_id")
        .annotate(last_id=Max("id"))
        .values("last_id")
    )
    history = list(
        StrategyHistoryModel.objects.filter(id__in=last_ids).values_list("strategy_id", "create_time", "content")
    )
    if not history:
        return {}

    # 按业务批量查询，避免对每条策略重复扫描导入任务。旧任务结果存的是字典的字符串表示。
    windows = defaultdict(list)
    tasks = AsCodeImportTask.objects.filter(
        Q(result__startswith="{'result': True,") | Q(result__startswith='{"result": true,'),
        bk_biz_id=bk_biz_id,
        params__app__in=set(app_by_id.values()),
        create_time__lte=max(t for _, t, _ in history),
        update_time__gte=min(t for _, t, _ in history),
    )
    for params, start, end in tasks.values_list("params", "create_time", "update_time"):
        windows[params["app"]].append((start, end))
    return {
        pk: content
        for pk, written_at, content in history
        if any(start <= written_at <= end for start, end in windows[app_by_id[pk]])
    }


def _available_name(name: str, occupied: set[str]) -> str:
    if name.lower() not in occupied:
        return name
    limit = StrategyModel._meta.get_field("name").max_length
    for index in count(1):
        suffix = "（BCS 内置）" if index == 1 else f"（BCS 内置 {index}）"
        candidate = name[: limit - len(suffix)] + suffix
        if candidate.lower() not in occupied:
            return candidate


def save_rules(bk_biz_id: int, records: list[dict]) -> None:
    """内置策略、托管关系和导入元数据一起提交，冲突时不留下无标记的副本。"""
    if not records:
        return
    for record in records:
        record["obj"].convert()

    with transaction.atomic(using=router.db_for_write(StrategyModel)):
        strategies = StrategyModel.objects.filter(bk_biz_id=bk_biz_id)
        ids = {r["obj"].id for r in records if r["obj"].id}
        locked = {s.id: s for s in strategies.select_for_update().filter(id__in=ids).order_by("id")}
        if ids != locked.keys():
            raise ValidationError("BCS 策略已变更，请重新导入")
        candidates = [s for s in locked.values() if not s.bcs_rule_key]
        unchanged = {r["obj"].id for r in records if r["obj"].id and locked[r["obj"].id].hash == r["hash"]}
        snapshots = _import_snapshots(bk_biz_id, [s for s in candidates if s.id not in unchanged])
        current = {s.id: s for s in Strategy.from_models(candidates)} if candidates else {}
        occupied = {name.lower() for name in strategies.values_list("name", flat=True)}

        for record in records:
            obj = record["obj"]
            key = rule_key(record["path"])
            old = locked.get(obj.id)
            if old and old.bcs_rule_key and old.bcs_rule_key != key:
                raise ValidationError("BCS 策略绑定已变更，请重新导入")
            if old and not old.bcs_rule_key:
                baseline = snapshots.get(old.id)
                # 相同摘要可还原上次输入，但仍要检查实际内容，旧批量编辑未必清空摘要。
                if old.id in unchanged:
                    baseline = obj.to_dict()
                if (
                    not baseline
                    or not current[old.id].items
                    or (_business_content(current[old.id].to_dict()) != _business_content(baseline))
                ):
                    logger.info(
                        "保留 BCS 业务策略 %s，另建内置策略，原因=%s", old.id, "内容不同" if baseline else "缺少历史"
                    )
                    obj.id = 0
                    old = None
            if old:
                obj.is_enabled = old.is_enabled
                occupied.discard(old.name.lower())
            obj.name = _available_name(obj.name, occupied)
            occupied.add(obj.name.lower())
            if not old or old.hash != record["hash"]:
                obj.save(bcs_rule_key=key)
            strategies.filter(id=obj.id).update(
                app=BCS_APP, path=record["path"], hash=record["hash"], snippet=record["snippet"], bcs_rule_key=key
            )
