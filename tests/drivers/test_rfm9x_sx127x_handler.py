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

"""Tests for defect §47.1: SpiBusError handling in Rfm9xSx127xHandler."""

import pytest

from pi_lora.drivers.rfm9x_sx127x_handler import (
    FrequencyCalculationConfig,
    Rfm9xSx127xHandler,
)
from pi_lora.drivers.rfm9x_sx127x_modes import ModeBits
from pi_lora.drivers.spi.bus import SpiBusError


class _StubSpiBus:
    """Minimal stub SPI bus with an awaitable ``xfer2`` for handler error-path tests."""

    async def xfer2(self, data: list[int]) -> list[int]:
        return [0x00, 0x00]


class _StubModule:
    """Minimal module stub with a non-None ``spi_bus`` for handler error-path tests."""

    def __init__(self) -> None:
        self.spi_bus: object = _StubSpiBus()


@pytest.mark.asyncio
async def test_set_module_mode_returns_false_on_spibuserror(
    monkeypatch: pytest.MonkeyPatch, caplog: object
) -> None:
    async def _raise(*_a: object, **_k: object) -> None:
        raise SpiBusError("SPI response < 2 bytes")

    monkeypatch.setattr(Rfm9xSx127xHandler, "read_reg", staticmethod(_raise))

    module = _StubModule()
    result = await Rfm9xSx127xHandler.set_module_mode(
        module, ModeBits.SLEEP_OR_ERROR_OR_NOT_A_DEVICE_OR_UNKNOWN_OR_RESET
    )

    assert result is False
    assert "SpiBusError" in caplog.text


@pytest.mark.asyncio
async def test_write_and_verify_frequency_for_khz_returns_false_on_spibuserror(
    monkeypatch: pytest.MonkeyPatch, caplog: object
) -> None:
    async def _raise(*_a: object, **_k: object) -> None:
        raise SpiBusError("SPI response < 2 bytes")

    monkeypatch.setattr(Rfm9xSx127xHandler, "read_reg", staticmethod(_raise))

    module = _StubModule()
    config = FrequencyCalculationConfig()
    result = await Rfm9xSx127xHandler.write_and_verify_frequency_for_khz(
        module, config, 868000
    )

    assert result[0] is False


@pytest.mark.asyncio
async def test_write_and_verify_frequency_for_khz_write_reg_spibuserror_returns_false(
    monkeypatch: pytest.MonkeyPatch, caplog: object
) -> None:
    """§49.2: write_reg() SpiBusError in write_and_verify_frequency_for_khz returns (False, ...) instead of propagating."""
    async def _raise_write(*_a: object, **_k: object) -> None:
        raise SpiBusError("SPI write failed")

    monkeypatch.setattr(Rfm9xSx127xHandler, "write_reg", staticmethod(_raise_write))

    module = _StubModule()
    config = FrequencyCalculationConfig()
    result = await Rfm9xSx127xHandler.write_and_verify_frequency_for_khz(
        module, config, 868000
    )

    assert result[0] is False
    assert result[4:] == (0, 0, 0)
