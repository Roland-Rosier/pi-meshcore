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

"""Deterministic verification of Plan-20 Fix Issue 2 in rfm9x_sx127x_modes.py.

Issue 2 has two parts:
  1. UnknownState.on_entry widened to accept a ``blackboard`` argument and
     delegates the reset side-effect to ``module.request_reset_transition()``.
  2. ResetState.on_entry reads the INIT_DONE notifier under
     ``_INIT_DONE_NOTIFIER_KEY`` and guards the call with ``callable()`` so a
     non-callable object in the blackboard (a test misconfiguration) is handled
     gracefully instead of raising ``TypeError``.

Each case targets a single documented branch and asserts the observable contract.
"""

import inspect
from enum import Enum
from unittest.mock import MagicMock

import pytest

from pi_lora.drivers.blackboard_keys import (
    _INIT_DONE_NOTIFIER_KEY,
    _SCHEDULER_REGISTRATION_KEY,
)
from pi_lora.drivers.rfm9x_sx127x_blackboard import Blackboard
from pi_lora.drivers.rfm9x_sx127x_modes import (
    ErrorState,
    FskOokSleepState,
    ResetState,
    Rfm9xSx127xMode,
    StateBitsMapping,
    UnknownState,
    _assert_state_bits_mapping_complete,
    _ConstantsMeta,
)
from pi_lora.drivers.rfm9x_sx127x_module import Rfm9xSx127xModule
from pi_lora.drivers.rfm9x_sx127x_radio_instance import RadioInstanceConfig
from pi_lora.framework.events import EventType, InitDoneEvent
from pi_lora.framework.protocols import SchedulerRegistration
from pi_lora.types import StateBits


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


def _make_mock_module() -> MagicMock:
    """Build a module double with the lifecycle getters the base on_entry needs."""
    module = MagicMock()
    module.get_spi_device_id.return_value = 0
    module.get_ce_number.return_value = 0
    return module


def test_unknown_state_on_entry_delegates_reset() -> None:
    """UnknownState.on_entry delegates the reset side-effect to the module."""
    module = _make_mock_module()
    bb = Blackboard()
    UnknownState().on_entry(module, bb)
    module.request_reset_transition.assert_called_once_with(reason="initial_reset")


def test_reset_state_on_entry_accepts_blackboard() -> None:
    """ResetState.on_entry is callable as (module, blackboard) without TypeError."""
    module = _make_mock_module()
    bb = Blackboard()
    ResetState().on_entry(module, bb)
    ResetState().on_exit(module, bb)


def test_reset_state_on_entry_emits_init_done() -> None:
    """ResetState.on_entry emits an INIT_DONE event via the installed notifier."""
    module = Rfm9xSx127xModule(_make_radio_config(), StateBits.FSK_OOK_SLEEP)
    ResetState().on_entry(module, module._blackboard)
    event = module.event_queue.get_nowait()
    assert event.event_type == EventType.INIT_DONE
    assert isinstance(event.payload, InitDoneEvent)
    assert event.payload.final_state == StateBits.RESET_STATE
    assert event.payload.success is True
    assert event.payload.detail == "reset_complete"


def test_reset_state_on_entry_handles_non_callable_gracefully() -> None:
    """A non-callable object under the notifier key is skipped, not TypeError."""
    module = _make_mock_module()
    bb = Blackboard()
    bb.set(_INIT_DONE_NOTIFIER_KEY, "not-callable")
    ResetState().on_entry(module, bb)
    module.event_queue.put_nowait.assert_not_called()


def test_reset_state_on_entry_handles_missing_notifier_gracefully() -> None:
    """A missing notifier key is skipped (None guard), not TypeError."""
    module = _make_mock_module()
    bb = Blackboard()
    ResetState().on_entry(module, bb)
    module.event_queue.put_nowait.assert_not_called()


def test_base_mode_on_entry_accepts_blackboard() -> None:
    """The base Rfm9xSx127xMode lifecycle hooks accept the blackboard argument."""
    module = _make_mock_module()
    bb = Blackboard()
    Rfm9xSx127xMode().on_entry(module, bb)
    Rfm9xSx127xMode().on_exit(module, bb)


def test_mode_constants_immutability() -> None:
    """The metaclass forbids reassignment of class-level mode constants."""
    with pytest.raises(AttributeError):
        ErrorState.STATE_BITS = 99  # type: ignore[assignment]


def test_state_bits_mapping_complete() -> None:
    """Every StateBits maps to exactly one mode class (no missing/extra)."""
    _assert_state_bits_mapping_complete()


