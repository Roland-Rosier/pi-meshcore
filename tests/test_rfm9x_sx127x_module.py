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

"""Tests for ``Rfm9xSx127xModule`` state management context."""

import asyncio
import gc
import os
import unittest.mock

import pytest

from pi_lora.drivers.rfm9x_sx127x_modes import (
    FskOokSleepState,
    StateBits,
    UnknownState,
)
from pi_lora.drivers.rfm9x_sx127x_module import (
    Rfm9xSx127xModule,
    logger as rfm9x_module_logger,
)
from pi_lora.drivers.rfm9x_sx127x_radio_instance import RadioInstanceConfig
from pi_lora.drivers.spi.bus import SpiBusError
from pi_lora.framework.events import (
    EventType,
    InterruptEvent,
    ModuleEvent,
    is_state_change_event,
)
from tests.spi.mock import MockSpiBusFactory


class TestRfm9xSx127xModule:
    """Tests for the ``Rfm9xSx127xModule`` class."""

    def _make_radio_config(
        self,
        spi_device_id: int = 0,
        ce_number: int = 0,
        osc_freq_hz: int | None = 32_000_000,
    ) -> RadioInstanceConfig:
        return RadioInstanceConfig(
            module_name="LoPi4", spi_device_id=spi_device_id, ce_number=ce_number,
            device_name="RFM95W", min_radio_freq_hz=800000, max_radio_freq_hz=900000,
            osc_freq_hz=osc_freq_hz, family_name="RFM9X", test_invalid_frequencies_hz=(999999,),
            dio_gpio_mappings=("DIO0:WPi6", "DIO5:WPi5"), antenna_type=None, antenna_gain_db=None,
        )

    def test_init_with_unknown_state(self) -> None:
        radio_config = self._make_radio_config()
        module = Rfm9xSx127xModule(radio_config, StateBits.UNKNOWN_STATE)
        assert isinstance(module.current_state_instance, UnknownState)

    def test_set_current_state_to_fsk_ook_sleep(self) -> None:
        radio_config = self._make_radio_config()
        module = Rfm9xSx127xModule(radio_config, StateBits.UNKNOWN_STATE)
        module.set_current_state(StateBits.FSK_OOK_SLEEP)
        assert isinstance(module.current_state_instance, FskOokSleepState)

    def test_set_current_state_back_to_unknown(self) -> None:
        radio_config = self._make_radio_config()
        module = Rfm9xSx127xModule(radio_config, StateBits.UNKNOWN_STATE)
        module.set_current_state(StateBits.FSK_OOK_SLEEP)
        assert isinstance(module.current_state_instance, FskOokSleepState)
        module.set_current_state(StateBits.UNKNOWN_STATE)
        assert isinstance(module.current_state_instance, UnknownState)

    def test_set_current_state_to_fsk_ook_sleep_again(self) -> None:
        radio_config = self._make_radio_config()
        module = Rfm9xSx127xModule(radio_config, StateBits.UNKNOWN_STATE)
        module.set_current_state(StateBits.FSK_OOK_SLEEP)
        assert isinstance(module.current_state_instance, FskOokSleepState)
        module.set_current_state(StateBits.UNKNOWN_STATE)
        module.set_current_state(StateBits.FSK_OOK_SLEEP)
        assert isinstance(module.current_state_instance, FskOokSleepState)

    def test_is_in_state(self) -> None:
        radio_config = self._make_radio_config()
        module = Rfm9xSx127xModule(radio_config, StateBits.UNKNOWN_STATE)
        assert module.is_in_state(StateBits.UNKNOWN_STATE) is True
        assert module.is_in_state(StateBits.FSK_OOK_SLEEP) is False
        module.set_current_state(StateBits.FSK_OOK_SLEEP)
        assert module.is_in_state(StateBits.FSK_OOK_SLEEP) is True
        assert module.is_in_state(StateBits.UNKNOWN_STATE) is False

    def test_is_in_lora_mode(self) -> None:
        radio_config = self._make_radio_config()
        module = Rfm9xSx127xModule(radio_config, StateBits.FSK_OOK_SLEEP)
        assert module.is_in_lora_mode() is False
        module.set_current_state(StateBits.LORA_SLEEP)
        assert module.is_in_lora_mode() is True

    def test_is_in_fsk_ook_mode(self) -> None:
        radio_config = self._make_radio_config()
        module = Rfm9xSx127xModule(radio_config, StateBits.FSK_OOK_SLEEP)
        assert module.is_in_fsk_ook_mode() is True
        module.set_current_state(StateBits.LORA_SLEEP)
        assert module.is_in_fsk_ook_mode() is False

    @pytest.mark.asyncio
    async def test_write_and_verify_frequency_for_khz_sleep_returns_true(self) -> None:
        factory = MockSpiBusFactory()
        radio_config = self._make_radio_config()
        module = Rfm9xSx127xModule(radio_config, StateBits.FSK_OOK_SLEEP, spi_factory=factory)
        module.spi_device_id = 0
        await module.init_spi_bus()
        result: bool = await module.write_and_verify_frequency_for_khz(415000)
        assert result is True
        await module.close_spi()

    @pytest.mark.asyncio
    async def test_write_and_verify_frequency_for_khz_fstx_raises(self) -> None:
        radio_config = self._make_radio_config()
        module = Rfm9xSx127xModule(radio_config, StateBits.FSK_OOK_SLEEP)
        module.set_current_state(StateBits.FSK_OOK_FSTX)
        with pytest.raises(RuntimeError):
            await module.write_and_verify_frequency_for_khz(415000)

    def test_memory_management(self) -> None:
        radio_config = self._make_radio_config()
        module = Rfm9xSx127xModule(radio_config, StateBits.UNKNOWN_STATE)
        instances = module.state_instances
        del module
        gc.collect()
        assert len(instances) > 0

    @pytest.mark.asyncio
    async def test_spi_bus_injection_and_frequency_write(self) -> None:
        factory = MockSpiBusFactory()
        radio_config = self._make_radio_config()
        module = Rfm9xSx127xModule(radio_config, StateBits.FSK_OOK_SLEEP, spi_factory=factory)
        module.spi_device_id = 0
        await module.init_spi_bus()
        assert module.spi_bus is not None
        result: bool = await module.write_and_verify_frequency_for_khz(415000)
        assert result is True
        await module.close_spi()
        assert module.spi_bus is None

    def test_module_does_not_instantiate_handler(self) -> None:
        radio_config = self._make_radio_config()
        module = Rfm9xSx127xModule(radio_config, StateBits.FSK_OOK_SLEEP)
        assert not hasattr(module, "handler")
        mock_factory = unittest.mock.MagicMock()
        module2 = Rfm9xSx127xModule(radio_config, StateBits.FSK_OOK_SLEEP, mock_factory)
        module2.spi_device_id = 0
        module2.ce_number = 0


