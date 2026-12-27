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

"""Regression tests for PLAN-37 Fix 1 (KNOWN_DEFECTs §40.3 Finding 9).

``Rfm9xSx127xModule.init_spi_bus()`` suppressed ``SpiBusError`` only when
``PI_LORA_ALLOW_NO_HARDWARE`` exactly equaled ``"true"`` (case-insensitive).
Values ``"1"``, ``"yes"``, ``"on"`` were silently treated as False and re-raised
the error. Fix 1 widened the truthy acceptance to the common env-var boolean
conventions ``{"true", "1", "yes", "on"}`` (all already ``.lower()``-normalized).

These tests verify the widened acceptance off-device (error suppressed, warning
logged once) while keeping real hardware behavior intact: any non-truthy value
and the default (flag unset) re-raises ``SpiBusError``. Real hardware behavior
is unchanged; only truthy-value acceptance changed.
"""

from __future__ import annotations

import os
from typing import Any
from unittest.mock import patch

import pytest

from pi_lora.drivers.spi.bus import SpiBus, SpiBusError


class _OpenErrorBus:
    """Fake ``SpiBus`` whose ``open()`` always raises ``SpiBusError``."""

    def open(self) -> None:
        raise SpiBusError("SPI bus open failed (test bus). Bus is closed.")

    def close(self) -> None:
        pass


class _SpySpiBusFactory:
    """Spy ``SpiBusFactory`` returning a bus whose ``open()`` raises ``SpiBusError``.

    Records every created bus so tests can assert exactly one bus was created and
    that it is the one assigned to ``module.spi_bus``.
    """

    def __init__(self) -> None:
        self.created: list[SpiBus] = []

    def create(
        self, bus: int, device: int, *, xfer_timeout: float = 5.0
    ) -> SpiBus:
        bus_obj: SpiBus = _OpenErrorBus()
        self.created.append(bus_obj)
        return bus_obj


def _make_module() -> Any:
    """Build a module with a spy factory whose bus open() raises SpiBusError."""
    from pi_lora.drivers.rfm9x_sx127x_modes import StateBits
    from pi_lora.drivers.rfm9x_sx127x_module import Rfm9xSx127xModule
    from pi_lora.drivers.rfm9x_sx127x_radio_instance import RadioInstanceConfig

    radio_config: RadioInstanceConfig = RadioInstanceConfig(
        module_name="LoPi4", spi_device_id=0, ce_number=0, device_name="RFM95W",
        min_radio_freq_hz=800000, max_radio_freq_hz=900000, osc_freq_hz=32_000_000,
        family_name="RFM9X", test_invalid_frequencies_hz=(999999,),
        dio_gpio_mappings=("DIO0:WPi6", "DIO5:WPi5"), antenna_type=None, antenna_gain_db=None,
    )
    return Rfm9xSx127xModule(
        radio_config, StateBits.UNKNOWN_STATE, spi_factory=_SpySpiBusFactory()
    )


class TestInitSpiBusConditionalSuppression:
    """Verify ``init_spi_bus()`` truthy/falsy ``PI_LORA_ALLOW_NO_HARDWARE`` guard."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "env_value",
        ["1", "yes", "on", "YES", "ON", "true", "True", "TRUE", "tRuE"],
    )
    async def test_truthy_env_values_suppress_spi_bus_error(
        self, env_value: str
    ) -> None:
        """Truthy env values (incl. widened "1"/"yes"/"on") suppress SpiBusError.

        Fix 1 widened truthy acceptance to {"true", "1", "yes", "on"} (all
        ``.lower()``-normalized). The error is suppressed, the warning is logged
        exactly once, and the bus is assigned to ``module.spi_bus``. Cross-reference:
        rfm9x_sx127x_module.py init_spi_bus() guard, KNOWN_DEFECTs §40.3 Finding 9.
        """
        from pi_lora.drivers.rfm9x_sx127x_module import logger

        module = _make_module()
        spy: _SpySpiBusFactory = module._spi_factory  # type: ignore[attr-defined]
        assert isinstance(spy, _SpySpiBusFactory)

        with patch.dict(os.environ, {"PI_LORA_ALLOW_NO_HARDWARE": env_value}), patch.object(
            logger, "warning", autospec=True
        ) as mock_warning:
            await module.init_spi_bus()
            mock_warning.assert_called_once()

        # Error suppressed off-device; the fake bus is assigned.
        assert module.spi_bus is not None
        assert spy.created == [module.spi_bus]

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "env_value",
        ["false", "0", "no", "off", "FALSE", "NO", "Off", "maybe", "tru"],
    )
    async def test_falsy_env_values_reraise_spi_bus_error(
        self, env_value: str
    ) -> None:
        """Falsy env values re-raise SpiBusError (real hardware behavior)."""
        module = _make_module()

        with patch.dict(os.environ, {"PI_LORA_ALLOW_NO_HARDWARE": env_value}), pytest.raises(
            SpiBusError
        ):
            await module.init_spi_bus()

        # Bus was created (factory.create ran) but open() raised, so spi_bus is set.
        assert module.spi_bus is not None

    @pytest.mark.asyncio
    async def test_default_env_value_reraises_spi_bus_error(self) -> None:
        """Default (flag unset) re-raises SpiBusError; default is "false"."""
        module = _make_module()

        # Ensure the flag is absent (os.environ default "false" path exercised).
        with patch.dict(os.environ, {}, clear=True), pytest.raises(SpiBusError):
            await module.init_spi_bus()

        assert module.spi_bus is not None
