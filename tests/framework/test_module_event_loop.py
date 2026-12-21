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

"""Unit tests for Rfm9xSx127xModule event loop with mock state."""

import asyncio
import importlib
from contextlib import suppress
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from pi_lora.drivers.rfm9x_sx127x_modes import StateBits
from pi_lora.framework.events import (
    EventType,
    InterruptEvent,
    ModuleEvent,
    StateChangeEvent,
    StopMode,
)


def _get_module_class() -> type:
    """Lazily import Rfm9xSx127xModule to avoid circular import at module level."""
    mod = importlib.import_module("pi_lora.drivers.rfm9x_sx127x_module")
    return mod.Rfm9xSx127xModule


@pytest.fixture
def mock_radio_config() -> MagicMock:
    """Create a mock RadioInstanceConfig for tests."""
    config = MagicMock()
    config.spi_device_id = 0
    config.ce_number = 0
    config.osc_freq_hz = 868000000
    return config


@pytest.fixture
def module(mock_radio_config: MagicMock) -> Any:
    """Create a fresh Rfm9xSx127xModule instance.

    Start in a settled non-UNKNOWN state so the startup auto-transition
    (UNKNOWN_STATE -> RESET_STATE, exercised separately in
    test_rfm9x_sx127x_module.py) does not queue an incidental STATE_CHANGE event
    that would shift the queue or replace the mock_state spy during dispatch tests.
    """
    Rfm9xSx127xModule = _get_module_class()
    return Rfm9xSx127xModule(radio_config=mock_radio_config, state=StateBits.FSK_OOK_SLEEP)


@pytest.fixture
def mock_state(module: Any) -> AsyncMock:
    """Replace current_state_instance with an AsyncMock."""
    mock = AsyncMock()
    module.current_state_instance = mock  # type: ignore[attr-defined]
    return mock


class TestEventLoopStartStop:
    """Verify event loop start/stop behavior."""

    @pytest.mark.asyncio
    async def test_start_event_loop_creates_task(self, module: Any) -> None:
        await module.start_event_loop()
        assert module.event_loop_task is not None

    @pytest.mark.asyncio
    async def test_stop_drain_cancels_task(
        self, module: Any, mock_state: AsyncMock
    ) -> None:
        await module.start_event_loop()
        await module.stop_event_loop(StopMode.DRAIN)
        assert module.event_loop_task.done()

    @pytest.mark.asyncio
    async def test_stop_cancel_all_cancels_task(
        self, module: Any, mock_state: AsyncMock
    ) -> None:
        await module.start_event_loop()
        await module.stop_event_loop(StopMode.CANCEL_ALL)
        assert module.event_loop_task.done()

    @pytest.mark.asyncio
    async def test_stop_pause_sets_paused(
        self, module: Any
    ) -> None:
        await module.start_event_loop()
        await module.stop_event_loop(StopMode.PAUSE)
        assert module._paused is True


class TestEventQueueProcessing:
    """Verify events are posted and processed sequentially."""

    @pytest.mark.asyncio
    async def test_process_single_event(
        self, module: Any, mock_state: AsyncMock
    ) -> None:
        await module.start_event_loop()
        event = ModuleEvent(event_type=EventType.TIMER)
        await module.event_queue.put(event)

        # Let the loop process it
        await asyncio.sleep(0.1)
        await module.stop_event_loop(StopMode.CANCEL_ALL)

        # Fix #4: TIMER dispatches to on_jiffy(module, blackboard), not on_event.
        mock_state.on_jiffy.assert_called_once_with(module, module._blackboard)

    @pytest.mark.asyncio
    async def test_process_multiple_events_sequentially(
        self, module: Any, mock_state: AsyncMock
    ) -> None:
        await module.start_event_loop()
        events = [
            ModuleEvent(event_type=EventType.TIMER),
            ModuleEvent(event_type=EventType.IDLE),
            ModuleEvent(event_type=EventType.INTERRUPT),
        ]
        for ev in events:
            await module.event_queue.put(ev)

        await asyncio.sleep(0.2)
        await module.stop_event_loop(StopMode.CANCEL_ALL)

        # Fix #4: each event type routes to its dedicated lifecycle hook.
        # INTERRUPT with no InterruptEvent payload is dropped per Plan-32 (§38.3.3).
        mock_state.on_jiffy.assert_called_once_with(module, module._blackboard)
        mock_state.on_idle.assert_called_once_with(module, module._blackboard)
        mock_state.on_interrupt.assert_not_called()


