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

"""Deterministic verification of Plan-20 Fix Issue 5 in rfm9x_sx127x_module.py.

Issue 5: ``wait_for_event()`` guards the replay-check + waiter-registration with a
per-event-type ``aiologic.Lock`` so the check-and-register is atomic across
asyncio tasks. The observable contract:
  - replay branch returns a pre-buffered matching event immediately,
  - timeout branch returns ``None`` and removes its waiter (no leak),
  - a matching event arriving after waiter registration is received,
  - the per-event-type lock registry is keyed by ``EventType`` (atomic guard).
"""


import pytest

from pi_lora.drivers.rfm9x_sx127x_modes import StateBits
from pi_lora.drivers.rfm9x_sx127x_module import Rfm9xSx127xModule
from pi_lora.drivers.rfm9x_sx127x_radio_instance import RadioInstanceConfig
from pi_lora.framework.events import (
    CommandEvent,
    EventType,
    ModuleEvent,
    StateChangeEvent,
    StopMode,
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


@pytest.mark.asyncio
async def test_wait_for_event_replays_buffered() -> None:
    """The replay branch returns a pre-buffered matching event immediately."""
    module = Rfm9xSx127xModule(_make_radio_config(), StateBits.FSK_OOK_SLEEP)
    pre_buffered = ModuleEvent(
        event_type=EventType.STATE_CHANGE,
        payload=StateChangeEvent(new_state=StateBits.UNKNOWN_STATE, reason="replay"),
    )
    module._event_buffer[EventType.STATE_CHANGE].append(pre_buffered)
    result = await module.wait_for_event(
        EventType.STATE_CHANGE, predicate=lambda event: True, timeout=5.0
    )
    assert result is pre_buffered


@pytest.mark.asyncio
async def test_wait_for_event_timeout_returns_none() -> None:
    """Timeout with no match returns None and leaves no waiter behind."""
    module = Rfm9xSx127xModule(_make_radio_config(), StateBits.FSK_OOK_SLEEP)
    result = await module.wait_for_event(
        EventType.COMMAND, predicate=None, timeout=0.01
    )
    assert result is None
    assert module._event_waiters[EventType.COMMAND] == []


@pytest.mark.asyncio
async def test_wait_for_event_atomic_lock_per_event_type() -> None:
    """Each EventType gets its own aiologic.Lock on first use (Issue 5).

    The registry is a ``defaultdict(Lock)`` so the per-type lock is created
    lazily on first ``wait_for_event`` access; the guard is atomic because the
    check-and-register runs inside the ``async with`` over that lock.
    """
    from aiologic import Lock as _Lock

    module = Rfm9xSx127xModule(_make_radio_config(), StateBits.FSK_OOK_SLEEP)
    await module.wait_for_event(EventType.COMMAND, predicate=None, timeout=0.01)
    lock_cmd = module._waiter_registration_locks[EventType.COMMAND]
    assert isinstance(lock_cmd, _Lock)
    lock_sc = module._waiter_registration_locks[EventType.STATE_CHANGE]
    assert isinstance(lock_sc, _Lock)
    assert lock_cmd is not lock_sc


@pytest.mark.asyncio
async def test_wait_for_event_receives_matching_event() -> None:
    """A matching event arriving after waiter registration is received."""
    module = Rfm9xSx127xModule(_make_radio_config(), StateBits.FSK_OOK_SLEEP)
    await module.start_event_loop()

    module.event_queue.put_nowait(
        ModuleEvent(
            event_type=EventType.COMMAND,
            payload=CommandEvent(command="target"),
        )
    )
    result = await module.wait_for_event(
        EventType.COMMAND,
        predicate=lambda event: event.payload is not None
        and event.payload.command == "target",
        timeout=5.0,
    )
    assert result is not None
    assert result.payload.command == "target"

    await module.stop_event_loop(StopMode.DRAIN)


@pytest.mark.asyncio
async def test_wait_for_event_multiple_waiters_all_receive() -> None:
    """Two waiters on the same type both receive the matching event."""
    module = Rfm9xSx127xModule(_make_radio_config(), StateBits.FSK_OOK_SLEEP)
    await module.start_event_loop()

    module.event_queue.put_nowait(
        ModuleEvent(
            event_type=EventType.COMMAND,
            payload=CommandEvent(command="shared"),
        )
    )
    first = await module.wait_for_event(
        EventType.COMMAND,
        predicate=lambda event: event.payload is not None,
        timeout=5.0,
    )
    second = await module.wait_for_event(
        EventType.COMMAND,
        predicate=lambda event: event.payload is not None,
        timeout=5.0,
    )
    assert first is not None
    assert second is not None
    assert first.payload.command == "shared"
    assert second.payload.command == "shared"

    await module.stop_event_loop(StopMode.DRAIN)


@pytest.mark.asyncio
async def test_wait_for_event_predicate_none_matches_all() -> None:
    """A ``None`` predicate matches any buffered event of the type."""
    module = Rfm9xSx127xModule(_make_radio_config(), StateBits.FSK_OOK_SLEEP)
    await module.start_event_loop()

    module.event_queue.put_nowait(
        ModuleEvent(
            event_type=EventType.COMMAND,
            payload=CommandEvent(command="any"),
        )
    )
    result = await module.wait_for_event(
        EventType.COMMAND, predicate=None, timeout=5.0
    )
    assert result is not None
    assert result.payload.command == "any"

    await module.stop_event_loop(StopMode.DRAIN)