def test_state_bits_mapping_from_bits_returns_class() -> None:
    """StateBitsMapping.from_bits resolves the concrete mode class for a bit."""
    mapped = StateBitsMapping.from_bits(StateBits.FSK_OOK_SLEEP)
    assert mapped.value is FskOokSleepState
    assert mapped.value.STATE_BITS is StateBits.FSK_OOK_SLEEP


def test_opt_in_to_scheduler_accepts_valid_scheduler_registration() -> None:
    """A valid SchedulerRegistration double has set_timer_interval/set_idle_enabled called."""
    module = _make_mock_module()
    bb = Blackboard()
    sched = MagicMock(spec=SchedulerRegistration)
    bb.set(_SCHEDULER_REGISTRATION_KEY, sched)
    Rfm9xSx127xMode()._opt_in_to_scheduler(module, bb, interval=0.1, idle_enabled=True)
    sched.set_timer_interval.assert_called_once_with(module, 0.1)
    sched.set_idle_enabled.assert_called_once_with(module, True)


def test_opt_in_to_scheduler_skips_non_conforming_blackboard_value() -> None:
    """A non-conforming value under the scheduler key is skipped without AttributeError."""
    module = _make_mock_module()
    bb = Blackboard()
    bb.set(_SCHEDULER_REGISTRATION_KEY, "not-a-scheduler")
    Rfm9xSx127xMode()._opt_in_to_scheduler(module, bb, interval=0.1, idle_enabled=True)
    # No AttributeError raised; the non-conforming value is silently skipped.
    assert bb.get(_SCHEDULER_REGISTRATION_KEY) == "not-a-scheduler"


def test_opt_out_from_scheduler_skips_non_conforming_blackboard_value() -> None:
    """A non-conforming value under the scheduler key is skipped without AttributeError."""
    module = _make_mock_module()
    bb = Blackboard()
    bb.set(_SCHEDULER_REGISTRATION_KEY, "not-a-scheduler")
    Rfm9xSx127xMode()._opt_out_from_scheduler(module, bb)
    # No AttributeError raised; the non-conforming value is silently skipped.
    assert bb.get(_SCHEDULER_REGISTRATION_KEY) == "not-a-scheduler"


def test_opt_out_from_scheduler_calls_set_timer_interval_and_set_idle_enabled() -> None:
    """A valid SchedulerRegistration double has set_timer_interval/set_idle_enabled called."""
    module = _make_mock_module()
    bb = Blackboard()
    sched = MagicMock(spec=SchedulerRegistration)
    bb.set(_SCHEDULER_REGISTRATION_KEY, sched)
    Rfm9xSx127xMode()._opt_out_from_scheduler(module, bb)
    sched.set_timer_interval.assert_called_once_with(module, None)
    sched.set_idle_enabled.assert_called_once_with(module, False)


def test_opt_out_from_scheduler_no_uses_cast() -> None:
    """The opt-out method uses an isinstance guard, not cast(), for runtime safety."""
    source = inspect.getsource(Rfm9xSx127xMode)
    assert "cast(SchedulerRegistration" not in source
    assert "isinstance(sched, SchedulerRegistration)" in source


# PLAN-39 FIX (Issue A / KNOWN_DEFECTs §46.1.10) negative tests: prove the
# _ConstantsMeta.__new__ validation fires at class-definition time. NoConstants uses
# _ConstantsMeta as metaclass (standalone) because getattr falls back to inherited
# _Constants -- a subclass of Rfm9xSx127xMode omitting _Constants would inherit it and
# NOT raise. NoStateBits defines its own _Constants (shadowing inherited) without
# STATE_BITS, which DOES raise. Cross-reference: plan-39.md §2, KNOWN_DEFECTs §46.1.10.
def test_metaclass_rejects_missing_constants() -> None:
    """A mode subclass with no _Constants namespace is rejected at definition time."""
    with pytest.raises(TypeError) as exc_info:
        class NoConstants(metaclass=_ConstantsMeta):
            pass
    assert "must define a nested _Constants" in str(exc_info.value)


def test_metaclass_rejects_missing_state_bits() -> None:
    """A _Constants enum without STATE_BITS is rejected at definition time."""
    with pytest.raises(TypeError) as exc_info:
        class NoStateBits(Rfm9xSx127xMode):
            class _Constants(Enum):
                MODE_BITS = 0  # no STATE_BITS member
    assert "_Constants must define a STATE_BITS" in str(exc_info.value)
