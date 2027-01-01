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

"""Handler layer for RFM9x/SX127x LoRa frequency register operations.

Provides ``Rfm9xSx127xHandler`` as a pure stateless utility class that performs
frequency calculations, writes, and verifications against SPI driver registers.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING

from .rfm9x_sx127x_modes import ModeBits, RegisterLayout
from .spi.bus import SpiBusError

if TYPE_CHECKING:
    from .rfm9x_sx127x_module import Rfm9xSx127xModule


logger = logging.getLogger(__name__)

# SX127x frequency step divisor: 2^19 = 524288
# Derived from 32 MHz crystal oscillator: 32_000_000 / 2^19 = 61.035 Hz/step
FREQ_STEP_DIVISOR: int = 524288
# PLAN-18 FIX (Issue E): 524288 (= 2^19) was previously inlined as a magic number at the calc site; now a module-level named constant with a documented derivation, per coding culture. KNOWN_DEFECTS.md / docs/coding_culture.md.


@dataclass(frozen=True)
class FrequencyCalculationConfig:
    """Configuration for LoRa frequency register calculations."""

    osc_freq_hz: int | None = None


class Rfm9xSx127xHandler:
    """Pure stateless utility for RFM9x/SX127x register operations."""

    @staticmethod
    async def read_reg(module: "Rfm9xSx127xModule", register: int) -> int:  # noqa: UP037
        """Read a single register via module's SPI bus."""
        spi_bus = module.spi_bus
        if spi_bus is None:
            raise RuntimeError("module.spi_bus is None")
        response = await spi_bus.xfer2([register & 0x7F, 0x00])
        # PLAN-21 FIX (Issue 1 / KNOWN_DEFECTs §30.2): read_reg previously returned 0 on a
        # <2-byte SPI response, masking hardware communication errors. Fail-fast with
        # SpiBusError instead; caller MUST call bus.open() before retrying.
        if len(response) < 2:
            raise SpiBusError(
                f"SPI read_reg: expected 2 bytes, got {len(response)} for register 0x{register:02X}"
            )
        return response[1]

    @staticmethod
    async def write_reg(module: "Rfm9xSx127xModule", register: int, value: int) -> None:  # noqa: UP037
        """Write a single register via module's SPI bus."""
        spi_bus = module.spi_bus
        if spi_bus is None:
            raise RuntimeError("module.spi_bus is None")
        await spi_bus.xfer2([register | 0x80, value])

    @staticmethod
    async def set_module_mode(module: "Rfm9xSx127xModule", mode: ModeBits) -> bool:  # noqa: UP037
        """Set module operational mode using read-modify-write on RegOpMode."""
        spi_bus = module.spi_bus
        if spi_bus is None:
            raise RuntimeError("module.spi_bus is None")
        # PLAN-40 FIX (§47.1 / known_defects §47.1): wrap read_reg() calls in try/except SpiBusError.
        # read_reg() raises SpiBusError on <2-byte SPI response (PLAN-21). Previously unhandled,
        # SpiBusError would propagate and crash the application during frequency writes or mode
        # changes. Now caught at the driver layer, logged, and an error indicator returned.
        # Cross-reference: plan-40.md §1, code_review-39.1.json finding 2.
        try:
            current_value: int = await Rfm9xSx127xHandler.read_reg(
                module, RegisterLayout.REG_OP_MODE
            )
        except SpiBusError:
            logger.exception(
                "SpiBusError reading REG_OP_MODE in set_module_mode"
            )
            return False
        new_value: int = (
            current_value
            & ~RegisterLayout.RegOpMode.MASK_MODE
            & ~RegisterLayout.RegOpMode.BIT_LF
            & ~RegisterLayout.RegOpMode.MASK_LORA
            & ~RegisterLayout.RegOpMode.MASK_META
        )
        new_value |= int(mode.value) & RegisterLayout.RegOpMode.MASK_MODE
        await Rfm9xSx127xHandler.write_reg(
            module, RegisterLayout.REG_OP_MODE, new_value
        )
        return True

    @staticmethod
    async def write_and_verify_frequency_for_khz(
        module: "Rfm9xSx127xModule", freq_config: FrequencyCalculationConfig, freq_khz: int  # noqa: UP037
    ) -> tuple[bool, int, int, int, int, int, int]:
        """Write and verify frequency registers (Frf MSB/MID/LSB)."""
        spi_bus = module.spi_bus
        if spi_bus is None:
            raise RuntimeError("module.spi_bus is None")
        freq_registers = Rfm9xSx127xHandler.calc_freq_registers_for_khz(
            freq_config, freq_khz
        )
        req_msb, req_mid, req_lsb = freq_registers

        # PLAN-42 FIX (§49.2 / code_review-41.1.json finding 2): wrap the three write_reg()
        # calls in try/except SpiBusError, consistent with the read_reg() calls below
        # (PLAN-40 FIX §47.1). Write failures now return an error indicator instead of
        # propagating uncaught. Cross-reference: code_review-41.1.json finding 2.
        try:
            await Rfm9xSx127xHandler.write_reg(module, RegisterLayout.REG_FRF_MSB, req_msb)
            await Rfm9xSx127xHandler.write_reg(module, RegisterLayout.REG_FRF_MID, req_mid)
            await Rfm9xSx127xHandler.write_reg(module, RegisterLayout.REG_FRF_LSB, req_lsb)
        except SpiBusError:
            logger.exception(
                "SpiBusError writing FRF registers in write_and_verify_frequency_for_khz"
            )
            return (False, req_msb, req_mid, req_lsb, 0, 0, 0)

        # PLAN-40 FIX (§47.1 / known_defects §47.1): wrap read_reg() calls in try/except SpiBusError.
        # read_reg() raises SpiBusError on <2-byte SPI response (PLAN-21). Previously unhandled,
        # SpiBusError would propagate and crash the application during frequency writes or mode
        # changes. Now caught at the driver layer, logged, and an error indicator returned.
        # Cross-reference: plan-40.md §1, code_review-39.1.json finding 2.
        try:
            read_msb: int = await Rfm9xSx127xHandler.read_reg(module, RegisterLayout.REG_FRF_MSB)
            read_mid: int = await Rfm9xSx127xHandler.read_reg(module, RegisterLayout.REG_FRF_MID)
            read_lsb: int = await Rfm9xSx127xHandler.read_reg(module, RegisterLayout.REG_FRF_LSB)
        except SpiBusError:
            logger.exception(
                "SpiBusError reading FRF registers in write_and_verify_frequency_for_khz"
            )
            return (False, req_msb, req_mid, req_lsb, 0, 0, 0)

        success: bool = (read_msb == req_msb and read_mid == req_mid and read_lsb == req_lsb)
        return (success, req_msb, req_mid, req_lsb, read_msb, read_mid, read_lsb)

    @staticmethod
    def calc_freq_registers_for_khz(
        freq_config: FrequencyCalculationConfig, freq_khz: int
    ) -> tuple[int, int, int]:
        """Calculate frequency register values (pure calculation, no I/O).

        FSTEP derived from ``freq_config.osc_freq_hz`` or defaults to 32 000 000 Hz.
        ``freq_register_value = int((freq_khz * 1_000) / fstep)``.
        Returns (msb, mid, lsb).
        """
        osc_freq: int = freq_config.osc_freq_hz if freq_config.osc_freq_hz is not None else 32_000_000
        if freq_config.osc_freq_hz is None:
            logging.getLogger(__name__).warning(
                "%s", "osc_freq_hz not configured; defaulting to 32 MHz"
            )
        freq_register_value: int = (freq_khz * 1_000 * FREQ_STEP_DIVISOR) // osc_freq
        lsb: int = freq_register_value & 0xFF
        mid: int = (freq_register_value & 0xFF00) >> 8
        msb: int = (freq_register_value & 0xFF0000) >> 16
        return (msb, mid, lsb)
