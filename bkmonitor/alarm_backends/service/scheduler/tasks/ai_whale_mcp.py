"""Dedicated Worker SchedulerCelery task for Monitor XiaoJing MCP Anywhere asynchronous turns.

Lives under `alarm_backends.service.scheduler.tasks` so Web/API Celery autodiscovery never imports
Worker-only `REDIS_CELERY_CONF` settings.
"""

from __future__ import annotations

from alarm_backends.service.scheduler.app import app as scheduler_app
from ai_whale.mcp.settings import dispatch_queue_name


@scheduler_app.task(
    name="ai_whale.run_mcp",
    queue=dispatch_queue_name(),
    shared=False,
    ignore_result=True,
    acks_late=True,
    reject_on_worker_lost=True,
    soft_time_limit=780,
    time_limit=840,
)
def run_mcp(request_id: str) -> str:
    from ai_whale.mcp.executor import execute_run

    return execute_run(str(request_id))
