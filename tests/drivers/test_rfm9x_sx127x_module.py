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

"""Deterministic verification of ``Rfm9xSx127xModule.wait_for_event`` timeout contract.

Plan-19 Fix 3 changed the catch from builtin ``TimeoutError`` to explicit
``asyncio.TimeoutError``. The observable behaviour is unchanged: when the timeout
elapses with no matching buffered event, ``wait_for_event`` returns ``None``.
The replay branch returns a pre-buffered matching event immediately, with no
timing dependency, which proves the method returns the correct event when one
already matches.
"""

import asyncio
from typing import Any

import pytest

from pi_lora.drivers.rfm9x_sx127x_modes import StateBits
from pi_lora.drivers.rfm9x_sx127x_radio_instance import RadioInstanceConfig
from pi_lora.framework.events import (
    CommandEvent,
    EventType,
    ModuleEvent,
    StateChangeEvent,
    StopMode,
    TimerEvent,
)
from pi_lora.framework.protocols import SchedulerRegistration


@pytest.mark.asyncio
async def test_rfm9x_module_explicit_timeout_error() -> None:
    from pi_lora.drivers.rfm9x_sx127x_module import Rfm9xSx127xModule

    radio_config: RadioInstanceConfig = RadioInstanceConfig(
        module_name="LoPi4", spi_device_id=0, ce_number=0, device_name="RFM95W",
        min_radio_freq_hz=800000, max_radio_freq_hz=900000, osc_freq_hz=32_000_000,
        family_name="RFM9X", test_invalid_frequencies_hz=(999999,),
        dio_gpio_mappings=("DIO0:WPi6", "DIO5:WPi5"), antenna_type=None, antenna_gain_db=None,
    )
    module: Rfm9xSx127xModule = Rfm9xSx127xModule(radio_config, StateBits.UNKNOWN_STATE)

    # Timeout path: empty buffer and nothing sets the waiter event, so the
    # asyncio.TimeoutError fires and the method returns None (Plan-19 Fix 3).
    timeout_result: ModuleEvent[Any] | None = await module.wait_for_event(
        EventType.COMMAND, predicate=None, timeout=0.01
    )
    assert timeout_result is None

    # Replay path: a pre-buffered matching event is returned immediately, with
    # no timing dependency, proving the method returns correctly.
    pre_buffered: ModuleEvent[StateChangeEvent] = ModuleEvent(
        event_type=EventType.STATE_CHANGE,
        payload=StateChangeEvent(new_state=StateBits.UNKNOWN_STATE, reason="replay"),
    )
    module._event_buffer[EventType.STATE_CHANGE].append(pre_buffered)
    replayed: ModuleEvent[Any] | None = await module.wait_for_event(
        EventType.STATE_CHANGE, predicate=lambda event: True, timeout=5.0
    )
    assert replayed is pre_buffered


@pytest.mark.asyncio
async def test_is_in_state_returns_false_when_no_current_state() -> None:
    from pi_lora.drivers.rfm9x_sx127x_module import Rfm9xSx127xModule

    radio_config: RadioInstanceConfig = RadioInstanceConfig(
        module_name="LoPi4", spi_device_id=0, ce_number=0, device_name="RFM95W",
        min_radio_freq_hz=800000, max_radio_freq_hz=900000, osc_freq_hz=32_000_000,
        family_name="RFM9X", test_invalid_frequencies_hz=(999999,),
        dio_gpio_mappings=("DIO0:WPi6", "DIO5:WPi5"), antenna_type=None, antenna_gain_db=None,
    )
    module: Rfm9xSx127xModule = Rfm9xSx127xModule(radio_config, StateBits.UNKNOWN_STATE)
    module.current_state_instance = None

    # Plan §Testing Strategy item 1: is_in_state() must return False when
    # current_state_instance is None instead of raising on the type() comparison.
    # Cross-reference: rfm9x_sx127x_module.py is_in_state() None guard (PLAN-2 FIX Issue 4.18).
    assert module.is_in_state(StateBits.UNKNOWN_STATE) is False
    assert module.is_in_state(StateBits.RESET_STATE) is False
    assert module.is_in_state(StateBits.FSK_OOK_SLEEP) is False


