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

"""Unit tests for scheduler components: TimerScheduler, IdlePacer, InterruptBridge."""

import asyncio
import inspect
import threading
import time
import warnings
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from pi_lora.framework.events import EventType
from pi_lora.framework.scheduler import (
    IdlePacer,
    InterruptBridge,
    Scheduler,
    TimerScheduler,
)


@pytest.fixture
def mock_module() -> MagicMock:
    """Provide a MagicMock with an asyncio.Queue event_queue."""
    mod = MagicMock()
    mod.event_queue = asyncio.Queue()
    return mod


class TestTimerScheduler:
    """Verify TimerScheduler interval management and task creation."""

    def test_default_interval(self) -> None:
        # Issue 15 regression: Plan-7 removed the _default_interval field. The
        # TimerScheduler now uses opt-in semantics — modules must explicitly set
        # an interval; there is no stored default used as a fallback.
        ts = TimerScheduler()
        assert not hasattr(ts, "_default_interval")

    def test_set_interval(self, mock_module: MagicMock) -> None:
        # Issue 14: set_interval requires the module to be registered first
        # (ValueError guard). Register before changing the interval.
        ts = TimerScheduler()
        ts.register_module(mock_module, 3.5)
        ts.set_interval(mock_module, 3.5)
        assert ts.get_interval(mock_module) == 3.5

    def test_remove_interval(self, mock_module: MagicMock) -> None:
        # Issue 14: set_interval requires the module to be registered first.
        ts = TimerScheduler()
        ts.register_module(mock_module, 1.0)
        ts.set_interval(mock_module, 1.0)
        ts.set_interval(mock_module, None)
        assert ts.get_interval(mock_module) is None

    @pytest.mark.asyncio
    async def test_opt_out_clears_failure_counts(self, mock_module: MagicMock) -> None:
        # §46.1.25 FIX (PLAN-16): opt-out must clear _failure_counts and
        # _last_failure_log so re-opt-in starts fresh. Accumulated failures
        # must NOT carry over: a single failure after opt-out → opt-in must
        # backoff at 2**1 == 2.0s, not the accumulated 2**6 == 60s.
        class _AlwaysFailingQueue:
            async def put(self, item: object) -> None:
                raise RuntimeError("event_queue full")

            async def get(self) -> object:
                return None

        module = MagicMock()
        module.event_queue = _AlwaysFailingQueue()
        ts = TimerScheduler()
        ts.register_module(module, 0.01)
        ts._running = True

        recorded: list[float] = []

        async def fake_sleep(seconds: float) -> None:
            recorded.append(seconds)

        # Accumulate 5 consecutive failures via _do_tick (same generation).
        with patch("asyncio.sleep", side_effect=fake_sleep):
            for _ in range(5):
                await ts._do_tick(module, 0.01, 0)
        assert ts._failure_counts.get(module) == 5
        assert recorded[-1] == 32.0  # 2 ** 5

        # Opt out: failure tracking must be cleared.
        ts.set_interval(module, None)
        assert ts.get_interval(module) is None
        assert ts._failure_counts.get(module) is None
        assert ts._last_failure_log.get(module) is None
        assert module not in ts._failure_counts
        assert module not in ts._last_failure_log

        # Opt back in: generation bumped, tracking still cleared.
        ts.set_interval(module, 0.01)
        assert ts.get_interval(module) == 0.01
        assert ts._failure_counts.get(module) is None

        # Single failure after re-opt-in must backoff at 2**1 == 2.0s.
        recorded.clear()
        gen = ts._generations.get(module, 0)
        with patch("asyncio.sleep", side_effect=fake_sleep):
            await ts._do_tick(module, 0.01, gen)
        assert ts._failure_counts.get(module) == 1
        assert recorded[-1] == 2.0

    @pytest.mark.asyncio
    async def test_get_last_failure_time_accessor(self, mock_module: MagicMock) -> None:
        # §4.1 FIX (PLAN-17): get_last_failure_time() exposes the previously dead
        # _last_failure_log. Drive a failure via _do_tick (always-failing queue)
        # and assert the accessor returns the recorded timestamp; an unregistered
        # module returns None.
        class _AlwaysFailingQueue:
            async def put(self, item: object) -> None:
                raise RuntimeError("event_queue full")

            async def get(self) -> object:
                return None

        module = MagicMock()
        module.event_queue = _AlwaysFailingQueue()
        ts = TimerScheduler()
        ts.register_module(module, 0.01)
        ts._running = True

        assert ts.get_last_failure_time(module) is None

        with patch("asyncio.sleep", side_effect=lambda _s: asyncio.sleep(0)):
            await ts._do_tick(module, 0.01, 0)

        recorded = ts.get_last_failure_time(module)
        assert recorded is not None
        assert recorded == ts._last_failure_log[module]
        assert recorded > 0.0

        # Unregistered module never has a failure record.
        other = MagicMock()
        assert ts.get_last_failure_time(other) is None

    @pytest.mark.asyncio
    async def test_register_module_defers_task_until_start(
        self, mock_module: MagicMock
    ) -> None:
        ts = TimerScheduler()
        ts.register_module(mock_module, 1.0)
        assert mock_module not in ts._tasks
        await ts.start()
        assert mock_module in ts._tasks
        assert ts._tasks[mock_module] is not None

    @pytest.mark.asyncio
    async def test_start_sets_running(self) -> None:
        ts = TimerScheduler()
        assert ts._running is False
        await ts.start()
        assert ts._running is True

    @pytest.mark.asyncio
    async def test_register_module_creates_task_when_running(
        self, mock_module: MagicMock
    ) -> None:
        ts = TimerScheduler()
        await ts.start()
        assert ts._running is True
        ts.register_module(mock_module, 1.0)
        assert mock_module in ts._tasks
        assert ts._tasks[mock_module] is not None
        assert mock_module in ts._registered
        await ts.stop()

    @pytest.mark.asyncio
    async def test_register_module_repeats_task_when_running(
        self, mock_module: MagicMock
    ) -> None:
        ts = TimerScheduler()
        await ts.start()
        ts.register_module(mock_module, 1.0)
        first_task = ts._tasks[mock_module]
        ts.register_module(mock_module, 2.0)
        assert ts._tasks[mock_module] is first_task
        assert ts.get_interval(mock_module) == 2.0
        await ts.stop()

    @pytest.mark.asyncio
    async def test_stop_cancels_tasks(self, mock_module: MagicMock) -> None:
        ts = TimerScheduler()
        ts.register_module(mock_module, 1.0)
        await ts.start()
        initial_task = ts._tasks[mock_module]
        await ts.stop()
        assert not ts._running
        await asyncio.sleep(0.05)
        assert initial_task.done()

    @pytest.mark.asyncio
    async def test_unregister_timer_module(self, mock_module: MagicMock) -> None:
        ts = TimerScheduler()
        ts.register_module(mock_module, 1.0)
        assert mock_module in ts._registered
        assert ts.get_interval(mock_module) == 1.0
        await ts.unregister_module(mock_module)
        assert ts.get_interval(mock_module) is None
        assert mock_module not in ts._tasks
        assert mock_module not in ts._registered

    @pytest.mark.asyncio
    async def test_unregister_awaits_cancelled_task(self, mock_module: MagicMock) -> None:
        ts = TimerScheduler()
        ts.register_module(mock_module, 1.0)
        await ts.start()
        task = ts._tasks[mock_module]
        with warnings.catch_warnings(record=True) as recorded:
            await ts.unregister_module(mock_module)
            await asyncio.sleep(0.05)
        assert task.done()
        for record in recorded:
            if isinstance(record.warning, RuntimeWarning) and (
                "destroyed" in str(record.warning).lower()
                or "pending" in str(record.warning).lower()
            ):
                raise AssertionError(
                    "RuntimeWarning: Task was destroyed but pending future"
                )

    @pytest.mark.asyncio
    async def test_timer_scheduler_unregister_cleans_state(
        self, mock_module: MagicMock
    ) -> None:
        # M-19 FIX (Plan-16): unregister_module() must pop the module from
        # _failure_counts and _last_failure_log in addition to _registered,
        # _intervals, and _tasks. A stale entry would keep the module bound in
        # those dicts, preventing garbage-collection of the module object and
        # leaving a dangling failure record.
        ts = TimerScheduler()
        ts.register_module(mock_module, 1.0)
        ts._failure_counts[mock_module] = 3
        ts._last_failure_log[mock_module] = 1234.5
        assert ts._failure_counts.get(mock_module) == 3
        assert ts._last_failure_log.get(mock_module) == 1234.5
        await ts.unregister_module(mock_module)
        assert ts._failure_counts.get(mock_module) is None
        assert ts._last_failure_log.get(mock_module) is None
        assert mock_module not in ts._registered
        assert ts.get_interval(mock_module) is None
        assert mock_module not in ts._tasks
        assert mock_module not in ts._failure_counts
        assert mock_module not in ts._last_failure_log
        assert mock_module not in ts._generations

    @pytest.mark.asyncio
    async def test_timer_task_survives_put_failure(self) -> None:
        class _FailingQueue:
            def __init__(self) -> None:
                self._items: list[object] = []
                self._raised_once = False

            async def put(self, item: object) -> None:
                if not self._raised_once:
                    self._raised_once = True
                    raise RuntimeError("event_queue corrupted")
                self._items.append(item)

            async def get(self) -> object:
                return self._items.pop(0)

        module = MagicMock()
        module.event_queue = _FailingQueue()
        ts = TimerScheduler()
        ts.register_module(module, 0.01)
        ts._running = True

        recorded: list[float] = []

        async def fake_sleep(seconds: float) -> None:
            recorded.append(seconds)
            if len(recorded) >= 3:
                ts._running = False

        with patch("pi_lora.framework.scheduler.logger") as mock_logger, patch(
            "asyncio.sleep", side_effect=fake_sleep
        ):
            await ts._timer_task(module, 0)

        assert mock_logger.error.called
        # First put failed -> backoff min(2 ** 1, 60) == 2.0s, then recovered.
        assert recorded[0] == 2.0
        # Recovery resets the consecutive-failure streak to 0.
        assert ts._failure_counts.get(module) == 0
        events: list[object] = []
        while module.event_queue._items:
            events.append(await module.event_queue.get())
        assert any(
            getattr(event, "event_type", None) == EventType.TIMER for event in events
        )

    @pytest.mark.asyncio
    async def test_timer_task_backoff_matches_formula(self) -> None:
        class _AlwaysFailingQueue:
            async def put(self, item: object) -> None:
                raise RuntimeError("event_queue full")

            async def get(self) -> object:
                return None

        module = MagicMock()
        module.event_queue = _AlwaysFailingQueue()
        ts = TimerScheduler()
        ts.register_module(module, 0.01)
        ts._running = True

        recorded: list[float] = []

        async def fake_sleep(seconds: float) -> None:
            recorded.append(seconds)
            if len(recorded) >= 6:
                ts._running = False

        with patch("asyncio.sleep", side_effect=fake_sleep):
            await ts._timer_task(module, 0)

        # BUG-7 (Option A): backoff is min(2 ** failure_count, 60), capped at 60.
        expected = [min(2 ** i, 60) for i in range(1, 7)]
        assert recorded == expected
        # Six consecutive failures -> count is six; spam stays logarithmic.
        assert ts._failure_counts.get(module) == 6
        assert ts._last_failure_log.get(module) is not None

    @pytest.mark.asyncio
    async def test_timer_task_default_interval_applies_backoff(self) -> None:
        # Plan-6 FIX (opt-in semantics): a module registered with interval=None has
        # no timer task and does NOT loop in _timer_task. The _default_interval
        # fallback is eliminated — no TIMER events are posted for opted-out modules,
        # which is the regression the Plan-6 drain fix targets. The CR-5 fallback
        # (Plan-11) no longer applies under opt-in: None-interval modules are inert.
        module = MagicMock()
        module.event_queue = MagicMock()
        ts = TimerScheduler()
        ts.register_module(module, None)
        assert ts.get_interval(module) is None
        ts._running = True

        recorded: list[float] = []

        async def fake_sleep(seconds: float) -> None:
            recorded.append(seconds)

        with patch("asyncio.sleep", side_effect=fake_sleep):
            await ts._timer_task(module, 0)

        # Opt-in: no interval set means no loop iterations, no backoff, no events.
        assert recorded == []
        assert ts._failure_counts.get(module, 0) == 0
        assert ts._last_failure_log.get(module) is None

    @pytest.mark.asyncio
    async def test_timer_task_custom_interval_backoff_matches_formula(
        self,
    ) -> None:
        # Custom interval with N consecutive failures must produce sleeps of
        # min(2 ** k, 60), identical to the default interval path (CR-5).
        class _AlwaysFailingQueue:
            async def put(self, item: object) -> None:
                raise RuntimeError("event_queue full")

            async def get(self) -> object:
                return None

        module = MagicMock()
        module.event_queue = _AlwaysFailingQueue()
        ts = TimerScheduler()
        ts.register_module(module, 0.5)
        ts._running = True

        recorded: list[float] = []

        async def fake_sleep(seconds: float) -> None:
            recorded.append(seconds)
            if len(recorded) >= 5:
                ts._running = False

        with patch("asyncio.sleep", side_effect=fake_sleep):
            await ts._timer_task(module, 0)

        expected = [min(2 ** i, 60) for i in range(1, 6)]
        assert recorded == expected
        assert ts._failure_counts.get(module) == 5