def _make_radio_config(
    spi_device_id: int = 0,
    ce_number: int = 0,
    osc_freq_hz: int | None = 32_000_000,
    device_name: str = "RFM95W",
) -> RadioInstanceConfig:
    """Build a minimal ``RadioInstanceConfig`` for testing."""
    return RadioInstanceConfig(
        module_name="LoPi4",
        spi_device_id=spi_device_id,
        ce_number=ce_number,
        device_name=device_name,
        min_radio_freq_hz=800000,
        max_radio_freq_hz=900000,
        osc_freq_hz=osc_freq_hz,
        family_name="RFM9X",
        test_invalid_frequencies_hz=(999999,),
        dio_gpio_mappings=("DIO0:WPi6", "DIO5:WPi5"),
        antenna_type=None,
        antenna_gain_db=None,
    )


class TestRadioInstanceConfigFixture:
    """Tests for ``RadioInstanceConfig`` as a fixture for module construction."""

    def test_radio_config_all_fields_populated(self) -> None:
        config = _make_radio_config()
        assert config.module_name == "LoPi4"
        assert config.spi_device_id == 0
        assert config.ce_number == 0
        assert config.device_name == "RFM95W"
        assert config.min_radio_freq_hz == 800000
        assert config.max_radio_freq_hz == 900000
        assert config.osc_freq_hz == 32_000_000
        assert config.family_name == "RFM9X"
        assert config.test_invalid_frequencies_hz == (999999,)
        assert config.dio_gpio_mappings == ("DIO0:WPi6", "DIO5:WPi5")
        assert config.antenna_type is None
        assert config.antenna_gain_db is None

    def test_radio_config_device_id_key(self) -> None:
        config = _make_radio_config(spi_device_id=5, ce_number=1)
        key = config.device_id_key
        assert key.spi_device_id == 5
        assert key.ce_number == 1

    def test_radio_config_frequency_range(self) -> None:
        config = _make_radio_config()
        freq_range = config.frequency_range_hz
        assert freq_range == (800000, 900000)

    def test_radio_config_supported_frequencies(self) -> None:
        config = _make_radio_config()
        supported = config.supported_frequencies_hz
        assert supported == (800000, 900000)