@pytest.mark.asyncio
async def test_request_reset_transition_accepts_custom_event_source() -> None:
    from pi_lora.drivers.rfm9x_sx127x_module import Rfm9xSx127xModule

    radio_config: RadioInstanceConfig = RadioInstanceConfig(
        module_name="LoPi4", spi_device_id=0, ce_number=0, device_name="RFM95W",
        min_radio_freq_hz=800000, max_radio_freq_hz=900000, osc_freq_hz=32_000_000,
        family_name="RFM9X", test_invalid_frequencies_hz=(999999,),
        dio_gpio_mappings=("DIO0:WPi6", "DIO5:WPi5"), antenna_type=None, antenna_gain_db=None,
    )
    module: Rfm9xSx127xModule = Rfm9xSx127xModule(radio_config, StateBits.FSK_OOK_SLEEP)

    # Plan §Testing Strategy items 2-3: request_reset_transition() forwards the caller's
    # event_source into the queued STATE_CHANGE event's source field.
    module.request_reset_transition(reason="custom_reset", event_source="my_source")
    event = module.event_queue.get_nowait()
    assert event.event_type == EventType.STATE_CHANGE
    assert event.source == "my_source"
    assert event.payload is not None
    assert event.payload.new_state == StateBits.RESET_STATE
    assert event.payload.reason == "custom_reset"


def test_all_state_on_entry_on_exit_accept_blackboard() -> None:
    """Verify every concrete state class accepts the blackboard parameter.

    Plan-3 Fix widened the ``Rfm9xSx127xMode`` lifecycle signatures to take a
    ``blackboard`` argument. Every concrete subclass (including the two overrides)
    must be callable as ``on_entry(module, blackboard)`` / ``on_exit(module,
    blackboard)`` without raising ``TypeError``.
    """
    from unittest.mock import MagicMock

    from pi_lora.drivers.rfm9x_sx127x_blackboard import Blackboard
    from pi_lora.drivers.rfm9x_sx127x_modes import (
        ErrorState,
        FskOokFsrxState,
        FskOokFstxState,
        FskOokRxState,
        FskOokSleepState,
        FskOokStandbyState,
        FskOokTxState,
        LoraCadState,
        LoraFsrxState,
        LoraFstxState,
        LoraRxContinuousState,
        LoraRxSingleState,
        LoraSleepState,
        LoraStandbyState,
        LoraTxState,
        NotARfm9xSx127xDeviceState,
        ResetState,
        UndefinedState,
        UnknownState,
    )

    module = MagicMock()
    module.get_spi_device_id.return_value = 0
    module.get_ce_number.return_value = 0
    bb = Blackboard()

    all_states = [
        ErrorState(),
        NotARfm9xSx127xDeviceState(),
        UndefinedState(),
        UnknownState(),
        ResetState(),
        FskOokSleepState(),
        LoraSleepState(),
        FskOokStandbyState(),
        LoraStandbyState(),
        FskOokFstxState(),
        LoraFstxState(),
        FskOokFsrxState(),
        LoraFsrxState(),
        FskOokTxState(),
        LoraTxState(),
        FskOokRxState(),
        LoraRxContinuousState(),
        LoraRxSingleState(),
        LoraCadState(),
    ]

    for state in all_states:
        state.on_entry(module, bb)
        state.on_exit(module, bb)


