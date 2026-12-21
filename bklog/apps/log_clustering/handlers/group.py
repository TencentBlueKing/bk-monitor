"""
索引组聚类有效成员口径、路由同步、组锁与 M 降为零时的告警收口。
"""

import copy
import threading
import uuid
from contextlib import contextmanager

from django.conf import settings
from django.core.cache import cache
from django.db import transaction
from django.db.models import F, Q
from django.utils import timezone
from django.utils.functional import cached_property

from apps.api import MonitorApi, TransferApi
from apps.log_clustering.constants import (
    QUIX_SIGNATURE_FIELD,
    SIGNATURE_FIELD,
    ClusteringRuntimePhaseEnum,
    StrategiesType,
)
from apps.log_clustering.exceptions import (
    ClusteringGroupLockException,
    ClusteringGroupRouteNotReadyException,
)
from apps.log_clustering.handlers.quix.adapter import clustering_table_id
from apps.log_clustering.models import (
    ClusteringConfig,
    ClusteringGroupConfig,
    ClusteringGroupDeleteTask,
    ClusteringGroupPatternStrategy,
    ClusteringGroupRouteState,
    ClusteringGroupStrategyOperation,
    LogClusteringRuntime,
    SignatureStrategySettings,
)
from apps.log_search.models import LogIndexSet, Scenario, Space
from apps.utils.local import get_request_tenant_id
from bkm_space.utils import space_uid_to_bk_biz_id
from apps.utils.log import logger

GROUP_CLUSTERING_LOCK_PREFIX = "bklog:group_clustering"
GROUP_CLUSTERING_LOCK_TTL = 60


class _GroupLock:
    """支持续租的索引组互斥锁，兼容 django-redis 与普通 cache 后端。"""

    def __init__(self, key: str, ttl: int):
        self.key = key
        self.ttl = ttl
        self.token = uuid.uuid4().hex
        self._stop = threading.Event()
        self._thread = None
        self._backend_lock = None
        lock_factory = getattr(cache, "lock", None)
        if callable(lock_factory):
            try:
                self._backend_lock = lock_factory(key, timeout=ttl, thread_local=False)
            except Exception:
                self._backend_lock = None

    def acquire(self) -> bool:
        if self._backend_lock is not None:
            acquired = bool(self._backend_lock.acquire(blocking=False))
        else:
            acquired = bool(cache.add(self.key, self.token, timeout=self.ttl))
        if not acquired:
            return False
        self._start_renew()
        return True

    def _start_renew(self) -> None:
        def renew():
            while not self._stop.wait(self.ttl / 3):
                try:
                    if self._backend_lock is not None:
                        self._backend_lock.reacquire()
                    elif cache.get(self.key) == self.token:
                        cache.set(self.key, self.token, timeout=self.ttl)
                except Exception:
                    logger.exception("renew group clustering lock failed, key=%s", self.key)
                    return

        self._thread = threading.Thread(target=renew, name=f"renew-{self.key}", daemon=True)
        self._thread.start()

    def release(self) -> None:
        self._stop.set()
        try:
            if self._backend_lock is not None:
                self._backend_lock.release()
            elif cache.get(self.key) == self.token:
                cache.delete(self.key)
        except Exception:
            logger.exception("release group clustering lock failed, key=%s", self.key)


@contextmanager
def group_clustering_lock(group_id: int, ttl: int = GROUP_CLUSTERING_LOCK_TTL):
    lock = _GroupLock(f"{GROUP_CLUSTERING_LOCK_PREFIX}:{group_id}", ttl)
    if not lock.acquire():
        raise ClusteringGroupLockException(
            ClusteringGroupLockException.MESSAGE.format(group_id=group_id)
        )
    try:
        yield lock
    finally:
        lock.release()


