"""Short-lived MCP execution state. AIDEV owns the conversations, Web and MCP share ChatRun."""

from __future__ import annotations

import uuid
from contextlib import contextmanager, suppress
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta
from hashlib import sha256
from typing import Any
from urllib.parse import quote

from django.core.cache import cache
from django.utils import timezone
from rest_framework.exceptions import APIException, NotFound

from ai_agent.services.agui import ChatRun, cache_mutex, set_chat_cache, update_chat_owner
from ai_whale.mcp.contracts import compute_input_digest
from ai_whale.mcp.settings import MAX_CONCURRENT_RUNS_PER_USER

LEASE_SECONDS = 60
HEARTBEAT_INTERVAL_SECONDS = 10
RUN_LIFETIME_SECONDS = 900
RECONCILE_SECONDS = 30
STATE_TTL = 24 * 60 * 60


class SessionBusy(APIException):
    status_code = 409
    default_detail = "当前会话有一轮问答正在执行，请等待完成或先停止后再继续。"


class IdempotencyConflict(APIException):
    status_code = 409
    default_detail = "该 idempotency_key 已被不同的请求参数使用，请生成新的幂等键。"


class SessionWebRequired(APIException):
    status_code = 409
    default_detail = "当前会话存在未完成的网页轮次，请先在监控网页确认或停止后再试。"


class ConcurrentRunLimitExceeded(APIException):
    status_code = 429
    default_detail = "当前账号正在执行的异步小鲸问答数量已达上限，请等待部分完成后重试。"


class WhaleUnavailable(APIException):
    status_code = 503
    default_detail = "监控小鲸服务暂不可用，请稍后重试。"


def _scope(tenant_id: str, username: str) -> str:
    return f"{quote(tenant_id, safe='')}:{quote(username, safe='')}"


@dataclass
class WhaleRunState:
    STATUS_INITIALIZING = "initializing"
    STATUS_QUEUED = "queued"
    STATUS_RUNNING = "running"
    STATUS_STOPPING = "stopping"
    STATUS_RECONCILING = "reconciling"
    STATUS_SUCCEEDED = "succeeded"
    STATUS_FAILED = "failed"
    STATUS_CANCELLED = "cancelled"
    STATUS_TIMED_OUT = "timed_out"
    STATUS_NEEDS_WEB = "needs_web"
    ACTIVE_STATUSES = frozenset(
        {STATUS_INITIALIZING, STATUS_QUEUED, STATUS_RUNNING, STATUS_STOPPING, STATUS_RECONCILING}
    )
    TERMINAL_STATUSES = frozenset(
        {STATUS_SUCCEEDED, STATUS_FAILED, STATUS_CANCELLED, STATUS_TIMED_OUT, STATUS_NEEDS_WEB}
    )

    tenant_id: str
    username: str
    bk_biz_id: int
    session_code: str
    created_at: datetime
    deadline_at: datetime
    lease_until: datetime
    request_id: str = field(default_factory=lambda: str(uuid.uuid4()))
    lease_token: str = field(default_factory=lambda: uuid.uuid4().hex)
    generation: int = 1
    status: str = STATUS_INITIALIZING
    started_at: datetime | None = None
    finished_at: datetime | None = None
    cancel_requested: bool = False
    assistant_message_id: str = ""
    error_code: str = ""
    pending_user_digest: str = ""
    progress: dict[str, Any] = field(default_factory=dict)

    @property
    def turn_id(self):
        return self.request_id

    @property
    def user_message_id(self):
        return f"{self.turn_id}:user"

    @property
    def scope(self):
        return _scope(self.tenant_id, self.username)

    @property
    def session_key(self):
        return ChatRun.session_key(self.session_code, self.username)

    @property
    def cancel_key(self):
        return f"{self.session_key}:{self.request_id}:stop"

    @property
    def session_request_key(self):
        return f"whale_mcp:session_req:{self.scope}:{self.session_code}"

    @property
    def active(self):
        return self.status in self.ACTIVE_STATUSES

    def matches(self, lease_token, generation):
        return self.lease_token == lease_token and self.generation == generation

    def expired(self):
        now = timezone.now()
        return self.lease_until <= now or self.deadline_at <= now