# ---------------------------------------------------------------------------
# Plan-8 Step 12B: 11 new deterministic verification tests for the
# Rfm9xSx127xModule public/internal API surface. Each case targets a single
# branch documented in rfm9x_sx127x_module.py and asserts the observable
# contract without any non-deterministic timing dependency (except the
# pause/resume/drain paths, which use bounded sleeps to let the single-threaded
# asyncio event loop progress).
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_init_spi_bus_no_factory_returns_early() -> None:
    from pi_lora.drivers.rfm9x_sx127x_module import Rfm9xSx127xModule

    radio_config: RadioInstanceConfig = RadioInstanceConfig(
        module_name="LoPi4", spi_device_id=0, ce_number=0, device_name="RFM95W",
        min_radio_freq_hz=800000, max_radio_freq_hz=900000, osc_freq_hz=32_000_000,
        family_name="RFM9X", test_invalid_frequencies_hz=(999999,),
        dio_gpio_mappings=("DIO0:WPi6", "DIO5:WPi5"), antenna_type=None, antenna_gain_db=None,
    )
    module: Rfm9xSx127xModule = Rfm9xSx127xModule(radio_config, StateBits.UNKNOWN_STATE)

    # Plan §Testing Strategy: init_spi_bus() must short-circuit when no SPI factory
    # was injected, leaving spi_bus at its __init__ value (None). Root cause: the
    # factory guard (line 183) is load-bearing -- with _spi_factory None no bus must
    # be created. Cross-reference: rfm9x_sx127x_module.py init_spi_bus() early-return.
    assert module.spi_bus is None
    await module.init_spi_bus()
    assert module.spi_bus is None


@pytest.mark.asyncio
async def test_set_current_state_creates_new_when_uncached() -> None:
    from pi_lora.drivers.rfm9x_sx127x_modes import Rfm9xSx127xMode
    from pi_lora.drivers.rfm9x_sx127x_module import Rfm9xSx127xModule

    radio_config: RadioInstanceConfig = RadioInstanceConfig(
        module_name="LoPi4", spi_device_id=0, ce_number=0, device_name="RFM95W",
        min_radio_freq_hz=800000, max_radio_freq_hz=900000, osc_freq_hz=32_000_000,
        family_name="RFM9X", test_invalid_frequencies_hz=(999999,),
        dio_gpio_mappings=("DIO0:WPi6", "DIO5:WPi5"), antenna_type=None, antenna_gain_db=None,
    )
    module: Rfm9xSx127xModule = Rfm9xSx127xModule(radio_config, StateBits.FSK_OOK_SLEEP)

    # Plan §Testing Strategy: set_current_state() resolves the mode class from
    # state_instances; when the cache lacks the class it must build a fresh instance
    # and register it (lines 219-221). All StateBits are pre-cached in __init__, so
    # the uncached branch is exercised by removing the instance from the cache.
    # Cross-reference: rfm9x_sx127x_module.py set_current_state() uncached branch.
    module.set_current_state(StateBits.FSK_OOK_SLEEP)
    cached_first: Rfm9xSx127xMode = module.current_state_instance

    del module.state_instances[type(cached_first)]
    module.set_current_state(StateBits.FSK_OOK_SLEEP)
    recreated: Rfm9xSx127xMode = module.current_state_instance

    assert recreated is not cached_first
    assert type(recreated) in module.state_instances
    assert isinstance(recreated, Rfm9xSx127xMode)


@pytest.mark.asyncio
async def test_is_in_lora_mode_none_state_returns_false() -> None:
    from pi_lora.drivers.rfm9x_sx127x_module import Rfm9xSx127xModule

    radio_config: RadioInstanceConfig = RadioInstanceConfig(
        module_name="LoPi4", spi_device_id=0, ce_number=0, device_name="RFM95W",
        min_radio_freq_hz=800000, max_radio_freq_hz=900000, osc_freq_hz=32_000_000,
        family_name="RFM9X", test_invalid_frequencies_hz=(999999,),
        dio_gpio_mappings=("DIO0:WPi6", "DIO5:WPi5"), antenna_type=None, antenna_gain_db=None,
    )
    module: Rfm9xSx127xModule = Rfm9xSx127xModule(radio_config, StateBits.UNKNOWN_STATE)
    module.current_state_instance = None

    # Plan §Testing Strategy: is_in_lora_mode() must return False when
    # current_state_instance is None instead of raising on the type() comparison.
    # Cross-reference: rfm9x_sx127x_module.py is_in_lora_mode() None guard (line 269).
    assert module.is_in_lora_mode() is False


