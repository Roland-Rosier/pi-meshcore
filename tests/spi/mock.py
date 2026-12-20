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

from __future__ import annotations

import os
from collections.abc import Iterator
from contextlib import contextmanager
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from pi_lora.drivers.spi.bus import SpiBus

from pi_lora.drivers.spi.bus import RealSpiBus, _is_spidev_patch_active


class MockSpiBus:
    """Mock implementation of SpiBus protocol with in-memory register simulation."""

    def __init__(
        self,
        bus_number: int = 0,
        device_number: int = 0,
        max_speed_hz: int = 1000000,
        mode: int = 0,
        lsbfirst: bool = False,
        no_cs: bool = False,
    ) -> None:
        """Initialize the mock SPI bus.

        Bus/device identity is fixed at construction — matching the ``SpiBus``
        protocol where ``open()`` takes no args and bus/device are set once.
        Cross-reference: Plan-25 Fix 11 / Issue 24.11 (LSP compliance).

        Args:
            bus_number: The bus identifier.
            device_number: The device identifier.
            max_speed_hz: Maximum speed in Hertz.
            mode: SPI mode setting.
            lsbfirst: Whether least significant bit comes first.
            no_cs: Whether chip select is disabled.
        """
        self.bus_number: int = bus_number
        self.device_number: int = device_number
        self._max_speed_hz: int = max_speed_hz
        self._mode: int = mode
        self._lsbfirst: bool = lsbfirst
        self._no_cs: bool = no_cs
        self._registers: dict[int, int] = {}
        self._opened: bool = False

    def open(self) -> None:
        """Open the SPI bus using bus/device fixed at construction.

        LSP compliance: ``open()`` takes no args, matching the ``SpiBus``
        protocol ``open(self) -> None``. bus/device are set once at
        construction (or via :func:`MockSpiBusFactory.create`).

        PLAN-25 FIX (Fix 11, Issue 24.11): LSP compliance — open() takes no
        args, matching the SpiBus protocol open(self) -> None. bus/device are
        fixed at construction via MockSpiBusFactory.create().
        Cross-reference: code_review-24.1.json finding 24.11.
        """
        # PLAN-30 FIX (Issue 4 / KNOWN_DEFECTs §33.4.12): Mirror RealSpiBus.open()
        # re-open guard so MockSpiBus honors the same SPI bus lifecycle contract.
        # <Root cause>: MockSpiBus.open() set self._opened = True unconditionally,
        # so a double-open silently reset registers instead of raising, diverging
        # from RealSpiBus semantics. <Fix>: raise RuntimeError when already open,
        # matching RealSpiBus.open()'s exact guard and f-string format.
        # Cross-reference: plan-30.md.
        if self._opened:
            raise RuntimeError(
                f"SPI bus {self.bus_number}.{self.device_number} already open. "
                "Call close() before open()."
            )
        self._opened = True
        self._registers = {}

    def close(self) -> None:
        """Close the SPI bus."""
        self._opened = False
        self._registers = {}

    async def xfer2(self, data: list[int] | bytearray | bytes) -> list[int]:
        """Transfer data through the SPI bus using in-memory simulation.

        Implements address-based register simulation matching ``FakeSpiDev``:
        each byte pair is (address_cmd, value) where the high bit of the
        address byte indicates write (0x80) vs read (0x7F).  Read operations
        return the stored register value; write operations store the value
        and echo back the command+value pair.

        Args:
            data: List of byte values to transfer.

        Returns:
            List of received byte values (simulated response).
        """
        if isinstance(data, bytearray | bytes):
            data = list(data)

        if not self._opened:
            raise RuntimeError("SPI bus not opened")

        if not data:
            return []

        result: list[int] = []
        i: int = 0
        while i < len(data):
            cmd_byte: int = data[i]
            address: int = cmd_byte & 0x7F
            is_write: bool = (cmd_byte & 0x80) != 0

            if is_write:
                if i + 1 >= len(data):
                    raise ValueError("Incomplete write command")
                value: int = data[i + 1]
                self._registers[address] = value
                result.append(cmd_byte)
                result.append(value)
                i += 2
            else:
                reg_value: int = self._registers.get(address, 0x00)
                result.append(cmd_byte)
                result.append(reg_value)
                i += 2

        return result

    @property
    def max_speed_hz(self) -> int:
        """Maximum speed in Hertz."""
        return self._max_speed_hz

    @max_speed_hz.setter
    def max_speed_hz(self, value: int) -> None:
        self._max_speed_hz = value

    @property
    def mode(self) -> int:
        """SPI mode setting."""
        return self._mode

    @mode.setter
    def mode(self, value: int) -> None:
        self._mode = value

    @property
    def lsbfirst(self) -> bool:
        """Whether least significant bit comes first."""
        return self._lsbfirst

    @lsbfirst.setter
    def lsbfirst(self, value: bool) -> None:
        self._lsbfirst = value

    @property
    def no_cs(self) -> bool:
        """Whether chip select is disabled."""
        return self._no_cs

    @no_cs.setter
    def no_cs(self, value: bool) -> None:
        self._no_cs = value


