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

"""Deterministic verification of Plan-20 Fix Issue 4 in rfm9x_sx127x_module.py.

Issue 4: ``_event_loop()`` dispatches dedicated lifecycle hooks by event type —
TIMER drives ``on_jiffy``, IDLE drives ``on_idle``, INTERRUPT drives
``on_interrupt``, and other events drive ``on_event``. Each dispatch target is a
real coroutine awaited by the loop.

This module also exercises the three ``StopMode`` values (DRAIN/PAUSE/CANCEL_ALL)
and the PAUSE-waiter cleanup introduced alongside Issue 5.
"""

import asyncio

import pytest

from pi_lora.drivers.rfm9x_sx127x_modes import StateBits
from pi_lora.drivers.rfm9x_sx127x_module import Rfm9xSx127xModule
from pi_lora.drivers.rfm9x_sx127x_radio_instance import RadioInstanceConfig
from pi_lora.framework.events import (
    CommandEvent,
    EventType,
    InterruptEvent,
    ModuleEvent,
    StopMode,
    TimerEvent,
)


def _make_radio_config() -> RadioInstanceConfig:
    """Build a minimal test config."""
    return RadioInstanceConfig(
        module_name="LoPi4",
        spi_device_id=0,
        ce_number=0,
        device_name="RFM95W",
        min_radio_freq_hz=800000,
        max_radio_freq_hz=900000,
        osc_freq_hz=32_000_000,
        family_name="RFM9X",
        test_invalid_frequencies_hz=(999999,),
        dio_gpio_mappings=("DIO0:WPi6", "DIO5:WPi5"),
        antenna_type=None,
        antenna_gain_db=None,
    )


class _AsyncMockStub:
    """Record awaited calls so on_jiffy/on_idle/on_interrupt/on_event are tracked."""

    def __init__(self) -> None:
        self.awaited: list[object] = []

    async def __call__(self, *args: object, **kwargs: object) -> None:
        self.awaited.append(args)


def _instrumented_state() -> object:
    """Return a state double whose four dispatch hooks record their awaits."""
    from unittest.mock import MagicMock

    state = MagicMock()
    state.on_jiffy = _AsyncMockStub()
    state.on_idle = _AsyncMockStub()
    state.on_interrupt = _AsyncMockStub()
    state.on_event = _AsyncMockStub()
    return state


@pytest.mark.asyncio
async def test_dispatch_by_event_type() -> None:
    """TIMER->on_jiffy, IDLE->on_idle, INTERRUPT->on_interrupt, COMMAND->on_event."""
    module = Rfm9xSx127xModule(_make_radio_config(), StateBits.FSK_OOK_SLEEP)
    state = _instrumented_state()
    module.current_state_instance = state

    await module.start_event_loop()
    module.event_queue.put_nowait(
        ModuleEvent(event_type=EventType.TIMER, payload=TimerEvent(interval_seconds=1.0))
    )
    module.event_queue.put_nowait(ModuleEvent(event_type=EventType.IDLE, payload=None))
    module.event_queue.put_nowait(
        ModuleEvent(event_type=EventType.INTERRUPT, payload=InterruptEvent(gpio_pin=6))
    )
    module.event_queue.put_nowait(
        ModuleEvent(event_type=EventType.COMMAND, payload=CommandEvent(command="x"))
    )
    await asyncio.sleep(0.3)

    assert state.on_jiffy.awaited  # type: ignore[attr-defined]
    assert state.on_idle.awaited  # type: ignore[attr-defined]
    assert state.on_interrupt.awaited  # type: ignore[attr-defined]
    assert state.on_event.awaited  # type: ignore[attr-defined]

    await module.stop_event_loop(StopMode.DRAIN)


@pytest.mark.asyncio
async def test_pause_mode_preserves_queue() -> None:
    """PAUSE pauses the loop and preserves queued events; resume drains them."""
    module = Rfm9xSx127xModule(_make_radio_config(), StateBits.FSK_OOK_SLEEP)
    await module.start_event_loop()
    await module.stop_event_loop(StopMode.PAUSE)
    assert module._paused is True

    module.event_queue.put_nowait(
        ModuleEvent(event_type=EventType.COMMAND, payload=CommandEvent(command="a"))
    )
    module.event_queue.put_nowait(
        ModuleEvent(event_type=EventType.COMMAND, payload=CommandEvent(command="b"))
    )
    await asyncio.sleep(0.05)
    assert module.event_queue.qsize() == 2

    await module.start_event_loop()
    await asyncio.sleep(0.3)
    assert module.event_queue.qsize() == 0


@pytest.mark.asyncio
async def test_cancel_all_mode_drains_queue() -> None:
    """CANCEL_ALL drains the queue without processing and stops the loop."""
    module = Rfm9xSx127xModule(_make_radio_config(), StateBits.FSK_OOK_SLEEP)
    await module.start_event_loop()
    await module.stop_event_loop(StopMode.PAUSE)
    assert module._paused is True

    module.event_queue.put_nowait(
        ModuleEvent(event_type=EventType.COMMAND, payload=CommandEvent(command="a"))
    )
    module.event_queue.put_nowait(
        ModuleEvent(event_type=EventType.COMMAND, payload=CommandEvent(command="b"))
    )
    await asyncio.sleep(0.02)
    await module.stop_event_loop(StopMode.CANCEL_ALL)
    assert module.event_queue.qsize() == 0


@pytest.mark.asyncio
async def test_drain_mode_processes_remaining_via_on_event() -> None:
    """DRAIN drains remaining queue events through on_event on cancellation."""
    module = Rfm9xSx127xModule(_make_radio_config(), StateBits.FSK_OOK_SLEEP)
    state = _instrumented_state()
    module.current_state_instance = state

    await module.start_event_loop()
    await module.stop_event_loop(StopMode.PAUSE)
    assert module._paused is True

    module.event_queue.put_nowait(
        ModuleEvent(event_type=EventType.COMMAND, payload=CommandEvent(command="a"))
    )
    module.event_queue.put_nowait(
        ModuleEvent(event_type=EventType.COMMAND, payload=CommandEvent(command="b"))
    )
    await asyncio.sleep(0.02)
    await module.stop_event_loop(StopMode.DRAIN)

    assert len(state.on_event.awaited) == 2  # type: ignore[attr-defined]
    assert module.event_queue.qsize() == 0


@pytest.mark.asyncio
async def test_pause_mode_cleans_waiters() -> None:
    """PAUSE cleans pending waiters so they do not hang (Issue 5 cleanup)."""
    module = Rfm9xSx127xModule(_make_radio_config(), StateBits.FSK_OOK_SLEEP)
    await module.start_event_loop()

    # Register a lingering waiter directly, then verify PAUSE cleans it.
    module._event_waiters[EventType.COMMAND].append(_EventWaiterStub())
    assert len(module._event_waiters[EventType.COMMAND]) == 1

    await module.stop_event_loop(StopMode.PAUSE)
    assert module._event_waiters[EventType.COMMAND] == []


class _EventWaiterStub:
    """Minimal waiter shape used to verify PAUSE cleanup."""

    def __init__(self) -> None:
        from asyncio import Event

        self.event = Event()
        self.result = None


@pytest.mark.asyncio
async def test_stop_mode_sets_stop_mode_value() -> None:
    """stop_event_loop records the requested StopMode before acting."""
    module = Rfm9xSx127xModule(_make_radio_config(), StateBits.FSK_OOK_SLEEP)
    await module.stop_event_loop(StopMode.CANCEL_ALL)
    assert module._stop_mode == StopMode.CANCEL_ALL