class TestQueueSizeGetter:
    """Verify get_event_queue_size returns correct count."""

    def test_empty_queue(self, module: Any) -> None:
        assert module.get_event_queue_size() == 0

    @pytest.mark.asyncio
    async def test_nonempty_queue(self, module: Any) -> None:
        await module.event_queue.put(ModuleEvent(event_type=EventType.TIMER))
        await module.event_queue.put(ModuleEvent(event_type=EventType.IDLE))
        assert module.get_event_queue_size() == 2


class TestIdentitySetters:
    """Verify identity getters return config values."""

    def test_get_spi_device_id(self, module: Any, mock_radio_config: MagicMock) -> None:
        mock_radio_config.spi_device_id = 1
        assert module.get_spi_device_id() == 1

    def test_get_ce_number(self, module: Any, mock_radio_config: MagicMock) -> None:
        mock_radio_config.ce_number = 0
        assert module.get_ce_number() == 0


class TestPauseResume:
    """Verify pause/resume preserves queue."""

    @pytest.mark.asyncio
    async def test_pause_preserves_queue(
        self, module: Any
    ) -> None:
        await module.start_event_loop()
        event = ModuleEvent(event_type=EventType.TIMER)
        await module.event_queue.put(event)

        await module.stop_event_loop(StopMode.PAUSE)
        assert module._paused is True
        assert module.get_event_queue_size() == 1

    @pytest.mark.asyncio
    async def test_resume_after_pause(
        self, module: Any, mock_state: AsyncMock
    ) -> None:
        await module.start_event_loop()
        event = ModuleEvent(event_type=EventType.TIMER)
        await module.event_queue.put(event)

        await module.stop_event_loop(StopMode.PAUSE)
        await module.start_event_loop()  # Resume
        assert module._paused is False

        await asyncio.sleep(0.1)
        await module.stop_event_loop(StopMode.CANCEL_ALL)

        # Fix #4: TIMER dispatches to on_jiffy(module, blackboard), not on_event.
        mock_state.on_jiffy.assert_called_once_with(module, module._blackboard)


class TestEventWaiters:
    """Verify wait_for_event predicate matching, timeout, race conditions, cleanup."""

    @pytest.mark.asyncio
    async def test_wait_for_event_matches_predicate(
        self, module: Any, mock_state: AsyncMock
    ) -> None:
        await module.start_event_loop()
        new_state = StateBits.FSK_OOK_SLEEP
        payload = ModuleEvent(
            event_type=EventType.STATE_CHANGE,
            payload=StateChangeEvent(new_state=new_state, reason="test"),
        )
        await module.event_queue.put(payload)

        def pred(ev: ModuleEvent[Any]) -> bool:
            return ev.event_type == EventType.STATE_CHANGE

        result = await module.wait_for_event(
            event_type=EventType.STATE_CHANGE, predicate=pred, timeout=1.0
        )
        await module.stop_event_loop(StopMode.CANCEL_ALL)

        assert result is not None
        assert result.event_type == EventType.STATE_CHANGE

    @pytest.mark.asyncio
    async def test_wait_for_event_timeout(
        self, module: Any
    ) -> None:
        result = await module.wait_for_event(
            event_type=EventType.TIMER, timeout=0.05
        )
        assert result is None

    @pytest.mark.asyncio
    async def test_wait_for_event_race_condition(
        self, module: Any, mock_state: AsyncMock
    ) -> None:
        await module.start_event_loop()

        async def collector(idx: int) -> ModuleEvent[Any] | None:
            ev = ModuleEvent(
                event_type=EventType.STATE_CHANGE,
                payload=StateChangeEvent(new_state=StateBits.FSK_OOK_SLEEP, reason=f"idx-{idx}"),
            )
            await module.event_queue.put(ev)
            return await module.wait_for_event(
                event_type=EventType.STATE_CHANGE, timeout=1.0
            )

        tasks = [asyncio.create_task(collector(i)) for i in range(5)]
        await asyncio.gather(*tasks)
        await module.stop_event_loop(StopMode.CANCEL_ALL)

        for res in tasks:
            assert res.result() is not None

    @pytest.mark.asyncio
    async def test_wait_for_event_waiter_cleanup(
        self, module: Any
    ) -> None:
        waiter_list = module._event_waiters.get(EventType.TIMER, [])
        assert len(waiter_list) == 0

        await module.wait_for_event(event_type=EventType.TIMER, timeout=0.05)

        waiter_list_after = module._event_waiters.get(EventType.TIMER, [])
        assert len(waiter_list_after) == 0