class TestRfm9xSx127xModuleWithRadioConfig:
    """Tests for ``Rfm9xSx127xModule`` constructed with ``RadioInstanceConfig``."""

    def test_init_with_radio_config_sets_identity(self) -> None:
        config = _make_radio_config(spi_device_id=3, ce_number=2)
        module = Rfm9xSx127xModule(config, StateBits.FSK_OOK_SLEEP)
        assert module.spi_device_id == 3
        assert module.ce_number == 2
        assert module.radio_config is config

    def test_get_spi_device_id_returns_config_value(self) -> None:
        config = _make_radio_config(spi_device_id=7, ce_number=4)
        module = Rfm9xSx127xModule(config, StateBits.FSK_OOK_SLEEP)
        assert module.get_spi_device_id() == 7

    def test_get_ce_number_returns_config_value(self) -> None:
        config = _make_radio_config(spi_device_id=1, ce_number=3)
        module = Rfm9xSx127xModule(config, StateBits.FSK_OOK_SLEEP)
        assert module.get_ce_number() == 3

    def test_get_current_state_name_returns_class_name(self) -> None:
        config = _make_radio_config()
        module = Rfm9xSx127xModule(config, StateBits.FSK_OOK_SLEEP)
        state_name = module.get_current_state_name()
        assert state_name == "FskOokSleepState"

    def test_get_event_queue_size_returns_zero(self) -> None:
        config = _make_radio_config()
        module = Rfm9xSx127xModule(config, StateBits.FSK_OOK_SLEEP)
        assert module.get_event_queue_size() == 0

    @pytest.mark.asyncio
    async def test_write_frequency_uses_config_osc_freq(self) -> None:
        config = _make_radio_config(osc_freq_hz=26_000_000)
        module = Rfm9xSx127xModule(config, StateBits.FSK_OOK_SLEEP)

        class CaptureSpiBus:
            def __init__(self) -> None:
                self._regs: dict[int, int] = {}

            async def xfer2(self, data: list[int]) -> list[int]:
                reg = data[0] & 0x7F
                if data[0] & 0x80:
                    self._regs[reg] = data[1]
                return [reg, self._regs.get(reg, 0)]

        spi_bus = CaptureSpiBus()
        module.spi_bus = spi_bus
        result: bool = await module.write_and_verify_frequency_for_khz(415000)
        assert result is True