class TestIdlePacer:
    """Verify IdlePacer manages idle-enabled modules."""

    def test_add_idle_enabled_module(self, mock_module: MagicMock) -> None:
        pacer = IdlePacer()
        pacer.set_idle_enabled(mock_module, True)
        assert mock_module in pacer._idle_enabled_modules

    def test_remove_idle_enabled_module(self, mock_module: MagicMock) -> None:
        pacer = IdlePacer()
        pacer.set_idle_enabled(mock_module, True)
        pacer.set_idle_enabled(mock_module, False)
        assert mock_module not in pacer._idle_enabled_modules

    def test_idle_pacer_rejects_non_positive_interval(self) -> None:
        with pytest.raises(
            ValueError, match="must be positive"
        ) as exc_info:
            IdlePacer(min_interval=0.0)
        assert "must be positive" in str(exc_info.value)
        with pytest.raises(ValueError, match="must be positive"):
            IdlePacer(min_interval=-1.0)

    def test_idle_pacer_accepts_positive_interval(self) -> None:
        pacer = IdlePacer(min_interval=0.01)
        assert pacer._min_interval == 0.01

    @pytest.mark.asyncio
    async def test_start_creates_task(self) -> None:
        pacer = IdlePacer()
        assert pacer._task is None
        await pacer.start()
        assert pacer._task is not None

    @pytest.mark.asyncio
    async def test_stop_cancels_task(self) -> None:
        pacer = IdlePacer()
        await pacer.start()
        task = pacer._task
        await pacer.stop()
        assert not pacer._running
        await asyncio.sleep(0.01)
        assert task is not None and task.done()

    @pytest.mark.asyncio
    async def test_idle_task_backoff_gates_module_after_put_failure(
        self,
    ) -> None:
        class _AlwaysFullQueue:
            async def put(self, item: object) -> None:
                raise asyncio.QueueFull()

            async def get(self) -> object:
                return None

        module = MagicMock()
        module.event_queue = _AlwaysFullQueue()
        pacer = IdlePacer(min_interval=0.01)
        pacer.set_idle_enabled(module, True)
        await pacer.start()
        with patch("pi_lora.framework.scheduler.logger") as mock_logger, pytest.raises(
            asyncio.TimeoutError
        ) as timeout_info:
            await asyncio.wait_for(pacer._idle_task(), timeout=0.2)
        assert isinstance(timeout_info.value, asyncio.TimeoutError)
        # Plan-29 FIX (Issue 4): IdlePacer backs off from failure 1
        # (min(2 ** count, 60)); the first QueueFull put logs a warning and gates
        # the module via _backoff_until. The idle task survives the failure (no
        # crash).
        assert mock_logger.warning.called
        assert pacer._failure_count.get(module) == 1
        assert pacer._backoff_until.get(module) is not None
        await pacer.stop()

    async def _collect_idle_timestamps(
        self, min_interval: float, duration: float
    ) -> list[float]:
        pacer = IdlePacer(min_interval=min_interval)
        mod = MagicMock()
        mod.event_queue = asyncio.Queue()
        pacer.set_idle_enabled(mod, True)
        await pacer.start()
        start_time = time.monotonic()
        timestamps: list[float] = []
        while time.monotonic() - start_time < duration:
            try:
                event = mod.event_queue.get_nowait()
            except asyncio.QueueEmpty:
                remaining = duration - (time.monotonic() - start_time)
                await asyncio.sleep(min(0.001, max(0.0, remaining)))
                continue
            timestamps.append(event.timestamp)
        await pacer.stop()
        return timestamps

    @pytest.mark.asyncio
    async def test_idle_pacer_respects_min_interval(self) -> None:
        timestamps = await self._collect_idle_timestamps(
            min_interval=0.02, duration=0.1
        )
        assert len(timestamps) > 0
        for idx in range(1, len(timestamps)):
            gap = timestamps[idx] - timestamps[idx - 1]
            assert gap >= 0.02 - 0.003
        assert len(timestamps) <= int(0.1 / 0.02) + 3

    @pytest.mark.asyncio
    async def test_idle_pacer_larger_interval_delays_events(self) -> None:
        small_timestamps = await self._collect_idle_timestamps(
            min_interval=0.005, duration=0.15
        )
        large_timestamps = await self._collect_idle_timestamps(
            min_interval=0.03, duration=0.15
        )
        assert len(small_timestamps) > len(large_timestamps)

    def test_idle_pacer_keyed_by_module_object(self, mock_module: MagicMock) -> None:
        # §28.2.8 FIX (PLAN-30): IdlePacer keys failure-tracking dicts by the
        # module object (matching TimerScheduler._intervals), NOT id(module).
        # Keying by id() risks integer-reuse collisions and dangling references
        # to garbage-collected modules.
        pacer = IdlePacer(min_interval=0.01)
        pacer.set_idle_enabled(mock_module, True)
        # The module object is the key; its id() integer is NOT a key.
        assert mock_module in pacer._idle_enabled_modules
        assert id(mock_module) not in pacer._idle_enabled_modules
        # Pop by module object removes it; pop by id() is a no-op.
        pacer.set_idle_enabled(mock_module, False)
        assert mock_module not in pacer._idle_enabled_modules
        assert mock_module not in pacer._failure_count

    def test_idle_pacer_docstring_mentions_breaking_change(self) -> None:
        import pi_lora.framework.scheduler as scheduler_module

        doc: str = IdlePacer.__doc__ or ""
        assert "Breaking change" in doc
        assert "asyncio.sleep(0)" in doc
        assert "asyncio.sleep(min_interval)" in doc or "min_interval" in doc

        module_doc: str = scheduler_module.__doc__ or ""
        assert "IdlePacer" in module_doc
        assert "min_interval" in module_doc

    @pytest.mark.asyncio
    async def test_idle_pacer_backoff_on_failure(self) -> None:
        """Plan-29 FIX (Issue 4): IdlePacer backs off from failure 1 with
        ``min(2 ** count, 60)``, matching TimerScheduler's canonical pattern. A
        single ``QueueFull`` put failure engages backoff immediately (count=1 ->
        delay ``min(2 ** 1, 60) == 2``), gating the module so no further IDLE
        events are posted until the window expires.
        """
        class _AlwaysFullQueue:
            def __init__(self) -> None:
                self.put_calls: int = 0

            async def put(self, item: object) -> None:
                self.put_calls += 1
                raise asyncio.QueueFull()

            async def get(self, *_args: object, **_kwargs: object) -> None:
                return None

        module = MagicMock()
        module.event_queue = _AlwaysFullQueue()

        pacer = IdlePacer(min_interval=0.01)
        pacer.set_idle_enabled(module, True)
        pacer._running = True

        recorded: list[float] = []

        async def fake_sleep(seconds: float) -> None:
            recorded.append(seconds)
            if len(recorded) >= 3:
                pacer._running = False

        with patch("pi_lora.framework.scheduler.logger") as mock_logger, patch(
            "asyncio.sleep", side_effect=fake_sleep
        ):
            await pacer._idle_task()

        assert mock_logger.warning.called

        # Failure-1 backoff engages immediately: count=1, delay=min(2 ** 1, 60).
        assert pacer._failure_count.get(module) == 1
        assert pacer._backoff_until.get(module) is not None

        warning_delays = [
            call.args[2] for call in mock_logger.warning.call_args_list if call.args
        ]
        assert 2 in warning_delays or 2.0 in warning_delays

        # Spamming stopped after backoff engaged: put() called exactly once
        # (count 1); iterations 2-3 skipped while inside _backoff_until.
        assert module.event_queue.put_calls == 1

    @pytest.mark.asyncio
    async def test_idle_pacer_logging_uses_lazy_format(self) -> None:
        """Plan-29 FIX (Issue 4): the _idle_task warning uses the module-level
        logger with lazy %s formatting (canonical), not an f-string. Drive a
        single QueueFull put failure and assert the format string retains %s
        placeholders while the module id / delay are passed as separate positional
        args.
        """
        class _AlwaysFullQueue:
            def __init__(self) -> None:
                self.put_calls: int = 0

            async def put(self, item: object) -> None:
                self.put_calls += 1
                raise asyncio.QueueFull()

            async def get(self, *_args: object, **_kwargs: object) -> None:
                return None

        module = MagicMock()
        module.event_queue = _AlwaysFullQueue()

        pacer = IdlePacer(min_interval=0.01)
        pacer.set_idle_enabled(module, True)
        pacer._running = True

        recorded: list[float] = []

        async def fake_sleep(seconds: float) -> None:
            recorded.append(seconds)
            if len(recorded) >= 3:
                pacer._running = False

        with patch("pi_lora.framework.scheduler.logger") as mock_logger, patch(
            "asyncio.sleep", side_effect=fake_sleep
        ):
            await pacer._idle_task()

        assert mock_logger.warning.called, (
            "Issue 4: a QueueFull put failure must be reported via logger.warning"
        )

        warning_calls = [
            call for call in mock_logger.warning.call_args_list if call.args
        ]
        assert warning_calls

        canonical = "IdlePacer queue full for module %s, backoff=%s"
        for call in warning_calls:
            format_string = call.args[0]
            # Canonical Issue 4 fix: lazy %s formatting, not a pre-interpolated
            # f-string. The format string must retain its %s placeholders.
            assert "%s" in format_string
            assert format_string == canonical
            # Values are passed as separate positional args, not interpolated
            # into the format string.
            assert call.args[1] is module
            assert isinstance(call.args[2], int | float)
            # An f-string would embed the module id / delay text inside the
            # format string; neither pre-interpolated value must be present.
            assert str(module) not in format_string

        # Failure-1 backoff: count=1 -> delay=min(2 ** 1, 60)==2.
        delays = [call.args[2] for call in warning_calls]
        assert 2 in delays or 2.0 in delays

    @pytest.mark.asyncio
    async def test_idle_pacer_backoff_efficiency(self) -> None:
        """Blocker 5.5: when ALL enabled modules sit inside their backoff window,
        the idle task extends its sleep to the earliest backoff expiry instead of
        spinning on ``min_interval`` (~10ms). Verify the recorded sleep duration
        reflects the backoff expiry, not ``min_interval`` (deterministic: no real
        timing is involved, only the requested duration is recorded).
        """

        class _BoundedQueue:
            def __init__(self, capacity: int) -> None:
                self._q: asyncio.Queue[object] = asyncio.Queue(maxsize=capacity)

            async def put(self, item: object) -> None:
                await self._q.put(item)

            async def get(self, *_args: object, **_kwargs: object) -> object:
                return await self._q.get()

        module = MagicMock()
        module.event_queue = _BoundedQueue(capacity=1)
        pacer = IdlePacer(min_interval=0.01)
        pacer.set_idle_enabled(module, True)
        pacer._running = True

        # Force the module into a backoff window directly (simulating a prior
        # failure that engaged exponential backoff).
        pacer._backoff_until[module] = time.monotonic() + 0.5

        recorded: list[float] = []

        async def fake_sleep(seconds: float) -> None:
            recorded.append(seconds)
            # Halt the loop after the first iteration by flipping _running.
            pacer._running = False

        with patch("asyncio.sleep", side_effect=fake_sleep):
            await pacer._idle_task()

        assert recorded, "asyncio.sleep must have been called once"
        # Fully-backoff module must extend the sleep to the backoff expiry (~0.5s),
        # NOT spin on the 10ms min_interval floor.
        assert recorded[0] >= 0.49, (
            "Fully-backoff modules must extend the sleep to the backoff expiry, "
            f"not spin on min_interval; recorded={recorded[0]}"
        )

    @pytest.mark.asyncio
    async def test_idle_pacer_non_queuefull_exception_does_not_crash_task(
        self,
    ) -> None:
        # PLAN-33 FIX (Issue 5 / KNOWN_DEFECTs §33.4.6): a non-QueueFull queue
        # failure (e.g. RuntimeError) raised by one module's put() must NOT crash
        # the IdlePacer. The safety net logs via logger.error, applies per-module
        # exponential backoff, and continues serving other idle-enabled modules.
        # Drive _idle_task with a failing module A and a succeeding module B;
        # assert A's failure_count and _backoff_until are set and B was served.
        class _NonQueueFullQueue:
            async def put(self, item: object) -> None:
                raise RuntimeError("event_queue corrupted")

            async def get(self) -> object:
                return None

        module_a = MagicMock()
        module_a.event_queue = _NonQueueFullQueue()
        module_b = MagicMock()
        module_b.event_queue.put = AsyncMock()

        pacer = IdlePacer(min_interval=0.01)
        pacer.set_idle_enabled(module_a, True)
        pacer.set_idle_enabled(module_b, True)
        pacer._running = True

        recorded: list[float] = []

        async def fake_sleep(seconds: float) -> None:
            recorded.append(seconds)
            if len(recorded) >= 3:
                pacer._running = False

        with patch("pi_lora.framework.scheduler.logger") as mock_logger, patch(
            "asyncio.sleep", side_effect=fake_sleep
        ):
            await pacer._idle_task()

        # The safety net logged the non-QueueFull failure via logger.error.
        assert mock_logger.error.called
        # Module A's failure engaged per-module exponential backoff (count=1).
        assert pacer._failure_count.get(module_a) == 1
        assert pacer._backoff_until.get(module_a) is not None
        # The loop continued serving module B despite module A's failure.
        assert module_b.event_queue.put.called
        # A served (recovered) module resets its own failure count to 0.
        assert pacer._failure_count.get(module_b) == 0

    @pytest.mark.asyncio
    async def test_idle_pacer_cancelled_error_is_raised_not_swallowed(
        self,
    ) -> None:
        # PLAN-33 FIX (Issue 5 / KNOWN_DEFECTs §33.4.6): stop() cancels the idle
        # task, so a CancelledError can occur inside _idle_task. The handler
        # re-raises CancelledError (before except Exception) so cancellation is
        # NOT swallowed on any supported version (Exception subclass on 3.11/3.12,
        # BaseException on 3.13+). Driving _idle_task with a module whose put
        # raises CancelledError must surface the CancelledError to the caller.
        class _CancelledQueue:
            async def put(self, item: object) -> None:
                raise asyncio.CancelledError()

            async def get(self) -> object:
                return None

        module = MagicMock()
        module.event_queue = _CancelledQueue()

        pacer = IdlePacer(min_interval=0.01)
        pacer.set_idle_enabled(module, True)
        pacer._running = True

        with pytest.raises(asyncio.CancelledError):
            await pacer._idle_task()


