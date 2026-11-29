"""Process-wide fair queue for LLM calls.

OpenCode is one account with a hard concurrency limit, while the core runs on
several event loops (uvicorn plus the resident Discord thread). The limiter is
therefore one object per process; waiters carry their own loop and are woken
with ``call_soon_threadsafe``.
"""

from __future__ import annotations

import asyncio
import threading
import time
from contextlib import asynccontextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from collections import Counter, deque
from typing import Any, Optional

DEFAULT_MAX_CONCURRENT = 6
DEFAULT_BACKGROUND_TIMEOUT = 60.0
DEFAULT_QUEUE_TIMEOUT = 15.0
DEFAULT_MAX_QUEUE = 200
DEFAULT_PER_OWNER = 1


class ProviderBusy(RuntimeError):
    """No free LLM slot within the queue timeout; safe to retry later."""

    def __init__(self, retry_after: float = 5.0):
        super().__init__("provider_busy")
        self.retry_after = max(1.0, float(retry_after))


@dataclass
class _Waiter:
    owner: str
    loop: asyncio.AbstractEventLoop
    future: asyncio.Future
    queued_at: float
    granted: bool = False


class QueueLimiter:
    """Thread-safe bounded FIFO with owner fairness and a wait timeout."""

    def __init__(
        self,
        *,
        max_concurrent: int = DEFAULT_MAX_CONCURRENT,
        queue_timeout: float = DEFAULT_QUEUE_TIMEOUT,
        max_queue: int = DEFAULT_MAX_QUEUE,
        per_owner: int = DEFAULT_PER_OWNER,
    ):
        self.max_concurrent = max(1, int(max_concurrent))
        self.queue_timeout = max(1.0, float(queue_timeout))
        self.max_queue = max(1, int(max_queue))
        self.per_owner = max(1, int(per_owner))
        self._lock = threading.RLock()
        self._active = 0
        self._owners: Counter[str] = Counter()
        self._waiters: deque[_Waiter] = deque()

    def _grant_locked(self, owner: str) -> None:
        self._active += 1
        self._owners[owner] += 1

    def _release_locked(self, owner: str) -> None:
        if self._active > 0:
            self._active -= 1
        if self._owners[owner] > 0:
            self._owners[owner] -= 1
            if self._owners[owner] == 0:
                del self._owners[owner]

    @staticmethod
    def _wake(waiter: _Waiter) -> bool:
        def resolve() -> None:
            if not waiter.future.done():
                waiter.future.set_result(None)

        try:
            waiter.loop.call_soon_threadsafe(resolve)
            return True
        except RuntimeError:
            # The waiter's loop is gone; do not hand out a slot nobody can release.
            return False

    def _dispatch_locked(self) -> None:
        while self._active < self.max_concurrent and self._waiters:
            granted = False
            for waiter in list(self._waiters):
                if waiter.granted:
                    self._waiters.remove(waiter)
                    continue
                if self._owners[waiter.owner] >= self.per_owner:
                    continue
                self._waiters.remove(waiter)
                waiter.granted = True
                self._grant_locked(waiter.owner)
                if not self._wake(waiter):
                    waiter.granted = False
                    self._release_locked(waiter.owner)
                    continue
                granted = True
                break
            if not granted:
                return

    def _drop_or_release(self, waiter: _Waiter) -> None:
        with self._lock:
            if waiter.granted:
                self._release_locked(waiter.owner)
                self._dispatch_locked()
                return
            try:
                self._waiters.remove(waiter)
            except ValueError:
                pass

    async def acquire(self, owner: str = "", *, timeout: float | None = None) -> None:
        owner = owner or "anonymous"
        loop = asyncio.get_running_loop()
        with self._lock:
            if (self._active < self.max_concurrent and not self._waiters
                    and self._owners[owner] < self.per_owner):
                self._grant_locked(owner)
                return
            if len(self._waiters) >= self.max_queue:
                raise ProviderBusy(self.queue_timeout)
            waiter = _Waiter(owner, loop, loop.create_future(), time.monotonic())
            self._waiters.append(waiter)
            self._dispatch_locked()
        wait = self.queue_timeout if timeout is None else max(0.1, float(timeout))
        try:
            await asyncio.wait_for(waiter.future, timeout=wait)
        except asyncio.TimeoutError:
            self._drop_or_release(waiter)
            raise ProviderBusy(wait)
        except asyncio.CancelledError:
            self._drop_or_release(waiter)
            raise

    def release(self, owner: str = "") -> None:
        with self._lock:
            self._release_locked(owner or "anonymous")
            self._dispatch_locked()

    def set_limits(self, *, max_concurrent: int, queue_timeout: float) -> None:
        with self._lock:
            self.max_concurrent = max(1, int(max_concurrent))
            self.queue_timeout = max(1.0, float(queue_timeout))
            self._dispatch_locked()

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            oldest = None
            if self._waiters:
                oldest = round(max(0.0, time.monotonic() - self._waiters[0].queued_at), 1)
            return {
                "active": self._active,
                "queued": len(self._waiters),
                "bg_active": sum(self._owners[owner] for owner in self._owners if owner.startswith("bg:")),
                "bg_queued": sum(1 for waiter in self._waiters if waiter.owner.startswith("bg:")),
                "max_concurrent": self.max_concurrent,
                "per_owner": self.per_owner,
                "queue_timeout_seconds": self.queue_timeout,
                "oldest_wait_seconds": oldest,
                "owners_active": len(self._owners),
            }


