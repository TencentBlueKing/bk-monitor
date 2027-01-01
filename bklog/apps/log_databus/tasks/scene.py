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

from blueapps.contrib.celery_tools.periodic import periodic_task
from celery.schedules import crontab

from apps.log_databus.handlers.scene import reconcile_bcs_index, run_scene_search_sync
from apps.utils.lock import share_lock
from apps.utils.task import high_priority_task


@high_priority_task(ignore_result=True, autoretry_for=(Exception,), retry_backoff=30, max_retries=3)
def retry_bcs_scene_sync(index_set_id):
    """只重读当前配置；重试耗尽后由每日全量校正兜底。"""
    reconcile_bcs_index(index_set_id)


@periodic_task(run_every=crontab(minute="0", hour="3"))
@share_lock()
def refresh_scene_labels_periodic():
    """场景化检索标签兜底任务。

    首次按远端 ResultTable.labels 校正，发布完成后常规采集项按本地补差，自定义 BCS 表继续核对远端。
    """
    return run_scene_search_sync()