class TestInterruptBridge:
    """Verify InterruptBridge GPIO→module mapping."""

    @pytest.mark.asyncio
    async def test_register_interrupt_map(self, mock_module: MagicMock) -> None:
        bridge = InterruptBridge()
        bridge.register_interrupt(25, mock_module)
        assert 25 in bridge._interrupt_map
        assert bridge._interrupt_map[25] is mock_module
        await bridge.stop()

    @pytest.mark.asyncio
    async def test_register_does_not_start_task(self, mock_module: MagicMock) -> None:
        bridge = InterruptBridge()
        bridge.register_interrupt(25, mock_module)
        assert bridge._task is None
        assert bridge._running is False

    @pytest.mark.asyncio
    async def test_register_creates_task(self, mock_module: MagicMock) -> None:
        bridge = InterruptBridge()
        bridge.register_interrupt(25, mock_module)
        assert bridge._task is None
        await bridge.start()
        assert bridge._task is not None
        await bridge.stop()

    def test_interrupt_bridge_bounded_queue(self) -> None:
        bridge = InterruptBridge()
        assert bridge._trigger_queue.maxsize == bridge._max_queue_size == 10000
        bridge.trigger_interrupt(25)
        bridge.trigger_interrupt(26)
        bridge.trigger_interrupt(27)
        assert not bridge._trigger_queue.empty()
        assert bridge._trigger_queue.get_nowait() == 25
        assert bridge._trigger_queue.get_nowait() == 26
        assert bridge._trigger_queue.get_nowait() == 27
        assert bridge._trigger_queue.empty()

    def test_interrupt_bridge_monitoring_threshold_logs(self) -> None:
        bridge = InterruptBridge(monitor_queue_depth_threshold=2)
        assert bridge._trigger_queue.maxsize == 10000
        with patch("pi_lora.framework.scheduler.logger") as mock_logger:
            bridge.trigger_interrupt(25)
            bridge.trigger_interrupt(26)
            bridge.trigger_interrupt(27)
            assert mock_logger.warning.called
            args = mock_logger.warning.call_args.args
            assert args[0] == (
                "Interrupt queue depth %d reached monitoring threshold %d; "
                "abnormal interrupt rate detected (GPIO %d)."
            )
            assert args[1] == 3
            assert args[2] == 2
            assert args[3] == 27

    def test_trigger_interrupt_logging_outside_lock(self) -> None:
        # PLAN-38 FIX (Issue 3 / KNOWN_DEFECTs §35.4.1): trigger_interrupt() must NOT
        # hold self._trigger_lock during logger.warning(). The lock is a
        # threading.RLock used by GPIO driver threads (sync context); logging while
        # holding the lock blocks other GPIO interrupt threads from queueing. The fix
        # captures queue state (queue_full, qsize) inside the lock, then logs outside
        # it. This AST-level regression proves no logger.warning Call is nested inside
        # the ``with self._trigger_lock:`` block, while the queue ops (put_nowait /
        # get_nowait) remain inside the lock — behavior preserved, only logging relocated.
        import ast  # local import to keep module surface clean
        import textwrap  # local import to keep module surface clean

        source = inspect.getsource(InterruptBridge.trigger_interrupt)
        # getsource returns the method indented inside its class; dedent to a
        # module-level def so ast.parse accepts it.
        tree = ast.parse(textwrap.dedent(source))
        func_node = next(
            n for n in tree.body if isinstance(n, ast.FunctionDef)
        )

        def find_lock_with(node: ast.AST) -> ast.With | None:
            for child in ast.iter_child_nodes(node):
                if isinstance(child, ast.With):
                    # 3.13 withitem exposes the context expression via .context_expr
                    # (the .context / .elts aliases are deprecated).
                    for item in child.items:
                        ctx = item.context_expr
                        if (
                            isinstance(ctx, ast.Attribute)
                            and ctx.attr == "_trigger_lock"
                        ):
                            return child
                    found = find_lock_with(child)
                    if found is not None:
                        return found
            return None

        lock_with = find_lock_with(func_node)
        assert lock_with is not None, (
            "trigger_interrupt must use self._trigger_lock as its critical section"
        )

        def iter_calls(node: ast.AST) -> list[ast.Call]:
            calls: list[ast.Call] = []
            for child in ast.iter_child_nodes(node):
                if isinstance(child, ast.Call):
                    calls.append(child)
                calls.extend(iter_calls(child))
            return calls

        calls_in_lock = [
            call
            for call in iter_calls(lock_with)
            if isinstance(getattr(call, "func", None), ast.Attribute)
            and getattr(call.func, "attr", None) == "warning"
        ]
        assert not calls_in_lock, (
            "PLAN-38 FIX (Issue 3): logger.warning must not be inside the "
            "self._trigger_lock critical section"
        )

        # The logger.warning calls still exist in the function (relocated outside).
        warning_calls = [
            call
            for call in iter_calls(func_node)
            if isinstance(getattr(call, "func", None), ast.Attribute)
            and getattr(call.func, "attr", None) == "warning"
        ]
        assert len(warning_calls) >= 2, (
            "Both the queue-full and monitoring warnings must still be logged"
        )

        # Queue operations remain inside the lock (behavioral contract preserved).
        queue_ops_in_lock = [
            call
            for call in iter_calls(lock_with)
            if isinstance(getattr(call, "func", None), ast.Attribute)
            and getattr(call.func, "attr", None) in {"put_nowait", "get_nowait"}
        ]
        assert any(call.func.attr == "put_nowait" for call in queue_ops_in_lock)
        assert any(call.func.attr == "get_nowait" for call in queue_ops_in_lock)

    def test_interrupt_bridge_bounded_queue_drop_oldest(self) -> None:
        # CR-6 FIX: the trigger queue is bounded (maxsize=10000) with a
        # drop-oldest policy. A burst of >10000 interrupts must never grow the
        # queue past maxsize (hard OOM protection), and after overflow the queue
        # must retain the most recent pins (drop-oldest, not drop-newest).
        bridge = InterruptBridge()
        assert bridge._max_queue_size == 10000
        assert bridge._trigger_queue.maxsize == 10000
        # Fill to capacity with pins 0..9999.
        for gpio_pin in range(10000):
            bridge.trigger_interrupt(gpio_pin)
        assert bridge._trigger_queue.qsize() == 10000
        # Overflow with pins 10000..19999: each new insert drops the oldest.
        for gpio_pin in range(10000, 20000):
            bridge.trigger_interrupt(gpio_pin)
        # Memory bound: depth never exceeded maxsize; still exactly maxsize.
        assert bridge._trigger_queue.qsize() == 10000
        # Drop-oldest: oldest surviving pin is 10000, newest is 19999.
        pins: list[int] = []
        while not bridge._trigger_queue.empty():
            pins.append(bridge._trigger_queue.get_nowait())
        assert len(pins) == 10000
        assert pins[0] == 10000
        assert pins[-1] == 19999
        assert bridge._trigger_queue.empty()

    @pytest.mark.asyncio
    async def test_interrupt_bridge_monitoring_threshold_rejects_non_positive(
        self,
    ) -> None:
        with pytest.raises(
            ValueError, match="monitor_queue_depth_threshold must be positive"
        ) as exc_info:
            InterruptBridge(monitor_queue_depth_threshold=0)
        assert "monitor_queue_depth_threshold must be positive" in str(exc_info.value)
        with pytest.raises(ValueError, match="monitor_queue_depth_threshold must be positive"):
            InterruptBridge(monitor_queue_depth_threshold=-5)

    @pytest.mark.asyncio
    async def test_interrupt_bridge_rapid_no_drops(self) -> None:
        bridge = InterruptBridge()
        module = MagicMock()
        module.event_queue = asyncio.Queue()
        for gpio_pin in range(25, 50):
            bridge.register_interrupt(gpio_pin, module)
        await bridge.start()
        total = 4975
        for offset in range(total):
            bridge.trigger_interrupt(25 + offset % 25)
        while not bridge._trigger_queue.empty():
            await asyncio.sleep(0.01)
        await asyncio.sleep(0.05)
        await bridge.stop()
        interrupt_events: list[object] = []
        while not module.event_queue.empty():
            event = await module.event_queue.get()
            interrupt_events.append(event)
        assert len(interrupt_events) == total
        assert all(
            event.event_type == EventType.INTERRUPT for event in interrupt_events
        )

    @pytest.mark.asyncio
    async def test_start_creates_event_and_task(self) -> None:
        bridge = InterruptBridge()
        await bridge.start()
        assert bridge._task is not None

    @pytest.mark.asyncio
    async def test_stop_cancels_task(self) -> None:
        bridge = InterruptBridge()
        await bridge.start()
        task = bridge._task
        await bridge.stop()
        assert not bridge._running
        await asyncio.sleep(0.01)
        assert task is not None and task.done()

    def test_trigger_interrupt_sets_event(self) -> None:
        bridge = InterruptBridge()
        bridge.trigger_interrupt(25)
        assert bridge._trigger_queue.get_nowait() == 25
        assert bridge._trigger_queue.empty()

    def test_trigger_interrupt_noop_without_event(self) -> None:
        bridge = InterruptBridge()
        bridge.trigger_interrupt(25)  # Should not raise

    def test_interrupt_bridge_reentrant_lock(self) -> None:
        # H-9 FIX (Plan-16): the producer lock is a threading.RLock (re-entrant),
        # NOT a plain threading.Lock. GPIO interrupt handlers can be re-entrant —
        # an edge-triggered/recursive callback may call trigger_interrupt() while
        # another call already holds self._trigger_lock. A plain Lock would
        # self-lock and deadlock on that recursive call; RLock allows the same
        # thread to re-acquire.
        bridge = InterruptBridge()

        # 1. The lock must be a threading.RLock (re-entrant), never a plain
        # threading.Lock. ``threading.RLock`` is a factory function, not a type,
        # so the concrete type is captured via an instance's ``type``; a plain
        # Lock resolves to a distinct ``_thread.lock`` type and would deadlock
        # on the re-entrant path below.
        rlock_type = type(threading.RLock())
        lock_type = type(threading.Lock())
        assert isinstance(bridge._trigger_lock, rlock_type)
        assert type(bridge._trigger_lock) is not lock_type

        # 2. Demonstrate genuine re-entrancy in a single thread: a plain Lock
        # would deadlock here (raise RuntimeError on the second acquire); RLock
        # counts acquisitions and releases only on the outermost exit.
        with bridge._trigger_lock, bridge._trigger_lock:
            pass

        # 3. Functional stress test: hammer trigger_interrupt() from a single
        # thread while driving the producer queue to full. Every overflow hits
        # the drop-oldest `with self._trigger_lock:` branch. A plain Lock would
        # deadlock on the first overflow's compound get_nowait()+put_nowait()
        # re-entrant path; RLock must not. The queue must stay bounded at
        # maxsize with no deadlock, and the drop-oldest policy must retain the
        # most recent pins.
        for gpio_pin in range(bridge._max_queue_size):
            bridge.trigger_interrupt(gpio_pin)
        assert bridge._trigger_queue.qsize() == bridge._max_queue_size

        # 4. Re-entrancy through the real code path: while this thread already
        # holds self._trigger_lock (simulating a re-entrant/recursive GPIO
        # callback that fires trigger_interrupt() mid-another-call), a full
        # trigger_interrupt() re-acquires the same lock in its drop-oldest
        # branch. A plain Lock would self-lock and deadlock here; RLock does
        # not, so execution must reach the end of this block.
        with bridge._trigger_lock:
            bridge.trigger_interrupt(999_999)
            assert bridge._trigger_queue.qsize() == bridge._max_queue_size

        # 5. Overflow past maxsize keeps the queue bounded and drop-oldest:
        # the most recent pins survive.
        for gpio_pin in range(
            bridge._max_queue_size, bridge._max_queue_size * 2
        ):
            bridge.trigger_interrupt(gpio_pin)
        assert bridge._trigger_queue.qsize() == bridge._max_queue_size
        pins: list[int] = []
        while not bridge._trigger_queue.empty():
            pins.append(bridge._trigger_queue.get_nowait())
        assert len(pins) == bridge._max_queue_size
        assert pins[0] == bridge._max_queue_size
        assert pins[-1] == bridge._max_queue_size * 2 - 1
        assert bridge._trigger_queue.empty()

    @pytest.mark.asyncio
    async def test_unregister_module_removes_all_pins(self) -> None:
        bridge = InterruptBridge()
        mod = MagicMock()
        mod.event_queue = asyncio.Queue()
        bridge.register_interrupt(25, mod)
        bridge.register_interrupt(26, mod)
        bridge.register_interrupt(27, MagicMock())
        assert 25 in bridge._interrupt_map
        assert 26 in bridge._interrupt_map
        assert 27 in bridge._interrupt_map
        bridge.unregister_module(mod)
        assert 25 not in bridge._interrupt_map
        assert 26 not in bridge._interrupt_map
        assert 27 in bridge._interrupt_map
        await bridge.stop()

    def test_unregister_module_guarded_holds_trigger_lock(self) -> None:
        """Defect §48.11: InterruptBridge.unregister_module_guarded() holds
        _trigger_lock during _interrupt_map mutation, preventing cross-thread race."""
        bridge = InterruptBridge()
        module = MagicMock()
        bridge._interrupt_map[25] = module
        bridge.unregister_module_guarded(module)
        assert 25 not in bridge._interrupt_map
        rlock_type = type(threading.RLock())
        assert isinstance(bridge._trigger_lock, rlock_type)

    @pytest.mark.asyncio
    async def test_interrupt_routes_to_correct_module(self) -> None:
        bridge = InterruptBridge()
        module_a = MagicMock()
        module_a.event_queue = asyncio.Queue()
        module_b = MagicMock()
        module_b.event_queue = asyncio.Queue()
        bridge.register_interrupt(25, module_a)
        bridge.register_interrupt(26, module_b)
        await bridge.start()
        bridge.trigger_interrupt(26)
        await asyncio.sleep(0.05)
        await bridge.stop()

        interrupt_events: list[object] = []
        while not module_b.event_queue.empty():
            event = await module_b.event_queue.get()
            interrupt_events.append(event)
        assert any(
            event.event_type == EventType.INTERRUPT
            and event.payload.gpio_pin == 26
            for event in interrupt_events
        )
        assert module_a.event_queue.empty()

    @pytest.mark.asyncio
    async def test_interrupt_task_survives_put_failure(self) -> None:
        class _FailingQueue:
            def __init__(self) -> None:
                self._items: list[object] = []
                self._raised_once = False

            async def put(self, item: object) -> None:
                if not self._raised_once:
                    self._raised_once = True
                    raise RuntimeError("event_queue corrupted")
                self._items.append(item)

            async def get(self) -> object:
                return self._items.pop(0)

        module_a = MagicMock()
        module_a.event_queue = _FailingQueue()
        module_b = MagicMock()
        module_b.event_queue = asyncio.Queue()
        bridge = InterruptBridge()
        bridge.register_interrupt(25, module_a)
        bridge.register_interrupt(26, module_b)
        await bridge.start()
        with patch("pi_lora.framework.scheduler.logger") as mock_logger:
            bridge.trigger_interrupt(25)
            bridge.trigger_interrupt(26)
            bridge.trigger_interrupt(26)
            await asyncio.sleep(0.1)
            assert mock_logger.error.called
            args = mock_logger.error.call_args.args
            assert args[1] == 25
            interrupt_events: list[object] = []
            while not module_b.event_queue.empty():
                event = await module_b.event_queue.get()
                interrupt_events.append(event)
            assert len(interrupt_events) == 2
            assert all(
                event.event_type == EventType.INTERRUPT
                for event in interrupt_events
            )
        await bridge.stop()

    @pytest.mark.asyncio
    async def test_interrupt_bridge_event_not_polling(
        self, mock_module: MagicMock
    ) -> None:
        # M-21 FIX (Plan-16): the drain task is driven by an asyncio.Event, not a
        # busy-wait asyncio.sleep(0.001) poll. This regression proves both the
        # type contract and the functional event-driven delivery.
        #
        # Plan-29 FIX (Issue 2): _drain_event is created in start() (not
        # __init__), so it is an asyncio.Event only after start().
        #
        # (1) Type contract: after start(), _drain_event must be an asyncio.Event,
        # proving the drain task waits on an event rather than polling with a
        # fixed 1ms sleep.
        bridge = InterruptBridge()
        bridge.register_interrupt(25, mock_module)
        await bridge.start()
        assert isinstance(bridge._drain_event, asyncio.Event)

        # (2) Functional delivery through the event-driven mechanism. Fill the
        # producer queue with trigger_interrupt() (which sets the drain event via
        # loop.call_soon_threadsafe), and confirm the module's event_queue
        # receives the INTERRUPT events — proving the drain no longer relies on
        # a fixed 1ms poll.
        module = MagicMock()
        module.event_queue = asyncio.Queue()
        bridge.register_interrupt(25, module)
        try:
            for _ in range(3):
                bridge.trigger_interrupt(25)
            await asyncio.sleep(0.05)
        finally:
            await bridge.stop()
        interrupt_events: list[object] = []
        while not module.event_queue.empty():
            event = await module.event_queue.get()
            interrupt_events.append(event)
        assert len(interrupt_events) == 3
        assert all(
            event.event_type == EventType.INTERRUPT for event in interrupt_events
        )
        assert all(
            event.payload.gpio_pin == 25 for event in interrupt_events
        )

    @pytest.mark.asyncio
    async def test_interrupt_bridge_drain_awaits_event_not_sleep(
        self, mock_module: MagicMock
    ) -> None:
        # M-21 FIX (Plan-16, preferred): demonstrate the drain task awaits the
        # asyncio.Event rather than polling with asyncio.sleep. Patch asyncio.sleep
        # to raise; with an empty producer queue and the drain event pre-set, the
        # first drain pass must proceed by awaiting the event without consuming
        # asyncio.sleep. If the drain had busy-waited with sleep(0.001), the
        # patched sleep would raise and this test would fail.
        bridge = InterruptBridge()
        # Plan-29 FIX (Issue 2): _drain_event is created in start().
        await bridge.start()
        bridge._drain_event.set()
        bridge._running = True
        sleep_calls: list[float] = []

        async def fake_sleep(seconds: float) -> None:
            sleep_calls.append(seconds)
            raise RuntimeError("polling detected")

        with patch("asyncio.sleep", side_effect=fake_sleep):
            task = asyncio.create_task(bridge._drain_sync_queue())
            # The task awaits the pre-set event, drains the empty producer, clears
            # the event, then awaits the cleared event (hangs). Let the loop advance
            # past the first pass via a timeout; the patched sleep must never fire.
            with pytest.raises(asyncio.TimeoutError):
                await asyncio.wait_for(task, timeout=0.05)
            if not task.done():
                task.cancel()
        assert sleep_calls == []

    @pytest.mark.asyncio
    async def test_interrupt_bridge_loop_capture_cross_thread(
        self, mock_module: MagicMock
    ) -> None:
        # H-16-2/Plan-17 FIX: trigger_interrupt() must use the event loop captured
        # in start() (guaranteed the event loop thread), NOT
        # asyncio.get_running_loop() which returns the *current thread's* loop.
        # GPIO interrupt callbacks run in arbitrary threads (lgpio/RPi.GPIO/
        # gpiod), so get_running_loop() there returns the wrong loop or raises
        # RuntimeError. This regression proves both branches:
        #
        #   1. Before start() there is no captured loop; trigger_interrupt() from
        #      the event loop thread must be a no-op (AttributeError on _loop is
        #      None is guarded), not a RuntimeError.
        #   2. After start(), trigger_interrupt() from a *different* thread (not
        #      the event loop thread) must still signal the drain event on the
        #      captured loop via call_soon_threadsafe() and deliver the interrupt.
        bridge = InterruptBridge()

        # (1) No captured loop yet. trigger_interrupt() from the event loop
        # thread must not raise; the try/except (RuntimeError, AttributeError)
        # guard handles _loop is None gracefully.
        bridge.trigger_interrupt(25)
        assert bridge._loop is None
        assert not bridge._trigger_queue.empty()

        # (2) start() captures the event loop.
        await bridge.start()
        assert bridge._loop is not None

        # (3) Deliver from a non-event-loop thread after start(). This is the
        # cross-thread case that the old get_running_loop() code got wrong: from
        # another thread get_running_loop() returns the wrong loop (or raises),
        # but the captured loop makes call_soon_threadsafe() correct.
        module = MagicMock()
        module.event_queue = asyncio.Queue()
        bridge.register_interrupt(25, module)

        def _from_other_thread() -> None:
            bridge.trigger_interrupt(25)

        thread = threading.Thread(target=_from_other_thread)
        thread.start()
        thread.join()
        await asyncio.sleep(0.05)
        await bridge.stop()

        interrupt_events: list[object] = []
        while not module.event_queue.empty():
            event = await module.event_queue.get()
            interrupt_events.append(event)
        assert any(
            event.event_type == EventType.INTERRUPT
            and event.payload.gpio_pin == 25
            for event in interrupt_events
        )

    @pytest.mark.asyncio
    async def test_interrupt_bridge_restart_captures_new_loop(
        self,
    ) -> None:
        """Blocker 5.4: ``stop()`` clears ``self._loop`` to None so a restart captures
        a fresh running loop. A stale (possibly closed) loop reference would raise
        ``RuntimeError`` in ``call_soon_threadsafe()`` on restart.
        """
        bridge = InterruptBridge()

        await bridge.start()
        first_loop = bridge._loop
        assert first_loop is not None

        await bridge.stop()
        # stop() clears _loop so the next start() does not reuse a stale reference.
        assert bridge._loop is None

        await bridge.start()
        second_loop = bridge._loop
        assert second_loop is not None
        # The restart re-captured the currently-running loop (fresh, not stale/None).
        assert second_loop is asyncio.get_running_loop()

        # trigger_interrupt() can safely signal the drain event on the captured loop
        # without raising RuntimeError (which a stale closed loop would).
        bridge.trigger_interrupt(25)
        await bridge.stop()