class GroupClusteringContext:
    """索引组聚类的统一有效成员范围与路由期望集合。"""

    def __init__(self, group: LogIndexSet, tenant_id: str | None = None):
        self.group = group
        self.group_id = int(group.index_set_id)
        self.bk_tenant_id = tenant_id or Space.get_tenant_id(space_uid=group.space_uid)

    @property
    def clustered_data_label(self) -> str:
        return f"bklog_index_set_{self.group_id}_clustered"

    @property
    def pattern_data_label(self) -> str:
        return f"bklog_index_set_{self.group_id}_pattern"

    @property
    def router_space(self) -> tuple[str, str]:
        space_uid = self.group.space_uid or ""
        if "__" not in space_uid:
            return "", ""
        return tuple(space_uid.split("__", 1))  # type: ignore[return-value]

    @cached_property
    def member_child_ids(self) -> list[int]:
        return list(dict.fromkeys(self.group.get_child_index_set_ids()))

    @cached_property
    def active_child_index_sets(self) -> dict[int, LogIndexSet]:
        return {
            child.index_set_id: child
            for child in LogIndexSet.objects.filter(
                index_set_id__in=self.member_child_ids, is_active=True
            ).order_by("index_set_id")
        }

    @property
    def active_child_ids(self) -> list[int]:
        return sorted(self.active_child_index_sets)

    @property
    def N(self) -> int:
        return len(self.active_child_ids)

    @property
    def total_child_count(self) -> int:
        return self.N

    @cached_property
    def all_runtimes(self) -> dict[int, LogClusteringRuntime]:
        return {
            runtime.index_set_id: runtime
            for runtime in LogClusteringRuntime.objects.filter(
                bk_tenant_id=self.bk_tenant_id, index_set_id__in=self.active_child_ids
            ).order_by("index_set_id")
        }

    @cached_property
    def effective_runtimes(self) -> dict[int, LogClusteringRuntime]:
        phases = (ClusteringRuntimePhaseEnum.RUNNING.value, ClusteringRuntimePhaseEnum.UPDATING.value)
        return {
            child_id: runtime
            for child_id, runtime in sorted(self.all_runtimes.items())
            if runtime.phase in phases and runtime.active_config
        }

    @property
    def M(self) -> int:
        return len(self.effective_runtimes)

    @property
    def clustered_child_count(self) -> int:
        return self.M

    @cached_property
    def legacy_bkdata_child_ids(self) -> list[int]:
        remaining = [child_id for child_id in self.active_child_ids if child_id not in self.all_runtimes]
        if not remaining:
            return []
        configs = (
            ClusteringConfig.objects.filter(
                index_set_id__in=remaining,
                signature_enable=True,
                access_finished=True,
            )
            .exclude(Q(clustered_rt__isnull=True) | Q(clustered_rt=""))
            .values_list("index_set_id", flat=True)
        )
        return sorted({int(child_id) for child_id in configs})

    @property
    def unsupported_bkdata_count(self) -> int:
        return len(self.legacy_bkdata_child_ids)

    @cached_property
    def not_connected_child_ids(self) -> list[int]:
        connected = set(self.effective_runtimes) | set(self.legacy_bkdata_child_ids)
        return [child_id for child_id in self.active_child_ids if child_id not in connected]

    @cached_property
    def child_log_paths(self) -> dict[int, str]:
        return {
            child_id: str((runtime.active_config or {}).get("input_mapping", {}).get("log") or "")
            for child_id, runtime in self.effective_runtimes.items()
        }

    @cached_property
    def virtual_table_to_child(self) -> dict[str, int]:
        mapping = {}
        for child_id in sorted(self.effective_runtimes):
            mapping[self.clustered_table_id(child_id)] = child_id
            mapping[self.pattern_table_id(child_id)] = child_id
        return mapping

    def clustered_table_id(self, child_id: int) -> str:
        return f"bklog_index_set_{self.group_id}_c_{child_id}_clustered.__default__"

    def pattern_table_id(self, child_id: int) -> str:
        return f"bklog_index_set_{self.group_id}_c_{child_id}_pattern.__default__"

    def clustered_origin(self, child_id: int) -> str:
        runtime = self.effective_runtimes[child_id]
        result_mode = (runtime.active_config or {}).get("result_mode", "update_original")
        if result_mode == "append":
            return clustering_table_id(runtime, "clustered")
        return runtime.table_id

    def pattern_origin(self, child_id: int) -> str:
        return clustering_table_id(self.effective_runtimes[child_id], "pattern")

    @cached_property
    def group_alias_mappings(self):
        if not self.group.query_alias_settings:
            return None
        from apps.log_search.handlers.index_set import IndexSetHandler

        try:
            mappings, __ = IndexSetHandler.get_rt_alias_settings(self.group_id, self.group.query_alias_settings)
        except Exception:
            logger.warning(
                "resolve group alias settings failed, group_id=%s", self.group_id, exc_info=True
            )
            return {}
        return mappings

    @cached_property
    def _nanos_table_ids(self) -> set[str]:
        from apps.log_databus.models import CollectorConfig

        table_ids = [runtime.table_id for runtime in self.effective_runtimes.values() if runtime.table_id]
        if not table_ids:
            return set()
        return set(
            CollectorConfig.objects.filter(table_id__in=table_ids, is_nanos=True).values_list(
                "table_id", flat=True
            )
        )

    def _build_clustered_aliases(self, child_id: int) -> list[dict]:
        runtime = self.effective_runtimes[child_id]
        mapping = self.group_alias_mappings
        resolved = mapping is None or runtime.table_id in mapping
        if resolved:
            if mapping is None:
                aliases = copy.deepcopy(self.group.query_alias_settings or [])
            else:
                aliases = copy.deepcopy(mapping.get(runtime.table_id) or [])
        else:
            aliases = []
        ordered = [{"field_name": QUIX_SIGNATURE_FIELD, "query_alias": SIGNATURE_FIELD}]
        ordered.extend(alias for alias in aliases if alias.get("query_alias") != SIGNATURE_FIELD)
        if resolved and runtime.table_id in self._nanos_table_ids:
            ordered.append({"field_name": "dtEventTimeStampNanos", "query_alias": "dtEventTimeStamp"})
        result = []
        seen = set()
        for alias in ordered:
            query_alias = alias.get("query_alias")
            if not query_alias or query_alias in seen:
                continue
            seen.add(query_alias)
            result.append(alias)
        return result

    def build_table_info(self, child_id: int, kind: str) -> dict:
        origin_table_id = (
            self.clustered_origin(child_id) if kind == "clustered" else self.pattern_origin(child_id)
        )
        table_id = (
            self.clustered_table_id(child_id) if kind == "clustered" else self.pattern_table_id(child_id)
        )
        info = {
            "table_id": table_id,
            "origin_table_id": origin_table_id,
            "storage_type": "elasticsearch",
            "source_type": Scenario.LOG,
            "follow_origin_storage": True,
            "index_set": origin_table_id.replace(".", "_"),
            "is_enable": True,
            "options": [{"name": "need_add_time", "value_type": "bool", "value": "true"}],
        }
        if kind == "clustered":
            info["query_alias_settings"] = self._build_clustered_aliases(child_id)
        return info

    @cached_property
    def expected_routes(self) -> dict[str, list[dict]]:
        child_ids = sorted(self.effective_runtimes)
        return {
            self.clustered_data_label: [
                self.build_table_info(child_id, "clustered") for child_id in child_ids
            ],
            self.pattern_data_label: [
                self.build_table_info(child_id, "pattern") for child_id in child_ids
            ],
        }

    @cached_property
    def expected_table_ids(self) -> dict[str, set[str]]:
        return {
            label: {info["table_id"] for info in table_infos}
            for label, table_infos in self.expected_routes.items()
        }

    def summary(self) -> dict:
        return {
            "total_child_count": self.total_child_count,
            "clustered_child_count": self.clustered_child_count,
            "unsupported_bkdata_count": self.unsupported_bkdata_count,
            "effective_child_ids": sorted(self.effective_runtimes),
            "unsupported_bkdata_child_ids": self.legacy_bkdata_child_ids,
            "not_connected_child_ids": self.not_connected_child_ids,
        }