class TestStateTransitions:
    """Verify state transition logging and ResetState stubs."""

    def test_state_transition_logs(
        self, module: Any, capfd: pytest.CaptureFixture
    ) -> None:
        import logging
        from io import StringIO

        stream = StringIO()
        handler = logging.StreamHandler(stream)
        handler.setLevel(logging.INFO)
        modes_logger = logging.getLogger("pi_lora.drivers.rfm9x_sx127x_modes")
        orig_level = modes_logger.level
        modes_logger.setLevel(logging.INFO)
        modes_logger.addHandler(handler)

        module.set_current_state(StateBits.FSK_OOK_SLEEP)

        output = stream.getvalue()
        modes_logger.removeHandler(handler)
        modes_logger.setLevel(orig_level)
        assert "Entering" in output or "Exiting" in output

    @pytest.mark.asyncio
    async def test_reset_state_handler_stubs(self) -> None:
        from unittest.mock import MagicMock

        from pi_lora.drivers.rfm9x_sx127x_modes import ResetState
        from pi_lora.framework.events import ModuleEvent

        rs = ResetState()
        module = MagicMock()

        # on_event is a no-op by design (event loop must survive dispatch into RESET_STATE)
        await rs.on_event(ModuleEvent(event_type=EventType.TIMER), module, module._blackboard)

        with pytest.raises(NotImplementedError):
            await rs.on_jiffy(module, module._blackboard)

        with pytest.raises(NotImplementedError):
            await rs.on_idle(module, module._blackboard)

        with pytest.raises(NotImplementedError):
            await rs.on_interrupt(gpio_pin=0, module=module, blackboard=module._blackboard)


class TestEventBuffer:
    """Verify event buffer bounded capacity and reader API."""

    def test_event_buffer_bounded(self, module: Any) -> None:
        for i in range(1500):
            module._event_buffer[EventType.TIMER].append(
                ModuleEvent(event_type=EventType.TIMER, timestamp=float(i))
            )
        assert len(module._event_buffer[EventType.TIMER]) == 1000

    def test_event_buffer_reader_api(self, module: Any) -> None:
        for i in range(5):
            module._event_buffer[EventType.IDLE].append(
                ModuleEvent(event_type=EventType.IDLE, timestamp=float(i))
            )

        drained = module.drain_events(EventType.IDLE)
        assert len(drained) == 5
        assert len(module._event_buffer[EventType.IDLE]) == 0

        for i in range(3):
            module._event_buffer[EventType.COMMAND].append(
                ModuleEvent(event_type=EventType.COMMAND, timestamp=float(i))
            )

        history = module.get_event_history(EventType.COMMAND, limit=2)
        assert len(history) == 2

        last = module.get_last_event(EventType.COMMAND)
        assert last is not None
        assert last.timestamp == 2.0

        empty_last = module.get_last_event(EventType.TIMER)
        assert empty_last is None


