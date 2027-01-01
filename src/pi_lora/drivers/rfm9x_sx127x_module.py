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

"""RFM9x/SX127x module state management context.

Provides `Rfm9xSx127xModule` as a stateful wrapper that manages transitions
between concrete ``Rfm9xSx127xMode`` subclasses (sleep, standby, FSTX, etc.)
using a shared ``state_instances`` dictionary to avoid redundant object creation.
"""
from __future__ import annotations

import asyncio
import logging
import os
import threading
from collections import defaultdict, deque
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from aiologic import Lock

# PLAN-15 FIX (Issue B): centralized blackboard keys in blackboard_keys.py for DRY compliance.
# All three keys are imported here (not from rfm9x_sx127x_modes) to enforce single
# source of truth across the driver layer. Cross-reference: blackboard_keys.py,
# rfm9x_sx127x_modes.py. Behavior-neutral (pure DRY consolidation).
from .blackboard_keys import (
        _INIT_DONE_NOTIFIER_KEY,
        _PENDING_VERIFICATION_READ_KEY,
        _SCHEDULER_REGISTRATION_KEY,
)
from .rfm9x_sx127x_blackboard import Blackboard, VerificationState
from .rfm9x_sx127x_handler import FrequencyCalculationConfig, Rfm9xSx127xHandler
from .rfm9x_sx127x_modes import (
        Rfm9xSx127xMode,
        StateBitsMapping,
)
from .rfm9x_sx127x_radio_instance import RadioInstanceConfig
from .spi.bus import SpiBus, SpiBusError
from .spi.factory import SpiBusFactory

# PLAN-1 FIX (Issue 1): StateChangeEvent payload must be importable at module
# level so request_reset_transition() can construct STATE_CHANGE events without
# TYPE_CHECKING coupling. Root cause: StateChangeEvent was previously only
# reachable via is_state_change_event() TypeGuard, not directly imported.
# Cross-reference: framework/events.py StateChangeEvent, types.py StateBits.RESET_STATE
from ..framework.events import (
        EventType,
        InitDoneEvent,
        InterruptEvent,
        ModuleEvent,
        StateChangeEvent,
        StopMode,
        is_state_change_event,
)
from ..types import LoraMode, ModeBits, StateBits

if TYPE_CHECKING:
    # PLAN-15 FIX (Issue B): retain the forward-quoted SchedulerRegistration import.
    # rfm9x_sx127x_module.py uses `from __future__ import annotations`, so the
    # set_scheduler_registration()/get_scheduler_registration() annotations reference
    # SchedulerRegistration as a string; mypy --strict must resolve this name or it
    # emits F821 (undefined name). A runtime function-local import (used by the
    # isinstance check) does NOT satisfy mypy's module-level annotation resolution, so
    # the TYPE_CHECKING import is required here. Behavior-neutral
    # (TYPE_CHECKING is False at runtime). Cross-reference: framework/protocols.py.
        from ..framework.protocols import SchedulerRegistration

logger = logging.getLogger(__name__)


@dataclass
class _EventWaiter:
    predicate: Callable[[ModuleEvent[Any]], bool]
    event: asyncio.Event
    result: ModuleEvent[Any] | None = None