def _dispatch_group_route_sync(states: list[tuple[str, int]]) -> None:
    for tenant_id, group_id in states:
        try:
            from apps.log_clustering.tasks.group import sync_group_clustering_routes

            sync_group_clustering_routes.delay(group_id, tenant_id)
        except Exception:
            logger.exception(
                "dispatch group clustering route sync failed, tenant=%s group_id=%s", tenant_id, group_id
            )
            ClusteringGroupRouteState.objects.filter(
                bk_tenant_id=tenant_id, index_set_id=group_id
            ).update(last_error="dispatch_failed")


def schedule_group_clustering_route_sync(
    group_ids: list[int], tenant_id: str | None = None
) -> list[tuple[str, int]]:
    """在原事务内递增待同步版本并标记待同步，提交后只负责派发任务。"""
    unique_ids = list(dict.fromkeys(int(group_id) for group_id in group_ids if group_id))
    if not unique_ids:
        return []
    states = []
    for group_id in unique_ids:
        state_tenant_id = tenant_id
        if not state_tenant_id:
            group = LogIndexSet.objects.filter(index_set_id=group_id, is_group=True).only("space_uid").first()
            state_tenant_id = (
                Space.get_tenant_id(space_uid=group.space_uid, is_need_default=False)
                if group
                else None
            ) or get_request_tenant_id() or settings.BK_APP_TENANT_ID
        state, __ = ClusteringGroupRouteState.objects.get_or_create(
            bk_tenant_id=state_tenant_id, index_set_id=group_id
        )
        ClusteringGroupRouteState.objects.filter(pk=state.pk).update(
            pending_version=F("pending_version") + 1,
            pending_sync=True,
            last_error="",
            updated_at=timezone.now(),
        )
        states.append((state_tenant_id, group_id))
    transaction.on_commit(lambda: _dispatch_group_route_sync(states))
    return states