class TestScopeLimitations:
    """Verify unimplemented event types are noops on mock state."""

    @pytest.mark.asyncio
    async def test_unimplemented_event_types_are_noops(
        self, module: Any, mock_state: AsyncMock
    ) -> None:
        initial_state = module.get_current_state_name()

        await module.start_event_loop()
        events = [
            ModuleEvent(event_type=EventType.TIMER),
            ModuleEvent(event_type=EventType.IDLE),
            ModuleEvent(event_type=EventType.INTERRUPT),
            ModuleEvent(event_type=EventType.COMMAND),
        ]
        for ev in events:
            await module.event_queue.put(ev)

        await asyncio.sleep(0.15)
        await module.stop_event_loop(StopMode.CANCEL_ALL)

        final_state = module.get_current_state_name()
        assert initial_state == final_state


class TestDispatch:
    """Fix #4 dispatch: _event_loop routes each event type to its lifecycle hook."""

    @pytest.mark.asyncio
    async def test_timer_dispatches_on_jiffy(
        self, module: Any, mock_state: AsyncMock
    ) -> None:
        await module.start_event_loop()
        event = ModuleEvent(event_type=EventType.TIMER)
        await module.event_queue.put(event)

        await asyncio.sleep(0.1)
        await module.stop_event_loop(StopMode.CANCEL_ALL)

        # Fix #4: TIMER -> on_jiffy(module, blackboard); on_event is not used.
        mock_state.on_jiffy.assert_called_once_with(module, module._blackboard)
        mock_state.on_event.assert_not_called()

    @pytest.mark.asyncio
    async def test_idle_dispatches_on_idle(
        self, module: Any, mock_state: AsyncMock
    ) -> None:
        await module.start_event_loop()
        event = ModuleEvent(event_type=EventType.IDLE)
        await module.event_queue.put(event)

        await asyncio.sleep(0.1)
        await module.stop_event_loop(StopMode.CANCEL_ALL)

        # Fix #4: IDLE -> on_idle(module, blackboard).
        mock_state.on_idle.assert_called_once_with(module, module._blackboard)
        mock_state.on_event.assert_not_called()

    @pytest.mark.asyncio
    async def test_interrupt_dispatches_on_interrupt_with_gpio_pin(
        self, module: Any, mock_state: AsyncMock
    ) -> None:
        await module.start_event_loop()
        event = ModuleEvent(
            event_type=EventType.INTERRUPT,
            payload=InterruptEvent(gpio_pin=27),
        )
        await module.event_queue.put(event)

        await asyncio.sleep(0.1)
        await module.stop_event_loop(StopMode.CANCEL_ALL)

        # Fix #4: INTERRUPT -> on_interrupt(gpio_pin, module, blackboard); gpio_pin
        # is extracted from the InterruptEvent payload.
        mock_state.on_interrupt.assert_called_once_with(
            27, module, module._blackboard
        )
        mock_state.on_event.assert_not_called()

    @pytest.mark.asyncio
    async def test_interrupt_without_payload_skips_dispatch(
        self, module: Any, mock_state: AsyncMock
    ) -> None:
        await module.start_event_loop()
        event = ModuleEvent(event_type=EventType.INTERRUPT)
        await module.event_queue.put(event)

        await asyncio.sleep(0.1)
        await module.stop_event_loop(StopMode.CANCEL_ALL)

        # No InterruptEvent payload -> dispatch dropped per Plan-32 (§38.3.3);
        # gpio_pin is NOT defaulted to 0, so on_interrupt is not called.
        mock_state.on_interrupt.assert_not_called()

    @pytest.mark.asyncio
    async def test_state_change_routes_to_set_current_state_not_on_event(
        self, module: Any, mock_state: AsyncMock
    ) -> None:
        await module.start_event_loop()
        event = ModuleEvent(
            event_type=EventType.STATE_CHANGE,
            payload=StateChangeEvent(
                new_state=StateBits.LORA_SLEEP, reason="test"
            ),
        )
        await module.event_queue.put(event)

        await asyncio.sleep(0.1)
        await module.stop_event_loop(StopMode.CANCEL_ALL)

        # Fix #4: STATE_CHANGE is handled by set_current_state() at module level;
        # the mode's on_event() is never invoked on the mock_state spy (the state
        # is replaced by the real LoraSleepState before any dispatch).
        mock_state.on_event.assert_not_called()
        assert module.get_current_state_name() == "LoraSleepState"

    @pytest.mark.asyncio
    async def test_command_dispatches_on_event(
        self, module: Any, mock_state: AsyncMock
    ) -> None:
        await module.start_event_loop()
        event = ModuleEvent(event_type=EventType.COMMAND)
        await module.event_queue.put(event)

        await asyncio.sleep(0.1)
        await module.stop_event_loop(StopMode.CANCEL_ALL)

        # Fix #4: COMMAND falls into the generic branch -> on_event(event, ...).
        mock_state.on_event.assert_called_once_with(
            event, module, module._blackboard
        )