@dataclass
class TurnSlot:
    active: bool = True


TURN_SLOT: ContextVar[TurnSlot | None] = ContextVar("neyra_llm_turn_slot", default=None)
_LIMITER = QueueLimiter()


def llm_limit_settings(agent: Any) -> tuple[int, float]:
    """Queue settings for all LLM calls of the process (CLI and HTTP)."""
    llm = (getattr(agent, "config", None) or {}).get("llm") or {}
    raw_max = llm.get("max_concurrent_requests", DEFAULT_MAX_CONCURRENT)
    raw_timeout = llm.get("queue_timeout_seconds", DEFAULT_QUEUE_TIMEOUT)
    max_concurrent = (
        min(8, max(1, int(raw_max)))
        if isinstance(raw_max, int) and not isinstance(raw_max, bool)
        else DEFAULT_MAX_CONCURRENT
    )
    queue_timeout = (
        min(120.0, max(1.0, float(raw_timeout)))
        if isinstance(raw_timeout, (int, float)) and not isinstance(raw_timeout, bool)
        else DEFAULT_QUEUE_TIMEOUT
    )
    return max_concurrent, queue_timeout


def limiter_for(agent: Any) -> QueueLimiter:
    max_concurrent, queue_timeout = llm_limit_settings(agent)
    _LIMITER.set_limits(max_concurrent=max_concurrent, queue_timeout=queue_timeout)
    return _LIMITER


def background_limiter() -> QueueLimiter:
    """Background work shares the process limiter; its timeout is handled by invoke."""
    return _LIMITER


def turn_owner() -> str:
    """Fair-queue bucket for the current turn (person/user/channel), if any."""
    try:
        from core.agent.model_trace import ACTIVE_TRACE

        trace = ACTIVE_TRACE.get()
        if trace is None:
            return ""
        return str(getattr(trace, "memory_owner_id", None) or "")
    except Exception:
        return ""


def limiter_stats() -> Optional[dict[str, Any]]:
    return _LIMITER.snapshot()


@asynccontextmanager
async def turn_slot(agent: Any, owner: str | None = None):
    """Hold one queue slot for the whole turn: brain, tools and talk share it."""
    current = TURN_SLOT.get()
    if current is not None and current.active:
        yield
        return
    limiter = limiter_for(agent)
    if owner is None:
        owner = turn_owner()
    await limiter.acquire(owner)
    slot = TurnSlot()
    token = TURN_SLOT.set(slot)
    try:
        yield
    finally:
        slot.active = False
        limiter.release(owner)
        try:
            TURN_SLOT.reset(token)
        except ValueError:
            # Generator closed in another task context; inactive slot is harmless.
            pass
