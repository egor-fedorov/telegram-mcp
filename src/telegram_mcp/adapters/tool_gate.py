"""Bound concurrent tool/resource calls and their FIFO admission queue."""

import asyncio
from collections import deque
from collections.abc import Awaitable, Callable
from contextlib import suppress
from typing import Any

from telegram_mcp.domain.models import ToolError


def _busy() -> ToolError:
    return ToolError(
        "SERVER_BUSY", "The request queue is full or its wait expired. Retry shortly.", 5
    )


def _closed() -> ToolError:
    return ToolError("SERVER_CLOSED", "The server has been closed.")


class ToolCallGate:
    def __init__(self, timeout_seconds: float = 120, *, capacity: int = 4, max_waiters: int = 16):
        if capacity < 1 or max_waiters < 0 or timeout_seconds <= 0:
            raise ValueError("Invalid admission limits")
        self.timeout_seconds = timeout_seconds
        self.capacity, self.max_waiters = capacity, max_waiters
        self._active = 0
        self._waiters: deque[asyncio.Future[None]] = deque()
        self._tasks: set[asyncio.Task[Any]] = set()
        self._held: set[asyncio.Task[Any]] = set()
        self._closed = False

    def _release(self) -> None:
        while self._waiters:
            waiter = self._waiters.popleft()
            if not waiter.done():
                waiter.set_result(None)
                return
        self._active -= 1

    async def _acquire(self) -> None:
        if self._closed:
            raise _closed()
        if self._active < self.capacity and not self._waiters:
            self._active += 1
        else:
            if len(self._waiters) >= self.max_waiters:
                raise _busy()
            waiter = asyncio.get_running_loop().create_future()
            self._waiters.append(waiter)
            try:
                await asyncio.wait_for(waiter, self.timeout_seconds)
            except BaseException as exc:
                # Cancellation can arrive just after a slot was transferred to us.
                if waiter.done() and not waiter.cancelled() and waiter.exception() is None:
                    self._release()
                with suppress(ValueError):
                    self._waiters.remove(waiter)
                if isinstance(exc, TimeoutError):
                    raise _busy() from None
                raise

    async def run[T](self, operation: Callable[[], Awaitable[T]]) -> T:
        await self._acquire()
        task = asyncio.current_task()
        if task is not None:
            self._tasks.add(task)
            self._held.add(task)
        try:
            if self._closed:
                raise _closed()
            return await operation()
        finally:
            if task is not None:
                self._tasks.discard(task)
                if task in self._held:
                    self._held.discard(task)
                    self._release()
            else:
                self._release()

    async def while_waiting[T](
        self,
        operation: Callable[[], Awaitable[T]],
        *,
        reacquire: Callable[[T], bool] | None = None,
    ) -> T:
        """Release admission while a human decides, then reacquire before remote work."""
        task = asyncio.current_task()
        if task not in self._held:
            return await operation()
        if len(self._tasks) - len(self._held) >= self.max_waiters:
            raise _busy()
        self._held.remove(task)
        self._release()
        result = await operation()
        if reacquire is None or reacquire(result):
            await self._acquire()
            self._held.add(task)
        return result

    async def close(self) -> None:
        self._closed = True
        for waiter in self._waiters:
            if not waiter.done():
                waiter.set_exception(_closed())
        self._waiters.clear()
        tasks = [task for task in self._tasks if task is not asyncio.current_task()]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