def schedule_parent_group_clustering_sync(
    index_set_id: int,
    *,
    sync_normal_route: bool = False,
    tenant_id: str | None = None,
) -> None:
    index_set = LogIndexSet.objects.filter(index_set_id=index_set_id).only("index_set_id").first()
    if not index_set:
        return
    parent_group_ids = index_set.get_parent_index_set_ids()
    if not parent_group_ids:
        return
    schedule_group_clustering_route_sync(parent_group_ids, tenant_id=tenant_id)
    if sync_normal_route:
        from apps.log_search.handlers.index_set import BaseIndexSetHandler

        BaseIndexSetHandler.schedule_sync_router_by_ids(parent_group_ids)


def _check_route_clean_result(result) -> None:
    if isinstance(result, dict) and (
        result.get("result") is False
        or result.get("error")
        or result.get("errors")
    ):
        raise RuntimeError(f"clean clustering route failed: {result}")


def _clean_clustering_router(context: GroupClusteringContext, data_label: str) -> None:
    space_type, space_id = context.router_space
    if not (space_type and space_id):
        raise ClusteringGroupRouteNotReadyException(
            ClusteringGroupRouteNotReadyException.MESSAGE.format(
                index_set_id=context.group_id, detail="invalid space_uid"
            )
        )
    params = {
        "data_label": data_label,
        "space_type": space_type,
        "space_id": space_id,
    }
    try:
        _check_route_clean_result(TransferApi.clean_log_router(params))
    except Exception:
        logger.warning(
            "clean group clustering route failed, retry compensate, group_id=%s label=%s",
            context.group_id,
            data_label,
            exc_info=True,
        )
        _check_route_clean_result(TransferApi.clean_log_router({**params, "compensate_only": True}))