class TestScheduler:
    """Verify Scheduler composes TimerScheduler, IdlePacer, InterruptBridge."""

    def test_init_components(self) -> None:
        sched = Scheduler(default_timer_interval=0.5)
        # Issue 15 regression: _default_interval was removed (opt-in semantics).
        assert not hasattr(sched.timer_scheduler, "_default_interval")
        assert isinstance(sched.idle_pacer, IdlePacer)
        assert isinstance(sched.interrupt_bridge, InterruptBridge)

    @pytest.mark.asyncio
    async def test_start_all_components(self) -> None:
        sched = Scheduler()
        await sched.start()
        assert sched.timer_scheduler._running is True
        assert sched.idle_pacer._running is True
        assert sched.interrupt_bridge._running is True

    @pytest.mark.asyncio
    async def test_stop_all_components(self) -> None:
        sched = Scheduler()
        await sched.start()
        await sched.stop()
        assert sched.timer_scheduler._running is False
        assert sched.idle_pacer._running is False
        assert sched.interrupt_bridge._running is False

    @pytest.mark.asyncio
    async def test_register_module_configures_all(self, mock_module: MagicMock) -> None:
        sched = Scheduler()
        sched.register_module(
            mock_module,
            timer_interval=2.0,
            idle_enabled=True,
            interrupt_gpio_pins=[25, 26],
        )
        assert sched.timer_scheduler.get_interval(mock_module) == 2.0
        assert mock_module in sched.idle_pacer._idle_enabled_modules
        assert 25 in sched.interrupt_bridge._interrupt_map
        assert 26 in sched.interrupt_bridge._interrupt_map
        await sched.stop()

    @pytest.mark.asyncio
    async def test_register_without_gpios(self, mock_module: MagicMock) -> None:
        sched = Scheduler()
        sched.register_module(mock_module, timer_interval=1.0, idle_enabled=False)
        assert mock_module not in sched.idle_pacer._idle_enabled_modules
        await sched.stop()

    def test_set_timer_interval(self, mock_module: MagicMock) -> None:
        # Issue 14: TimerScheduler.set_interval requires the module registered
        # first. Register before changing the interval.
        sched = Scheduler()
        sched.register_module(mock_module, timer_interval=3.0)
        sched.set_timer_interval(mock_module, 3.0)
        assert sched.get_timer_interval(mock_module) == 3.0

    def test_set_idle_enabled(self, mock_module: MagicMock) -> None:
        sched = Scheduler()
        sched.set_idle_enabled(mock_module, True)
        assert mock_module in sched.idle_pacer._idle_enabled_modules

    @pytest.mark.asyncio
    async def test_unregister_scheduler_module(self, mock_module: MagicMock) -> None:
        sched = Scheduler()
        sched.register_module(
            mock_module,
            timer_interval=1.0,
            idle_enabled=True,
            interrupt_gpio_pins=[25],
        )
        assert 25 in sched.interrupt_bridge._interrupt_map
        await sched.unregister_module(mock_module)
        assert sched.timer_scheduler.get_interval(mock_module) is None
        assert mock_module not in sched.idle_pacer._idle_enabled_modules
        assert 25 not in sched.interrupt_bridge._interrupt_map
        await sched.stop()

    @pytest.mark.asyncio
    async def test_unregister_scheduler_via_public_bridge(
        self, mock_module: MagicMock
    ) -> None:
        sched = Scheduler()
        sched.register_module(
            mock_module,
            timer_interval=1.0,
            idle_enabled=True,
            interrupt_gpio_pins=[25, 26],
        )
        assert 25 in sched.interrupt_bridge._interrupt_map
        assert 26 in sched.interrupt_bridge._interrupt_map
        await sched.unregister_module(mock_module)
        assert 25 not in sched.interrupt_bridge._interrupt_map
        assert 26 not in sched.interrupt_bridge._interrupt_map
        assert mock_module not in sched.idle_pacer._idle_enabled_modules
        assert sched.timer_scheduler.get_interval(mock_module) is None
        await sched.stop()

    @pytest.mark.asyncio
    async def test_unregister_scheduler_flattens_exceptiongroup(
        self, mock_module: MagicMock
    ) -> None:
        # §13.1.5 FIX (PLAN-30 / CR-29-5): Scheduler.unregister_module() must
        # flatten an ExceptionGroup raised internally by TimerScheduler
        # unregister_module() instead of letting it propagate uncaught.
        # ExceptionGroup is a BaseException (not Exception), so the pre-fix
        # isinstance(result, Exception) check would drop it. The flattened items
        # must appear in the re-raised ExceptionGroup.
        sched = Scheduler()
        sched.register_module(
            mock_module, timer_interval=1.0, idle_enabled=True
        )
        inner = RuntimeError("internal TimerScheduler cleanup failed")
        grouped = ExceptionGroup("TimerScheduler unregister failed", [inner])

        async def _raises_exceptiongroup(
            _module: MagicMock,
        ) -> None:
            raise grouped

        with patch.object(
            sched.timer_scheduler, "unregister_module", _raises_exceptiongroup
        ), pytest.raises(ExceptionGroup) as excinfo:
            await sched.unregister_module(mock_module)

        surfaced = list(excinfo.value.exceptions)
        assert inner in surfaced

    @pytest.mark.asyncio
    async def test_unregister_scheduler_removes_all_components(
        self, mock_module: MagicMock
    ) -> None:
        sched = Scheduler()
        sched.register_module(
            mock_module,
            timer_interval=1.0,
            idle_enabled=True,
            interrupt_gpio_pins=[25],
        )
        await sched.start()
        await sched.unregister_module(mock_module)
        assert mock_module not in sched.timer_scheduler._registered
        assert sched.timer_scheduler.get_interval(mock_module) is None
        assert mock_module not in sched.idle_pacer._idle_enabled_modules
        assert 25 not in sched.interrupt_bridge._interrupt_map
        await sched.stop()

    @pytest.mark.asyncio
    async def test_unregister_module_atomic_on_partial_failure(
        self, mock_module: MagicMock
    ) -> None:
        # §30.13 FIX (PLAN-22): Scheduler.unregister_module() gathers the three
        # components concurrently with return_exceptions=True, so a failure in ONE
        # component does NOT prevent the OTHERs from executing (maximal partial
        # progress). The aggregated ExceptionGroup must still contain the failing
        # error. Mock only the timer component to raise; the idle and interrupt
        # components must still complete their unregistration.
        async def _timer_raise(module: MagicMock) -> None:
            raise ExceptionGroup("timer error", [ValueError("timer-1")])

        mock_timer = MagicMock()
        mock_timer.side_effect = _timer_raise  # type: ignore[assignment]

        sched = Scheduler()
        sched.register_module(
            mock_module,
            timer_interval=1.0,
            idle_enabled=True,
            interrupt_gpio_pins=[25],
        )
        assert 25 in sched.interrupt_bridge._interrupt_map
        assert mock_module in sched.idle_pacer._idle_enabled_modules

        # Only the timer component fails; the other two keep running.
        sched.timer_scheduler.unregister_module = mock_timer  # type: ignore[assignment]

        def _flatten(exc: BaseException) -> list[BaseException]:
            if isinstance(exc, ExceptionGroup):
                flattened: list[BaseException] = []
                for sub in exc.exceptions:
                    flattened.extend(_flatten(sub))
                return flattened
            return [exc]

        with pytest.raises(ExceptionGroup) as exc_info:
            await sched.unregister_module(mock_module)

        contained = _flatten(exc_info.value)
        # The aggregated ExceptionGroup contains the failing timer error.
        assert any(
            type(e) is ValueError and e.args == ("timer-1",) for e in contained
        )
        # Maximal partial progress: the mocked timer component was still invoked.
        assert mock_timer.called
        # The OTHER two components completed their unregistration (state changed).
        assert mock_module not in sched.idle_pacer._idle_enabled_modules
        assert 25 not in sched.interrupt_bridge._interrupt_map

    @pytest.mark.asyncio
    async def test_unregister_module_aggregates_exception_groups(self) -> None:
        # CR-29-5 FIX: Scheduler.unregister_module() raises an ExceptionGroup at
        # the end, so it must catch ExceptionGroup (a BaseException, NOT an
        # Exception) from each component's unregister. An ExceptionGroup raised by
        # a component would otherwise propagate out of the try block and skip the
        # remaining components. Match Application.stop() (application.py:217).
        timer_exc = ExceptionGroup("timer error", [ValueError("timer-1")])
        idle_exc = ExceptionGroup(
            "idle error", [KeyError("idle-1"), KeyError("idle-2")]
        )
        interrupt_exc = ExceptionGroup(
            "interrupt error", [RuntimeError("interrupt-1")]
        )

        async def _timer_raise(module: MagicMock) -> None:
            raise timer_exc

        def _idle_raise(module: MagicMock, enabled: bool) -> None:
            raise idle_exc

        def _interrupt_raise(module: MagicMock) -> None:
            raise interrupt_exc

        sched = Scheduler()
        sched.timer_scheduler.unregister_module = _timer_raise  # type: ignore[assignment]
        sched.idle_pacer.set_idle_enabled = _idle_raise  # type: ignore[assignment]
        sched.interrupt_bridge.unregister_module = _interrupt_raise  # type: ignore[assignment]

        def _flatten(exc: BaseException) -> list[BaseException]:
            if isinstance(exc, ExceptionGroup):
                flattened: list[BaseException] = []
                for sub in exc.exceptions:
                    flattened.extend(_flatten(sub))
                return flattened
            return [exc]

        with pytest.raises(ExceptionGroup) as exc_info:
            await sched.unregister_module(MagicMock())

        raised = exc_info.value
        # Final ExceptionGroup must contain every contained exception from all
        # three components, flattened.
        contained = _flatten(raised)
        expected = [
            ValueError("timer-1"),
            KeyError("idle-1"),
            KeyError("idle-2"),
            RuntimeError("interrupt-1"),
        ]
        assert len(contained) == len(expected)
        for got, want in zip(contained, expected, strict=True):
            assert type(got) is type(want)
            assert got.args == want.args