class Rfm9xSx127xModule:
    """State management context for a RFM9x/SX127x radio module.

    Stores one active ``Rfm9xSx127xMode`` instance in ``current_state_instance``
    and a cache of every known state in ``state_instances`` keyed by the concrete
    class type.
    """

    def __init__(
        self,
        radio_config: RadioInstanceConfig,
        state: StateBits,
        spi_factory: SpiBusFactory | None = None,
    ) -> None:
        """Initialize the module.

        Args:
            radio_config: Radio instance configuration (SPI device, CE pin, oscillator frequency).
            state: Initial state. **Expected to be ``StateBits.UNKNOWN_STATE`` for normal
                operation** — this triggers an automatic transition to ``RESET_STATE`` via
                ``UnknownState.on_entry()``. Other ``StateBits`` values are accepted for
                testing or specific scenarios but will not trigger the auto-reset behavior.
            spi_factory: Optional SPI bus factory for hardware communication.
        """
        self.radio_config: RadioInstanceConfig = radio_config
        self.spi_device_id: int = radio_config.spi_device_id
        self.ce_number: int = radio_config.ce_number
        # PLAN-15 FIX (Issue A): Track event loop thread ID for cross-thread guard in _drain_event_queue
        self._event_loop_thread_id: int | None = None
        self._spi_factory: SpiBusFactory | None = spi_factory
        self.spi_bus: SpiBus | None = None
        # PLAN-14 FIX (code_review-12.1 finding 10): Load-bearing initialization
        # order delegated to _initialize() below to prevent accidental reordering.
        self._initialize(state)

        self.event_loop_task: asyncio.Task[None] | None = None
        self._stop_mode: StopMode = StopMode.DRAIN
        self._paused: bool = False
        # PLAN-27 FIX (Issue 4 / KNOWN_DEFECTs §46.1.24): asyncio.Event resume signal for
        # _event_loop(). Replaced asyncio.sleep(0.01) busy-wait while paused so the loop
        # consumes zero CPU when paused. set() wakes a paused loop (start_event_loop),
        # clear() makes a subsequent pause wait rather than immediately resuming
        # (stop_event_loop PAUSE branch). asyncio.Event.set()/.clear()/.wait() available
        # at Python 3.11+ (project requires >=3.11). Cross-reference: _EventWaiter.event.
        self._resume_event: asyncio.Event = asyncio.Event()
        self._event_buffer: dict[EventType, deque[ModuleEvent[Any]]] = defaultdict(
             lambda: deque(maxlen=1000)
         )
        self._event_waiters: dict[EventType, list[_EventWaiter]] = defaultdict(list)
        # PLAN-20 FIX (Issue 5 / KNOWN_DEFECTs §46.1.21): per-event-type aiologic.Lock
        # guards the replay-check + waiter-registration in wait_for_event() so the
        # check-and-register is atomic across asyncio tasks. aiologic.Lock() is a sync
        # constructor (no running event loop needed), so defaultdict(Lock) is safe to
        # build eagerly here. Cross-reference: docs/patterns/concurrency_lazy_async_lock.md.
        self._waiter_registration_locks: dict[EventType, Lock] = defaultdict(Lock)

    def _initialize(self, state: StateBits) -> None:
        """Initialize module state in load-bearing order.

        ORDER IS CRITICAL — DO NOT ReORDER:
        1. state_instances must exist first (set_current_state reads it)
        2. _blackboard must exist before set_current_state
           (UnknownState.on_entry uses it for pending_verification_read)
        3. event_queue must exist before set_current_state
           (request_reset_transition uses put_nowait)
        4. current_state_instance = None must be set before set_current_state
           (guard reads it in is_in_state)
        5. set_current_state() called LAST — fires UnknownState.on_entry
           which calls request_reset_transition() → put_nowait()

        PLAN-14 FIX (code_review-12.1 finding 10): Encapsulate load-bearing
        order in dedicated method to prevent accidental reordering.
        Cross-reference: PLAN-4 FIX (Item 6), code_review-3.1.json finding 6.
        """
        # 1. State instances (created first)
        self.state_instances: dict[type[Rfm9xSx127xMode], Rfm9xSx127xMode] = (
            self._create_instances()
        )

        # 2. Blackboard (before set_current_state)
        self._blackboard: Blackboard = Blackboard()
        self._blackboard.set(_PENDING_VERIFICATION_READ_KEY, VerificationState.VERIFICATION_IDLE)

        # 3. INIT_DONE notifier (before set_current_state)
        def _notify_init_done(
            module: Rfm9xSx127xModule,
            final_state: StateBits,
            success: bool,
            detail: str = "",
        ) -> None:
            init_event = ModuleEvent(
                event_type=EventType.INIT_DONE,
                payload=InitDoneEvent(
                    final_state=final_state,
                    success=success,
                    detail=detail,
                ),
                source="reset_state.on_entry",
            )
            module.event_queue.put_nowait(init_event)

        self._blackboard.set(_INIT_DONE_NOTIFIER_KEY, _notify_init_done)

        # 4. Event queue (before set_current_state)
        self.event_queue: asyncio.Queue[ModuleEvent[Any]] = asyncio.Queue()

        # 5. Current state instance = None (before set_current_state)
        self.current_state_instance: Rfm9xSx127xMode | None = None

        # Defense-in-depth: reordering would surface as AttributeError here
        assert self._blackboard is not None
        assert self.event_queue is not None

        # 6. set_current_state() LAST
        self.set_current_state(state)

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _create_state_instance(state: StateBits) -> Rfm9xSx127xMode:
        """Map a ``StateBits`` enum to its corresponding mode class and instantiate it."""
        mode_class: type[Rfm9xSx127xMode] = StateBitsMapping.from_bits(state).value
        return mode_class()

    def _create_instances(self) -> dict[type[Rfm9xSx127xMode], Rfm9xSx127xMode]:
        """Build and return the ``state_instances`` cache for every known ``StateBits``."""
        instances: dict[type[Rfm9xSx127xMode], Rfm9xSx127xMode] = {}
        # PLAN-28 FIX (§46.1.23 / KNOWN_DEFECTs §46.1.23): StateBits is an enum.Enum; iterating it yields unique members, so the set() wrapper is unnecessary (perf-only elimination). Iterating StateBits directly yields identical members.
        for state_bit in StateBits:
            mode_instance = self._create_state_instance(state_bit)
            instances[type(mode_instance)] = mode_instance
        return instances

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    async def init_spi_bus(self) -> None:
        """Open the SPI bus using the injected factory.

        SPI bus open failures are suppressed only for off-device testing
        (``PI_LORA_ALLOW_NO_HARDWARE=true``); on real hardware the error propagates
        so device-not-found / permission-denied / bus-in-use errors are not silently
        masked. Cross-reference: KNOWN_DEFECTS.md §13.2, code_review-3.1.json
        finding 5.
        """
        if self._spi_factory is None:
            return
        self.spi_bus = self._spi_factory.create(
            bus=self.spi_device_id, device=self.ce_number
        )
        # PLAN-4 FIX (Item 5): Replace `with suppress(SpiBusError)` (anti-pattern #3 in
        # docs/patterns/exception_handling.md) with an explicit try/except so off-device
        # test config (`PI_LORA_ALLOW_NO_HARDWARE=true`) is the only path that swallows the
        # failure; on real hardware the error propagates. The `suppress` import remains used
        # elsewhere (stop_event_loop() uses suppress(asyncio.CancelledError)) and is kept.
        try:
            self.spi_bus.open()
        except SpiBusError as exc:
            # PLAN-37 FIX (Fix 1 / KNOWN_DEFECTs §40.3 Finding 9): off-device test
            # suppression accepted only exact "true". Widened to the common env-var
            # boolean conventions {"true", "1", "yes", "on"} (all already .lower()-
            # normalized) so those truthy values suppress SpiBusError off-device too.
            # Real hardware behavior unchanged: flag not set to a truthy value still
            # re-raises SpiBusError. Only truthy-value acceptance changed; conditional
            # logic structure and logging unchanged. Cross-reference: docs/patterns/
            # exception_handling.md (off-device suppression via boolean guard, not
            # contextlib.suppress), KNOWN_DEFECTs §40.3 Finding 9.
            if os.environ.get("PI_LORA_ALLOW_NO_HARDWARE", "false").lower() in {"true", "1", "yes", "on"}:
                logger.warning(
                    "SPI bus open failed (suppressed for off-device testing): %s",
                    exc,
                )
            else:
                raise

    async def close_spi(self) -> None:
        """Close the SPI bus if one is open."""
        if self.spi_bus is not None:
            self.spi_bus.close()
            self.spi_bus = None

    def set_current_state(self, state: StateBits) -> None:
        """Transition the module to *state*, firing ``on_exit``/``on_entry`` hooks.

        State machine invariant: if on_exit fails, on_entry is NOT called.
        If on_entry fails, state is rolled back to the previous state.

        PLAN-16 FIX (§46.1.19): Proper sync exception handling with rollback.
        Sync methods raise Exception (not CancelledError/BaseException), so
        standard try/except Exception is appropriate. Cross-reference:
        docs/patterns/exception_handling.md, docs/patterns/module_event_queue.md.
        """
        old_instance = self.current_state_instance
        old_cls = type(old_instance) if old_instance is not None else None

        # Resolve new instance first (may create if uncached)
        new_instance = self.state_instances.get(StateBitsMapping.from_bits(state).value)
        if new_instance is None:
            new_instance = self._create_state_instance(state)
            self.state_instances[type(new_instance)] = new_instance

        # 1. Run on_exit on old state
        if old_instance is not None and old_cls is not None:
            cached = self.state_instances.get(old_cls)
            if cached is not None and isinstance(cached, Rfm9xSx127xMode):
                try:
                    cached.on_exit(self, self._blackboard)
                except Exception:
                    logger.warning("on_exit failed for %s", old_cls.__name__)
                    # Don't proceed to on_entry if on_exit failed
                    raise

        # 2. Commit new state and run on_entry
        self.current_state_instance = new_instance
        try:
            new_instance.on_entry(self, self._blackboard)
        except Exception as original_exc:
            logger.warning("on_entry failed for %s", type(new_instance).__name__)
            # Rollback to old state on entry failure
            self.current_state_instance = old_instance
            # PLAN-42 FIX (§49.4 / code_review-41.1.json finding 4): on rollback after
            # new_state.on_entry() failure, re-invoke old_instance.on_entry() to restore
            # the old state's entry-side effects. Wrapped in its own try/except so a
            # rollback entry failure does not mask the original on_entry failure.
            # Cross-reference: code_review-41.1.json finding 4, known_defects §0.4.
            if old_instance is not None:
                try:
                    old_instance.on_entry(self, self._blackboard)
                except Exception:
                    logger.exception("rollback on_entry failed for %s", type(old_instance).__name__)
            raise original_exc

    # PLAN-1 FIX (Issue 1): Add request_reset_transition() so UnknownState.on_entry()
    # can queue a RESET_STATE STATE_CHANGE event without importing EventType/StateChangeEvent
    # into the state classes themselves (decoupling). Root cause: state classes previously
    # could not emit reset transitions without coupling to event types.
    # Cross-reference: framework/events.py ModuleEvent, EventType.STATE_CHANGE, StateChangeEvent;
    # types.py StateBits.RESET_STATE.
    def request_reset_transition(
        self, reason: str = "reset", event_source: str = "unknown_state_entry"
    ) -> None:
        """Queue a STATE_CHANGE event to RESET_STATE.

        Called by UnknownState.on_entry to avoid coupling state classes to event types.
        Safe to call during __init__ (before event loop starts) — uses put_nowait().

        Args:
            reason: Human-readable reason for the reset transition (default: "reset").
            event_source: Source identifier for the event. Defaults to "unknown_state_entry"
                for the automatic transition from UnknownState. Future callers (recovery
                paths, watchdog, etc.) should pass their own identifier.
        """
        reset_event = ModuleEvent(
            event_type=EventType.STATE_CHANGE,
            payload=StateChangeEvent(new_state=StateBits.RESET_STATE, reason=reason),
            source=event_source,
        )
        # Unbounded queue → put_nowait() never raises QueueFull
        self.event_queue.put_nowait(reset_event)

    def is_in_state(self, state: StateBits) -> bool:
        """Return ``True`` when the current active instance matches *state*."""
        # PLAN-2 FIX (Issue 4.18): Add explicit None guard to is_in_state.
        # The type(None) comparison was fragile; explicit guard makes intent clear
        # and protects against future initialization order changes.
        # Cross-reference: KNOWN_DEFECTS.md item 4.18, code_review-1.1.json.
        if self.current_state_instance is None:
            return False
        expected_cls = StateBitsMapping.from_bits(state).value
        if expected_cls is None:
            return False
        return type(self.current_state_instance) is expected_cls

    def is_in_lora_mode(self) -> bool:
        """Return ``True`` when the current state's ``LORA_MODE`` is ``LoraMode.LORA``."""
        if self.current_state_instance is not None:
            lora_mode = type(self.current_state_instance).LORA_MODE
            return lora_mode == LoraMode.LORA
        else:
            return False

    def is_in_fsk_ook_mode(self) -> bool:
        """Return ``True`` when the module is **not** in LoRa mode."""
        return not self.is_in_lora_mode()

    async def write_and_verify_frequency_for_khz(self, frequency_khz: int) -> bool:
        """Guard method: allows frequency write in SLEEP, STANDBY, and error/reset states.

        Error/reset states (ERROR, NOT_A_DEVICE, UNKNOWN, RESET) are included because
        the device may be attempting to reset back to a known state, which requires
        frequency configuration.
        """
        if self.current_state_instance is not None:
            mode_bits = type(self.current_state_instance).MODE_BITS
            # Allowed: SLEEP/STANDBY (normal operation) + error/reset states (device recovery)
            if mode_bits in (ModeBits.SLEEP_OR_ERROR_OR_NOT_A_DEVICE_OR_UNKNOWN_OR_RESET, ModeBits.STANDBY):
                freq_config = FrequencyCalculationConfig(
                    osc_freq_hz=self.radio_config.osc_freq_hz
                )
                success, *_ = await Rfm9xSx127xHandler.write_and_verify_frequency_for_khz(
                    self, freq_config, frequency_khz
                )
                return success
        raise RuntimeError(
            "Frequency write only allowed in SLEEP, STANDBY, or error/reset states "
            "(device may be recovering to known state)"
        )

    # Encapsulation getters (for Application.get_status())
    def get_current_state_name(self) -> str:
        if self.current_state_instance is not None:
            return type(self.current_state_instance).__name__
        return "None"

    def get_event_queue_size(self) -> int:
        return self.event_queue.qsize()

    def get_spi_device_id(self) -> int:
        """Return the SPI device ID (always ``int``, never ``None``)."""
        return self.radio_config.spi_device_id

    def get_ce_number(self) -> int:
        """Return the CE number (always ``int``, never ``None``)."""
        return self.radio_config.ce_number

    # Event loop control
    async def start_event_loop(self) -> None:
        self._paused = False
        # PLAN-27 FIX (§46.1.24 / KNOWN_DEFECTs §46.1.24): set the resume event so a loop that was paused resumes promptly instead of waiting up to 0.01s for the next poll.
        self._resume_event.set()
        if self.event_loop_task is None or self.event_loop_task.done():
            self.event_loop_task = asyncio.create_task(self._event_loop())
            # PLAN-15 FIX (Issue A): Capture thread ID when event loop starts
            self._event_loop_thread_id = threading.get_ident()
        # If paused, just resume; queue kept and accepting new events

    async def stop_event_loop(self, mode: StopMode = StopMode.DRAIN) -> None:
        self._stop_mode = mode
        if mode == StopMode.PAUSE:
            self._paused = True
            # PLAN-27 FIX (§46.1.24 / KNOWN_DEFECTs §46.1.24): clear the resume event so a subsequent pause waits (rather than immediately resuming). Only the PAUSE branch; DRAIN/CANCEL_ALL stop the loop entirely.
            self._resume_event.clear()
            # PLAN-20 FIX (Issue 4 / KNOWN_DEFECTs §46.1.20): Clean up waiters even
            # in PAUSE mode. Previously waiters leaked and received stale events while
            # paused. Cleanup is identical to DRAIN/CANCEL_ALL — waiters re-register if
            # needed after resume (wait_for_event called again). Loop stays running,
            # _paused=True, queue keeps accepting events.
            for waiter_list in self._event_waiters.values():
                for waiter in waiter_list:
                    if waiter.result is None:
                        waiter.event.set()
            self._event_waiters.clear()
            return

        # PLAN-8 FIX (§14.9): Clean up all pending event waiters to prevent
        # memory leak when module stops while waiters pending.
        # Signal all waiters so they don't hang indefinitely.
        for waiter_list in self._event_waiters.values():
            for waiter in waiter_list:
                if waiter.result is None:
                    waiter.event.set()
        self._event_waiters.clear()

        if self.event_loop_task and not self.event_loop_task.done():
            self.event_loop_task.cancel()
            if mode == StopMode.DRAIN:
                # Wait for task to finish draining
                with suppress(asyncio.CancelledError):
                    await self.event_loop_task
            elif mode == StopMode.CANCEL_ALL:
                # Drain queue without processing
                while not self.event_queue.empty():
                    try:
                        self.event_queue.get_nowait()
                    except Exception:
                        break
                with suppress(asyncio.CancelledError):
                    await self.event_loop_task
        # PLAN-15 FIX (Issue A): Clear thread ID on stop for proper reinitialization
        self._event_loop_thread_id = None

    async def _event_loop(self) -> None:
        try:
            while True:
                if self._paused:
                    # PLAN-27 FIX (§46.1.24 / KNOWN_DEFECTs §46.1.24): replaced asyncio.sleep(0.01) busy-wait while paused with asyncio.Event resume signaling; zero CPU when paused.
                    await self._resume_event.wait()  # Wait for resume signal instead of polling
                    continue
                event = await self.event_queue.get()

                # Buffer all events for waiters (never lose events even if dispatch fails)
                self._event_buffer[event.event_type].append(event)

                # Notify waiters atomically (before dispatch so waiters get the event)
                for waiter in self._event_waiters[event.event_type]:
                    if waiter.predicate(event) and waiter.result is None:
                        waiter.result = event
                        waiter.event.set()

                # THEN dispatch — exceptions here don't affect buffering/waiters
                try:
                    # Intercept STATE_CHANGE at module level
                    if event.event_type == EventType.STATE_CHANGE and is_state_change_event(event):
                        new_state: StateBits = event.payload.new_state if event.payload is not None else StateBits.UNDEFINED_STATE
                        self.set_current_state(new_state)

                    if self.current_state_instance is not None:
                        # PLAN-4 FIX (Item 4): dispatch dedicated lifecycle hooks based on
                        # event type. TIMER events drive on_jiffy (scheduler/timer callbacks),
                        # IDLE events drive on_idle (IdlePacer), INTERRUPT events drive
                        # on_interrupt (InterruptBridge, gpio_pin from InterruptEvent payload).
                        # on_event handles only STATE_CHANGE/COMMAND/generic events. Hooks that
                        # raise NotImplementedError (e.g. ResetState) are caught by the enclosing
                        # except block, logged, and the loop continues — no crash. Cross-reference:
                        # rfm9x_sx127x_modes.py on_jiffy/on_idle/on_interrupt, code_review-3.1.json
                        # finding 4.
                        if event.event_type == EventType.TIMER:
                            await self.current_state_instance.on_jiffy(self, self._blackboard)
                        elif event.event_type == EventType.IDLE:
                            await self.current_state_instance.on_idle(self, self._blackboard)
                        elif event.event_type == EventType.INTERRUPT:
                            # PLAN-32 FIX (Issue 1 / KNOWN_DEFECTs §38.3.3 / code_review-10.1 finding 7):
                            # INTERRUPT event payload is not an InterruptEvent. Dropping the dispatch
                            # rather than defaulting gpio_pin=0 prevents routing the interrupt to the
                            # wrong radio driver (which would corrupt that driver's state). Log a
                            # warning so the misconfiguration is visible.
                            if isinstance(event.payload, InterruptEvent):
                                await self.current_state_instance.on_interrupt(
                                    event.payload.gpio_pin, self, self._blackboard
                                )
                            else:
                                logger.warning(
                                    "INTERRUPT event payload is not an InterruptEvent; "
                                    "dropping dispatch to avoid routing the interrupt to "
                                    "the wrong radio driver.",
                                )
                        else:
                            await self.current_state_instance.on_event(event, self, self._blackboard)
                except NotImplementedError:
                    # PLAN-14 FIX (code_review-12.1 finding 12): Explicitly handle
                    # NotImplementedError from pseudo-states (ErrorState, ResetState,
                    # UnknownState, etc.) that don't implement TIMER/IDLE/INTERRUPT handlers.
                    # These should never be called due to opt-in semantics (Plan-5/7), but
                    # the handlers exist as a safety net. Log at DEBUG to avoid ERROR spam.
                    logger.debug(
                        "State %s does not handle %s events (NotImplementedError)",
                        type(self.current_state_instance).__name__,
                        event.event_type,
                    )
                    continue
                except Exception:
                    logger.exception(
                        "Event dispatch failed for event_type=%s; continuing loop",
                        event.event_type,
                    )
                    continue
        except asyncio.CancelledError:
            if self._stop_mode == StopMode.DRAIN:
                while not self.event_queue.empty():
                    try:
                        ev = self.event_queue.get_nowait()
                        if self.current_state_instance is not None:
                            await self.current_state_instance.on_event(ev, self, self._blackboard)
                    except Exception:
                        break
            raise

    async def wait_for_event(
        self,
        event_type: EventType,
        predicate: Callable[[ModuleEvent[Any]], bool] | None = None,
        timeout: float = 5.0,
    ) -> ModuleEvent[Any] | None:
        """Wait for an event matching predicate, with timeout. Replays already-buffered events."""
        check_pred = predicate or (lambda _: True)

        # PLAN-20 FIX (Issue 5 / KNOWN_DEFECTs §46.1.21): Make the replay check +
        # waiter registration atomic with a per-event-type aiologic.Lock. The prior
        # "race-free" comment was wrong: in a multi-task scenario there is a window
        # between the buffer check and waiter registration where an event could be
        # buffered and missed. Holding the lock over both steps closes that window.
        # The lock is held only for the brief check+register section, never during
        # the wait, so there is no deadlock with the event loop.
        async with self._waiter_registration_locks[event_type]:
            # Replay check: return buffered events that already match
            buffered = self._event_buffer.get(event_type)
            if buffered is not None:
                events: list[ModuleEvent[Any]] = list(buffered)
                for ev in reversed(events):
                    if check_pred(ev):
                        found: ModuleEvent[Any] = ev
                        return found

            # No match yet — register and wait
            waiter = _EventWaiter(
                predicate=check_pred,
                event=asyncio.Event(),
            )
            self._event_waiters[event_type].append(waiter)

        try:
            try:
                await asyncio.wait_for(waiter.event.wait(), timeout=timeout)
            except asyncio.TimeoutError:  # Python 3.11+: asyncio.TimeoutError is the builtin TimeoutError
            # PLAN-12 FIX (Item 4b): The prior comment asserted `asyncio.TimeoutError` is a
            # distinct alias of builtin `TimeoutError`. Root cause: since Python 3.11 they
            # are the same object (KNOWN_DEFECTs.md §4.6). Project requires >=3.11, so the
            # explicit `asyncio.TimeoutError` is correct but the comment was stale. Updated
            # to state the aliasing truth so future edits don't reintroduce the misconception.
                return None
            return waiter.result
        finally:
            # Clean up waiter from registry to prevent memory leak
            with suppress(ValueError):
                self._event_waiters[event_type].remove(waiter)

    def drain_events(self, event_type: EventType) -> list[ModuleEvent[Any]]:
        """Return and clear all buffered events of the given type."""
        buffer = self._event_buffer.get(event_type)
        if not buffer:
            return []
        events = list(buffer)
        buffer.clear()
        return events

    def get_event_history(self, event_type: EventType, limit: int | None = None) -> list[ModuleEvent[Any]]:
        """Return a copy of recent events of the given type, up to limit."""
        buffer = self._event_buffer.get(event_type)
        if not buffer:
            return []
        if limit is None or limit >= len(buffer):
            return list(buffer)
        if limit <= 0:
            return []
        return list(buffer)[-limit:]

    def get_last_event(self, event_type: EventType) -> ModuleEvent[Any] | None:
        """Return the most recent event of the given type, or None if empty."""
        buffer = self._event_buffer.get(event_type)
        return buffer[-1] if buffer else None

    def _drain_event_queue(self, event_type: EventType) -> list[ModuleEvent[Any]]:
        """Drain all events of the given type from the event queue.

        Returns the drained events. Remaining events are re-queued in order.
        Must be called from the event loop thread. Assumes single-threaded event
        loop execution — safe because called from state on_exit during event loop
        processing of STATE_CHANGE events.

        Args:
            event_type: The EventType to drain (TIMER, IDLE, etc.)

        Returns:
            List of drained ModuleEvent instances.
        """
        # PLAN-40 FIX (§47.3 / known_defects §47.3): lazily anchor _event_loop_thread_id on first
        # call to _drain_event_queue, then validate all subsequent calls. Previously the guard was
        # silently skipped when _event_loop_thread_id was None (before start_event_loop ran),
        # allowing cross-thread calls to corrupt asyncio.Queue state.
        # Cross-reference: plan-40.md §3, code_review-39.1.json finding 4.
        if self._event_loop_thread_id is None:
            self._event_loop_thread_id = threading.get_ident()
        if threading.get_ident() != self._event_loop_thread_id:
            raise RuntimeError("_drain_event_queue called from outside event loop thread")

        drained: list[ModuleEvent[Any]] = []
        remaining: list[ModuleEvent[Any]] = []

        # Drain entire queue, filtering by event_type
        while True:
            try:
                event = self.event_queue.get_nowait()
                if event.event_type == event_type:
                    drained.append(event)
                else:
                    remaining.append(event)
            except asyncio.QueueEmpty:
                break

        # Re-queue remaining events in original order
        for event in remaining:
            self.event_queue.put_nowait(event)

        return drained

    # PLAN-5 FIX (Issue 2): Add set_scheduler_registration()/get_scheduler_registration()
    # so ModuleManager can register the scheduler with the module's blackboard after
    # scheduler.register_module(). Root cause: state classes had no access to scheduler
    # registration before this API. Cross-reference: framework/scheduler.py SchedulerRegistration,
    # rfm9x_sx127x_blackboard.py Blackboard.get().
    def set_scheduler_registration(self, scheduler_registration: SchedulerRegistration) -> None:
        """Store scheduler registration in blackboard for state access.

        Called by ModuleManager after scheduler.register_module().
        States access via blackboard.get(_SCHEDULER_REGISTRATION_KEY).

        Args:
            scheduler_registration: Object implementing SchedulerRegistration protocol
                (TimerScheduler/IdlePacer/InterruptBridge composition via Scheduler class).
        """
        from ..framework.protocols import SchedulerRegistration

        # PLAN-5 FIX (Issue 2): isinstance check requires SchedulerRegistration to be
        # @runtime_checkable (Fix 1); a bare Protocol cannot be matched by isinstance().
        # SchedulerRegistration is imported under TYPE_CHECKING only, so it is not
        # bound at runtime; the lazy local import resolves the NameError on the
        # runtime isinstance() path while keeping mypy happy via the quoted annotation.
        if not isinstance(scheduler_registration, SchedulerRegistration):
            raise TypeError("scheduler_registration must implement SchedulerRegistration protocol")
        # PLAN-15 FIX (Issue B): use centralized _SCHEDULER_REGISTRATION_KEY from blackboard_keys.py for DRY compliance.
        self._blackboard.set(_SCHEDULER_REGISTRATION_KEY, scheduler_registration)

    def get_scheduler_registration(self) -> SchedulerRegistration | None:
        """Retrieve scheduler registration from blackboard (for testing/debugging)."""
        # PLAN-40 FIX (§47.2 / known_defects §47.2): add local import of SchedulerRegistration
        # inside get_scheduler_registration(). Previously SchedulerRegistration was only imported
        # under TYPE_CHECKING, causing NameError on the runtime isinstance() check. Matches the
        # same local import already used by set_scheduler_registration().
        # Cross-reference: plan-40.md §2, code_review-39.1.json finding 3.
        from ..framework.protocols import SchedulerRegistration
        # PLAN-15 FIX (Issue B): use centralized _SCHEDULER_REGISTRATION_KEY from blackboard_keys.py for DRY compliance.
        reg = self._blackboard.get(_SCHEDULER_REGISTRATION_KEY)
        return reg if isinstance(reg, SchedulerRegistration) else None
