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

"""Integration tests for LoRa module detection using FakeSpiDev."""

import os
import sys

# Add the project root to path
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
# sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), 'src'))
current_dir = os.path.abspath(os.path.dirname(__file__))
# project_root = os.path.abspath(os.path.join(current_dir, '..'))
project_root = os.path.abspath(os.path.join(current_dir, '..', 'src'))

if project_root not in sys.path:
    sys.path.append(project_root)
    print(f"✅ Added project root to sys.path: {project_root}")

from unittest.mock import patch

import pytest

from fakes import FakeSpiDev
from pi_lora.drivers.lora_detection import LoRaModuleDetector, logger
from pi_lora.drivers.lora_module import LoRaModule


class _CloseFakeSpiDev:
    """Minimal SPI device whose close() raises a caller-supplied exception."""

    def __init__(self, ce_pin: int, close_exc: Exception) -> None:
        self.ce_pin = ce_pin
        self._close_exc = close_exc
        self._opened = False

    def open(self, bus: int, device: int) -> None:
        self._opened = True

    def close(self) -> None:
        raise self._close_exc


class TestLoRaModuleDetection:
    """Test cases for LoRa module detection using FakeSpiDev."""

    def test_rfm95w_detection(self) -> None:
        """Test detection of RFM95W module type."""
        fake = FakeSpiDev(module_type="rfm95w")

        # Simulate the initialization sequence
        fake.open(0, 0)

        # Check silicon revision (register 0x42)
        response = fake.xfer2([0x42, 0x00])  # Read register 0x42
        assert response[1] == 0x12  # RFM95W silicon revision

        # Check high frequency support (RFM95W does not support LF mode, so only HF bands)
        assert fake.is_frequency_supported(1015000) is True

        # Check LF mode retention
        fake.set_register(FakeSpiDev.REG_OP_MODE, FakeSpiDev.MODE_SLEEP | FakeSpiDev.BIT_LF_MODE_ON)
        fake.set_register(FakeSpiDev.REG_OP_MODE, FakeSpiDev.MODE_STANDBY | FakeSpiDev.BIT_LF_MODE_ON)
        current_op_mode = fake.get_register(FakeSpiDev.REG_OP_MODE)
        assert (current_op_mode & FakeSpiDev.BIT_LF_MODE_ON) == FakeSpiDev.BIT_LF_MODE_ON

    def test_rfm98w_detection(self) -> None:
        """Test detection of RFM98W module type."""
        fake = FakeSpiDev(module_type="rfm98w")

        # Simulate the initialization sequence
        fake.open(0, 0)

        # Check silicon revision (register 0x42)
        response = fake.xfer2([0x42, 0x00])  # Read register 0x42
        assert response[1] == 0x19  # RFM98W silicon revision

        # Check low frequency support
        freq_khz = 415000
        assert fake.is_frequency_supported(freq_khz) is True

        # Check high frequency not supported
        assert fake.is_frequency_supported(1015000) is False

    def test_multi_band_detection(self) -> None:
        """Test detection of multi-band module type."""
        fake = FakeSpiDev(module_type="multi_band")

        # Simulate the initialization sequence
        fake.open(0, 0)

        # Check both high and low frequency support
        assert fake.is_frequency_supported(1015000) is True
        assert fake.is_frequency_supported(415000) is True

    def test_none_module_detection(self) -> None:
        """Test handling of 'none' module type."""
        fake = FakeSpiDev(module_type="none")

        # Should raise OSError on open
        with pytest.raises(OSError):
            fake.open(0, 0)

    def test_frequency_calculation(self) -> None:
        """Test frequency calculation from register values."""
        fake = FakeSpiDev()

        # Test various frequencies
        test_cases = [
            (0x00, 0x00, 0x00, 0),  # Zero frequency
            (0x12, 0x34, 0x56, None),  # Valid frequency
            (0xFF, 0xFF, 0xFF, None),  # Maximum frequency
        ]

        for msb, mid, lsb, expected_min in test_cases:
            freq_khz = fake.calculate_frequency_from_registers(msb, mid, lsb)
            assert freq_khz >= 0
            if expected_min is not None:
                assert freq_khz >= expected_min

    def test_lf_mode_retention_simulation(self) -> None:
        """Test LF mode retention simulation."""
        fake = FakeSpiDev(module_type="rfm95w")

        # Simulate LF mode test sequence
        fake.set_register(FakeSpiDev.REG_OP_MODE, FakeSpiDev.MODE_SLEEP | FakeSpiDev.BIT_LF_MODE_ON)
        standby_mode = FakeSpiDev.MODE_STANDBY | FakeSpiDev.BIT_LF_MODE_ON
        fake.set_register(FakeSpiDev.REG_OP_MODE, standby_mode)

        # Check LF mode bit retention
        current_op_mode = fake.get_register(FakeSpiDev.REG_OP_MODE)
        assert (current_op_mode & FakeSpiDev.BIT_LF_MODE_ON) == FakeSpiDev.BIT_LF_MODE_ON

    def test_error_handling(self) -> None:
        """Test error handling in SPI operations."""
        fake = FakeSpiDev(module_type="rfm95w")
        fake.open(0, 0)

        # Test read failure simulation
        fake.enable_failure_read()
        with pytest.raises(Exception):
            fake.xfer2([0x42, 0x00])

        # Test write failure simulation
        fake.enable_failure_write()
        with pytest.raises(Exception):
            fake.xfer2([0x81, 0x08])

    def test_register_reset(self) -> None:
        """Test register reset functionality."""
        fake = FakeSpiDev()

        # Set some registers
        fake.set_register(0x42, 0xFF)
        fake.set_register(0x01, 0x08)

        # Reset and verify
        fake.reset()
        assert fake.get_register(0x42) == 0x00
        assert fake.get_register(0x01) == 0x00