class GroupClusteringRouteSyncer:
    """按索引组当前有效成员集合维护聚类两条路由。"""

    def __init__(self, group_id: int, tenant_id: str | None = None):
        self.group_id = int(group_id)
        self.tenant_id = tenant_id

    def sync(self):
        with group_clustering_lock(self.group_id):
            group = LogIndexSet.objects.filter(index_set_id=self.group_id, is_group=True).first()
            if not group:
                return
            tenant_id = self.tenant_id or Space.get_tenant_id(space_uid=group.space_uid)
            if ClusteringGroupDeleteTask.objects.filter(index_set_id=self.group_id).exclude(
                stage=ClusteringGroupDeleteTask.Stage.DONE
            ).exists():
                return
            return self.sync_locked(group, tenant_id=tenant_id)

    def sync_locked(self, group: LogIndexSet, tenant_id: str | None = None):
        tenant_id = tenant_id or self.tenant_id or Space.get_tenant_id(space_uid=group.space_uid)
        state, __ = ClusteringGroupRouteState.objects.get_or_create(
            bk_tenant_id=tenant_id, index_set_id=self.group_id
        )
        version = state.pending_version
        context = GroupClusteringContext(group, tenant_id=tenant_id)
        try:
            if context.M == 0:
                cleaner = GroupClusteringAlertCleaner(self.group_id, tenant_id=tenant_id)
                if not cleaner.run_locked():
                    return
                _clean_clustering_router(context, context.clustered_data_label)
                _clean_clustering_router(context, context.pattern_data_label)
            else:
                self._sync_routes_locked(context)
            if state is not None:
                updates = {
                    "pending_sync": False,
                    "published_version": version,
                    "last_error": "",
                    "updated_at": timezone.now(),
                }
                if context.M > 0:
                    if state.first_ready_at is None:
                        updates["first_ready_at"] = timezone.now()
                else:
                    updates["first_ready_at"] = None
                ClusteringGroupRouteState.objects.filter(pk=state.pk, pending_version=version).update(
                    **updates
                )
        except Exception as exc:
            if state is not None:
                ClusteringGroupRouteState.objects.filter(pk=state.pk).update(
                    last_error=str(exc)[:1000], updated_at=timezone.now()
                )
            raise

    def _sync_routes_locked(self, context: GroupClusteringContext) -> None:
        space_type, space_id = context.router_space
        if not (space_type and space_id):
            raise ClusteringGroupRouteNotReadyException(
                ClusteringGroupRouteNotReadyException.MESSAGE.format(
                    index_set_id=context.group_id, detail="invalid space_uid"
                )
            )
        payloads = context.expected_routes
        for label, table_info in payloads.items():
            TransferApi.bulk_create_or_update_log_router(
                {
                    "space_type": space_type,
                    "space_id": space_id,
                    "data_label": label,
                    "table_info": table_info,
                }
            )
        self._verify_routes_available(context, payloads)

    def _verify_routes_available(
        self, context: GroupClusteringContext, payloads: dict[str, list[dict]]
    ) -> None:
        space_type, space_id = context.router_space
        result = TransferApi.get_log_clustering_routes_status(
            {
                "space_type": space_type,
                "space_id": space_id,
                "data_labels": list(payloads),
            }
        )
        tables = (result or {}).get("tables") or {}
        if (result or {}).get("pending_sink_pks"):
            raise ClusteringGroupRouteNotReadyException(
                ClusteringGroupRouteNotReadyException.MESSAGE.format(
                    index_set_id=context.group_id, detail="sink routes are pending"
                )
            )
        for label, table_infos in payloads.items():
            expected = {info["table_id"]: info for info in table_infos}
            actual = {
                table_id: row
                for table_id, row in tables.items()
                if row.get("data_label") == label
            }
            if set(expected) != set(actual):
                raise ClusteringGroupRouteNotReadyException(
                    ClusteringGroupRouteNotReadyException.MESSAGE.format(
                        index_set_id=context.group_id,
                        detail=f"route set mismatch for {label}",
                    )
                )
            for table_id, info in expected.items():
                row = actual[table_id]
                expected_aliases = {
                    alias["query_alias"]: alias["field_name"]
                    for alias in info.get("query_alias_settings") or []
                }
                if (
                    not row.get("is_enable")
                    or row.get("is_deleted")
                    or row.get("origin_table_id") != info["origin_table_id"]
                    or not row.get("storage_cluster_id")
                    or row.get("route_sync_pending")
                    or not row.get("redis_published")
                    or row.get("redis_storage_id") != row.get("storage_cluster_id")
                    or row.get("redis_data_label") != label
                    or (row.get("redis_field_alias") or {}) != expected_aliases
                ):
                    raise ClusteringGroupRouteNotReadyException(
                        ClusteringGroupRouteNotReadyException.MESSAGE.format(
                            index_set_id=context.group_id,
                            detail=f"route not ready: {table_id}",
                        )
                    )