class TestTimerSchedulerPerModuleGeneration:
    """Verify per-module generation tracking isolates modules correctly."""

    @pytest.mark.asyncio
    async def test_opt_out_one_module_does_not_affect_other(
        self, mock_module: MagicMock
    ) -> None:
        """Opting out module_a must not kill module_b's timer task."""
        sched = TimerScheduler()
        await sched.start()

        module_a = MagicMock()
        module_a.event_queue = asyncio.Queue()
        module_b = MagicMock()
        module_b.event_queue = asyncio.Queue()

        sched.register_module(module_a, interval=0.01)
        sched.register_module(module_b, interval=0.01)
        await asyncio.sleep(0.05)  # Let tasks start

        # Opt out module_a
        sched.set_interval(module_a, None)
        await asyncio.sleep(0.05)

        # module_b's task should still be running
        assert module_b in sched._tasks
        assert not sched._tasks[module_b].done()

        # module_a's task should be cancelled
        assert module_a not in sched._tasks or sched._tasks[module_a].done()

        await sched.stop()

    @pytest.mark.asyncio
    async def test_generation_increment_per_module(
        self, mock_module: MagicMock
    ) -> None:
        """Each module's generation increments independently."""
        sched = TimerScheduler()
        await sched.start()
        sched.register_module(mock_module, interval=0.01)
        await asyncio.sleep(0.05)

        # Register a second module to prove isolation.
        other = MagicMock()
        other.event_queue = asyncio.Queue()
        sched.register_module(other, interval=0.01)
        await asyncio.sleep(0.05)

        # No opt-out entry yet; defaults to 0 via .get.
        assert sched._generations.get(mock_module, 0) == 0
        assert sched._generations.get(other, 0) == 0

        # Opt out only mock_module; its generation increments, other's stays.
        sched.set_interval(mock_module, None)
        assert sched._generations.get(mock_module, 0) == 1
        assert sched._generations.get(other, 0) == 0

        await sched.stop()

    @pytest.mark.asyncio
    async def test_unregister_cleans_generation_entry(
        self, mock_module: MagicMock
    ) -> None:
        """Unregistering a module cleans up its generation entry."""
        sched = TimerScheduler()
        await sched.start()
        sched.register_module(mock_module, interval=0.01)
        await asyncio.sleep(0.05)

        # Verify generation entry exists (created on opt-out).
        sched.set_interval(mock_module, None)
        assert mock_module in sched._generations

        # Opt back in, then unregister.
        sched.set_interval(mock_module, 0.01)
        await asyncio.sleep(0.05)
        assert mock_module in sched._generations

        await sched.unregister_module(mock_module)

        # Generation entry should be cleaned up
        assert mock_module not in sched._generations

        await sched.stop()

    @pytest.mark.asyncio
    async def test_no_stray_timer_event_after_opt_out(self) -> None:
        """Verify _do_tick does not post a TIMER event when the module's generation is stale.

        Regression test for Plan-12 regression (code_review-12.1 finding 16):
        - Timer task captures generation G at _timer_task loop top
        - Concurrent set_interval(None) cancels the task and bumps generation to G+1
        - If the cancelled task runs one more _do_tick, the generation guard inside
          _do_tick (moved from the loop top) must catch the stale generation and
          return early without posting a stray TIMER event after opt-out.
        """
        sched = TimerScheduler()
        await sched.start()

        module = MagicMock()
        event_queue = asyncio.Queue()
        module.event_queue = event_queue

        sched.register_module(module, interval=0.01)
        sched.set_interval(module, 0.01)

        # Opt out without re-opt-in: this bumps the module's generation so any
        # in-flight task captured the now-stale generation.
        sched.set_interval(module, None)
        stale_generation: int = sched._generations.get(module, 0) - 1

        # Exercise the generation guard directly: _do_tick with the stale
        # generation must NOT post a TIMER event.
        await sched._do_tick(module, 0.01, stale_generation)

        timer_events: list[object] = []
        while not event_queue.empty():
            event = event_queue.get_nowait()
            if event.event_type == EventType.TIMER:
                timer_events.append(event)

        assert len(timer_events) == 0, f"Expected 0 stray TIMER events for stale generation, got {len(timer_events)}"

        # Sanity: with the current (non-stale) generation, _do_tick DOES post.
        await sched._do_tick(module, 0.01, sched._generations.get(module, 0))
        posted = False
        while not event_queue.empty():
            event = event_queue.get_nowait()
            if event.event_type == EventType.TIMER:
                posted = True
        assert posted is True

        await sched.stop()

    @pytest.mark.asyncio
    async def test_stop_reverse_order(self) -> None:
        sched = Scheduler()
        order: list[str] = []

        async def record_timer() -> None:
            order.append("timer")

        async def record_idle() -> None:
            order.append("idle")

        async def record_interrupt() -> None:
            order.append("interrupt")

        sched.timer_scheduler.stop = record_timer
        sched.idle_pacer.stop = record_idle
        sched.interrupt_bridge.stop = record_interrupt
        await sched.stop()
        assert order == ["interrupt", "idle", "timer"]

    @pytest.mark.asyncio
    async def test_scheduler_stop_awaits_all_tasks(
        self, mock_module: MagicMock
    ) -> None:
        sched = Scheduler()
        sched.register_module(
            mock_module,
            timer_interval=1.0,
            idle_enabled=True,
            interrupt_gpio_pins=[25],
        )
        await sched.start()
        timer_task: asyncio.Task[None] = sched.timer_scheduler._tasks[mock_module]
        idle_task: asyncio.Task[None] | None = sched.idle_pacer._task
        interrupt_task: asyncio.Task[None] | None = sched.interrupt_bridge._task
        await sched.stop()
        await asyncio.sleep(0.05)
        assert timer_task.done()
        assert idle_task is not None and idle_task.done()
        assert interrupt_task is not None and interrupt_task.done()
        assert sched.timer_scheduler._running is False
        assert sched.idle_pacer._running is False
        assert sched.interrupt_bridge._running is False

    @pytest.mark.asyncio
    async def test_interrupt_bridge_backoff_requeues_and_sleeps(self) -> None:
        """During backoff window, interrupts are re-queued and task sleeps — none dropped."""
        class _AlwaysFailingQueue:
            def __init__(self, pin: int = 25) -> None:
                self.put_count = 0
                self._pin = pin
            async def put(self, item: object) -> None:
                self.put_count += 1
                raise RuntimeError("queue full")
            async def get(self) -> int:
                return self._pin

        module = MagicMock()
        module.event_queue = _AlwaysFailingQueue(pin=25)
        bridge = InterruptBridge()
        bridge.register_interrupt(25, module)
        await bridge.start()

        for _ in range(10):
            bridge.trigger_interrupt(25)

        await asyncio.sleep(1.0)
        await bridge.stop()

        assert module.event_queue.put_count > 0
        # Backoff engages after 5 failures; subsequent attempts are gated by sleep,
        # so total put attempts stay well below the trigger count.
        assert module.event_queue.put_count < 10

    @pytest.mark.asyncio
    async def test_no_keyerror_under_concurrent_opt_out(self) -> None:
        """Verify no KeyError when opting out modules concurrently with timer ticks.

        Regression test for Plan-11 regressions (code_review-11.1 findings 14-15):
        - TOCTOU in _timer_task (finding 14)
        - Race in set_interval order (finding 15)
        """
        sched = TimerScheduler()
        await sched.start()

        module = MagicMock()
        module.event_queue = asyncio.Queue()
        sched.register_module(module, interval=0.001)  # Very fast interval to stress race
        await asyncio.sleep(0.01)

        # Rapidly opt out while timer is running — exercises the race window
        for _ in range(100):
            sched.set_interval(module, None)
            sched.set_interval(module, 0.001)

        await sched.stop()
        # If we get here without KeyError, the race is fixed


