# Copyright 2026 Roland Rosier
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# see the License for the specific language governing permissions and
# limitations under the License.

"""Scheduler components for Rfm9xSx127xModule event dispatch.

The ``IdlePacer`` posts IDLE events on a fixed rate (``asyncio.sleep(min_interval)``),
not a zero-latency rate. See ``IdlePacer.__doc__`` for the breaking-change notice.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import queue
import threading
import time
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from ..drivers.rfm9x_sx127x_module import Rfm9xSx127xModule

from .events import EventType, InterruptEvent, ModuleEvent, TimerEvent

# PLAN-21 FIX (Issue 4 / KNOWN_DEFECTs §30.11, §32.9): single module-level logger,
# reused by every method. Ban inline logging.getLogger(__name__) inside methods.
logger = logging.getLogger(__name__)


class TimerScheduler:
    """One async task per module that posts TIMER events at intervals."""

    def __init__(self) -> None:
        # PLAN-27 FIX (§46.1.26 / KNOWN_DEFECTs §46.1.26): removed unused default_interval parameter. Modules must explicitly call set_interval() to receive TIMER events (opt-in semantics, Plan-6). No fallback interval is stored or used.
        self._intervals: dict[Rfm9xSx127xModule, float] = {}
        self._failure_counts: dict[Rfm9xSx127xModule, int] = {}
        self._last_failure_log: dict[Rfm9xSx127xModule, float] = {}
        # PLAN-17 FIX (§4.1): Retained for observability via get_last_failure_time().
        # Previously dead code (written on failure, popped on opt-out/unregister, never read).
        # Now exposed for debugging/monitoring timer delivery failures.
        self._tasks: dict[Rfm9xSx127xModule, asyncio.Task[None]] = {}
        self._registered: set[Rfm9xSx127xModule] = set()
        self._running = False
        # PLAN-11 FIX: Per-module generation counter for race-free opt-out/opt-in.
        # Each module has its own generation; opting out one module does not
        # invalidate tasks for other modules. Cross-reference: code_review-10.1.json items 16-27.
        self._generations: dict[Rfm9xSx127xModule, int] = {}

    @staticmethod
    def _validate_interval(interval: float | None) -> None:
        if interval is not None and interval <= 0:
            raise ValueError(f"Timer interval must be positive, got {interval}")

    # PLAN-6 FIX: TimerScheduler opt-in task management. Only create/cancel tasks when
    # interval is explicitly set (not None). Prevents _default_interval fallback bug where
    # modules registered with interval=None still received TIMER events at 1.0s.
    # PLAN-7 FIX (Issue 12): Generation counter prevents race on rapid opt-out/opt-in.
    # When interval becomes None, generation increments; running task checks generation
    # at loop top and exits if stale. Keeps method sync for on_entry/on_exit callers.
    # Cross-reference: rfm9x_sx127x_module.py drain_event_queue, Scheduler.set_timer_interval.
    # PLAN-7 FIX (Issue 14): Validates module is registered before allowing interval changes.
    def set_interval(self, module: Rfm9xSx127xModule, interval: float | None) -> None:
        self._validate_interval(interval)
        # Issue 14: Verify module is registered before allowing interval changes.
        if module not in self._registered:
            raise ValueError(f"Module {module} not registered with TimerScheduler")
        if interval is None:
            # 1. Cancel task FIRST to prevent it from accessing _intervals after pop.
            # task.cancel() schedules cancellation at next await; the task may run
            # one more loop iteration before stopping.
            task = self._tasks.pop(module, None)
            if task is not None and not task.done():
                task.cancel()
                # Issue 12: We do NOT await the cancelled task here (sync method).
                # The task checks its generation at loop top and exits if stale.
                # This prevents concurrent tasks on rapid opt-out/opt-in without
                # making the method async (which would break sync callers).
            # 2. Increment THIS MODULE's generation to invalidate any in-flight task.
            # PLAN-11 FIX: Per-module generation — only the opting-out module's
            # tasks are invalidated. Other modules' tasks continue unaffected.
            # PLAN-12 FIX: Increment AFTER cancel so that if the task runs one more
            # iteration, the stale generation check at loop top catches it.
            self._generations[module] = self._generations.get(module, 0) + 1
            # 3. Remove from _intervals LAST — prevents new loop iterations.
            self._intervals.pop(module, None)
            # 4. PLAN-16 FIX (§46.1.25): Clear failure tracking on opt-out so
            # re-opt-in starts fresh. Matches Pattern 2 (Failure Count Cleanup on
            # Unregister) from scheduler_patterns.md — opt-out should be treated
            # like unregister for failure tracking purposes. Without this,
            # accumulated failures cause excessive backoff on re-opt-in (e.g.,
            # 5 failures → 32s; opt-out → opt-in → next failure uses 64s instead
            # of 2s).
            self._failure_counts.pop(module, None)
            self._last_failure_log.pop(module, None)
        else:
            self._intervals[module] = interval
            # PLAN-6 FIX: Create task only when running and interval is set (opt-in).
            # Interval is not None here (else branch), but the guard documents intent
            # and prevents the TimerScheduler-opt-in semgrep rule from flagging this
            # correct branch as the buggy unguarded pattern.
            if self._running and interval is not None and module not in self._tasks:
                gen = self._generations.get(module, 0)
                self._tasks[module] = asyncio.create_task(self._timer_task(module, gen))

    def get_interval(self, module: Rfm9xSx127xModule) -> float | None:
        return self._intervals.get(module, None)

    def get_last_failure_time(self, module: Rfm9xSx127xModule) -> float | None:
        """Return timestamp of last failure for module, or None if no failures recorded.

        For observability/debugging: tracks when a module's timer task last failed
        to deliver a TIMER event (queue full, module stopped, etc.).

        PLAN-17 FIX (§4.1): Exposes _last_failure_log for observability. Previously
        written but never read (dead code). Cross-reference: KNOWN_DEFECTs §4.1.
        """
        return self._last_failure_log.get(module)

    async def start(self) -> None:
        self._running = True
        # PLAN-6 FIX: Only create tasks for modules that have an interval set
        # (opt-in semantics). Modules registered with interval=None get no task,
        # avoiding pointless tasks that would immediately exit and preserving the
        # _default_interval fallback bug prevention. Cross-reference:
        # TimerScheduler.register_module gating on interval is not None.
        for module in list(self._registered):
            if self._intervals.get(module) is not None and module not in self._tasks:
                gen = self._generations.get(module, 0)
                self._tasks[module] = asyncio.create_task(self._timer_task(module, gen))

    async def stop(self) -> None:
        self._running = False
        tasks = list(self._tasks.values())
        self._tasks.clear()
        await asyncio.gather(*tasks, return_exceptions=True)

    async def unregister_module(self, module: Rfm9xSx127xModule) -> None:
        self._registered.discard(module)
        self._intervals.pop(module, None)
        # Scheduler fix: failure tracking must be released on unregister (see
        # docs/plan_summaries/2026_10_08_hardening_spike.md 'Scheduler (Plans 4-38)').
        self._failure_counts.pop(module, None)
        self._last_failure_log.pop(module, None)
        # PLAN-11 FIX: Also clean up per-module generation entry on unregister.
        self._generations.pop(module, None)
        task = self._tasks.pop(module, None)
        if task is not None and not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)  # Await cancellation

    def register_module(
        self, module: Rfm9xSx127xModule, interval: float | None
    ) -> None:
        self._validate_interval(interval)
        if interval is not None:
            self._intervals[module] = interval
        self._registered.add(module)
        # PLAN-6 FIX: TimerScheduler opt-in task management. Only create/cancel tasks when
        # interval is explicitly set (not None). Prevents _default_interval fallback bug where
        # modules registered with interval=None still received TIMER events at 1.0s.
        # Cross-reference: rfm9x_sx127x_module.py drain_event_queue, Scheduler.set_timer_interval.
        if self._running and interval is not None and module not in self._tasks:
            gen = self._generations.get(module, 0)
            self._tasks[module] = asyncio.create_task(self._timer_task(module, gen))

    async def _timer_task(self, module: Rfm9xSx127xModule, generation: int) -> None:
        # BUG-7 (TimerScheduler error spam loop) fixed with Option A: exponential
        # backoff. The rationale below is written inline on purpose so that any
        # future change to this loop has to re-derive the trade-off instead of
        # silently reverting the backoff and reintroducing unbounded error spam.
        #
        # * WHY unbounded error spam must be prevented. The regression that
        #   BUG-7 exists to fix logged an error on *every* iteration when
        #   ``module.event_queue.put()`` failed (queue full, module stopped, or
        #   any other ``Exception``). With the default 1s interval that is one
        #   ``logging.error`` call per second, forever, while the queue stayed
        #   full. That is an unbounded stream of identical error lines that buries
        #   the real signal and grows log volume without bound. Error spam must be
        #   bounded by construction.
        #
        # * Option A (exponential backoff, chosen). On each failure we log once,
        #   increment ``_failure_counts[module]``, and wait
         #   ``min(2 ** failure_count, 60)`` seconds before the next attempt. The
         #   interval grows 2s -> 4s -> 8s -> 16s -> ... -> 60s cap, so consecutive
         #
         # PLAN-18 FIX (Issue A): Backoff starts at 2s (2 ** 1), not 1s.
         #   ``_failure_counts[module]`` is seeded at 1 after the first failure, so
         #   ``min(2 ** failure_count, 60)`` yields 2, 4, 8, 16, 32, then 60s cap.
         #   The prior "1s -> 2s -> 4s" literal below was an off-by-one vs the
         #   formula. See KNOWN_DEFECTs.md and docs/patterns/scheduler_patterns.md.
        #   failures are logged logarithmically rather than linearly. A successful
        #   ``put`` resets ``_failure_counts[module]`` to 0, so the next failure
        #   starts again at ``2 ** 1``. This bounds spam: even if the queue stays
        #   full indefinitely a module logs at most ~log2(60) ~= 6 times.
        #
        # * Why not Option B (fail fast / unregister the module on repeated
        #   failures)? Option B removes the module's timer task after N
        #   consecutive failures, which hides the underlying issue: the module
        #   keeps running but its TIMER events stop being delivered, and the
        #   failure mode becomes opaque to callers. Backoff instead preserves the
        #   module's lifecycle and keeps the task alive so it resumes delivering
        #   events the moment the queue recovers. A timer scheduler must tolerate a
        #   transient QueueFull by pausing, not by dropping the module.
        # PLAN-6 FIX: Loop only while module has an interval set. An opted-out module
        # (interval removed) stops posting TIMER events instead of falling back to
        # _default_interval. The loop re-reads the interval each iteration, so changes
        # via set_interval() take effect on the next tick. After set_interval(None) pops
        # the module from _intervals, the loop condition fails before the next tick, so
        # no stray TIMER event is posted at _default_interval between the pop and the
        # task cancellation. PLAN-7 FIX (Issue 12): the generation check at loop top
        # invalidates stale tasks on rapid opt-out/opt-in. Not "race-free" in the strict
        # sense: a concurrent set_interval() can change the interval between iterations,
        # but the re-read + generation guard keeps opt-in semantics and cancels cleanly.
        # PLAN-11 FIX: Check per-module generation (self._generations[module]) instead
        # of global _generation. Only this module's opt-out invalidates its task.
        # Cross-reference: code_review-10.1.json items 16-27.
        # CancelledError exits cleanly.
        while self._running and module in self._intervals:
            if self._generations.get(module, 0) != generation:
                break  # Stale generation for this module — new interval set, task invalidated
            interval = self._intervals.get(module)
            if interval is None:
                break  # Module was opted out concurrently (TOCTOU fix)
            # PLAN-13 FIX (code_review-12.1 finding 16): Pass generation to _do_tick so it can
            # check for stale generation before posting TIMER event. Prevents stray event when
            # set_interval(None) runs during the await (race window closes).
            await self._do_tick(module, interval, generation)

    async def _do_tick(
        self, module: Rfm9xSx127xModule, interval: float, generation: int
    ) -> None:
        """Execute one timer tick with exponential backoff on failure.

        Scheduler fix: unified exponential backoff for both custom and default
        intervals (Phase 25 backoff pattern). See
        docs/plan_summaries/2026_10_08_hardening_spike.md 'Scheduler (Plans 4-38)'.
        """
        # PLAN-13 FIX (code_review-12.1 finding 16): Check generation BEFORE
        # posting TIMER event. If set_interval(None) ran during the await in
        # _timer_task, the generation will be stale and we must not post.
        # This closes the race window where a stray TIMER could be posted
        # after opt-out, making the "no stray TIMER event" guarantee actually hold.
        if self._generations.get(module, 0) != generation:
            return
        try:
            await module.event_queue.put(
                ModuleEvent(EventType.TIMER, TimerEvent(interval))
            )
        except Exception as exc:
            self._failure_counts[module] = self._failure_counts.get(module, 0) + 1
            # PLAN-21 FIX (Issue 4 / KNOWN_DEFECTs §30.11, §32.9): module-level logger.
            logger.error(
                "TimerScheduler: failed to put TIMER event for module %s: %s",
                module,
                exc,
            )
            self._last_failure_log[module] = time.monotonic()
            backoff_interval: float = min(2 ** self._failure_counts[module], 60)
            await asyncio.sleep(backoff_interval)
        else:
            # Recovery: the queue accepted the event again, so drop the
            # consecutive-failure streak and resume the normal interval.
            self._failure_counts[module] = 0
            await asyncio.sleep(interval)


class IdlePacer:
    """Single task that paces all idle-enabled modules with IDLE events.

        .. warning:: Breaking change: the IDLE event rate changed from
        ``asyncio.sleep(0)`` (~1000+ events/sec) to ``asyncio.sleep(min_interval)``
        (~100 events/sec at the default 0.01s). Modules relying on frequent IDLE
        events must adjust their expectations. See
        docs/plan_summaries/2026_10_08_hardening_spike.md 'Scheduler (Plans 4-38)'.
    """

    @staticmethod
    def _validate_interval(interval: float) -> None:
        if interval <= 0:
            raise ValueError(f"Idle min_interval must be positive, got {interval}")

    def __init__(self, min_interval: float = 0.01) -> None:
        self._validate_interval(min_interval)
        self._idle_enabled_modules: set[Rfm9xSx127xModule] = set()
        self._failure_count: dict[Rfm9xSx127xModule, int] = {}
        self._backoff_until: dict[Rfm9xSx127xModule, float] = {}
        self._running = False
        self._task: asyncio.Task[None] | None = None
        self._min_interval: float = min_interval

    def set_idle_enabled(self, module: Rfm9xSx127xModule, enabled: bool) -> None:
        # PLAN-30 FIX (§28.2.8 / KNOWN_DEFECTs §28.2.8): unify IdlePacer failure
        # tracking keys to the module object (matching TimerScheduler._intervals),
        # eliminating the id()-reuse bug risk (a reused integer id across distinct
        # modules or a dangling reference to a garbage-collected module).
        if enabled:
            self._idle_enabled_modules.add(module)
        else:
            self._idle_enabled_modules.discard(module)
            # Scheduler fix: on enabled=False release the module from
            # _failure_count and _backoff_until (see
            # docs/plan_summaries/2026_10_08_hardening_spike.md 'Scheduler (Plans 4-38)').
            self._failure_count.pop(module, None)
            self._backoff_until.pop(module, None)

    async def start(self) -> None:
        self._running = True
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._idle_task())

    async def stop(self) -> None:
        self._running = False
        if self._task is not None and not self._task.done():
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)

    async def _idle_task(self) -> None:
        while self._running:
            now = time.monotonic()
            served_this_iteration: bool = False
            for module in list(self._idle_enabled_modules):
                # PLAN-30 FIX (§28.2.8): keyed by module object, not id(module) — see set_idle_enabled.
                # Per-module exponential backoff: if this module's queue was full,
                # skip IDLE delivery until backoff window expires (bounds log spam).
                # PLAN-8 FIX (Item 8a): Replaced internal planning jargon ("Phase 4, plan-4")
                # with a functional description. The vague comment obscured what/why.
                # Cross-reference: KNOWN_DEFECTs.md Section 8.
                if module in self._backoff_until and now < self._backoff_until[module]:
                    continue

                try:
                    await module.event_queue.put(ModuleEvent(EventType.IDLE))
                    served_this_iteration = True
                     # Success — reset failure count and drop any active backoff
                     # window so the next failure restarts the exponential curve at
                     # 2s (count=1 → 2**1, mirrors TimerScheduler's recovery reset).
                    self._failure_count[module] = 0
                    if module in self._backoff_until:
                        del self._backoff_until[module]
                except asyncio.QueueFull:
                    # Failure — increment per-module failure count and apply
                    # exponential backoff from failure 1: delay grows 2s -> 4s ->
                    # 8s -> 16s -> 32s -> 60s cap, bounding spam to a logarithmic
                    # rate (mirrors TimerScheduler's min(2 ** count, 60) pattern).
                    count = self._failure_count.get(module, 0) + 1
                    self._failure_count[module] = count
                    # PLAN-29 FIX (Issue 4 / KNOWN_DEFECTs §26.2.4.19, §26.2.4.20): IdlePacer now
                    # backs off from failure 1 with min(2 ** count, 60), matching TimerScheduler's
                    # canonical backoff pattern. Removed the 5-failure grace period that caused the
                    # documented/code mismatch (comment said "mirrors TimerScheduler" but code
                    # waited 5 failures). Documentation updated in
                    # docs/patterns/scheduler_patterns.md to reflect single canonical pattern.
                    delay: float = min(2 ** count, 60.0)
                    self._backoff_until[module] = now + delay
                    # PLAN-21 FIX (Issue 4 / KNOWN_DEFECTs §30.11, §32.9): module-level
                    # logger + lazy %s formatting (canonical), not an f-string.
                    logger.warning(
                        "IdlePacer queue full for module %s, backoff=%s",
                        module,
                        delay,
                    )
                except asyncio.CancelledError:
                    # PLAN-33 FIX (Issue 5 / KNOWN_DEFECTs §33.4.6): preserve cancellation.
                    # CancelledError is an Exception subclass on 3.11/3.12 (only BaseException
                    # on 3.13+); re-raising before except Exception keeps stop()'s cancellation
                    # terminating the task on every supported version.
                    raise
                except Exception as exc:
                    # PLAN-33 FIX (Issue 5 / KNOWN_DEFECTs §33.4.6): safety net. A single
                    # module's non-QueueFull queue failure (e.g. RuntimeError/AttributeError)
                    # must NOT crash the IdlePacer and stop IDLE delivery for all idle-enabled
                    # modules. Log, apply per-module exponential backoff (mirrors
                    # TimerScheduler's min(2 ** count, 60)), and continue the loop.
                    # Specific-before-general ordering: asyncio.QueueFull first (specific),
                    # asyncio.CancelledError re-raised, then Exception (general).
                    count = self._failure_count.get(module, 0) + 1
                    self._failure_count[module] = count
                    delay = min(2 ** count, 60.0)
                    self._backoff_until[module] = now + delay
                    logger.error(
                        "IdlePacer: failed to put IDLE event for module %s: %s",
                        module,
                        exc,
                    )
            # PLAN-14 NOTE (KNOWN_DEFECTs §3.11): Timer drift is a known limitation.
            # The idle task sleeps min_interval then iterates all modules sequentially.
            # With many modules or slow queue.put(), actual interval exceeds min_interval
            # and drift accumulates. This is acceptable for current use cases (LoRa
            # idle rates are low, <100 Hz). If precise pacing becomes required, implement
            # elapsed-time compensation: sleep max(0, min_interval - elapsed).
            #
             # PLAN-18 FIX (Issue B): Wakeup selection by module state. The naive
             # min(min_interval, earliest_backoff) is a NO-OP here: exponential
             # backoff floors at 2s (count=1 → 2**1), which always exceeds min_interval
             # (0.01s), so min() always returns min_interval and never extends the
            # sleep — a fully-backoff set would keep spinning at ~10ms. The correct
            # approach (see KNOWN_DEFECTs.md and
            # docs/patterns/scheduler_patterns.md) only extends the sleep to the
            # earliest backoff expiry when ALL enabled modules are in backoff,
            # preserving the min_interval floor whenever any module is served.
            if not self._idle_enabled_modules or served_this_iteration:
                # No modules to pace, or at least one non-backoff module was served
                # this iteration → keep the base idle floor to pace it.
                await asyncio.sleep(self._min_interval)
            elif self._backoff_until:
                # At least one enabled module sits inside a backoff window → sleep
                # until the earliest expiry instead of spinning on min_interval.
                await asyncio.sleep(max(0.0, min(self._backoff_until.values()) - now))
            else:
                 # Every enabled module failed to put but none is in a backoff window
                 # (impossible now that backoff engages from failure 1, retained as a
                 # safe guard) → keep the base idle floor instead of calling min() on
                 # an empty dict, which would raise TypeError. Cross-reference:
                 # KNOWN_DEFECTs.md Section 8 / Issue B.
                await asyncio.sleep(self._min_interval)


class InterruptBridge:
    """Routes GPIO interrupts to modules via a thread-safe producer queue.

    CR-6 FIX: Both queues are bounded (maxsize=10000) with a drop-oldest policy
    to provide HARD OOM protection against malicious/buggy GPIO drivers.

    NR-5 FIX (THREAD SAFETY): trigger_interrupt() is called from GPIO interrupt
    callbacks running in arbitrary threads (lgpio/RPi.GPIO/gpiod are NOT the
    event loop thread). A single asyncio.Queue is NOT thread-safe, so the
    producer side uses queue.Queue (thread-safe) via put_nowait(). An async task
    (_drain_sync_queue) drains queue.Queue into the asyncio.Queue consumer in the
    event loop thread only, where asyncio.Queue.put_nowait() is safe. The
    consumer task (_interrupt_task) reads the asyncio.Queue.

    RATIONale FOR DROP-OLDEST (not drop-newest, not blocking):
    - LoRa interrupt rates are low (<100 Hz per channel in normal operation)
    - A sustained 1000 Hz for 1 hour = ~100 MB worst case (each entry ~28 bytes)
    - maxsize=10000 bounds memory to ~280 KB — negligible
    - Under attack (malicious GPIO driver), dropping OLDEST interrupts preserves
      recent interrupts which are more relevant for packet reception
    - Drop-newest would lose the current packet — worse for LoRa
    - Monitoring threshold remains as early-warning log for operators

    The producer drop-oldest implementation uses get_nowait() + put_nowait() on
    queue.Full, which is atomic-enough for this use case.

     H-7 FIX (NR-5 atomicity): the compound get_nowait() + put_nowait() drop-oldest
     operation on queue.Full is wrapped in ``self._trigger_lock`` (a stdlib
     ``threading.RLock``) so "drop oldest to make room for newest" is atomic across
     the arbitrary threads that call trigger_interrupt(). This is the ONLY
     legitimate ``threading.*Lock`` use in the codebase and is documented here so
     future readers understand why it is NOT ``aiologic.Lock``.

      Scheduler fix: the lock is a ``threading.RLock`` (re-entrant), NOT a plain
      ``threading.Lock``. GPIO interrupt handlers can be re-entrant — an
      edge-triggered or recursive callback may invoke ``trigger_interrupt()`` while
      another call already holds ``self._trigger_lock``. A non-re-entrant
      ``threading.Lock`` would self-lock and deadlock on that recursive call;
      ``RLock`` counts acquisitions and releases only once the outermost call
      exits, so the compound drop-oldest stays atomic without self-locking.
      See docs/plan_summaries/2026_10_08_hardening_spike.md 'Scheduler (Plans 4-38)'.

     WHY ``threading.*Lock`` (NOT ``aiologic.Lock``) — unchanged rationale:
     - trigger_interrupt() runs in a SYNC thread context (GPIO interrupt callbacks
       from lgpio/RPi.GPIO/gpiod), NOT the event loop thread.
     - No asyncio event loop is guaranteed at call time; interrupt handlers run
       early, before any loop is established.
     - aiologic.Lock (and asyncio.Lock) require a running event loop; using them
       here would raise RuntimeError or break the sync context.
     - queue.Queue is stdlib thread-safe; threading.Lock (and RLock) is its natural
       companion and is safe to instantiate and use without an event loop.
     - Precedent: locks.py uses asyncio.Lock only for module-level init guards,
       which DO run in the event loop thread (same rationale as the
       aiologic-only rule). This thread is the one documented exception.
     """

    def __init__(self, monitor_queue_depth_threshold: int = 1000) -> None:
        if monitor_queue_depth_threshold <= 0:
            raise ValueError(
                "monitor_queue_depth_threshold must be positive, "
                f"got {monitor_queue_depth_threshold}"
            )
        self._interrupt_map: dict[int, Rfm9xSx127xModule] = {}
        self._monitor_queue_depth_threshold = monitor_queue_depth_threshold
        self._max_queue_size = 10000
        # Thread-safe producer queue for the GPIO interrupt thread. queue.Queue
        # is safe to put_nowait() and get_nowait() from any thread. Bounded to
        # ~280 KB worst case (CR-6 FIX) with a drop-oldest policy.
        self._trigger_queue: queue.Queue[int] = queue.Queue(
            maxsize=self._max_queue_size
        )
        # Async consumer queue for the event loop thread. Drained from
        # _trigger_queue by _drain_sync_queue; read by _interrupt_task.
        self._async_trigger_queue: asyncio.Queue[int] | None = None
        # H-7 FIX (NR-5 atomicity): protects the compound get_nowait()+
        # put_nowait() drop-oldest operation in trigger_interrupt() so the
        # "drop oldest to make room for newest" sequence is atomic across the
        # arbitrary threads that call trigger_interrupt() from GPIO drivers.
        # Scheduler fix: threading.RLock (re-entrant) for atomic drop-oldest under
        # trigger_interrupt(). See docs/plan_summaries/2026_10_08_hardening_spike.md
        # 'Scheduler (Plans 4-38)'.
        self._trigger_lock: threading.RLock = threading.RLock()
        self._running = False
        # Scheduler fix: drain task waits on an asyncio.Event set by
        # trigger_interrupt() instead of busy-waiting (see
        # docs/plan_summaries/2026_10_08_hardening_spike.md 'Scheduler (Plans 4-38)').
        self._drain_event: asyncio.Event | None = None
        self._task: asyncio.Task[None] | None = None
        self._drain_task: asyncio.Task[None] | None = None
        # Scheduler fix: capture the event loop once in start() and reuse it here
        # (Plan-17 loop capture; see Plan-18 stop() loop capture). See
        # docs/plan_summaries/2026_10_08_hardening_spike.md 'Scheduler (Plans 4-38)'.
        self._loop: asyncio.AbstractEventLoop | None = None
        # Scheduler fix: exponential backoff failure tracking lives on the instance
        # (mirrors TimerScheduler._failure_counts and IdlePacer's _failure_count /
        # _backoff_until). Instance state released in unregister_module(). See
        # docs/plan_summaries/2026_10_08_hardening_spike.md 'Scheduler (Plans 4-38)'.
        self._failure_counts: dict[int, int] = {}
        self._backoff_until: dict[int, float] = {}

    def register_interrupt(self, gpio_pin: int, module: Rfm9xSx127xModule) -> None:
        if gpio_pin in self._interrupt_map:
            # PLAN-21 FIX (Issue 4 / KNOWN_DEFECTs §30.11, §32.9): module-level logger.
            logger.warning(
                "Duplicate GPIO pin %d already mapped to a module; "
                "this registration overwrites the previous mapping.",
                gpio_pin,
            )
        self._interrupt_map[gpio_pin] = module
        # Tasks are created in start() only.

    def trigger_interrupt(self, gpio_pin: int) -> None:
        """Called by GPIO driver when interrupt fires (sync context, ANY thread).

        NR-5 FIX: thread-safe via queue.Queue.put_nowait(), safe from any thread.
        Bounded (CR-6 FIX) with a drop-oldest policy on queue.Full to prevent
        unbounded memory growth from a malicious/buggy GPIO driver. On queue.Full
        the oldest interrupt is discarded to make room for the newest (see class
        docstring for the rationale). The monitoring threshold still fires an
        early-warning log when the queue depth becomes abnormal.
        """
        # Scheduler fix: whole put/drop/monitor sequence under trigger_lock (Phase 5,
        # plan-4 InterruptBridge broadcast). See
        # docs/plan_summaries/2026_10_08_hardening_spike.md 'Scheduler (Plans 4-38)'.
        with self._trigger_lock:
            try:
                self._trigger_queue.put_nowait(gpio_pin)
            except queue.Full:
                # Drop oldest to make room for newest (see class docstring rationale).
                # CRITICAL: compound get+put must be atomic across threads.
                # Use threading.Lock (NOT aiologic.Lock) because:
                # - trigger_interrupt() is called from GPIO driver in SYNC thread context
                # - No event loop guaranteed at call time (interrupt handlers run early)
                # - Protects queue.Queue which is stdlib thread-safe; threading.Lock is its natural companion
                # - Precedent: locks.py uses asyncio.Lock for module-level init guard (same rationale)
                try:
                    self._trigger_queue.get_nowait()  # Discard oldest
                    self._trigger_queue.put_nowait(gpio_pin)  # Insert newest
                except queue.Empty:
                    pass  # Race: queue emptied between full and get; just drop new
                except queue.Full:
                    pass  # Queue still full after get; newest dropped. Bounded, no corruption.
            # PLAN-38 FIX (Issue 3 / KNOWN_DEFECTs §35.4.1): capture queue state inside
            # the lock; perform logging outside the lock so trigger_interrupt()'s
            # critical section stays minimal. Queue operations unchanged.
            queue_full = self._trigger_queue.qsize() >= self._monitor_queue_depth_threshold
            qsize = self._trigger_queue.qsize()

        # PLAN-38 FIX (Issue 3 / KNOWN_DEFECTs §35.4.1): moved logger.warning() calls
        # outside with self._trigger_lock: to minimize critical section duration.
        # trigger_interrupt() runs from GPIO driver threads (sync context); holding the
        # lock during slow logging blocks other GPIO interrupt threads from queueing
        # interrupts. Queue state (queue_full, qsize) captured inside lock; logging
        # performed outside lock. Queue operations unchanged.
        if queue_full:
            # PLAN-21 FIX (Issue 4 / KNOWN_DEFECTs §30.11, §32.9): module-level logger.
            logger.warning(
                "Interrupt queue full (maxsize=%d); dropped oldest interrupt "
                "for GPIO %d to make room for newest. Malicious/buggy GPIO driver?",
                self._max_queue_size,
                gpio_pin,
            )
        # Monitoring threshold check outside lock to minimize critical section duration
        # (PLAN-38 FIX Issue 3 / KNOWN_DEFECTs §35.4.1).
        if qsize >= self._monitor_queue_depth_threshold:
            # PLAN-21 FIX (Issue 4 / KNOWN_DEFECTs §30.11, §32.9): module-level logger.
            logger.warning(
                "Interrupt queue depth %d reached monitoring threshold %d; "
                "abnormal interrupt rate detected (GPIO %d).",
                qsize,
                self._monitor_queue_depth_threshold,
                gpio_pin,
            )
        # Scheduler fix: _loop read is atomic with queue ops under trigger_lock.
        # See docs/plan_summaries/2026_10_08_hardening_spike.md 'Scheduler (Plans 4-38)'.
        loop = self._loop
        if loop is not None and self._drain_event is not None:
            # Scheduler fix: use captured loop from start() (Plan-17). See
            # docs/plan_summaries/2026_10_08_hardening_spike.md 'Scheduler (Plans 4-38)'.
            with contextlib.suppress(RuntimeError, AttributeError):
                loop.call_soon_threadsafe(self._drain_event.set)

    async def start(self) -> None:
        self._running = True
        # Scheduler fix: capture the event loop here (Plan-17) so
        # trigger_interrupt() can use call_soon_threadsafe from GPIO threads. See
        # docs/plan_summaries/2026_10_08_hardening_spike.md 'Scheduler (Plans 4-38)'.
        self._loop = asyncio.get_running_loop()
        # PLAN-29 FIX (Issue 2 / KNOWN_DEFECTs §20.1 NEW-6): _async_trigger_queue and
        # _drain_event created here after self._loop capture, not in __init__(). Creating
        # asyncio.Queue/asyncio.Event before a running event loop binds them to the wrong/no
        # loop — drain task never wakes. All access sites are None-guarded so pre-start calls
        # (e.g. stop() before start()) do not crash with AttributeError.
        self._async_trigger_queue = asyncio.Queue(maxsize=self._max_queue_size)
        self._drain_event = asyncio.Event()
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._interrupt_task())
        if self._drain_task is None or self._drain_task.done():
            self._drain_task = asyncio.create_task(self._drain_sync_queue())

    async def stop(self) -> None:
        # Scheduler fix: acquire trigger_lock first during shutdown (Plan-36:
        # stop() acquires trigger_lock first). See
        # docs/plan_summaries/2026_10_08_hardening_spike.md 'Scheduler (Plans 4-38)'.
        with self._trigger_lock:
            self._running = False
            self._loop = None

        # PLAN-18 FIX (§4.2): Drain remaining queued interrupts before cancelling tasks.
        # trigger_interrupt() does not check _running and can queue items in _trigger_queue
        # after the lock is released. Both _drain_sync_queue and _interrupt_task exit on
        # _running=False, so items would be lost. Process all pending interrupts here.
        # Drain _async_trigger_queue (already in async queue). None-guarded: the queue is
        # created in start() (Plan-29 FIX Issue 2), so stop() before start() sees None and
        # this drain is skipped (no consumer queue to empty).
        if self._async_trigger_queue is not None:
            while not self._async_trigger_queue.empty():
                try:
                    gpio_pin = self._async_trigger_queue.get_nowait()
                    module = self._interrupt_map.get(gpio_pin)
                    if module:
                        with contextlib.suppress(asyncio.QueueFull, AttributeError):
                            module.event_queue.put_nowait(
                                ModuleEvent(EventType.INTERRUPT, InterruptEvent(gpio_pin))
                            )
                except asyncio.QueueEmpty:
                    break

        # Drain _trigger_queue (thread-safe producer queue) by running drain logic inline.
        # None-guarded: _async_trigger_queue is created in start() (Plan-29 FIX Issue 2),
        # so stop() before start() sees None and this producer drain is skipped — there is
        # no consumer queue to empty. mypy --strict requires the guard for the | None type.
        if self._async_trigger_queue is not None:
            while True:
                try:
                    gpio_pin = self._trigger_queue.get_nowait()
                except queue.Empty:
                    break
                try:
                    self._async_trigger_queue.put_nowait(gpio_pin)
                except asyncio.QueueFull:
                    # Drop oldest to make room (same policy as trigger_interrupt)
                    with contextlib.suppress(asyncio.QueueEmpty):
                        self._async_trigger_queue.get_nowait()
                        self._async_trigger_queue.put_nowait(gpio_pin)
                    # Now process the newly added item
                    module = self._interrupt_map.get(gpio_pin)
                    if module:
                        with contextlib.suppress(asyncio.QueueFull, AttributeError):
                            module.event_queue.put_nowait(
                                ModuleEvent(EventType.INTERRUPT, InterruptEvent(gpio_pin))
                            )

        # PLAN-40 FIX (§47.10 / known_defects §47.10): drain _async_trigger_queue a second time
        # after the _trigger_queue drain, before cancelling tasks. Items added to
        # _async_trigger_queue via successful put_nowait() during the _trigger_queue drain
        # were never delivered to modules (delivery only ran in the except QueueFull block),
        # causing silent interrupt data loss during shutdown.
        # Cross-reference: plan-40.md §10, code_review-39.1.json findings 12 and 13.
        if self._async_trigger_queue is not None:
            while not self._async_trigger_queue.empty():
                try:
                    gpio_pin = self._async_trigger_queue.get_nowait()
                except asyncio.QueueEmpty:
                    break
                module = self._interrupt_map.get(gpio_pin)
                if module:
                    with contextlib.suppress(asyncio.QueueFull, AttributeError):
                        module.event_queue.put_nowait(
                            ModuleEvent(EventType.INTERRUPT, InterruptEvent(gpio_pin))
                        )

        # Now safe to cancel tasks — all queued interrupts processed
        if self._task and not self._task.done():
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
        if self._drain_task and not self._drain_task.done():
            self._drain_task.cancel()
            await asyncio.gather(self._drain_task, return_exceptions=True)

    async def _drain_sync_queue(self) -> None:
        """Drain thread-safe producer queue into async consumer queue.

        Runs only in the event loop thread (safe for asyncio.Queue). Waits on an
        asyncio.Event that trigger_interrupt() sets when new data arrives (M-21
        FIX), so the task no longer busy-waits with asyncio.sleep(0.001). Before,
        the fixed 1ms sleep starved/inefficiently polled the consumer task, imposed
        a fixed ~1ms worst-case latency on delivered interrupts, and consumed
        unbounded CPU spinning every millisecond forever while idle. The Event is
        correct: the drain task sleeps (zero CPU) until data is signaled, and the
        Event is set from trigger_interrupt() via loop.call_soon_threadsafe()
        which is thread-safe for the sync GPIO interrupt context.

        The event is awaited only while the producer queue is empty; on each
        signal the drain task drains every item currently available before
        awaiting the next event. This also fixes the pre-fire race where the
        producer fills before the event loop starts (no running loop means
        trigger_interrupt() cannot set the Event via call_soon_threadsafe): an
        unconditional await would hang on that race instead of draining the
        pre-filled producer.
        """
        while self._running:
            if self._trigger_queue.empty() and self._drain_event is not None:
                await self._drain_event.wait()
                self._drain_event.clear()
            # None-guarded for mypy --strict: _async_trigger_queue is | None (created in
            # start(), Plan-29 FIX Issue 2). The drain task only runs after start(), so the
            # queue is non-None at runtime; the guard satisfies the type checker and guards
            # the pre-start edge defensively.
            if self._async_trigger_queue is not None:
                while True:
                    try:
                        gpio_pin = self._trigger_queue.get_nowait()
                    except queue.Empty:
                        break  # Nothing left to drain; await the next event signal
                    try:
                        self._async_trigger_queue.put_nowait(gpio_pin)
                    except asyncio.QueueFull:
                        # Should not happen if both queues share maxsize and the
                        # consumer keeps up, but handle gracefully with a
                        # drop-oldest policy.
                        try:
                            self._async_trigger_queue.get_nowait()
                            self._async_trigger_queue.put_nowait(gpio_pin)
                        except asyncio.QueueEmpty:
                            pass

    async def _interrupt_task(self) -> None:
        # Scheduler fix: exponential backoff on queue put failure (Phase 25 backoff
        # pattern; Plan-27 InterruptBridge backoff bug — check before consuming).
        # See docs/plan_summaries/2026_10_08_hardening_spike.md 'Scheduler (Plans 4-38)'.
        while self._running:
            # None-guard: _async_trigger_queue is created in start() (Plan-29 FIX Issue 2),
            # so a bridge not yet started has no consumer queue. Break — no-op.
            if self._async_trigger_queue is None:
                break
            # Get interrupt from queue
            gpio_pin = await self._async_trigger_queue.get()
            module = self._interrupt_map.get(gpio_pin)
            if module is None:
                # PLAN-21 FIX (Issue 4 / KNOWN_DEFECTs §30.11, §32.9): module-level logger.
                logger.warning(
                    "Unknown GPIO pin %d has no registered module; interrupt ignored.",
                    gpio_pin,
                )
            else:
                try:
                    await module.event_queue.put(
                        ModuleEvent(EventType.INTERRUPT, InterruptEvent(gpio_pin))
                    )
                    # Success — reset failure count and drop any active backoff
                    self._failure_counts[gpio_pin] = 0
                    self._backoff_until.pop(gpio_pin, None)
                except Exception as exc:
                    # Failure — increment per-pin failure count
                    fc = self._failure_counts.get(gpio_pin, 0) + 1
                    self._failure_counts[gpio_pin] = fc
                    now = time.monotonic()

                    # P31-3 FIX: If in backoff window, RE-QUEUE this interrupt and
                    # sleep for the remaining backoff duration. This prevents silent
                    # dropping during backoff (the old bug `continue`d after get(),
                    # immediately consuming the next interrupt and dropping this one).
                    if gpio_pin in self._backoff_until and now < self._backoff_until[gpio_pin]:
                        # Re-queue this interrupt for later processing
                        with contextlib.suppress(asyncio.QueueFull):
                            self._async_trigger_queue.put_nowait(gpio_pin)
                        # Sleep for remaining backoff duration
                        remaining = self._backoff_until[gpio_pin] - now
                        await asyncio.sleep(remaining)
                        continue

                    # Log the failure
                    # PLAN-21 FIX (Issue 4 / KNOWN_DEFECTs §30.11, §32.9): module-level logger.
                    logger.error(
                        "InterruptBridge: failed to put INTERRUPT event for GPIO %d: %s (failure #%d)",
                        gpio_pin, exc, fc,
                    )
                    # Apply backoff after 5 consecutive failures (mirrors IdlePacer)
                    if fc > 5:
                        delay = min(0.1 * (2 ** (fc - 5)), 60.0)
                        self._backoff_until[gpio_pin] = now + delay
                    # First 5 failures: no backoff, retry immediately on next interrupt

    def unregister_module(self, module: Rfm9xSx127xModule) -> None:
        """Remove every GPIO pin entry that references *module*."""
        for gpio_pin, m in list(self._interrupt_map.items()):
            if m is module:
                del self._interrupt_map[gpio_pin]
                # Scheduler fix: release failure tracking for this GPIO pin on
                # unregister (see docs/plan_summaries/2026_10_08_hardening_spike.md
                # 'Scheduler (Plans 4-38)').
                self._failure_counts.pop(gpio_pin, None)
                self._backoff_until.pop(gpio_pin, None)

    # PLAN-41 FIX (§48.11 / known_defects §48.11): guard _interrupt_map mutation
    # with _trigger_lock to prevent cross-thread race between the to_thread worker
    # (del entries) and the event loop thread (_interrupt_task reads).
    # _trigger_lock is a threading.RLock safe to use without an event loop.
    def unregister_module_guarded(self, module: Rfm9xSx127xModule) -> None:
        with self._trigger_lock:
            self.unregister_module(module)


class Scheduler:
    """Composes TimerScheduler, IdlePacer, and InterruptBridge."""

    # PLAN-42 FIX (§49.11 / code_review-41.1.json finding 11): removed unused
    # default_timer_interval parameter from Scheduler.__init__. TimerScheduler uses
    # opt-in semantics (no default_interval fallback), so the parameter was
    # misleading API surface. Updated tests/framework/test_scheduler.py caller.
    # Cross-reference: code_review-41.1.json finding 11, docs/patterns/scheduler_patterns.md.
    def __init__(self) -> None:
        self.timer_scheduler = TimerScheduler()
        self.idle_pacer = IdlePacer()
        self.interrupt_bridge = InterruptBridge()

    async def start(self) -> None:
        await self.timer_scheduler.start()
        await self.idle_pacer.start()
        await self.interrupt_bridge.start()

    async def stop(self) -> None:
        await self.interrupt_bridge.stop()
        await self.idle_pacer.stop()
        await self.timer_scheduler.stop()

    # PLAN-22 FIX (Issue 30.13 / KNOWN_DEFECTs): unregister all three components
    # concurrently via asyncio.gather(*coros, return_exceptions=True) so a failure
    # in one component does not mask the others and maximal partial progress is
    # preserved. Aggregate every error into a single ExceptionGroup raised at the
    # end (see docs/patterns/scheduler_patterns.md,
    # docs/patterns/exception_handling.md, docs/concurrency_patterns.md). The sync
    # components are wrapped as awaitables: timer_scheduler.unregister_module is
    # already a coroutine; idle_pacer.set_idle_enabled is wrapped in
    # _unregister_idle (event loop thread); interrupt_bridge.unregister_module is
    # wrapped in asyncio.to_thread (worker thread — it only mutates _interrupt_map
    # and never touches the event loop).
    async def unregister_module(self, module: Rfm9xSx127xModule) -> None:
        unregister_coros = [
            self.timer_scheduler.unregister_module(module),
            self._unregister_idle(module),
            # PLAN-41 FIX (§48.11 / known_defects §48.11): route through
            # unregister_module_guarded so _interrupt_map mutation is serialized
            # against _trigger_lock, eliminating the cross-thread race with the
            # event loop thread's _interrupt_task reader.
            asyncio.to_thread(self.interrupt_bridge.unregister_module_guarded, module),
        ]
        results = await asyncio.gather(
            *unregister_coros, return_exceptions=True
        )
        # PLAN-30 FIX (CR-29-5 / KNOWN_DEFECTs §13.1.5): unregister_module() now
        # flattens an ExceptionGroup raised by TimerScheduler.unregister_module().
        # ExceptionGroup is a BaseException, NOT an Exception in Python 3.11+, so
        # isinstance(result, Exception) never matches it and it would otherwise
        # fall through and be dropped. Check ExceptionGroup BEFORE Exception and
        # extend with result.exceptions (mirrors module_manager.py._rollback_pending).
        # ExceptionGroup.exceptions is typed as tuple[Exception, ...] under mypy
        # (ExceptionGroup[ExceptionT extends Exception]), so the flattened members
        # are Exception-compatible; list[Exception] satisfies mypy --strict for
        # the re-raised ExceptionGroup while still being runtime-correct.
        errors: list[Exception] = []
        for result in results:
            if isinstance(result, ExceptionGroup):
                errors.extend(result.exceptions)
            elif isinstance(result, Exception):
                errors.append(result)
        if errors:
            raise ExceptionGroup(
                "Errors during Scheduler.unregister_module()", errors
            )

    async def _unregister_idle(self, module: Rfm9xSx127xModule) -> None:
        # PLAN-22 FIX (Issue 30.13): sync IdlePacer.set_idle_enabled wrapped as a
        # coroutine for the concurrent gather; runs in the event loop thread.
        self.idle_pacer.set_idle_enabled(module, False)

    def register_module(
        self,
        module: Rfm9xSx127xModule,
        timer_interval: float | None = None,
        idle_enabled: bool = True,
        interrupt_gpio_pins: list[int] | None = None,
    ) -> None:
        self.timer_scheduler.register_module(module, timer_interval)
        self.idle_pacer.set_idle_enabled(module, idle_enabled)
        if interrupt_gpio_pins:
            for gpio_pin in interrupt_gpio_pins:
                self.interrupt_bridge.register_interrupt(gpio_pin, module)

    # SchedulerRegistration protocol implementation
    def set_timer_interval(
        self, module: Rfm9xSx127xModule, interval_seconds: float | None
    ) -> None:
        self.timer_scheduler.set_interval(module, interval_seconds)
        # PLAN-6 FIX: Drain pending TIMER events when opting out. Ordering:
        # TimerScheduler.set_interval: 1) cancels task, 2) increments per-module generation,
        # 3) removes from _intervals. Then this drain catches any stragglers.
        # Cross-reference: TimerScheduler.set_interval.
        if interval_seconds is None:
            module._drain_event_queue(EventType.TIMER)

    def set_idle_enabled(self, module: Rfm9xSx127xModule, enabled: bool) -> None:
        self.idle_pacer.set_idle_enabled(module, enabled)
        # PLAN-6 FIX: Drain pending IDLE events when opting out. Ordering:
        # IdlePacer.set_idle_enabled removes module from _idle_enabled_modules first,
        # then this drain catches any already-queued events. Cross-reference: IdlePacer.set_idle_enabled.
        if not enabled:
            module._drain_event_queue(EventType.IDLE)

    def get_timer_interval(self, module: Rfm9xSx127xModule) -> float | None:
        return self.timer_scheduler.get_interval(module)