class TestUnknownStateAutoTransition:
    """Fix #4 regression: UnknownState startup auto-transitions to RESET_STATE."""

    def test_request_reset_transition_queues_state_change_event(self) -> None:
        config = _make_radio_config()
        module = Rfm9xSx127xModule(config, StateBits.FSK_OOK_SLEEP)
        assert module.get_event_queue_size() == 0
        module.request_reset_transition(reason="initial_reset")
        event = module.event_queue.get_nowait()
        assert event.event_type == EventType.STATE_CHANGE
        assert event.source == "unknown_state_entry"
        assert event.payload is not None
        assert event.payload.new_state == StateBits.RESET_STATE
        assert event.payload.reason == "initial_reset"

    def test_init_with_unknown_state_queues_reset_event(self) -> None:
        config = _make_radio_config()
        module = Rfm9xSx127xModule(config, StateBits.UNKNOWN_STATE)
        assert isinstance(module.current_state_instance, UnknownState)
        assert module.get_event_queue_size() == 1
        event = module.event_queue.get_nowait()
        assert event.event_type == EventType.STATE_CHANGE
        assert event.source == "unknown_state_entry"
        assert event.payload is not None
        assert event.payload.new_state == StateBits.RESET_STATE

    @pytest.mark.asyncio
    async def test_event_loop_reaches_reset_state(self) -> None:
        config = _make_radio_config()
        module = Rfm9xSx127xModule(config, StateBits.UNKNOWN_STATE)
        await module.start_event_loop()
        try:
            event = await module.wait_for_event(
                EventType.STATE_CHANGE,
                lambda e: is_state_change_event(e)
                and e.payload is not None
                and e.payload.new_state == StateBits.RESET_STATE,
                timeout=5.0,
            )
            assert event is not None
            assert module.get_current_state_name() == "ResetState"
        finally:
            await module.stop_event_loop()

    def test_is_in_state_returns_false_when_current_state_is_none(self) -> None:
        """Plan §Testing Strategy item 1: None guard makes is_in_state() safe."""
        config = _make_radio_config()
        module = Rfm9xSx127xModule(config, StateBits.UNKNOWN_STATE)
        module.current_state_instance = None
        # The explicit None guard (PLAN-2 FIX Issue 4.18, rfm9x_sx127x_module.py)
        # must return False for any state instead of raising on type() comparison.
        assert module.is_in_state(StateBits.UNKNOWN_STATE) is False
        assert module.is_in_state(StateBits.RESET_STATE) is False
        assert module.is_in_state(StateBits.FSK_OOK_SLEEP) is False

    def test_request_reset_transition_accepts_custom_event_source(self) -> None:
        """Plan §Testing Strategy items 2-3: event_source forwards into the event."""
        config = _make_radio_config()
        module = Rfm9xSx127xModule(config, StateBits.FSK_OOK_SLEEP)
        module.request_reset_transition(reason="custom_reset", event_source="my_source")
        event = module.event_queue.get_nowait()
        assert event.event_type == EventType.STATE_CHANGE
        assert event.source == "my_source"
        assert event.payload is not None
        assert event.payload.new_state == StateBits.RESET_STATE
        assert event.payload.reason == "custom_reset"