@pytest.mark.asyncio
async def test_is_in_fsk_ook_mode_none_state_returns_true() -> None:
    from pi_lora.drivers.rfm9x_sx127x_module import Rfm9xSx127xModule

    radio_config: RadioInstanceConfig = RadioInstanceConfig(
        module_name="LoPi4", spi_device_id=0, ce_number=0, device_name="RFM95W",
        min_radio_freq_hz=800000, max_radio_freq_hz=900000, osc_freq_hz=32_000_000,
        family_name="RFM9X", test_invalid_frequencies_hz=(999999,),
        dio_gpio_mappings=("DIO0:WPi6", "DIO5:WPi5"), antenna_type=None, antenna_gain_db=None,
    )
    module: Rfm9xSx127xModule = Rfm9xSx127xModule(radio_config, StateBits.UNKNOWN_STATE)
    module.current_state_instance = None

    # is_in_fsk_ook_mode() is the logical negation of is_in_lora_mode(); with a None
    # current state it therefore returns True. Cross-reference: rfm9x_sx127x_module.py
    # is_in_fsk_ook_mode() (line 275).
    assert module.is_in_fsk_ook_mode() is True


@pytest.mark.asyncio
async def test_write_frequency_invalid_state_raises() -> None:
    from pi_lora.drivers.rfm9x_sx127x_module import Rfm9xSx127xModule

    radio_config: RadioInstanceConfig = RadioInstanceConfig(
        module_name="LoPi4", spi_device_id=0, ce_number=0, device_name="RFM95W",
        min_radio_freq_hz=800000, max_radio_freq_hz=900000, osc_freq_hz=32_000_000,
        family_name="RFM9X", test_invalid_frequencies_hz=(999999,),
        dio_gpio_mappings=("DIO0:WPi6", "DIO5:WPi5"), antenna_type=None, antenna_gain_db=None,
    )
    module: Rfm9xSx127xModule = Rfm9xSx127xModule(radio_config, StateBits.UNKNOWN_STATE)
    module.current_state_instance = None

    # Plan §Testing Strategy: write_and_verify_frequency_for_khz() only allows a
    # frequency write in SLEEP/STANDBY; any other state (including None) raises
    # RuntimeError. Cross-reference: rfm9x_sx127x_module.py guard (line 291).
    with pytest.raises(RuntimeError):
        await module.write_and_verify_frequency_for_khz(1000)


@pytest.mark.asyncio
async def test_event_loop_pause_resume_preserves_queue() -> None:
    from pi_lora.drivers.rfm9x_sx127x_module import Rfm9xSx127xModule

    radio_config: RadioInstanceConfig = RadioInstanceConfig(
        module_name="LoPi4", spi_device_id=0, ce_number=0, device_name="RFM95W",
        min_radio_freq_hz=800000, max_radio_freq_hz=900000, osc_freq_hz=32_000_000,
        family_name="RFM9X", test_invalid_frequencies_hz=(999999,),
        dio_gpio_mappings=("DIO0:WPi6", "DIO5:WPi5"), antenna_type=None, antenna_gain_db=None,
    )
    module: Rfm9xSx127xModule = Rfm9xSx127xModule(radio_config, StateBits.FSK_OOK_SLEEP)

    # Plan §Testing Strategy: a paused event loop must not consume queued events;
    # resuming (start_event_loop() unpauses) drains them in order. Cross-reference:
    # rfm9x_sx127x_module.py _event_loop() pause branch (line 351) and PAUSE (319).
    await module.start_event_loop()
    await module.stop_event_loop(StopMode.PAUSE)
    assert module._paused is True

    module.event_queue.put_nowait(
        ModuleEvent(event_type=EventType.COMMAND, payload=CommandEvent(command="a"))
    )
    module.event_queue.put_nowait(
        ModuleEvent(event_type=EventType.COMMAND, payload=CommandEvent(command="b"))
    )

    # Paused loop must not consume -- queue preserved.
    await asyncio.sleep(0.05)
    assert module.event_queue.qsize() == 2

    # Resume: start_event_loop() unpauses; the still-running task drains the queue.
    await module.start_event_loop()
    await asyncio.sleep(0.3)
    assert module.event_queue.qsize() == 0