class TestEventQueueDrain:
    """Verify drain_event_queue removes specific event types, FIFO order, and preserves the remainder."""

    def test_drain_timer_events(self, module: Any) -> None:
        module.event_queue.put_nowait(ModuleEvent(event_type=EventType.TIMER))
        module.event_queue.put_nowait(ModuleEvent(event_type=EventType.IDLE))
        module.event_queue.put_nowait(ModuleEvent(event_type=EventType.TIMER))
        module.event_queue.put_nowait(ModuleEvent(event_type=EventType.COMMAND))

        drained = module._drain_event_queue(EventType.TIMER)

        assert len(drained) == 2
        assert all(ev.event_type == EventType.TIMER for ev in drained)

        remaining = module._drain_event_queue(EventType.COMMAND)
        assert len(remaining) == 1

        remaining_idle = module._drain_event_queue(EventType.IDLE)
        assert len(remaining_idle) == 1
        assert module.get_event_queue_size() == 0

    def test_drain_idle_events(self, module: Any) -> None:
        module.event_queue.put_nowait(ModuleEvent(event_type=EventType.IDLE))
        module.event_queue.put_nowait(ModuleEvent(event_type=EventType.TIMER))
        module.event_queue.put_nowait(ModuleEvent(event_type=EventType.IDLE))

        drained = module._drain_event_queue(EventType.IDLE)

        assert len(drained) == 2
        assert all(ev.event_type == EventType.IDLE for ev in drained)

        drained_timer = module._drain_event_queue(EventType.TIMER)
        assert len(drained_timer) == 1
        assert drained_timer[0].event_type == EventType.TIMER
        assert module.get_event_queue_size() == 0

    def test_drain_empty_queue(self, module: Any) -> None:
        drained = module._drain_event_queue(EventType.TIMER)
        assert drained == []
        assert module.get_event_queue_size() == 0

    def test_drain_no_matching_events(self, module: Any) -> None:
        module.event_queue.put_nowait(ModuleEvent(event_type=EventType.COMMAND))

        drained = module._drain_event_queue(EventType.TIMER)

        assert drained == []
        assert module.get_event_queue_size() == 1

    @pytest.mark.asyncio
    async def test_drain_event_queue_from_event_loop_thread_works(
        self, module: Any
    ) -> None:
        # When the running coroutine IS the event loop task, the drain works.
        module.event_queue.put_nowait(ModuleEvent(event_type=EventType.TIMER))
        module.event_queue.put_nowait(ModuleEvent(event_type=EventType.IDLE))
        module.event_loop_task = asyncio.current_task()
        assert module.event_loop_task is not None
        drained = module._drain_event_queue(EventType.TIMER)
        assert len(drained) == 1
        assert drained[0].event_type == EventType.TIMER
        assert module.get_event_queue_size() == 1

    @pytest.mark.asyncio
    async def test_drain_event_queue_from_different_task_same_thread_works(
        self, module: Any
    ) -> None:
        """Verify _drain_event_queue allows calls from different asyncio task in same thread.

        This is the production scenario: Scheduler task calls module._drain_event_queue()
        while module's event loop runs in a different task on the same thread.
        """
        module.event_queue.put_nowait(ModuleEvent(event_type=EventType.TIMER))
        module.event_queue.put_nowait(ModuleEvent(event_type=EventType.IDLE))

        # Simulate event loop running in a different task on same thread
        module.event_loop_task = asyncio.create_task(asyncio.sleep(10))
        await asyncio.sleep(0)  # Let task start
        try:
            # This should NOT raise — same thread, different task
            drained = module._drain_event_queue(EventType.TIMER)
            assert len(drained) == 1
            assert drained[0].event_type == EventType.TIMER
            assert module.get_event_queue_size() == 1
        finally:
            module.event_loop_task.cancel()
            with suppress(asyncio.CancelledError):
                await module.event_loop_task

    def test_drain_event_queue_cross_thread_raises(self, module: Any) -> None:
        """Verify _drain_event_queue raises when called from a different thread."""
        import threading

        module.event_queue.put_nowait(ModuleEvent(event_type=EventType.TIMER))

        # Simulate event loop running in another thread
        module._event_loop_thread_id = threading.get_ident() + 1  # Different thread ID

        with pytest.raises(
            RuntimeError,
            match="_drain_event_queue called from outside event loop thread",
        ):
            module._drain_event_queue(EventType.TIMER)