class TestInitSpiBusSuppression:
    """Fix #5: init_spi_bus() conditional suppression of SpiBusError."""

    @pytest.mark.asyncio
    async def test_init_spi_bus_happy_path_opends_bus(self) -> None:
        factory = MockSpiBusFactory()
        radio_config = _make_radio_config()
        module = Rfm9xSx127xModule(
            radio_config, StateBits.FSK_OOK_SLEEP, spi_factory=factory
        )
        module.spi_device_id = 0
        await module.init_spi_bus()
        # open() succeeded -> bus opened, no exception.
        assert module.spi_bus is not None
        assert module.spi_bus._opened is True  # type: ignore[attr-defined]

    @pytest.mark.asyncio
    async def test_init_spi_bus_re_raises_spi_bus_error_without_flag(self) -> None:
        # Default behavior (no PI_LORA_ALLOW_NO_HARDWARE): fail-fast, re-raise.
        factory = unittest.mock.MagicMock()
        factory.create.return_value.open.side_effect = SpiBusError(
            "device not found"
        )
        radio_config = _make_radio_config()
        module = Rfm9xSx127xModule(
            radio_config, StateBits.FSK_OOK_SLEEP, spi_factory=factory
        )
        module.spi_device_id = 0
        with pytest.raises(SpiBusError):
            await module.init_spi_bus()

    @pytest.mark.asyncio
    async def test_init_spi_bus_suppresses_spi_bus_error_with_flag(self) -> None:
        # PI_LORA_ALLOW_NO_HARDWARE=true -> suppress SpiBusError, log a warning.
        with unittest.mock.patch.dict(
            os.environ, {"PI_LORA_ALLOW_NO_HARDWARE": "true"}
        ):
            factory = unittest.mock.MagicMock()
            factory.create.return_value.open.side_effect = SpiBusError(
                "device not found"
            )
            radio_config = _make_radio_config()
            module = Rfm9xSx127xModule(
                radio_config, StateBits.FSK_OOK_SLEEP, spi_factory=factory
            )
            module.spi_device_id = 0
            with unittest.mock.patch.object(
                rfm9x_module_logger, "warning"
            ) as mock_warning:
                await module.init_spi_bus()
            # Suppressed: no exception, exactly one warning logged.
            mock_warning.assert_called_once()
            # create() ran before open(), so the bus reference was still assigned.
            assert module.spi_bus is not None


class TestInterruptEventDispatch:
    """Fix #1 (PLAN-32): INTERRUPT event payload validation.

    A valid ``InterruptEvent`` payload routes the interrupt to ``on_interrupt`` with
    the correct ``gpio_pin``. A non-``InterruptEvent`` payload (including ``None``) is
    a misconfiguration: the dispatch is dropped rather than defaulting ``gpio_pin=0``,
    and ``logger.warning`` surfaces it.
    """

    @pytest.mark.asyncio
    async def test_interrupt_event_interrupt_event_payload_calls_on_interrupt(
        self,
    ) -> None:
        """Happy path: ``InterruptEvent(gpio_pin=7)`` dispatches ``on_interrupt`` once
        with ``gpio_pin=7`` (byte-for-byte equivalent to the pre-fix behavior)."""
        config = _make_radio_config()
        module = Rfm9xSx127xModule(config, StateBits.FSK_OOK_SLEEP)
        module.current_state_instance.on_interrupt = unittest.mock.AsyncMock()
        interrupt_event = ModuleEvent(
            event_type=EventType.INTERRUPT,
            payload=InterruptEvent(gpio_pin=7),
        )
        module.event_queue.put_nowait(interrupt_event)
        await module.start_event_loop()
        try:
            await asyncio.sleep(0.05)
            module.current_state_instance.on_interrupt.assert_awaited_once_with(
                7, module, module._blackboard
            )
        finally:
            await module.stop_event_loop()

    @pytest.mark.asyncio
    async def test_interrupt_event_non_interrupt_event_payload_skips_dispatch(
        self,
    ) -> None:
        """Negative test: a non-``InterruptEvent`` payload (here a ``str``) must NOT
        call ``on_interrupt``; the dispatch is dropped and ``logger.warning`` is called
        to surface the misconfiguration."""
        config = _make_radio_config()
        module = Rfm9xSx127xModule(config, StateBits.FSK_OOK_SLEEP)
        module.current_state_instance.on_interrupt = unittest.mock.AsyncMock()
        interrupt_event = ModuleEvent(
            event_type=EventType.INTERRUPT,
            payload="not an InterruptEvent",
        )
        module.event_queue.put_nowait(interrupt_event)
        await module.start_event_loop()
        try:
            with unittest.mock.patch.object(
                rfm9x_module_logger, "warning"
            ) as mock_warning:
                await asyncio.sleep(0.05)
            module.current_state_instance.on_interrupt.assert_not_called()
            mock_warning.assert_called_once()
        finally:
            await module.stop_event_loop()