@pytest.mark.asyncio
async def test_event_loop_state_change_transition() -> None:
    from pi_lora.drivers.rfm9x_sx127x_module import Rfm9xSx127xModule

    radio_config: RadioInstanceConfig = RadioInstanceConfig(
        module_name="LoPi4", spi_device_id=0, ce_number=0, device_name="RFM95W",
        min_radio_freq_hz=800000, max_radio_freq_hz=900000, osc_freq_hz=32_000_000,
        family_name="RFM9X", test_invalid_frequencies_hz=(999999,),
        dio_gpio_mappings=("DIO0:WPi6", "DIO5:WPi5"), antenna_type=None, antenna_gain_db=None,
    )
    module: Rfm9xSx127xModule = Rfm9xSx127xModule(radio_config, StateBits.FSK_OOK_SLEEP)

    # Plan §Testing Strategy: STATE_CHANGE events drive set_current_state() via the
    # module-level dispatch branch. Cross-reference: rfm9x_sx127x_module.py _event_loop()
    # STATE_CHANGE dispatch (lines 368-370).
    await module.start_event_loop()
    module.event_queue.put_nowait(
        ModuleEvent(
            event_type=EventType.STATE_CHANGE,
            payload=StateChangeEvent(new_state=StateBits.LORA_TX, reason="tx"),
        )
    )
    await asyncio.sleep(0.3)
    assert module.is_in_state(StateBits.LORA_TX) is True
    assert type(module.current_state_instance).__name__ == "LoraTxState"


@pytest.mark.asyncio
async def test_event_loop_cancelled_drain_mode() -> None:
    from pi_lora.drivers.rfm9x_sx127x_module import Rfm9xSx127xModule

    radio_config: RadioInstanceConfig = RadioInstanceConfig(
        module_name="LoPi4", spi_device_id=0, ce_number=0, device_name="RFM95W",
        min_radio_freq_hz=800000, max_radio_freq_hz=900000, osc_freq_hz=32_000_000,
        family_name="RFM9X", test_invalid_frequencies_hz=(999999,),
        dio_gpio_mappings=("DIO0:WPi6", "DIO5:WPi5"), antenna_type=None, antenna_gain_db=None,
    )
    module: Rfm9xSx127xModule = Rfm9xSx127xModule(radio_config, StateBits.FSK_OOK_SLEEP)

    # Plan §Testing Strategy: stop_event_loop(DRAIN) cancels the task and drains the
    # remaining queue via on_event in the CancelledError handler. Pausing first keeps
    # the events in the queue; the loop must be actively awaiting (here, mid a paused
    # sleep) for cancellation to raise CancelledError inside _event_loop rather than
    # before the coroutine runs. Cross-reference: rfm9x_sx127x_module.py _event_loop()
    # cancellation drain (lines 400-407).
    await module.start_event_loop()
    await module.stop_event_loop(StopMode.PAUSE)
    assert module._paused is True

    module.event_queue.put_nowait(
        ModuleEvent(event_type=EventType.COMMAND, payload=CommandEvent(command="a"))
    )
    module.event_queue.put_nowait(
        ModuleEvent(event_type=EventType.COMMAND, payload=CommandEvent(command="b"))
    )
    assert module.event_queue.qsize() == 2

    # Let the paused loop reach a sleep await so cancellation lands mid-await.
    await asyncio.sleep(0.02)
    await module.stop_event_loop(StopMode.DRAIN)
    assert module.event_queue.qsize() == 0


