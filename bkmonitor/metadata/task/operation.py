"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

import logging
from uuid import uuid4

from django.core.cache import caches
from rest_framework import serializers

from alarm_backends.service.scheduler.app import app

logger = logging.getLogger("metadata")
TTL = 3600


class TaskQuery(serializers.Serializer):
    task_id = serializers.UUIDField()


def _key(app_code, tenant, task_id):
    return f"metadata:operation:{app_code}:{tenant}:{task_id}"


def get_status(app_code, tenant, params):
    query = TaskQuery(data=params)
    query.is_valid(raise_exception=True)
    key = _key(app_code, tenant, query.validated_data["task_id"])
    result = caches["default"].get(key)
    if result is None:
        raise serializers.ValidationError({"task_id": "任务不存在或结果已过期"})
    return result


def submit(app_code, tenant, name, params):
    task_id = str(uuid4())
    key = _key(app_code, tenant, task_id)
    result = {"task_id": task_id, "status": "pending"}
    caches["default"].set(key, result, TTL)
    run_operation.apply_async(args=(key, tenant, name, params), task_id=task_id, expires=TTL, retry=False)
    return result


@app.task(ignore_result=True, queue="celery_metadata_task_worker", acks_late=False)
def run_operation(key, tenant, name, params):
    from metadata.operations.registry import operations

    cache = caches["default"]
    cache.set(key, {"status": "running"}, TTL)
    try:
        result = operations[name].run(tenant, **params)
    except Exception as exc:
        logger.exception("metadata operation failed: %s", name)
        cache.set(key, {"status": "failed", "error": type(exc).__name__}, TTL)
        raise
    cache.set(key, {"status": "success", "result": result}, TTL)