@contextmanager
def _cache_errors():
    try:
        yield
    except APIException:
        raise
    except Exception as exc:
        raise WhaleUnavailable("小鲸运行状态暂不可用，请稍后重试。") from exc


@contextmanager
def _user_lock(scope):
    """Serialize short read/modify/write sections only. Never hold this lock over AIDEV or IAM."""
    with _cache_errors(), cache_mutex(f"whale_mcp:lock:{scope}"):
        yield


def _update_session(run, ttl=LEASE_SECONDS):
    return update_chat_owner(run.session_key, run.request_id, ttl)


def _set(key, value, timeout=STATE_TTL):
    set_chat_cache(key, value, timeout)


def _save(run):
    run.progress["stage"] = run.status
    _set(f"whale_mcp:run:{run.request_id}", asdict(run))


def _get(request_id) -> WhaleRunState | None:
    data = cache.get(f"whale_mcp:run:{request_id}")
    if data is None:
        return None
    run = WhaleRunState(**data)
    # A terminal write can succeed even if the subsequent Redis release is lost.
    # CAS also protects a newer Web or MCP owner during this read repair.
    if not run.active and cache.get(run.session_key) == run.request_id:
        _update_session(run, ttl=0)
    return run


@contextmanager
def _locked_run(request_id):
    with _cache_errors():
        first = _get(request_id)
        if first is None:
            yield None
            return
        with _user_lock(first.scope):
            yield _get(request_id)


def _stopped(run):
    return run.cancel_requested or bool(cache.get(run.cancel_key))


def _finish(run, status, error_code="", assistant_message_id=""):
    # Web stop takes the same lock. Recheck after the remote read and commit
    # the terminal state before a stop can observe this owner again.
    with cache_mutex(f"{run.session_key}:transition"):
        if _stopped(run):
            status, error_code, assistant_message_id = run.STATUS_CANCELLED, "", ""
        run.status = status
        run.finished_at = timezone.now()
        run.error_code = error_code
        run.pending_user_digest = ""
        run.assistant_message_id = assistant_message_id
        run.cancel_requested |= status == run.STATUS_CANCELLED
        _save(run)
        _update_session(run, ttl=0)
        cache.delete(run.cancel_key)
        update_chat_owner(run.session_request_key, run.request_id)
    key = f"whale_mcp:user_active:{run.scope}"
    _set(key, [rid for rid in cache.get(key, []) if rid != run.request_id])


