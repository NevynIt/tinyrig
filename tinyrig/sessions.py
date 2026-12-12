"""Reconcile App Server thread bindings independently of message delivery."""

import asyncio
from dataclasses import dataclass

from . import operations
from .codex import CodexError

RECHECK_SECONDS = 20
CAPACITY_RETRY_SECONDS = 30
ACTIVE_CHECK_SECONDS = 60
CHECK_TIMEOUT_SECONDS = 10


@dataclass(frozen=True)
class Check:
    thread: str
    turn: str | None
    status: str
    detail: str = ""
    receipt: dict | None = None
    transport_error: bool = False


class Sessions:
    """Process-local observations. SQLite owns identities and delivery receipts."""

    def __init__(self, now, wake):
        self.now = now
        self.wake = wake
        self.bound = set()
        self.pending = {}
        self.after = {}
        self.start_after = {}
        self.connection_check = None

    def ready(self, thread):
        return thread in self.bound

    def checking(self, thread):
        return (thread, None) in self.pending

    def forget(self, thread):
        self.bound.discard(thread)

    def defer_capacity(self, thread):
        self.forget(thread)
        self.after[thread, None] = self.now() + CAPACITY_RETRY_SECONDS

    def bind(self, thread):
        self.bound.add(thread)
        self.after.pop((thread, None), None)

    def may_start(self, seat):
        if self.now() < self.start_after.get(seat, 0):
            return False
        self.start_after[seat] = self.now() + RECHECK_SECONDS
        return True

    def started(self, seat, thread):
        self.start_after.pop(seat, None)
        self.bind(thread)

    def watch(self, thread, turn):
        self.after[thread, turn] = self.now() + ACTIVE_CHECK_SECONDS

    def turn_finished(self, thread, turn):
        self.after.pop((thread, turn), None)
        task = self.pending.pop((thread, turn), None)
        if task:
            task.cancel()

    def schedule(self, runtime, seat, thread, turn=None):
        key = (thread, turn)
        if key in self.pending or self.now() < self.after.get(key, 0):
            return False
        self.after[key] = self.now() + (ACTIVE_CHECK_SECONDS if turn else RECHECK_SECONDS)
        task = asyncio.create_task(self.check(runtime, seat, thread, turn))
        self.pending[key] = task
        task.add_done_callback(lambda _: self.wake.set())
        return True

    async def check(self, runtime, seat, thread, turn=None):
        receipt = None
        try:
            async with asyncio.timeout(CHECK_TIMEOUT_SECONDS):
                status = await runtime.thread_status(thread)
                if turn is None and status in {"idle", "notLoaded", "systemError"}:
                    observed = await runtime.resume(seat, thread)
                    status = "ready" if observed in {"idle", "notLoaded"} else observed
                elif turn is not None and status in {"idle", "notLoaded", "systemError"}:
                    try:
                        receipt = await runtime.turn_receipt(thread, turn)
                    except CodexError as exc:
                        return Check(thread, turn, status, f"Could not read the terminal receipt: {exc}")
        except TimeoutError:
            return Check(thread, turn, "unavailable", "Codex did not answer the session check", transport_error=True)
        except CodexError as exc:
            return Check(thread, turn, "unavailable", str(exc), transport_error=exc.code is None)
        return Check(thread, turn, status, receipt=receipt)

    def check_connection(self, runtime):
        if self.connection_check is None:
            self.connection_check = asyncio.create_task(self.probe_connection(runtime))
            self.connection_check.add_done_callback(lambda _: self.wake.set())

    @staticmethod
    async def probe_connection(runtime):
        try:
            async with asyncio.timeout(CHECK_TIMEOUT_SECONDS):
                return await runtime.connection_alive()
        except TimeoutError:
            return False

    def connection_failed(self):
        if self.connection_check is None or not self.connection_check.done():
            return False
        task, self.connection_check = self.connection_check, None
        return not task.result()

    def completed(self):
        for key, task in list(self.pending.items()):
            if task.done():
                del self.pending[key]
                if not task.cancelled():
                    yield task.result()

    async def reset(self):
        checks = list(self.pending.values())
        if self.connection_check is not None:
            checks.append(self.connection_check)
            self.connection_check = None
        self.pending.clear()
        self.after.clear()
        self.start_after.clear()
        self.bound.clear()
        for task in checks:
            task.cancel()
        if checks:
            await asyncio.gather(*checks, return_exceptions=True)


async def start(runtime, seat, generation):
    return await runtime.start(seat, operations.native_tools(seat), generation)