def test_drain_event_queue_timer_idle_state_change() -> None:
    from pi_lora.drivers.rfm9x_sx127x_module import Rfm9xSx127xModule

    radio_config: RadioInstanceConfig = RadioInstanceConfig(
        module_name="LoPi4", spi_device_id=0, ce_number=0, device_name="RFM95W",
        min_radio_freq_hz=800000, max_radio_freq_hz=900000, osc_freq_hz=32_000_000,
        family_name="RFM9X", test_invalid_frequencies_hz=(999999,),
        dio_gpio_mappings=("DIO0:WPi6", "DIO5:WPi5"), antenna_type=None, antenna_gain_db=None,
    )
    module: Rfm9xSx127xModule = Rfm9xSx127xModule(radio_config, StateBits.FSK_OOK_SLEEP)

    # Plan §Testing Strategy: drain_event_queue() removes all events of the given type
    # and re-queues the rest in original order. Exercise TIMER, COMMAND, IDLE and
    # STATE_CHANGE. Cross-reference: rfm9x_sx127x_module.py drain_event_queue()
    # (lines 494-506).
    module.event_queue.put_nowait(
        ModuleEvent(event_type=EventType.TIMER, payload=TimerEvent(interval_seconds=1.0))
    )
    module.event_queue.put_nowait(
        ModuleEvent(event_type=EventType.COMMAND, payload=CommandEvent(command="x"))
    )
    module.event_queue.put_nowait(ModuleEvent(event_type=EventType.IDLE, payload=None))
    module.event_queue.put_nowait(
        ModuleEvent(
            event_type=EventType.STATE_CHANGE,
            payload=StateChangeEvent(new_state=StateBits.RESET_STATE, reason="r"),
        )
    )
    module.event_queue.put_nowait(
        ModuleEvent(event_type=EventType.TIMER, payload=TimerEvent(interval_seconds=2.0))
    )

    drained_timer = module._drain_event_queue(EventType.TIMER)
    assert len(drained_timer) == 2
    assert all(ev.event_type == EventType.TIMER for ev in drained_timer)
    assert drained_timer[0].payload.interval_seconds == 1.0
    assert drained_timer[1].payload.interval_seconds == 2.0

    # Remaining re-queued in original order: COMMAND, IDLE, STATE_CHANGE.
    assert module.event_queue.get_nowait().event_type == EventType.COMMAND
    assert module.event_queue.get_nowait().event_type == EventType.IDLE
    assert module.event_queue.get_nowait().event_type == EventType.STATE_CHANGE
    assert module.event_queue.qsize() == 0

    # Draining an empty type returns [].
    assert module._drain_event_queue(EventType.TIMER) == []
    assert module._drain_event_queue(EventType.IDLE) == []


@pytest.mark.asyncio
async def test_wait_for_event_timeout_returns_none() -> None:
    from pi_lora.drivers.rfm9x_sx127x_module import Rfm9xSx127xModule

    radio_config: RadioInstanceConfig = RadioInstanceConfig(
        module_name="LoPi4", spi_device_id=0, ce_number=0, device_name="RFM95W",
        min_radio_freq_hz=800000, max_radio_freq_hz=900000, osc_freq_hz=32_000_000,
        family_name="RFM9X", test_invalid_frequencies_hz=(999999,),
        dio_gpio_mappings=("DIO0:WPi6", "DIO5:WPi5"), antenna_type=None, antenna_gain_db=None,
    )
    module: Rfm9xSx127xModule = Rfm9xSx127xModule(radio_config, StateBits.FSK_OOK_SLEEP)

    # Plan §Testing Strategy: with an empty buffer and no matching event, the timeout
    # fires and wait_for_event returns None. Cross-reference: rfm9x_sx127x_module.py
    # wait_for_event() timeout branch (lines 438-444).
    result: ModuleEvent[Any] | None = await module.wait_for_event(
        EventType.COMMAND, predicate=None, timeout=0.01
    )
    assert result is None


@pytest.mark.asyncio
async def test_wait_for_event_cleanup_on_exception() -> None:
    from pi_lora.drivers.rfm9x_sx127x_module import Rfm9xSx127xModule

    radio_config: RadioInstanceConfig = RadioInstanceConfig(
        module_name="LoPi4", spi_device_id=0, ce_number=0, device_name="RFM95W",
        min_radio_freq_hz=800000, max_radio_freq_hz=900000, osc_freq_hz=32_000_000,
        family_name="RFM9X", test_invalid_frequencies_hz=(999999,),
        dio_gpio_mappings=("DIO0:WPi6", "DIO5:WPi5"), antenna_type=None, antenna_gain_db=None,
    )
    module: Rfm9xSx127xModule = Rfm9xSx127xModule(radio_config, StateBits.FSK_OOK_SLEEP)

    # Plan §Testing Strategy: wait_for_event() always removes its waiter from
    # _event_waiters in the finally block, preventing memory leaks even when the
    # timeout fires. Cross-reference: rfm9x_sx127x_module.py wait_for_event() finally
    # cleanup (lines 446-449).
    result: ModuleEvent[Any] | None = await module.wait_for_event(
        EventType.COMMAND, predicate=None, timeout=0.01
    )
    assert result is None
    assert module._event_waiters[EventType.COMMAND] == []