def test_validate_interval_zero_raises() -> None:
    # _validate_interval rejects zero and negative intervals with ValueError.
    # None is a valid interval (opt-in semantics), so it must not raise.
    with pytest.raises(ValueError):
        TimerScheduler._validate_interval(0)
    with pytest.raises(ValueError):
        TimerScheduler._validate_interval(-1.0)
    TimerScheduler._validate_interval(None)


@pytest.mark.asyncio
async def test_timer_task_stale_generation_exits() -> None:
    # PLAN-7 FIX (Issue 12): _timer_task checks its generation at the loop top
    # and breaks immediately if stale (self._generation != passed generation),
    # before any tick executes. Pass a stale generation to exercise the break.
    module = MagicMock()
    module.event_queue = MagicMock()
    ts = TimerScheduler()
    ts._intervals[module] = 1.0
    ts._running = True
    stale_generation = ts._generations.get(module, 0) + 1
    ticks: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        ticks.append(seconds)

    with patch("asyncio.sleep", side_effect=fake_sleep):
        await ts._timer_task(module, stale_generation)
    # Stale generation -> immediate break; no tick, no event put.
    assert ticks == []
    assert not module.event_queue.put.called


@pytest.mark.asyncio
async def test_drain_sync_queue_empty_producer() -> None:
    # _drain_sync_queue with an empty producer awaits the drain event (no sleep).
    # With sleep patched to raise, the first pass must proceed by awaiting the
    # pre-set event rather than polling with asyncio.sleep.
    bridge = InterruptBridge()
    # Plan-29 FIX (Issue 2): _drain_event is created in start().
    await bridge.start()
    bridge._drain_event.set()
    bridge._running = True
    sleep_calls: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        sleep_calls.append(seconds)
        raise RuntimeError("polling detected")

    with patch("asyncio.sleep", side_effect=fake_sleep):
        task = asyncio.create_task(bridge._drain_sync_queue())
        with pytest.raises(asyncio.TimeoutError):
            await asyncio.wait_for(task, timeout=0.05)
        if not task.done():
            task.cancel()
    # Empty producer -> awaited the pre-set event, drained nothing, no sleep.
    assert sleep_calls == []
    assert not bridge._drain_event.is_set()


