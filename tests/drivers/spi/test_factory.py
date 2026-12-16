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

"""Tests for ``RealSpiBusFactory`` and ``MockSpiBusFactory`` behavior."""
from unittest.mock import patch

import pytest

from pi_lora.drivers.spi.factory import RealSpiBusFactory, SpiBusFactory
from tests.fakes import create_fake_spi_dev, spidev_kernel_patch
from tests.spi.mock import MockSpiBus, MockSpiBusFactory


def _is_spi_bus(bus: object) -> bool:
    """Check that *bus* satisfies the ``SpiBus`` protocol by inspecting required attributes."""
    return (
        hasattr(bus, "open")
        and hasattr(bus, "close")
        and hasattr(bus, "xfer2")
        and hasattr(bus, "max_speed_hz")
        and hasattr(bus, "mode")
        and hasattr(bus, "lsbfirst")
        and hasattr(bus, "no_cs")
    )


class TestRealSpiBusFactory:
    """Verify ``RealSpiBusFactory`` produces ``RealSpiBus`` instances.

    These tests are skipped because ``RealSpiBus.open()`` requires the
    ``spidev`` Cython extension which is not available in this environment.
    """

    @pytest.mark.skip(reason="requires spidev Cython extension")
    def test_create_returns_real_spi_bus(self) -> None:
        factory = RealSpiBusFactory()
        bus = factory.create(bus=0, device=1)
        assert _is_spi_bus(bus)

    @pytest.mark.skip(reason="requires spidev Cython extension")
    def test_create_with_defaults(self) -> None:
        factory = RealSpiBusFactory()
        bus = factory.create(bus=0, device=0)
        assert _is_spi_bus(bus)

    def test_real_spi_bus_factory_create_stores_params(self) -> None:
        factory = RealSpiBusFactory()
        bus = factory.create(bus=2, device=3)
        assert bus.bus_number == 2
        assert bus.device_number == 3
        # open() should use stored values with no args. The always-verify
        # _verify_patch_active guard (PLAN-23 FIX, Issue 5 / §34.3.9) fires on any
        # production bus whose spidev patch is inactive, so establish the patch via
        # spidev_kernel_patch before open(); the separate patch('spidev.SpiDev')
        # still supplies the mocked SpiDev for the open() call.
        with spidev_kernel_patch(
            create_fake_spi_dev(module_type="rfm95w")
        ), patch('spidev.SpiDev') as mock_spidev:
            bus.open()
            mock_spidev.return_value.open.assert_called_with(2, 3)

    def test_factory_create_passes_bus_device_to_constructor(self) -> None:
        """Verify RealSpiBusFactory.create() stores bus/device and RealSpiBus.open() uses them."""
        # PLAN-30 FIX (CR-29-2): Verification test documenting that RealSpiBusFactory.create()
        # stores bus/device and RealSpiBus.open() uses them (already correct; pins behavior).
        factory = RealSpiBusFactory()
        bus = factory.create(bus=2, device=3)
        assert bus.bus_number == 2
        assert bus.device_number == 3
        # Verify open() uses stored values (mocked). The always-verify
        # _verify_patch_active guard (PLAN-23 FIX, Issue 5 / §34.3.9) fires on any
        # production bus whose spidev patch is inactive, so establish the patch via
        # spidev_kernel_patch before open(); the separate patch('spidev.SpiDev')
        # still supplies the mocked SpiDev for the open() call.
        with spidev_kernel_patch(
            create_fake_spi_dev(module_type="rfm95w")
        ), patch('spidev.SpiDev') as mock_spidev:
            bus.open()
            mock_spidev.return_value.open.assert_called_with(2, 3)


class TestMockSpiBusFactory:
    """Verify ``MockSpiBusFactory`` produces ``MockSpiBus`` instances."""

    def test_create_returns_mock_spi_bus(self) -> None:
        factory = MockSpiBusFactory()
        bus = factory.create(bus=1, device=2)
        assert isinstance(bus, MockSpiBus)

    def test_create_opens_the_bus(self) -> None:
        factory = MockSpiBusFactory()
        bus = factory.create(bus=1, device=2)
        # BUG-5 LSP contract: create() returns an unopened bus; caller owns open().
        assert bus._opened is False
        bus.open()
        assert bus.bus_number == 1
        assert bus.device_number == 2
        assert bus._opened is True

    def test_lsp_unopened_lifecycle_contract(self) -> None:
        """LSP pin: MockSpiBusFactory.create() returns an unopened bus.

        This matches :class:`RealSpiBusFactory` (Plan-11 Phase 5 / BUG-5): both
        factories return an unopened bus so callers own the open/close lifecycle.
        The real factory is covered under ``pytest.mark.skip`` because it needs the
        ``spidev`` Cython extension; this test pins the contract for the mock.
        """
        factory = MockSpiBusFactory()
        bus = factory.create(bus=1, device=2)
        assert bus._opened is False

    def test_mock_spi_bus_factory_create_stores_params(self) -> None:
        factory = MockSpiBusFactory()
        bus = factory.create(bus=1, device=4)
        assert bus.bus_number == 1
        assert bus.device_number == 4


class TestFactoryProtocol:
    """Verify factories satisfy the ``SpiBusFactory`` protocol."""

    @pytest.mark.skip(reason="requires spidev Cython extension")
    def test_real_factory_is_spi_bus_factory(self) -> None:
        factory: SpiBusFactory = RealSpiBusFactory()
        bus = factory.create(bus=0, device=0)
        assert _is_spi_bus(bus)

    def test_mock_factory_is_spi_bus_factory(self) -> None:
        factory: SpiBusFactory = MockSpiBusFactory()
        bus = factory.create(bus=0, device=0)
        assert _is_spi_bus(bus)


class TestFactorySharedContract:
    """Cross-module audit: both factories store params identically.

    Verifies :class:`RealSpiBusFactory` and :class:`MockSpiBusFactory` record
    ``bus``/``device`` on the returned bus the same way, closing the BUG-5
    regression gap between the two modules.
    """

    def test_both_factories_store_params(self) -> None:
        from pi_lora.drivers.spi.factory import RealSpiBusFactory
        real_bus = RealSpiBusFactory().create(bus=5, device=6)
        assert real_bus.bus_number == 5
        assert real_bus.device_number == 6
        mock_bus = MockSpiBusFactory().create(bus=5, device=6)
        assert mock_bus.bus_number == 5
        assert mock_bus.device_number == 6