class GroupClusteringAlertCleaner:
    """M 降为零时停用并核验组自有策略，不删除绑定、通知组和参数。"""

    def __init__(self, group_id: int, tenant_id: str | None = None):
        self.group_id = int(group_id)
        self.tenant_id = tenant_id

    def _context(self) -> GroupClusteringContext | None:
        group = LogIndexSet.objects.filter(index_set_id=self.group_id, is_group=True).first()
        if not group:
            return None
        return GroupClusteringContext(group, tenant_id=self.tenant_id)

    def run(self) -> bool:
        with group_clustering_lock(self.group_id):
            return self.run_locked()

    def run_locked(self) -> bool:
        """返回 True 表示仍然没有有效成员并已完成停用，False 表示成员恢复已同步路由。"""
        context = self._context()
        if not context:
            return False
        if context.M > 0:
            GroupClusteringRouteSyncer(self.group_id, tenant_id=context.bk_tenant_id).sync_locked(
                context.group, tenant_id=context.bk_tenant_id
            )
            return False
        self._disable_strategies(context)
        return True

    def _disable_strategies(self, context: GroupClusteringContext) -> None:
        group_config = ClusteringGroupConfig.objects.filter(index_set_id=self.group_id).first()
        if group_config:
            monitor_bk_biz_id = (
                group_config.related_space_pre_bk_biz_id or group_config.bk_biz_id
            )
        else:
            monitor_bk_biz_id = space_uid_to_bk_biz_id(context.group.space_uid)

        bindings = list(
            SignatureStrategySettings.objects.filter(
                index_set_id=self.group_id,
                signature="",
                strategy_type__in=[StrategiesType.NEW_CLS_strategy, StrategiesType.NORMAL_STRATEGY],
            )
        )
        pattern_bindings = list(
            ClusteringGroupPatternStrategy.objects.filter(index_set_id=self.group_id)
        )
        strategy_ids = sorted(
            {
                binding.strategy_id
                for binding in [*bindings, *pattern_bindings]
                if binding.strategy_id
            }
        )
        if strategy_ids:
            MonitorApi.update_partial_strategy_v3(
                {
                    "bk_biz_id": monitor_bk_biz_id,
                    "ids": strategy_ids,
                    "edit_data": {"is_enabled": False},
                }
            )
            for strategy_id in strategy_ids:
                self._verify_disabled(monitor_bk_biz_id, strategy_id)

        for binding in bindings:
            if binding.enabled:
                binding.enabled = False
                binding.save(update_fields=["enabled", "updated_at", "updated_by"])
        for binding in pattern_bindings:
            if binding.strategy_enabled:
                binding.strategy_enabled = False
                binding.save(update_fields=["strategy_enabled", "updated_at", "updated_by"])
        if group_config and (group_config.new_cls_strategy_enable or group_config.normal_strategy_enable):
            group_config.new_cls_strategy_enable = False
            group_config.normal_strategy_enable = False
            group_config.save(
                update_fields=[
                    "new_cls_strategy_enable",
                    "normal_strategy_enable",
                    "updated_at",
                    "updated_by",
                ]
            )

    def _verify_disabled(self, bk_biz_id: int, strategy_id: int) -> None:
        result = MonitorApi.search_alarm_strategy_v3(
            {
                "bk_biz_id": bk_biz_id,
                "conditions": [{"key": "strategy_id", "value": [str(strategy_id)]}],
            }
        )
        if not isinstance(result, dict) or result.get("result") is False or "strategy_config_list" not in result:
            raise RuntimeError(f"query group clustering strategy failed: {strategy_id}")
        strategies = result.get("strategy_config_list") or []
        strategy = next((item for item in strategies if str(item.get("id")) == str(strategy_id)), None)
        if strategy is None:
            return
        if strategy.get("is_enabled"):
            raise RuntimeError(f"group clustering strategy is still enabled: {strategy_id}")