class TestEdgeCases:
    """Test edge cases and boundary conditions."""

    def test_boundary_frequencies(self) -> None:
        """Test boundary frequency values."""
        fake_rfm95w = FakeSpiDev(module_type="rfm95w")
        fake_rfm98w = FakeSpiDev(module_type="rfm98w")

        # RFM95W boundary (862 MHz)
        assert fake_rfm95w.is_frequency_supported(862000) is True
        assert fake_rfm95w.is_frequency_supported(861999) is False

        # RFM98W boundary (525 MHz)
        assert fake_rfm98w.is_frequency_supported(525000) is True
        assert fake_rfm98w.is_frequency_supported(525001) is False

    def test_multiple_module_types(self) -> None:
        """Test creating multiple FakeSpiDev instances."""
        modules = [
            FakeSpiDev(module_type="rfm95w"),
            FakeSpiDev(module_type="rfm98w"),
            FakeSpiDev(module_type="multi_band"),
            FakeSpiDev(module_type="none"),
        ]

        for i, module in enumerate(modules):
            assert module.module_type == ["rfm95w", "rfm98w", "multi_band", "none"][i]

    def test_register_overflow(self) -> None:
        """Test register value overflow handling."""
        fake = FakeSpiDev()

        # Test with maximum register value
        fake.set_register(0x42, 0xFF)
        assert fake.get_register(0x42) == 0xFF

        # Test with zero register value
        fake.set_register(0x42, 0x00)
        assert fake.get_register(0x42) == 0x00


def _make_detector_with_close_fake(close_exc: Exception) -> tuple[LoRaModuleDetector, _CloseFakeSpiDev]:
    """Build a LoRaModuleDetector with one module whose spi_device.close() raises close_exc."""
    fake = _CloseFakeSpiDev(ce_pin=0, close_exc=close_exc)
    module = LoRaModule.__new__(LoRaModule)
    module.ce_pin = 0
    module.spi_device = fake
    detector = LoRaModuleDetector.__new__(LoRaModuleDetector)
    detector.modules = [module]
    return detector, fake


class TestLoRaModuleDetectorExit:
    """Tests for LoRaModuleDetector.__exit__ close-path exception handling."""

    def test_close_oserror_is_swallowed_and_logged(self) -> None:
        """OSError from spi_device.close() must be logged and swallowed."""
        detector, _ = _make_detector_with_close_fake(
            OSError("SPI device could not be closed")
        )
        with patch.object(logger, "warning") as mock_warning:
            detector.__exit__(None, None, None)
        mock_warning.assert_called_once()
        assert module_spi_device_is_none(detector)

    def test_close_typeerror_propagates(self) -> None:
        """TypeError (programming error) from spi_device.close() must propagate."""
        detector, _ = _make_detector_with_close_fake(
            TypeError("spi_device.close() contract violated")
        )
        with pytest.raises(TypeError):
            detector.__exit__(None, None, None)


def module_spi_device_is_none(detector: LoRaModuleDetector) -> bool:
    return detector.modules[0].spi_device is None








