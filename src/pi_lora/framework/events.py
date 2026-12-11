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

"""Asyncio framework event types and payloads for Rfm9xSx127xModule instances."""

from dataclasses import dataclass, field
from enum import Enum
from time import monotonic
from typing import Any, Generic, Protocol, TypeGuard, TypeVar

from ..types import StateBits

T = TypeVar('T')

__all__ = [
    "EventType",
    "StopMode",
    "ModuleEvent",
    "TimerEvent",
    "InterruptEvent",
    "CommandEvent",
    "StateChangeEvent",
    "InitDoneEvent",
    "EventHandler",
    "is_state_change_event",
    "is_init_done_event",
]


class EventType(Enum):
    """Types of events that can be posted to a module's event queue."""

    TIMER = "timer"
    IDLE = "idle"
    INTERRUPT = "interrupt"
    COMMAND = "command"
    STATE_CHANGE = "state_change"
    INIT_DONE = "init_done"  # PLAN-9 FIX (Issue): add INIT_DONE event type; see docs/coding_culture.md and framework/events.py


class StopMode(Enum):
    """Cancellation modes for stopping an event loop."""

    DRAIN = "drain"
    CANCEL_ALL = "cancel_all"
    PAUSE = "pause"


@dataclass(frozen=True)
class ModuleEvent(Generic[T]):
    """Base event posted to module event queues."""

    event_type: EventType
    payload: T | None = None
    # PLAN-18 FIX (§4.15): Use monotonic directly as default_factory instead of lambda.
    # Lambda allocates new function per instance; direct reference avoids allocation.
    # Cross-reference: KNOWN_DEFECTs §4.15.
    timestamp: float = field(default_factory=monotonic)
    source: str = ""


@dataclass(frozen=True)
class TimerEvent:
    """Payload for TIMER events."""

    interval_seconds: float


@dataclass(frozen=True)
class InterruptEvent:
    """Payload for INTERRUPT events."""

    gpio_pin: int


@dataclass(frozen=True)
class CommandEvent:
    """Payload for COMMAND events."""

    command: Any


@dataclass(frozen=True)
class StateChangeEvent:
    """Payload for STATE_CHANGE events."""

    new_state: StateBits
    reason: str


@dataclass(frozen=True)
class InitDoneEvent:
    """Payload for INIT_DONE events."""

    final_state: StateBits
    success: bool
    detail: str = ""  # PLAN-9 FIX (Issue): add InitDoneEvent payload; see docs/coding_culture.md and framework/events.py


class EventHandler(Generic[T], Protocol):
    """Protocol for objects that handle ModuleEvent instances."""

    async def on_event(self, event: ModuleEvent[T]) -> None: ...


def is_state_change_event(event: ModuleEvent[Any]) -> TypeGuard[ModuleEvent[StateChangeEvent]]:
    return event.event_type == EventType.STATE_CHANGE


def is_init_done_event(event: ModuleEvent[Any]) -> TypeGuard[ModuleEvent[InitDoneEvent]]:
    return event.event_type == EventType.INIT_DONE  # PLAN-9 FIX (Issue): add is_init_done_event TypeGuard; see docs/coding_culture.md and framework/events.py