class MockSpiBusFactory:
    """Mock SPI bus factory that produces ``MockSpiBus`` instances."""

    def create(
        self,
        bus: int = 0,
        device: int = 0,
        *,  # keyword-only args to match protocol
        xfer_timeout: float = 5.0,
        factory_owned: bool = False,
    ) -> SpiBus:
        """Return a new *unopened* mock SPI bus for *bus* and *device*.

        FIX (BUG-5, Plan-11 Phase 5): this factory aligns with
        :class:`RealSpiBusFactory`, which returns an unopened bus. ``create()``
        must NOT open the bus so both implementations honor the same
        ``SpiBusFactory`` Liskov contract — callers own the open/close lifecycle
        and must call :meth:`MockSpiBus.open` explicitly after :meth:`create`.

        FIX 11 (Issue 24.11, Plan-25): bus/device are passed into the
        ``MockSpiBus`` constructor so they are fixed at construction, and
        ``open()`` takes no args to satisfy the ``SpiBus`` protocol.

        FIX 7 (Plan-38): ``xfer_timeout`` and ``factory_owned`` are added as
        keyword-only params to satisfy the ``SpiBusFactory`` protocol Liskov
        contract — callers passing these keywords to the mock must not fail.
        They are accepted but ignored since the mock needs neither.
        """
        mock_bus = MockSpiBus(
            bus_number=bus,
            device_number=device,
            max_speed_hz=1000000,
            mode=0,
            lsbfirst=False,
            no_cs=False,
        )
        return mock_bus


class TestRealSpiBus(RealSpiBus):
    """Test-only subclass of :class:`RealSpiBus`.

    :class:`FakeSpiBusKernelFactory.create_bus` yields a bus whose ``_spidev``
    is a fake kernel installed through :func:`spidev_kernel_patch`. This subclass
    enforces the kernel-patch guard (production :class:`RealSpiBus` no-ops it):
    after the context-manager block exits the bus is closed (``_spidev`` is
    ``None``) and the patch is deactivated, so a retained bus reference whose
    :meth:`open` / :meth:`xfer2` is then called raises :class:`RuntimeError`
    instead of a mysterious ``import spidev`` failure.

    # PLAN-23 FIX (Issue 5 / KNOWN_DEFECTs §34.3.9): TestRealSpiBus enforces the
    # test-only patch guard; production RealSpiBus no-ops it
    # (src/pi_lora/drivers/spi/bus.py). Inverted from the plan-23 Issue-5 text,
    # which said test no-op and production always-verify.
    """

    def _verify_patch_active(self) -> None:
        """Enforce the spidev kernel-patch guard for test buses.

        Test buses simulate hardware via a process-global
        ``sys.modules["spidev"]`` swap (see :func:`spidev_kernel_patch`). After
        the context-manager block exits, the bus is closed (``_spidev`` is
        ``None``) and the patch is deactivated, so a retained bus reference whose
        :meth:`open` / :meth:`xfer2` is then called must raise
        :class:`RuntimeError` instead of a spurious ``import spidev`` failure.
        """

        # PLAN-23 FIX (Issue 5 / KNOWN_DEFECTs §34.3.9): TestRealSpiBus enforces
        # the test-only patch guard; production RealSpiBus no-ops it.
        if self._spidev is None and not _is_spidev_patch_active():
            raise RuntimeError(
                "RealSpiBus operation failed: the spidev kernel patch is no longer "
                "active. This happens when you retain a bus reference after the "
                "FakeSpiBusKernelFactory.create_bus() context manager exits. "
                "Fix: do not store the bus outside the 'with' block, or restructure "
                "the test to keep the context manager open for the bus's lifetime."
            )