class TestSchedulerOptInDrain:
    """Verify Scheduler.set_timer_interval(module, None) drains TIMER and Scheduler.set_idle_enabled(module, False) drains IDLE."""

    @staticmethod
    def _count_in_queue(module: Any, event_type: EventType) -> int:
        drained = module._drain_event_queue(event_type)
        for ev in drained:
            module.event_queue.put_nowait(ev)
        return len(drained)

    @pytest.mark.asyncio
    async def test_set_timer_interval_none_drains_queue(
        self, module: Any
    ) -> None:
        from pi_lora.framework.scheduler import Scheduler

        sched = Scheduler()
        await sched.start()
        sched.register_module(module, timer_interval=1.0)

        await asyncio.sleep(0.15)
        assert self._count_in_queue(module, EventType.TIMER) > 0

        # PLAN-6 FIX: opting out of the timer interval drains pending TIMER events.
        sched.set_timer_interval(module, None)

        assert self._count_in_queue(module, EventType.TIMER) == 0

        await sched.stop()

    @pytest.mark.asyncio
    async def test_set_idle_enabled_false_drains_queue(
        self, module: Any
    ) -> None:
        from pi_lora.framework.scheduler import Scheduler

        sched = Scheduler()
        await sched.start()
        sched.register_module(module, timer_interval=None, idle_enabled=True)

        await asyncio.sleep(0.15)
        assert self._count_in_queue(module, EventType.IDLE) > 0

        # PLAN-6 FIX: disabling idle drains pending IDLE events.
        sched.set_idle_enabled(module, False)

        assert self._count_in_queue(module, EventType.IDLE) == 0

        await sched.stop()


class TestTimerSchedulerRegistrationValidation:
    """Verify set_interval validates module registration (Issue 14)."""

    def test_set_interval_unregistered_raises(self, module: Any) -> None:
        from pi_lora.framework.scheduler import TimerScheduler

        sched = TimerScheduler()
        # Module not registered -> ValueError (fires before the None branch).
        with pytest.raises(ValueError, match="not registered with TimerScheduler"):
            sched.set_interval(module, 1.0)
        # A None interval also raises when the module is unregistered; None passes
        # _validate_interval (only <= 0 raises there), so the not-registered branch
        # is what raises.
        with pytest.raises(ValueError, match="not registered with TimerScheduler"):
            sched.set_interval(module, None)