class WhaleSessionCoordinator:
    @staticmethod
    @_cache_errors()
    def get_run(request_id) -> WhaleRunState | None:
        return _get(request_id)

    @staticmethod
    @_cache_errors()
    def get_owned_run(*, tenant_id, username, request_id, session_code="") -> WhaleRunState:
        try:
            uid = str(uuid.UUID(str(request_id)))
        except ValueError:
            raise NotFound("找不到指定的运行记录") from None
        run = _get(uid)
        if (
            not run
            or (run.tenant_id, run.username) != (tenant_id, username)
            or (session_code and session_code != run.session_code)
        ):
            raise NotFound("找不到指定的运行记录")
        return run

    @staticmethod
    @_cache_errors()
    def session_state(tenant_id, username, session_code) -> tuple[WhaleRunState | None, bool]:
        rid = cache.get(f"whale_mcp:session_req:{_scope(tenant_id, username)}:{session_code}")
        run = _get(rid) if rid else None
        if (
            run
            and run.active
            and (run.tenant_id, run.username, run.session_code) == (tenant_id, username, session_code)
        ):
            return run, cache.get(run.session_key) == run.request_id
        return None, ChatRun.is_active(session_code, username)

    @staticmethod
    def reserve_mcp_run(
        *, tenant_id, username, bk_biz_id, session_code, idempotency_key, normalized_input
    ) -> tuple[WhaleRunState, bool]:
        scope = _scope(tenant_id, username)
        idem_key = f"whale_mcp:idem:{scope}:{sha256(idempotency_key.encode()).hexdigest()}"
        digest = compute_input_digest(normalized_input)
        active_key = f"whale_mcp:user_active:{scope}"
        with _user_lock(scope):
            previous = cache.get(idem_key)
            if previous is not None:
                run = _get(previous["request_id"])
                if run is not None:
                    if previous["request_hash"] != digest:
                        raise IdempotencyConflict()
                    if (run.scope, run.bk_biz_id) != (scope, bk_biz_id):
                        raise WhaleUnavailable()
                    return run, False
                if not update_chat_owner(idem_key, previous):
                    raise WhaleUnavailable()
                # Repair a dangling reservation only when both pointers still name the lost run.
                rid = previous["request_id"]
                if update_chat_owner(f"whale_mcp:session_req:{scope}:{session_code}", rid):
                    update_chat_owner(ChatRun.session_key(session_code, username), rid)

            if ChatRun.is_active(session_code, username):
                owner = cache.get(ChatRun.session_key(session_code, username))
                if owner:
                    _get(owner)  # Repair a terminal run whose unlock failed.
                if ChatRun.is_active(session_code, username):
                    raise SessionBusy()
            active = [
                rid
                for rid in cache.get(active_key, [])
                if (other := _get(rid)) and other.active and not other.expired()
            ]
            if len(active) >= MAX_CONCURRENT_RUNS_PER_USER:
                raise ConcurrentRunLimitExceeded()
            now = timezone.now()
            run = WhaleRunState(
                tenant_id=tenant_id,
                username=username,
                bk_biz_id=bk_biz_id,
                session_code=session_code,
                created_at=now,
                deadline_at=now + timedelta(seconds=RUN_LIFETIME_SECONDS),
                lease_until=now + timedelta(seconds=LEASE_SECONDS),
            )
            entry = {"request_id": run.request_id, "request_hash": digest}
            try:
                if not cache.add(run.session_key, run.request_id, timeout=LEASE_SECONDS):
                    raise SessionBusy()
                _set(active_key, [*active, run.request_id])
                _set(run.session_request_key, run.request_id)
                # Publish the idempotency mapping last, after all data needed by a replay is present.
                _save(run)
                if not cache.add(idem_key, entry, timeout=STATE_TTL):
                    raise WhaleUnavailable()
            except BaseException:
                # Redis can commit ADD and lose its reply. Roll back only our mapping
                # while still holding the user's lock. Try each cleanup independently.
                with suppress(Exception):
                    update_chat_owner(idem_key, entry)
                with suppress(Exception):
                    update_chat_owner(run.session_request_key, run.request_id)
                with suppress(Exception):
                    update_chat_owner(f"whale_mcp:run:{run.request_id}", asdict(run))
                with suppress(Exception):
                    update_chat_owner(active_key, [*active, run.request_id], STATE_TTL, replacement=active)
                with suppress(Exception):
                    _update_session(run, ttl=0)
                raise
            return run, True

    @staticmethod
    @_cache_errors()
    def is_initializing_lease_valid(request_id, lease_token, generation):
        run = _get(request_id)
        return bool(
            run
            and run.status == run.STATUS_INITIALIZING
            and run.matches(lease_token, generation)
            and not run.expired()
            and not _stopped(run)
            and cache.get(run.session_key) == run.request_id
        )

    @staticmethod
    def defer_user_write(run, digest):
        """Fence an unconfirmed POST. An immediate empty read can race a late commit."""
        with _locked_run(run.request_id) as current:
            if not current or not current.active or not current.matches(run.lease_token, run.generation):
                return
            current.status = current.STATUS_RECONCILING
            current.pending_user_digest = digest
            current.generation += 1
            current.lease_token = uuid.uuid4().hex
            current.lease_until = min(current.deadline_at, timezone.now() + timedelta(seconds=LEASE_SECONDS))
            _save(current)
            _update_session(current)

    @staticmethod
    def reconcile_user_write(run, *, confirmed):
        with _locked_run(run.request_id) as current:
            if not current or not current.pending_user_digest or not current.matches(run.lease_token, run.generation):
                return
            if current.deadline_at <= timezone.now():
                _finish(current, current.STATUS_TIMED_OUT, "deadline_exceeded")
            elif confirmed:
                # No worker has run. Leave the committed user turn available for Web to resume.
                _finish(current, current.STATUS_NEEDS_WEB, "user_write_confirmed")
            elif current.expired():
                _finish(current, current.STATUS_FAILED, "user_write_unconfirmed")

    @staticmethod
    def mark_run_queued(run):
        with _locked_run(run.request_id) as current:
            if (
                not current
                or current.status != current.STATUS_INITIALIZING
                or not current.matches(run.lease_token, run.generation)
                or current.expired()
                or _stopped(current)
                or not _update_session(current)
            ):
                return False
            current.status = current.STATUS_QUEUED
            current.lease_until = timezone.now() + timedelta(seconds=LEASE_SECONDS)
            _save(current)
            return True

    @staticmethod
    def fail_queued_run(request_id):
        with _locked_run(request_id) as run:
            if run and run.status == run.STATUS_QUEUED:
                _finish(run, run.STATUS_FAILED, "submit_failed")

    @staticmethod
    def claim_queued_run(request_id) -> WhaleRunState | None:
        with _locked_run(request_id) as run:
            if not run or run.status != run.STATUS_QUEUED or run.expired():
                return None
            if _stopped(run):
                _finish(run, run.STATUS_CANCELLED)
                return None
            if not _update_session(run):
                return None
            run.status = run.STATUS_RUNNING
            run.lease_token = uuid.uuid4().hex
            run.generation += 1
            run.started_at = timezone.now()
            run.lease_until = run.started_at + timedelta(seconds=LEASE_SECONDS)
            _save(run)
            return run

    @staticmethod
    def refresh_run_heartbeat(request_id, lease_token, generation, *, progress=None):
        with _locked_run(request_id) as run:
            if (
                not run
                or run.status not in {run.STATUS_INITIALIZING, run.STATUS_RUNNING}
                or not run.matches(lease_token, generation)
            ):
                return False
            if run.expired() or _stopped(run) or not _update_session(run):
                return False
            run.lease_until = timezone.now() + timedelta(seconds=LEASE_SECONDS)
            if progress is not None:
                run.progress = dict(progress)
            _save(run)
            return True

    @staticmethod
    def freeze_for_reconciliation(request_id, *, worker=None, assistant_message_id="") -> WhaleRunState | None:
        """Fence the previous writer before any remote read. A live worker can also yield an uncertain result."""
        with _locked_run(request_id) as run:
            if not run or not run.active:
                return None
            if run.deadline_at <= timezone.now():
                if _stopped(run):
                    _finish(run, run.STATUS_CANCELLED)
                else:
                    _finish(run, run.STATUS_TIMED_OUT, "deadline_exceeded")
                return run
            if run.pending_user_digest:
                return None
            if worker is not None:
                if (
                    run.status != run.STATUS_RUNNING
                    or not run.matches(worker.lease_token, worker.generation)
                    or run.expired()
                    or cache.get(run.session_key) != run.request_id
                ):
                    return None
                run.assistant_message_id = assistant_message_id
            elif not run.expired() and (
                run.status == run.STATUS_RECONCILING or cache.get(run.session_key) == run.request_id
            ):
                return None
            run.cancel_requested = _stopped(run)
            run.generation += 1
            run.lease_token = uuid.uuid4().hex
            run.status = run.STATUS_RECONCILING
            # A worker yielding its result has no read to protect. Let the next poll
            # take the first reader lease even when less than one lease remains.
            now = timezone.now()
            run.lease_until = now if worker else min(run.deadline_at, now + timedelta(seconds=RECONCILE_SECONDS))
            # Publish the new fence before reacquiring a missing ChatRun key with the same request ID.
            _save(run)
            if cache.get(run.session_request_key) == run.request_id and not _update_session(run):
                cache.add(run.session_key, run.request_id, timeout=LEASE_SECONDS)
            return run

    @staticmethod
    def finish_run(
        *,
        request_id,
        lease_token,
        generation,
        status,
        error_code="",
        progress=None,
        assistant_message_id="",
        from_reconciler=False,
    ) -> bool:
        with _locked_run(request_id) as run:
            if not run or not run.active or not run.matches(lease_token, generation):
                return False
            if status not in run.TERMINAL_STATUSES or from_reconciler != (run.status == run.STATUS_RECONCILING):
                return False
            stopped = _stopped(run)
            if status == run.STATUS_TIMED_OUT and run.deadline_at > timezone.now() and not stopped:
                return False
            if not from_reconciler:
                if status == run.STATUS_TIMED_OUT and run.deadline_at <= timezone.now():
                    if stopped:
                        _finish(run, run.STATUS_CANCELLED)
                    else:
                        _finish(run, run.STATUS_TIMED_OUT, "deadline_exceeded")
                    return True
                if run.expired() or cache.get(run.session_key) != run.request_id:
                    return False
                if status == run.STATUS_SUCCEEDED and (run.status != run.STATUS_RUNNING or stopped):
                    return False
            elif run.deadline_at <= timezone.now():
                status, error_code, assistant_message_id = run.STATUS_TIMED_OUT, "deadline_exceeded", ""
            elif run.expired() and not stopped:
                return False
            if stopped:
                status, error_code, assistant_message_id = run.STATUS_CANCELLED, "", ""
            if progress is not None:
                run.progress = dict(progress)
            _finish(run, status, error_code, assistant_message_id)
            return True

    @classmethod
    def cancel_run_by_id(cls, *, tenant_id, username, request_id, session_code=""):
        with _user_lock(_scope(tenant_id, username)):
            run = cls.get_owned_run(
                tenant_id=tenant_id, username=username, request_id=request_id, session_code=session_code
            )
            if run.active:
                run.cancel_requested = True
                if not run.pending_user_digest and (
                    run.status in {run.STATUS_QUEUED, run.STATUS_RECONCILING} or run.expired()
                ):
                    # The writer is absent or fenced. Do not read AIDEV before recording this cancellation.
                    _finish(run, run.STATUS_CANCELLED)
                else:
                    # Target this request's stop key even if Web has since acquired a different run.
                    _set(run.cancel_key, True, timeout=RUN_LIFETIME_SECONDS)
                    run.status = run.STATUS_STOPPING
                    _save(run)
            return {
                "request_id": run.request_id,
                "session_code": run.session_code,
                "bk_biz_id": run.bk_biz_id,
                "status": run.status,
                "cancel_requested": run.cancel_requested,
                "terminal": not run.active,
            }


class CoordinatedRunHandle:
    """ChatRun adapter. Only the coordinator can release the session after stream cleanup and verification."""

    def __init__(self, run: WhaleRunState):
        self.run = run
        self.run_id = run.request_id

    @_cache_errors()
    def owns_lease(self) -> bool:
        key = f"whale_mcp:run:{self.run_id}"
        values = cache.get_many([key, self.run.session_key, self.run.cancel_key])
        if values.get(self.run.session_key) != self.run_id or values.get(self.run.cancel_key) or not values.get(key):
            return False
        current = WhaleRunState(**values[key])
        return (
            current.status == current.STATUS_RUNNING
            and current.matches(self.run.lease_token, self.run.generation)
            and not current.cancel_requested
            and not current.expired()
        )

    def cancelled(self):
        return not self.owns_lease()

    def close(self):
        pass