def hardware_enabled() -> bool:
    """Return True when the ``PI_LORA_HARDWARE`` runtime flag is set to ``1``.

    Real-hardware integration tests are gated on this flag so they run only on
    actual RPi hardware and remain valid no-ops when the flag is unset.

    :return: True when ``os.environ["PI_LORA_HARDWARE"] == "1"``.
    """
    return os.environ.get("PI_LORA_HARDWARE", "0") == "1"


def spidev_available() -> bool:
    """Return True when the real ``spidev`` Cython extension is importable.

    :return: True if ``import spidev`` succeeds.
    """
    try:
        import spidev  # noqa: F401

        return True
    except ImportError:
        return False


class FakeSpiBusKernelFactory:
    """Produces a ``RealSpiBus`` wired to a fake ``spidev`` kernel SPI.

    The factory builds a real :class:`RealSpiBus`, then opens it inside
    :func:`spidev_kernel_patch` so ``RealSpiBus.open`` exercises the genuine
    ``import spidev`` / ``spidev.SpiDev()`` / ``.open()`` path with a
    :class:`FakeSpiDev` kernel instead of the real Cython extension. This
    exercises the ``RealSpiBus -> spidev -> kernel SPI`` chain end-to-end.

    The factory is a context-manager factory: :meth:`create_bus` must be used
    inside a ``with`` block so the ``spidev`` patch stays active for the bus's
    whole lifetime and the bus is closed on block exit.
    """

    @contextmanager
    def create_bus(self, bus: int, device: int, module_type: str = "rfm95w") -> Iterator[RealSpiBus]:
        """Yield an opened ``RealSpiBus`` whose ``_spidev`` is a :class:`FakeSpiDev`.

        The ``spidev`` patch remains active for the entire duration the bus is
        yielded, so any ``import spidev`` performed by ``RealSpiBus`` / ``xfer2``
        resolves to the injected fake module. The bus is closed on block exit.

        Args:
            bus: The bus identifier.
            device: The device identifier.
            module_type: Type of module to simulate ("rfm95w", "rfm98w", "multi_band", "none").
                Defaults to "rfm95w" for backward compatibility.

        Yields:
            An opened ``RealSpiBus`` whose ``_spidev`` is the fake kernel while
            the ``spidev`` patch is active.

        .. warning:: The yielded bus is ONLY valid within the ``with`` block. The
            ``spidev`` kernel patch and the bus are closed in ``finally`` after the
            ``yield``. Using the bus after the block exits raises ``RuntimeError``
            (the ``_spidev`` is nulled and the patch is removed). Do not retain the
            bus reference beyond the context manager.
        """
        from tests.fakes import create_fake_spi_dev, spidev_kernel_patch

        # PLAN-23 FIX (Issue 5 / KNOWN_DEFECTs §34.3.9): construct TestRealSpiBus
        # (subclass of production RealSpiBus, defined in this module) instead of
        # RealSpiBus(factory_owned=True). Production RealSpiBus no longer accepts
        # factory_owned; the subclass bypasses the always-verify
        # _verify_patch_active guard so the yielded bus stays valid inside the
        # 'with' block without leaking factory_owned into production.
        bus_instance: RealSpiBus = TestRealSpiBus(
            bus_number=bus, device_number=device
        )
        fake_kernel = create_fake_spi_dev(module_type=module_type)
        with spidev_kernel_patch(fake_kernel):
            bus_instance.open()
            try:
                yield bus_instance
            finally:
                bus_instance.close()