class TestRapidOptOutOptIn:
    """Verify generation tracking prevents concurrent tasks on rapid opt-out/opt-in (Issue 12)."""

    @pytest.mark.asyncio
    async def test_rapid_opt_out_opt_in_no_concurrent_tasks(self, module: Any) -> None:
        from pi_lora.framework.scheduler import TimerScheduler

        sched = TimerScheduler()
        await sched.start()
        sched.register_module(module, interval=1.0)
        await asyncio.sleep(0.05)  # Let the task start
        assert len(sched._tasks) == 1

        # Rapid opt-out: cancel and pop the running task, awaiting cancellation cleanly.
        old_task = sched._tasks[module]
        sched.set_interval(module, None)
        await asyncio.gather(old_task, return_exceptions=True)
        assert len(sched._tasks) == 0

        # Opt back in: a fresh task is created with the current generation.
        sched.set_interval(module, 2.0)
        assert len(sched._tasks) == 1
        task = sched._tasks[module]
        assert not task.done()

        await sched.stop()

    @pytest.mark.asyncio
    async def test_generation_increment_on_opt_out(self, module: Any) -> None:
        from pi_lora.framework.scheduler import TimerScheduler

        sched = TimerScheduler()
        await sched.start()
        sched.register_module(module, interval=1.0)
        await asyncio.sleep(0.05)

        gen_before = sched._generations.get(module, 0)
        old_task = sched._tasks[module]
        sched.set_interval(module, None)
        await asyncio.gather(old_task, return_exceptions=True)
        assert sched._generations.get(module, 0) == gen_before + 1

        # Opt-in does NOT increment generation (only opt-out does).
        sched.set_interval(module, 2.0)
        assert sched._generations.get(module, 0) == gen_before + 1

        await sched.stop()


class TestInitDoneEvent:
    """Verify INIT_DONE event emission, buffering, and waiter integration."""

    @pytest.mark.asyncio
    async def test_init_done_emitted_on_reset_state_entry(
        self, module: Any
    ) -> None:
        """ResetState.on_entry posts INIT_DONE via blackboard notifier."""
        from pi_lora.drivers.rfm9x_sx127x_modes import StateBits
        from pi_lora.framework.events import EventType, is_init_done_event

        # Transition to RESET_STATE fires ResetState.on_entry() -> INIT_DONE into queue.
        module.set_current_state(StateBits.RESET_STATE)
        await module.start_event_loop()

        # wait_for_event: buffer empty at first await -> waiter mechanism receives it.
        event = await module.wait_for_event(
            EventType.INIT_DONE,
            predicate=lambda e: is_init_done_event(e)
            and e.payload is not None
            and e.payload.success is True,
            timeout=1.0,
        )
        await module.stop_event_loop(StopMode.CANCEL_ALL)

        assert event is not None
        assert event.event_type == EventType.INIT_DONE
        assert is_init_done_event(event)
        assert event.payload is not None
        assert event.payload.final_state == StateBits.RESET_STATE
        assert event.payload.success is True
        assert event.payload.detail == "reset_complete"

    @pytest.mark.asyncio
    async def test_init_done_historical_replay(self, module: Any) -> None:
        """INIT_DONE event is buffered and replayed to late waiters."""
        from pi_lora.drivers.rfm9x_sx127x_modes import StateBits
        from pi_lora.framework.events import EventType, is_init_done_event

        module.set_current_state(StateBits.RESET_STATE)
        await module.start_event_loop()
        await asyncio.sleep(0.05)  # Let the loop buffer the INIT_DONE event
        await module.stop_event_loop(StopMode.CANCEL_ALL)

        # Late waiter replays the buffered INIT_DONE from _event_buffer.
        event = await module.wait_for_event(
            EventType.INIT_DONE,
            predicate=lambda e: is_init_done_event(e) and e.payload is not None,
            timeout=0.1,
        )
        assert event is not None
        assert event.payload is not None
        assert event.payload.final_state == StateBits.RESET_STATE