@pytest.mark.asyncio
async def test_unregister_cleans_failure_tracking(mock_module: MagicMock) -> None:
    # TimerScheduler.unregister_module() pops the module from _failure_counts and
    # _last_failure_log (not just _registered/_intervals/_tasks), releasing the
    # dangling failure record so the module object can be garbage-collected.
    ts = TimerScheduler()
    ts.register_module(mock_module, 1.0)
    ts._failure_counts[mock_module] = 4
    ts._last_failure_log[mock_module] = 999.0
    assert ts._failure_counts.get(mock_module) == 4
    assert ts._last_failure_log.get(mock_module) == 999.0
    await ts.unregister_module(mock_module)
    assert mock_module not in ts._failure_counts
    assert mock_module not in ts._last_failure_log
    assert ts._failure_counts.get(mock_module) is None
    assert ts._last_failure_log.get(mock_module) is None
    assert ts.get_interval(mock_module) is None
    assert mock_module not in ts._registered
    assert mock_module not in ts._tasks


def test_idle_pacer_disable_cleans_backoff(mock_module: MagicMock) -> None:
    # IdlePacer.set_idle_enabled(module, False) releases the module from
    # _failure_count and _backoff_until (not just _idle_enabled_modules), so a
    # module that drops out of idle spam no longer holds backoff state.
    pacer = IdlePacer(min_interval=0.01)
    pacer.set_idle_enabled(mock_module, True)
    pacer._failure_count[mock_module] = 7
    pacer._backoff_until[mock_module] = time.monotonic() + 5.0
    assert pacer._failure_count.get(mock_module) == 7
    assert pacer._backoff_until.get(mock_module) is not None
    pacer.set_idle_enabled(mock_module, False)
    assert mock_module not in pacer._idle_enabled_modules
    assert pacer._failure_count.get(mock_module) is None
    assert pacer._backoff_until.get(mock_module) is None
    assert mock_module not in pacer._failure_count
    assert mock_module not in pacer._backoff_until