def test_get_scheduler_registration_no_nameerror() -> None:
    from pi_lora.drivers.rfm9x_sx127x_module import Rfm9xSx127xModule

    radio_config: RadioInstanceConfig = RadioInstanceConfig(
        module_name="LoPi4", spi_device_id=0, ce_number=0, device_name="RFM95W",
        min_radio_freq_hz=800000, max_radio_freq_hz=900000, osc_freq_hz=32_000_000,
        family_name="RFM9X", test_invalid_frequencies_hz=(999999,),
        dio_gpio_mappings=("DIO0:WPi6", "DIO5:WPi5"), antenna_type=None, antenna_gain_db=None,
    )
    module: Rfm9xSx127xModule = Rfm9xSx127xModule(radio_config, StateBits.UNKNOWN_STATE)

    reg: SchedulerRegistration | None = module.get_scheduler_registration()
    assert reg is None or isinstance(reg, SchedulerRegistration)


def test_drain_event_queue_raises_from_wrong_thread() -> None:
    import threading

    from pi_lora.drivers.rfm9x_sx127x_module import Rfm9xSx127xModule

    radio_config: RadioInstanceConfig = RadioInstanceConfig(
        module_name="LoPi4", spi_device_id=0, ce_number=0, device_name="RFM95W",
        min_radio_freq_hz=800000, max_radio_freq_hz=900000, osc_freq_hz=32_000_000,
        family_name="RFM9X", test_invalid_frequencies_hz=(999999,),
        dio_gpio_mappings=("DIO0:WPi6", "DIO5:WPi5"), antenna_type=None, antenna_gain_db=None,
    )
    module: Rfm9xSx127xModule = Rfm9xSx127xModule(radio_config, StateBits.UNKNOWN_STATE)

    module._drain_event_queue(EventType.COMMAND)

    exc: BaseException | None = None

    def _caller() -> None:
        nonlocal exc
        try:
            module._drain_event_queue(EventType.COMMAND)
        except RuntimeError as e:
            exc = e

    thread = threading.Thread(target=_caller)
    thread.start()
    thread.join()

    assert exc is not None
    assert isinstance(exc, RuntimeError)
    assert "outside event loop thread" in str(exc)


@pytest.mark.asyncio
async def test_set_current_state_rollback_reinvokes_old_on_entry() -> None:
    """§49.4: rollback re-invokes old_instance.on_entry() when new state's on_entry() fails."""
    from pi_lora.drivers.rfm9x_sx127x_modes import StateBitsMapping
    from pi_lora.drivers.rfm9x_sx127x_module import Rfm9xSx127xModule

    radio_config: RadioInstanceConfig = RadioInstanceConfig(
        module_name="LoPi4", spi_device_id=0, ce_number=0, device_name="RFM95W",
        min_radio_freq_hz=800000, max_radio_freq_hz=900000, osc_freq_hz=32_000_000,
        family_name="RFM9X", test_invalid_frequencies_hz=(999999,),
        dio_gpio_mappings=("DIO0:WPi6", "DIO5:WPi5"), antenna_type=None, antenna_gain_db=None,
    )
    module: Rfm9xSx127xModule = Rfm9xSx127xModule(radio_config, StateBits.UNKNOWN_STATE)

    old_calls: list[str] = []

    class OldState:
        def on_entry(self, module, blackboard) -> None:
            old_calls.append("entry")
        def on_exit(self, module, blackboard) -> None:
            pass

    class NewState:
        def on_entry(self, module, blackboard) -> None:
            raise RuntimeError("new on_entry failed")
        def on_exit(self, module, blackboard) -> None:
            pass

    old_instance = OldState()
    new_instance = NewState()
    module.state_instances[type(old_instance)] = old_instance
    module.state_instances[StateBitsMapping.from_bits(StateBits.FSK_OOK_SLEEP).value] = new_instance
    module.current_state_instance = old_instance

    with pytest.raises(RuntimeError, match="new on_entry failed"):
        module.set_current_state(StateBits.FSK_OOK_SLEEP)

    assert len(old_calls) >= 1, "old.on_entry should have been called during rollback"