class GroupClusteringDeleteTaskRunner:
    """删组后按持久化任务逐条清理组自有策略和四条路由，支持任意步骤幂等续跑。"""

    def __init__(self, task_id: int):
        self.task_id = int(task_id)

    def run(self) -> None:
        task = ClusteringGroupDeleteTask.objects.filter(pk=self.task_id).first()
        if not task or task.stage == ClusteringGroupDeleteTask.Stage.DONE:
            return
        with group_clustering_lock(task.index_set_id):
            task = ClusteringGroupDeleteTask.objects.get(pk=self.task_id)
            if task.stage == ClusteringGroupDeleteTask.Stage.DONE:
                return
            try:
                if task.stage == ClusteringGroupDeleteTask.Stage.CLEAN_STRATEGIES:
                    self._clean_strategies(task)
                    task.stage = ClusteringGroupDeleteTask.Stage.CLEAN_ROUTES
                    task.last_error = ""
                    task.save(update_fields=["stage", "last_error", "updated_at", "updated_by"])
                if task.stage == ClusteringGroupDeleteTask.Stage.CLEAN_ROUTES:
                    self._clean_routes(task)
                    task.stage = ClusteringGroupDeleteTask.Stage.DONE
                    task.finished_at = timezone.now()
                    task.last_error = ""
                    task.save(
                        update_fields=["stage", "finished_at", "last_error", "updated_at", "updated_by"]
                    )
            except Exception as exc:
                ClusteringGroupDeleteTask.objects.filter(pk=task.pk).update(
                    last_error=str(exc)[:2000], updated_at=timezone.now()
                )
                raise

    def _owns_group_strategy(self, strategy: dict, task: ClusteringGroupDeleteTask) -> bool:
        strategy_id = strategy.get("id")
        if not strategy_id:
            return False
        labels = set(strategy.get("labels") or [])
        required_labels = {
            f"LogClustering/Count/{task.index_set_id}",
            f"LogClustering/Group/{task.index_set_id}",
        }
        if not required_labels.issubset(labels):
            return False
        return any(
            str(query.get("index_set_id")) == str(task.index_set_id)
            for item in strategy.get("items") or []
            for query in item.get("query_configs") or []
        )

    def _query_remote_strategies(self, bk_biz_id: int, strategy_ids: list[int]) -> dict[int, dict]:
        found = {}
        for start in range(0, len(strategy_ids), 100):
            batch = strategy_ids[start : start + 100]
            result = MonitorApi.search_alarm_strategy_v3(
                {
                    "bk_biz_id": bk_biz_id,
                    "conditions": [{"key": "strategy_id", "value": [str(item) for item in batch]}],
                    "page": 1,
                    "page_size": len(batch),
                    "with_notice_group": False,
                }
            )
            if not isinstance(result, dict) or result.get("result") is False or "strategy_config_list" not in result:
                raise RuntimeError(f"query group strategies failed: {result}")
            for strategy in result.get("strategy_config_list") or []:
                try:
                    found[int(strategy["id"])] = strategy
                except (KeyError, TypeError, ValueError):
                    continue
        return found

    def _clean_strategies(self, task: ClusteringGroupDeleteTask) -> None:
        pending_operations = ClusteringGroupStrategyOperation.objects.filter(
            bk_tenant_id=task.bk_tenant_id,
            index_set_id=task.index_set_id,
        ).exclude(
            status__in=[
                ClusteringGroupStrategyOperation.Status.CONFIRMED,
                ClusteringGroupStrategyOperation.Status.FAILED,
            ]
        )
        if pending_operations.exists():
            raise RuntimeError("group strategy operation is still pending confirmation")

        signature_bindings = list(
            SignatureStrategySettings.objects.filter(
                index_set_id=task.index_set_id,
                signature="",
                strategy_id__gt=0,
            )
        )
        pattern_bindings = list(
            ClusteringGroupPatternStrategy.objects.filter(
                index_set_id=task.index_set_id, strategy_id__gt=0
            )
        )
        snapshot = task.strategy_snapshot or {}
        snapshot_ids = {
            int(item["strategy_id"])
            for item in snapshot.get("strategies") or []
            if item.get("strategy_id")
        }
        local_ids = {
            int(binding.strategy_id)
            for binding in [*signature_bindings, *pattern_bindings]
            if binding.strategy_id
        }
        strategy_ids = sorted(snapshot_ids | local_ids)
        if strategy_ids:
            remote = self._query_remote_strategies(task.monitor_bk_biz_id, strategy_ids)
            for strategy_id in strategy_ids:
                strategy = remote.get(strategy_id)
                if strategy is None:
                    continue
                if not self._owns_group_strategy(strategy, task):
                    raise RuntimeError(f"strategy ownership mismatch in delete task: {strategy_id}")
                MonitorApi.delete_alarm_strategy_v3(
                    params={"bk_biz_id": task.monitor_bk_biz_id, "ids": [strategy_id]}
                )
            remaining = self._query_remote_strategies(task.monitor_bk_biz_id, strategy_ids)
            still_exists = [strategy_id for strategy_id in strategy_ids if strategy_id in remaining]
            if still_exists:
                raise RuntimeError(f"group strategies still exist: {still_exists}")
            remaining_local_bindings = ClusteringGroupStrategyOperation.objects.filter(
                bk_tenant_id=task.bk_tenant_id,
                index_set_id=task.index_set_id,
                status=ClusteringGroupStrategyOperation.Status.PENDING,
            )
            if remaining_local_bindings.exists():
                raise RuntimeError("group strategy operation appeared during delete cleanup")

        for binding in signature_bindings:
            binding.delete()
        for binding in pattern_bindings:
            binding.delete()
        if SignatureStrategySettings.objects.filter(
            index_set_id=task.index_set_id, signature=""
        ).exists() or ClusteringGroupPatternStrategy.objects.filter(index_set_id=task.index_set_id).exists():
            raise RuntimeError("group strategy bindings are not fully cleaned")

    def _clean_routes(self, task: ClusteringGroupDeleteTask) -> None:
        completed = list(task.completed_data_labels or [])
        attempted = list(task.strategy_snapshot.get("route_attempts") or []) if isinstance(task.strategy_snapshot, dict) else []
        labels = list(task.data_labels or [])
        if not labels:
            from apps.log_search.handlers.index_set import BaseIndexSetHandler

            labels = BaseIndexSetHandler.get_clean_data_labels(task.index_set_id)
            task.data_labels = labels
            task.save(update_fields=["data_labels", "updated_at", "updated_by"])
        for data_label in labels:
            if data_label in completed:
                continue
            params = {
                "data_label": data_label,
                "space_type": task.space_type,
                "space_id": task.space_id,
            }
            if data_label in attempted:
                params["compensate_only"] = True
            try:
                _check_route_clean_result(TransferApi.clean_log_router(params))
            except Exception:
                if "compensate_only" not in params:
                    attempted.append(data_label)
                    snapshot = dict(task.strategy_snapshot or {})
                    snapshot["route_attempts"] = attempted
                    task.strategy_snapshot = snapshot
                    task.save(update_fields=["strategy_snapshot", "updated_at", "updated_by"])
                raise
            completed.append(data_label)
            task.completed_data_labels = completed
            if isinstance(task.strategy_snapshot, dict):
                snapshot = dict(task.strategy_snapshot)
                snapshot["route_attempts"] = [label for label in attempted if label != data_label]
                task.strategy_snapshot = snapshot
            task.save(
                update_fields=["completed_data_labels", "strategy_snapshot", "updated_at", "updated_by"]
            )