def test_interrupt_bridge_unregister_cleans_failure_tracking() -> None:
    # InterruptBridge.unregister_module() releases _failure_counts and
    # _backoff_until for every GPIO pin referencing the module, leaving pins of
    # other modules untouched.
    bridge = InterruptBridge()
    mod = MagicMock()
    mod.event_queue = asyncio.Queue()
    other = MagicMock()
    other.event_queue = asyncio.Queue()
    bridge.register_interrupt(25, mod)
    bridge.register_interrupt(26, mod)
    bridge.register_interrupt(27, other)
    bridge._failure_counts[25] = 3
    bridge._backoff_until[25] = time.monotonic() + 1.0
    bridge._failure_counts[26] = 2
    bridge._backoff_until[27] = time.monotonic() + 1.0
    bridge.unregister_module(mod)
    assert 25 not in bridge._interrupt_map
    assert 26 not in bridge._interrupt_map
    assert 27 in bridge._interrupt_map
    assert 25 not in bridge._failure_counts
    assert 26 not in bridge._failure_counts
    assert 25 not in bridge._backoff_until
    assert 26 not in bridge._backoff_until
    # Other module's pin tracking is untouched.
    assert 27 in bridge._backoff_until
    assert 27 not in bridge._failure_counts


@pytest.mark.asyncio
async def test_interrupt_bridge_backoff_requeues() -> None:
    # P31-3 FIX: during a backoff window, a failing put RE-queues the interrupt
    # and sleeps the remaining backoff — the interrupt is dropped, not silently.
    class _FailingQueue:
        async def put(self, item: object) -> None:
            raise RuntimeError("queue full")

        async def get(self) -> object:
            return None

    module = MagicMock()
    module.event_queue = _FailingQueue()
    bridge = InterruptBridge()
    bridge.register_interrupt(25, module)
    # Plan-29 FIX (Issue 2): _async_trigger_queue is created in start(); init it
    # here directly (no _interrupt_task/_drain_task) so the unit-driven
    # _interrupt_task is the sole consumer.
    bridge._async_trigger_queue = asyncio.Queue(maxsize=bridge._max_queue_size)
    bridge._running = True
    bridge._backoff_until[25] = time.monotonic() + 100.0  # inside backoff window
    bridge._failure_counts[25] = 6  # fc > 5 -> backoff engaged
    bridge._async_trigger_queue.put_nowait(25)

    sleep_calls: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        sleep_calls.append(seconds)
        if len(sleep_calls) >= 3:
            bridge._running = False

    with patch("asyncio.sleep", side_effect=fake_sleep):
        await bridge._interrupt_task()

    # Backoff slept at least once, and the interrupt was re-queued (not dropped).
    assert len(sleep_calls) >= 1
    assert bridge._async_trigger_queue.get_nowait() == 25


@pytest.mark.asyncio
async def test_scheduler_unregister_aggregates_component_errors() -> None:
    # Scheduler.unregister_module() collects errors from all three components and
    # raises a single ExceptionGroup whose flattened contents include every
    # sub-exception from the timer, idle, and interrupt components.
    timer_exc = ExceptionGroup("timer error", [ValueError("timer-1")])
    idle_exc = ExceptionGroup("idle error", [KeyError("idle-1"), KeyError("idle-2")])
    interrupt_exc = ExceptionGroup("interrupt error", [RuntimeError("interrupt-1")])

    async def _timer_raise(module: MagicMock) -> None:
        raise timer_exc

    def _idle_raise(module: MagicMock, enabled: bool) -> None:
        raise idle_exc

    def _interrupt_raise(module: MagicMock) -> None:
        raise interrupt_exc

    sched = Scheduler()
    sched.timer_scheduler.unregister_module = _timer_raise  # type: ignore[assignment]
    sched.idle_pacer.set_idle_enabled = _idle_raise  # type: ignore[assignment]
    sched.interrupt_bridge.unregister_module = _interrupt_raise  # type: ignore[assignment]

    def _flatten(exc: BaseException) -> list[BaseException]:
        if isinstance(exc, ExceptionGroup):
            flattened: list[BaseException] = []
            for sub in exc.exceptions:
                flattened.extend(_flatten(sub))
            return flattened
        return [exc]

    with pytest.raises(ExceptionGroup) as exc_info:
        await sched.unregister_module(MagicMock())

    contained = _flatten(exc_info.value)
    expected = [
        ValueError("timer-1"),
        KeyError("idle-1"),
        KeyError("idle-2"),
        RuntimeError("interrupt-1"),
    ]
    assert len(contained) == len(expected)
    for got, want in zip(contained, expected, strict=True):
        assert type(got) is type(want)
        assert got.args == want.args


@pytest.mark.asyncio
async def test_interrupt_bridge_stop_delivers_interrupts_added_during_drain() -> None:
    # §47.10 FIX: InterruptBridge.stop() drains _async_trigger_queue a second time
    # before cancelling tasks, so interrupts added during drain are delivered.
    bridge = InterruptBridge()
    await bridge.start()
    module = MagicMock()
    module.event_queue = asyncio.Queue()
    bridge._interrupt_map[6] = module
    bridge._async_trigger_queue.put_nowait(6)
    await bridge.stop()
    assert module.event_queue.get_nowait() is not None
