"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

import datetime
import time
from abc import ABC, abstractmethod
from collections.abc import Callable
import logging
from itertools import islice

import pytz
from apm.constants import ApmCacheConfig
from apm.core.handlers.apm_cache_handler import ApmCacheHandler
from apm.core.discover.instance_data import BaseInstanceData
from apm.models import TopoBase, ApmApplication

logger = logging.getLogger("apm")


class CachedDiscoverMixin(ABC):
    bk_biz_id: int
    app_name: str
    model: TopoBase
    application: ApmApplication
    MAX_COUNT: int = 100000
    CACHE_REFRESH_INTERVAL_SECONDS = 30
    # 提供类级默认属性，兼容单测中未继承 DiscoverBase 的独立 Mixin 子类。
    _check_lease: Callable[[], None] | None = None

    def begin_cache_batch(self):
        """仅在一次拓扑发现任务内合并已有对象的心跳。"""
        self._pending_cache_updates = {}
        self._pending_cache_deletes = set()
        self._last_cache_refresh = time.monotonic()
        self._cache_cleanup_done = False

    def flush_cache_updates(self, cache_data=None):
        """重读共享 JSON 后合并观察时间；写入成功前保留待发布数据。"""
        started = time.monotonic()
        updates = self._pending_cache_updates
        deletes = self._pending_cache_deletes
        if not updates and not deletes:
            return
        if cache_data is None:
            cache_data = self._query_cache_data()
        for key in deletes:
            cache_data.pop(key, None)
        for key, observed_at in updates.items():
            cache_data[key] = max(cache_data.get(key, observed_at), observed_at)
        cache_key = ApmCacheHandler.get_cache_key(self._get_cache_type(), self.bk_biz_id, self.app_name)
        ApmCacheHandler().refresh_data(cache_key, cache_data, ApmCacheConfig.get_expire_time(self._get_cache_type()))
        logger.info(
            "[apm_discovery] event=cache_batch_refreshed bk_biz_id=%s app_name=%s cache_type=%s "
            "entry_count=%s updated_count=%s deleted_count=%s duration_s=%.3f",
            self.bk_biz_id,
            self.app_name,
            self._get_cache_type(),
            len(cache_data),
            len(updates),
            len(deletes),
            time.monotonic() - started,
        )
        updates.clear()
        deletes.clear()
        self._last_cache_refresh = time.monotonic()

    def _refresh_cache_batch(self, remain_data, created_data, updated_instances):
        now = int(time.time())
        _, observed_keys = self._to_id_and_key(created_data + updated_instances)
        self._pending_cache_updates.update(dict.fromkeys(observed_keys, now))
        self._pending_cache_deletes.difference_update(observed_keys)

        cache_data = None
        if not self._cache_cleanup_done or len(remain_data) > self.MAX_COUNT:
            if len(remain_data) > self.MAX_COUNT and any(instance.id is None for instance in remain_data.values()):
                # MySQL bulk_create 不回填主键，实际淘汰前重新读取持久化对象。
                persisted = self.get_remain_data()
                remain_data.clear()
                remain_data.update(persisted)
            cache_data = self._query_cache_data()
            for key, observed_at in self._pending_cache_updates.items():
                cache_data[key] = max(cache_data.get(key, observed_at), observed_at)
            deleted_keys = self._clear_data(cache_data, list(remain_data.values()))
            self._pending_cache_deletes.update(deleted_keys)
            for key in deleted_keys:
                self._pending_cache_updates.pop(key, None)
            for found_key, instance in list(remain_data.items()):
                if self.to_cache_key(instance) in deleted_keys:
                    del remain_data[found_key]
            self._cache_cleanup_done = True

        if (
            cache_data is not None
            or created_data
            or self._pending_cache_deletes
            or time.monotonic() - self._last_cache_refresh >= self.CACHE_REFRESH_INTERVAL_SECONDS
        ):
            self.flush_cache_updates(cache_data)

    @classmethod
    @abstractmethod
    def _get_cache_type(cls) -> str:
        """
        获取缓存类型
        子类需要重写此方法，返回 ApmCacheType 中定义的缓存类型
        :return: 缓存类型（如 ApmCacheType.HOST）
        """
        raise NotImplementedError("Subclass must implement get_cache_type()")

    @classmethod
    @abstractmethod
    def to_cache_key(cls, instance: BaseInstanceData) -> str:
        """
        从实例数据对象生成唯一的 key
        子类需要重写此方法，直接从 instance 对象中提取所需字段并生成 key
        :param instance: 实例数据对象
        :return: 实例 key
        """
        raise NotImplementedError("Subclass must implement to_cache_key()")

    @classmethod
    @abstractmethod
    def build_instance_data(cls, instance_obj):
        raise NotImplementedError("Subclass must implement build_instance_data()")

    def handle_cache_refresh_after_create(
        self,
        existing_instances: list[BaseInstanceData],
        created_db_instances: list,
        updated_instances: list[BaseInstanceData],
        remain_data: dict | None = None,
    ):
        """
        处理创建实例后的缓存刷新逻辑

        :param existing_instances: 已存在的实例数据列表 (从数据库查询得到)
        :param created_db_instances: 新创建的数据库对象列表 (bulk_create 返回的对象)
        :param updated_instances: 需要更新的实例数据列表
        :param remain_data: 本轮任务共享的业务唯一键映射，创建和清理后同步更新
        """
        started: float = time.monotonic()
        # 将新创建的数据库对象转换为数据类对象
        created_instance_data: list[BaseInstanceData] = []
        create_instance_keys = set()
        if created_db_instances:
            created_instance_data = [self.build_instance_data(db_obj) for db_obj in created_db_instances]
            _, create_instance_keys = self._to_id_and_key(created_instance_data)

        if remain_data is not None:
            for instance in created_instance_data:
                remain_data[self._to_found_key(instance)] = instance

        if hasattr(self, "_pending_cache_updates"):
            self._refresh_cache_batch(remain_data, created_instance_data, updated_instances)
            return

        cache_data = self._query_cache_data()
        # 合并已存在的和新创建的实例数据
        all_instance_data: list[BaseInstanceData] = existing_instances + created_instance_data

        # 计算需要删除的实例（过期或超量）
        delete_instance_keys = self._clear_data(cache_data, all_instance_data)
        if remain_data is not None:
            for found_key, instance in list(remain_data.items()):
                if self.to_cache_key(instance) in delete_instance_keys:
                    del remain_data[found_key]

        # 计算需要更新的实例 keys
        _, update_instance_keys = self._to_id_and_key(updated_instances)

        # 刷新缓存
        self._refresh_cache_data(
            old_cache_data=cache_data,
            create_instance_keys=create_instance_keys,
            update_instance_keys=update_instance_keys,
            delete_instance_keys=delete_instance_keys,
        )
        if create_instance_keys or update_instance_keys or delete_instance_keys:
            logger.info(
                "[apm_discovery] event=cache_refreshed bk_biz_id=%s app_name=%s cache_type=%s "
                "existing_count=%s created_count=%s updated_count=%s deleted_count=%s duration_s=%.3f",
                self.bk_biz_id,
                self.app_name,
                self._get_cache_type(),
                len(existing_instances),
                len(create_instance_keys),
                len(update_instance_keys),
                len(delete_instance_keys),
                time.monotonic() - started,
            )

    @classmethod
    def _to_id_and_key(cls, instances: list[BaseInstanceData]) -> tuple[set, set]:
        """
        将实例列表转换为 id 集合和 key 集合
        :param instances: 实例列表
        :return: (ids, keys)
        """
        ids, keys = set(), set()
        for inst in instances:
            inst_id = inst.id
            inst_key = cls.to_cache_key(inst)
            keys.add(inst_key)
            ids.add(inst_id)
        return ids, keys

    @classmethod
    def _merge_data(cls, instances: list[BaseInstanceData], cache_data: dict) -> list[BaseInstanceData]:
        """
        合并实例数据和缓存数据，使用缓存中的 updated_at 时间戳
        :param instances: 实例数据列表
        :param cache_data: 缓存数据 {key: timestamp}
        :return: 合并后的数据
        """
        merge_data = []
        for inst in instances:
            key = cls.to_cache_key(inst)
            if key in cache_data:
                inst.updated_at = datetime.datetime.fromtimestamp(cache_data.get(key), tz=pytz.UTC)
            merge_data.append(inst)
        return merge_data

    def _instance_clear_if_overflow(self, instances: list[BaseInstanceData]) -> tuple[list, list]:
        """
        数据量超过 MAX_COUNT 时,清除最旧的数据
        :param instances: 实例数据
        :return: (删除的数据, 保留的数据)
        """
        overflow_delete_data = []
        count = len(instances)
        if count > self.MAX_COUNT:
            delete_count = count - self.MAX_COUNT
            # 按照 updated_at 排序,从小到大
            # 将 None 值视为最新时间(使用 datetime.max),优先保留新创建的实例
            instances.sort(key=lambda item: item.updated_at or datetime.datetime.max.replace(tzinfo=pytz.UTC))
            overflow_delete_data = instances[:delete_count]
            remain_instance_data = instances[delete_count:]
        else:
            remain_instance_data = instances
        return overflow_delete_data, remain_instance_data

    def _instance_clear_expired(
        self, instances: list[BaseInstanceData], retention_days: int | None = None
    ) -> tuple[list, list]:
        """
        清除过期数据
        :param instances: 实例数据
        :param retention_days: 预加载的数据保留天数，未传入时按当前应用数据源读取
        :return: (过期的数据, 保留的数据)
        """
        resolved_retention: int = (
            self.application.trace_datasource.retention if retention_days is None else retention_days
        )
        # mysql 中的 updated_at 时间字段, 它的时区是 UTC, 跟数据库保持一致
        boundary = datetime.datetime.now(tz=pytz.UTC) - datetime.timedelta(days=resolved_retention)
        # 按照时间进行过滤
        expired_delete_data = []
        remain_instance_data = []
        for instance in instances:
            updated_at = instance.updated_at
            # 跳过 updated_at 为 None 的实例(新创建的实例),将其保留
            if updated_at is None:
                remain_instance_data.append(instance)
            elif updated_at <= boundary:
                expired_delete_data.append(instance)
            else:
                remain_instance_data.append(instance)
        return expired_delete_data, remain_instance_data

    def _query_cache_data(self) -> dict:
        """
        查询缓存数据
        :return: cache_data
        """
        cache_key = ApmCacheHandler.get_cache_key(self._get_cache_type(), self.bk_biz_id, self.app_name)
        return ApmCacheHandler().get_cache_data(cache_key)

    def _clear_data(
        self,
        cache_data: dict,
        instance_data: list[BaseInstanceData],
        retention_days: int | None = None,
    ) -> set:
        """
        数据清除(过期 + 超量)
        :param cache_data: 缓存数据
        :param instance_data: mysql 数据
        :param retention_days: 预加载的数据保留天数，未传入时按当前应用数据源读取
        :return: 需要删除的 instance keys
        """
        merge_data = self._merge_data(instance_data, cache_data)
        # 过期数据：仅在显式传入 retention_days 时透传覆盖，规避 DiscoverBase.application 触发 N+1 SQL 且兼容旧单参桩。
        if retention_days is None:
            expired_delete_data, remain_instance_data = self._instance_clear_expired(merge_data)
        else:
            expired_delete_data, remain_instance_data = self._instance_clear_expired(
                merge_data, retention_days=retention_days
            )
        # 超量数据
        overflow_delete_data, remain_instance_data = self._instance_clear_if_overflow(remain_instance_data)
        delete_data = expired_delete_data + overflow_delete_data

        delete_ids, delete_keys = self._to_id_and_key(delete_data)
        if delete_ids:
            resolved_retention: int = (
                self.application.trace_datasource.retention if retention_days is None else retention_days
            )
            # 日志输出前先验租避免失租后打印误导日志；完成 QuerySet 主键预处理后紧邻 DELETE 再次验租阻止已失租删库。
            if self._check_lease is not None:
                self._check_lease()
            logger.log(
                logging.WARNING if overflow_delete_data else logging.INFO,
                "[apm_discovery] event=cleanup_started bk_biz_id=%s app_name=%s cache_type=%s "
                "expired_count=%s overflow_count=%s retention_days=%s max_count=%s delete_count=%s id_sample=%s",
                self.bk_biz_id,
                self.app_name,
                self._get_cache_type(),
                len(expired_delete_data),
                len(overflow_delete_data),
                resolved_retention,
                self.MAX_COUNT,
                len(delete_ids),
                list(islice(delete_ids, 10)),
            )
            delete_queryset = self.model.objects.filter(pk__in=delete_ids)
            if self._check_lease is not None:
                self._check_lease()
            delete_queryset.delete()

        return delete_keys

    def cleanup_idle(self, retention_days: int) -> None:
        """对探活确认空闲的应用执行去重、过期与超量清理，并按最小开销维护 Redis 心跳。"""
        # 空表早退：数据库无存量拓扑记录时不访问 Redis。
        remain_data: dict = self.get_remain_data()
        if not remain_data:
            return

        cache_handler = ApmCacheHandler()
        cache_type: str = self._get_cache_type()
        cache_key: str = cache_handler.get_cache_key(cache_type, self.bk_biz_id, self.app_name)
        cache_expire: int = ApmCacheConfig.get_expire_time(cache_type)
        cache_data: dict = cache_handler.get_cache_data(cache_key)
        deleted_keys: set = self._clear_data(
            cache_data,
            list(remain_data.values()),
            retention_days=retention_days,
        )
        # 无淘汰记录且缓存非空时仅发送轻量 EXPIRE 续期 7 天，避免全量 JSON 重序列化写入。
        if not deleted_keys:
            if cache_data:
                if self._check_lease is not None:
                    self._check_lease()
                cache_handler.redis_client.expire(cache_key, cache_expire)
            return

        # 有淘汰记录时先在内存剔除过期项再验租，剩余非空则刷新 JSON，全部删空则直接 DEL 清除残留键。
        for key in deleted_keys:
            cache_data.pop(key, None)
        if self._check_lease is not None:
            self._check_lease()
        if cache_data:
            cache_handler.refresh_data(cache_key, cache_data, cache_expire)
        else:
            cache_handler.redis_client.delete(cache_key)

    def _refresh_cache_data(
        self,
        old_cache_data: dict,
        create_instance_keys: set,
        update_instance_keys: set,
        delete_instance_keys: set,
    ):
        """刷新 Redis 缓存数据"""
        now = int(time.time())

        # 先过滤要删除的 keys，再添加新的/更新的
        cache_data = {key: val for key, val in old_cache_data.items() if key not in delete_instance_keys}
        cache_data.update({key: now for key in create_instance_keys | update_instance_keys})

        cache_key = ApmCacheHandler.get_cache_key(self._get_cache_type(), self.bk_biz_id, self.app_name)
        cache_expire = ApmCacheConfig.get_expire_time(self._get_cache_type())
        ApmCacheHandler().refresh_data(cache_key, cache_data, cache_expire)