def schedule_index_set_member_change_sync(
    index_set_id: int, old_parent_ids: list[int] | None = None, tenant_id: str | None = None
) -> None:
    """把成员变更前后的父组并集在事务提交后统一重算两类路由。"""
    parent_ids = set(old_parent_ids or [])
    index_set = LogIndexSet.objects.filter(index_set_id=index_set_id).only("index_set_id").first()
    if index_set:
        parent_ids.update(index_set.get_parent_index_set_ids())
    parent_ids = sorted(parent_ids)
    if not parent_ids:
        return
    schedule_group_clustering_route_sync(parent_ids, tenant_id=tenant_id)

    def _sync_normal_routes():
        from apps.log_search.handlers.index_set import BaseIndexSetHandler

        parent_index_sets = list(LogIndexSet.objects.filter(index_set_id__in=parent_ids, is_group=True))
        if parent_index_sets:
            BaseIndexSetHandler.sync_router(parent_index_sets)

    transaction.on_commit(_sync_normal_routes)


def enqueue_group_delete_task(task_id: int) -> None:
    try:
        from apps.log_clustering.tasks.group import run_group_clustering_delete_task

        run_group_clustering_delete_task.delay(task_id)
    except Exception:
        logger.exception("dispatch group delete task failed, task_id=%s", task_id)
        ClusteringGroupDeleteTask.objects.filter(pk=task_id).update(
            last_error="dispatch_failed", updated_at=timezone.now()
        )
