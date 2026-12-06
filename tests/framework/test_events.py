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

"""Unit tests for framework event dataclasses and enums."""

import math
from time import monotonic

import pytest

from pi_lora.drivers.rfm9x_sx127x_modes import StateBits
from pi_lora.framework.events import (
    CommandEvent,
    EventType,
    InitDoneEvent,
    InterruptEvent,
    ModuleEvent,
    StateChangeEvent,
    StopMode,
    TimerEvent,
    is_init_done_event,
)


class TestEventType:
    """Verify EventType enum values."""

    def test_timer_value(self) -> None:
        assert EventType.TIMER.value == "timer"

    def test_idle_value(self) -> None:
        assert EventType.IDLE.value == "idle"

    def test_interrupt_value(self) -> None:
        assert EventType.INTERRUPT.value == "interrupt"

    def test_command_value(self) -> None:
        assert EventType.COMMAND.value == "command"

    def test_state_change_value(self) -> None:
        assert EventType.STATE_CHANGE.value == "state_change"

    def test_init_done_value(self) -> None:
        assert EventType.INIT_DONE.value == "init_done"


class TestStopMode:
    """Verify StopMode enum values."""

    def test_drain_value(self) -> None:
        assert StopMode.DRAIN.value == "drain"

    def test_cancel_all_value(self) -> None:
        assert StopMode.CANCEL_ALL.value == "cancel_all"

    def test_pause_value(self) -> None:
        assert StopMode.PAUSE.value == "pause"


class TestModuleEvent:
    """Verify ModuleEvent dataclass creation and defaults."""

    def test_creation_with_all_fields(self) -> None:
        event = ModuleEvent(
            event_type=EventType.TIMER,
            payload="test_payload",
            timestamp=1.23,
            source="test_source",
        )
        assert event.event_type == EventType.TIMER
        assert event.payload == "test_payload"
        assert event.timestamp == 1.23
        assert event.source == "test_source"

    def test_creation_with_defaults(self) -> None:
        event = ModuleEvent(event_type=EventType.IDLE)
        assert event.event_type == EventType.IDLE
        assert event.payload is None
        assert isinstance(event.timestamp, float)
        assert event.timestamp > 0.0
        assert event.source == ""

    def test_frozen_immutability(self) -> None:
        event = ModuleEvent(event_type=EventType.COMMAND)
        with pytest.raises(Exception):  # noqa: B017
            event.payload = "modified"

    def test_timestamp_default_is_monotonic(self) -> None:
        first = ModuleEvent(event_type=EventType.IDLE)
        second = ModuleEvent(event_type=EventType.TIMER)
        assert isinstance(first.timestamp, float)
        assert math.isfinite(first.timestamp)
        assert first.timestamp > 0.0
        assert second.timestamp >= first.timestamp
        assert monotonic() >= first.timestamp


class TestTimerEvent:
    """Verify TimerEvent dataclass."""

    def test_creation(self) -> None:
        event = TimerEvent(interval_seconds=2.5)
        assert event.interval_seconds == 2.5


class TestInterruptEvent:
    """Verify InterruptEvent dataclass."""

    def test_creation(self) -> None:
        event = InterruptEvent(gpio_pin=25)
        assert event.gpio_pin == 25


class TestCommandEvent:
    """Verify CommandEvent dataclass."""

    def test_creation(self) -> None:
        cmd = {"action": "start"}
        event = CommandEvent(command=cmd)
        assert event.command == cmd


class TestStateChangeEvent:
    """Verify StateChangeEvent dataclass."""

    def test_creation_with_reason(self) -> None:
        event = StateChangeEvent(new_state=StateBits.LORA_FSTX, reason="transition")
        assert event.new_state == StateBits.LORA_FSTX
        assert event.reason == "transition"

    def test_creation_with_default_reason(self) -> None:
        event = StateChangeEvent(new_state=StateBits.LORA_SLEEP, reason="test")
        assert event.new_state == StateBits.LORA_SLEEP
        assert event.reason == "test"


class TestInitDoneEvent:
    """Verify InitDoneEvent dataclass and TypeGuard."""

    def test_creation_with_all_fields(self) -> None:
        event = InitDoneEvent(
            final_state=StateBits.RESET_STATE,
            success=True,
            detail="reset_complete",
        )
        assert event.final_state == StateBits.RESET_STATE
        assert event.success is True
        assert event.detail == "reset_complete"

    def test_creation_with_default_detail(self) -> None:
        event = InitDoneEvent(final_state=StateBits.RESET_STATE, success=False)
        assert event.final_state == StateBits.RESET_STATE
        assert event.success is False
        assert event.detail == ""

    def test_frozen_immutability(self) -> None:
        event = InitDoneEvent(final_state=StateBits.RESET_STATE, success=True)
        with pytest.raises(Exception):  # noqa: B017
            event.detail = "modified"

    def test_type_guard(self) -> None:
        from pi_lora.framework.events import EventType, ModuleEvent

        event = ModuleEvent(
            event_type=EventType.INIT_DONE,
            payload=InitDoneEvent(
                final_state=StateBits.RESET_STATE, success=True
            ),
        )
        assert is_init_done_event(event) is True
        other = ModuleEvent(event_type=EventType.STATE_CHANGE)
        assert is_init_done_event(other) is False
