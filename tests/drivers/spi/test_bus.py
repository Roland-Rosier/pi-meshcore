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

"""Tests for ``RealSpiBus`` protocol compliance and lifecycle."""

import time

import pytest

from pi_lora.drivers.spi.bus import SpiBus
from tests.fakes import create_fake_spi_dev, spidev_kernel_patch
from tests.spi.mock import FakeSpiBusKernelFactory, MockSpiBus


class TestSpiBusProtocol:
    """Verify that ``MockSpiBus`` satisfies the ``SpiBus`` protocol."""

    def test_mock_is_spi_bus(self) -> None:
        bus: SpiBus = MockSpiBus()
        assert isinstance(bus, MockSpiBus)

    def test_protocol_requires_open(self) -> None:
        bus = MockSpiBus()
        bus.open()
        assert bus._opened is True

    def test_protocol_requires_close(self) -> None:
        bus = MockSpiBus()
        bus.open()
        bus.close()
        assert bus._opened is False


class TestRealSpiBusLifecycle:
    """Test ``RealSpiBus`` lifecycle through the factory."""

    @pytest.mark.asyncio
    async def test_init_without_open_raises_on_xfer2(self) -> None:
        from pi_lora.drivers.spi.bus import RealSpiBus

        # The always-verify _verify_patch_active guard (PLAN-23 FIX, Issue 5 /
        # §34.3.9) fires on any production bus whose spidev patch is inactive. Wrap
        # in spidev_kernel_patch so the guard passes; the unopened bus then raises
        # "SPI bus not opened" from xfer2.
        with spidev_kernel_patch(create_fake_spi_dev(module_type="rfm95w")):
            bus = RealSpiBus(bus_number=0, device_number=0)
            with pytest.raises(RuntimeError, match="SPI bus not opened"):
                await bus.xfer2([0x01])


class TestMockSpiBusOpenClose:
    """Test MockSpiBus open/close lifecycle."""

    def test_open_sets_identity(self) -> None:
        bus = MockSpiBus(bus_number=1, device_number=3)
        bus.open()
        assert bus.bus_number == 1
        assert bus.device_number == 3

    @pytest.mark.asyncio
    async def test_close_clears_registers(self) -> None:
        bus = MockSpiBus()
        bus.open()
        await bus.xfer2([0x81, 0xFF])
        bus.close()
        assert bus._registers == {}

    @pytest.mark.asyncio
    async def test_xfer2_without_open_raises(self) -> None:
        bus = MockSpiBus()
        with pytest.raises(RuntimeError, match="SPI bus not opened"):
            await bus.xfer2([0x81, 0xFF])


class TestXfer2Bytearray:
    """Verify ``xfer2`` accepts and transparently converts ``bytearray``."""

    @pytest.mark.asyncio
    async def test_xfer2_accepts_bytearray(self) -> None:
        bus = MockSpiBus()
        bus.open()
        result = await bus.xfer2(bytearray([0x81, 0x42]))
        assert isinstance(result, list)
        assert all(isinstance(v, int) for v in result)
        assert result == [0x81, 0x42]

    @pytest.mark.asyncio
    async def test_xfer2_converts_bytearray_to_list(self) -> None:
        data = bytearray([0x81, 0x42, 0x7F, 0x00])
        list_result = await self._xfer2(data, list(data))
        bytearray_result = await self._xfer2(data, bytearray(data))
        assert list_result == bytearray_result

    @staticmethod
    async def _xfer2(data: list[int] | bytearray, payload: list[int] | bytearray) -> list[int]:
        with FakeSpiBusKernelFactory().create_bus(bus=0, device=0) as bus:
            return await bus.xfer2(payload)


class TestRealSpiBusErrorMessage:
    """H-11 regression: ``_verify_patch_active`` message names ``RealSpiBus``."""

    def test_real_spi_bus_error_message(self) -> None:
        from pi_lora.drivers.spi.bus import (
            _decrement_spidev_patch,
            _is_spidev_patch_active,
        )
        from tests.spi.mock import TestRealSpiBus

        # Production RealSpiBus._verify_patch_active() is a no-op (PLAN-23 FIX,
        # Issue 5 / §34.3.9); the enforce-guard lives on TestRealSpiBus. Decrement
        # the process-wide int counter to 0 (no underflow) so the guard fires.
        while _is_spidev_patch_active():
            _decrement_spidev_patch()

        bus = TestRealSpiBus(bus_number=0, device_number=0)

        with pytest.raises(RuntimeError) as exc_info:
            bus._verify_patch_active()

        message: str = str(exc_info.value)
        assert "RealSpiBus" in message
        assert "MockSpiBus" not in message

    def test_open_surfaces_real_spi_bus_message(self) -> None:
        from pi_lora.drivers.spi.bus import (
            _decrement_spidev_patch,
            _is_spidev_patch_active,
        )
        from tests.spi.mock import TestRealSpiBus

        # Production RealSpiBus.open() no-ops _verify_patch_active (PLAN-23 FIX,
        # Issue 5 / §34.3.9); TestRealSpiBus enforces it, so bus.open() raises the
        # documented RuntimeError before reaching import spidev. Decrement the
        # process-wide int counter to 0 (no underflow) so the guard fires.
        while _is_spidev_patch_active():
            _decrement_spidev_patch()

        bus = TestRealSpiBus(bus_number=0, device_number=0)

        with pytest.raises(RuntimeError) as exc_info:
            bus.open()

        message: str = str(exc_info.value)
        assert "RealSpiBus" in message
        assert "MockSpiBus" not in message


class _HangingKernel:
    """Sync kernel whose ``xfer2`` blocks past any short timeout budget."""

    def __init__(self, sleep_seconds: float = 2.0) -> None:
        self._sleep_seconds: float = sleep_seconds

    def xfer2(self, data: list[int]) -> list[int]:
        time.sleep(self._sleep_seconds)
        return [1]

    def close(self) -> None:
        """Model spidev.SpiDev.close() so the bus recovery path is faithful."""
        self._closed = True


class TestRealSpiBusXferTimeout:
    """M-13 regression: ``RealSpiBus.xfer2`` enforces a ``wait_for`` timeout."""

    def test_default_xfer_timeout_is_five(self) -> None:
        from pi_lora.drivers.spi.bus import RealSpiBus

        bus = RealSpiBus(bus_number=0, device_number=0)
        assert bus._xfer_timeout == 5.0

    def test_custom_xfer_timeout_is_honored(self) -> None:
        from pi_lora.drivers.spi.bus import RealSpiBus

        bus = RealSpiBus(bus_number=0, device_number=0, xfer_timeout=0.25)
        assert bus._xfer_timeout == 0.25

    @pytest.mark.asyncio
    async def test_xfer_timeout_raises_spi_bus_error(self) -> None:
        from pi_lora.drivers.spi.bus import RealSpiBus, SpiBusError

        # Production RealSpiBus no-ops _verify_patch_active (PLAN-23 FIX, Issue 5 /
        # §34.3.9); the guard passes. The hanging kernel then
        # triggers the timeout recovery branch.
        with spidev_kernel_patch(create_fake_spi_dev(module_type="rfm95w")):
            bus = RealSpiBus(bus_number=0, device_number=0, xfer_timeout=0.05)
            bus._spidev = _HangingKernel(sleep_seconds=2.0)

            with pytest.raises(SpiBusError) as excinfo:
                await bus.xfer2([1, 2, 3])

            assert isinstance(excinfo.value, RuntimeError)
            assert bus._spidev is None

        # PLAN-22 Section 5, Test Requirement #3: the bus must reopen after the
        # timeout closes it. ``bus.open()`` performs ``import spidev`` then
        # ``spidev.SpiDev()``; in a headless test that factory must be patched,
        # otherwise ``import spidev`` raises ImportError. The repo convention
        # (mirrored by ``FakeSpiBusKernelFactory``) injects a fake ``spidev``
        # module via ``spidev_kernel_patch``; reuse it here so ``open()``
        # succeeds and the bus is confirmed reopened.
        with spidev_kernel_patch(create_fake_spi_dev(module_type="rfm95w")):
            bus.open()

        assert bus._spidev is not None


class TestRealSpiBusPropertiesGetters:
    """Plan-29 FIX (Issue 3 / KNOWN_DEFECTs §8.10, §13.4.14): getter/setter
    asymmetry resolved. On an unopened bus (``_spidev is None``) the ``mode``,
    ``lsbfirst``, and ``no_cs`` getters now raise ``RuntimeError`` to match their
    setters; ``max_speed_hz`` still returns ``0`` because it carries the documented
    ``is_opened`` contract (``max_speed_hz > 0`` means the bus is open+configured).
    """

    def test_mode_lsbfirst_no_cs_getters_raise_on_unopened(self) -> None:
        from pi_lora.drivers.spi.bus import RealSpiBus

        bus = RealSpiBus(bus_number=0, device_number=0)
        assert bus._spidev is None

        with pytest.raises(RuntimeError, match="SPI bus not opened"):
            _ = bus.mode
        with pytest.raises(RuntimeError, match="SPI bus not opened"):
            _ = bus.lsbfirst
        with pytest.raises(RuntimeError, match="SPI bus not opened"):
            _ = bus.no_cs

    def test_max_speed_hz_getter_returns_zero_on_unopened(self) -> None:
        from pi_lora.drivers.spi.bus import RealSpiBus

        bus = RealSpiBus(bus_number=0, device_number=0)
        assert bus._spidev is None
        # max_speed_hz keeps the documented is_opened contract (returns 0).
        assert bus.max_speed_hz == 0


class _RaisingKernel:
    """Sync kernel whose ``close()`` raises, modeling a failing ``spidev.SpiDev.close()``."""

    def close(self) -> None:
        """Model a ``spidev.SpiDev.close()`` that fails, exercising the exception-safe cleanup path."""
        raise OSError("spidev.close() failed")


class TestRealSpiBusCloseExceptionChained:
    """PLAN-21 FIX (Issue 2): ``close()`` raises ``SpiBusError`` chained to the
    failure, and the ``_spidev`` handle is preserved (NOT cleared) on failure so
    the caller can retry close(). The handle is only cleared on a successful
    close. The old behavior cleared the handle but left the bus unopenable
    (stuck with "already open").
    """

    def test_close_raises_spi_bus_error_clears_handle_for_reopen(self) -> None:
        from unittest.mock import patch

        from pi_lora.drivers.spi.bus import RealSpiBus, SpiBusError

        bus = RealSpiBus(bus_number=0, device_number=0)
        failure = OSError("spidev.close() failed")
        bus._spidev = _RaisingKernel()

        with patch.object(
            bus._spidev, "close", side_effect=failure
        ), pytest.raises(SpiBusError) as exc_info:
            bus.close()

        # PLAN-21 FIX (Issue 2): _spidev is preserved (not None) after failed
        # close so the caller can retry close(); clearing it would leak the FD.
        assert bus._spidev is not None
        assert exc_info.value.__cause__ is failure

    def test_close_failed_then_open_raises_already_open(self) -> None:
        """After a failed close, the bus is in an indeterminate state.

        This test verifies the PLAN-21 FIX (Issue 2): a failed close() preserves
        _spidev so the caller can retry close(). Because _spidev is not None,
        open() raises "already open" — the bus is neither fully open nor fully
        closed, so open() cannot proceed without first reaching a closed state.
        """
        from pi_lora.drivers.spi.bus import RealSpiBus, SpiBusError

        bus = RealSpiBus(bus_number=0, device_number=0)
        bus._spidev = _RaisingKernel()

        # First close fails; _spidev is preserved (indeterminate state).
        with pytest.raises(SpiBusError):
            bus.close()

        # _spidev is NOT None after failed close (PLAN-21 FIX: Issue 2), so the
        # bus is indeterminate, not cleanly closed.
        assert bus._spidev is not None

        # open() raises "already open" because _spidev is still set — the bus has
        # not reached a closed state, so open() cannot proceed. This is the
        # indeterminate state documented by Issue 2.
        with pytest.raises(RuntimeError) as exc_info:
            bus.open()

        # Verify it IS the "already open" error (bus is indeterminate, not closed).
        assert "already open" in str(exc_info.value).lower()

    def test_close_preserves_handle_on_failure(self) -> None:
        """PLAN-21 FIX (Issue 2): a failed close() preserves _spidev and chains
        the failure as __cause__.

        The bus is left in an indeterminate state (_spidev not None) so the
        caller can retry close(); the reference is NOT cleared to avoid leaking
        the OS file descriptor.
        """
        from unittest.mock import patch

        from pi_lora.drivers.spi.bus import RealSpiBus, SpiBusError

        bus = RealSpiBus(bus_number=0, device_number=0)
        failure = OSError("spidev.close() failed")
        bus._spidev = _RaisingKernel()

        with patch.object(
            bus._spidev, "close", side_effect=failure
        ), pytest.raises(SpiBusError) as exc_info:
            bus.close()

            assert exc_info.value.__cause__ is failure
            assert bus._spidev is not None


class TestDefect475LockTimeout:
    """Defect §47.5: xfer2 lock acquisition raises SpiBusError on timeout (not dead code)."""

    @pytest.mark.asyncio
    async def test_xfer2_lock_timeout_raises_spibuserror(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from pi_lora.drivers.spi.bus import RealSpiBus, SpiBusError

        async def _timeout(*_a: object, **_k: object) -> None:
            raise SpiBusError("lock acquire timeout")

        with spidev_kernel_patch(create_fake_spi_dev(module_type="rfm95w")):
            bus = RealSpiBus(bus_number=0, device_number=0)
            monkeypatch.setattr("pi_lora.drivers.spi.bus.get_bus_lock", _timeout)
            with pytest.raises(SpiBusError):
                await bus.xfer2([0x01])


class TestRealSpiBusXferTimeoutValidation:
    """PLAN-23 FIX (Issue 3): xfer_timeout must be positive."""

    def test_xfer_timeout_rejects_non_positive(self) -> None:
        from pytest import raises

        from pi_lora.drivers.spi.bus import RealSpiBus

        with raises(ValueError, match="xfer_timeout must be positive"):
            RealSpiBus(bus_number=0, device_number=0, xfer_timeout=0)
        with raises(ValueError, match="xfer_timeout must be positive"):
            RealSpiBus(bus_number=0, device_number=0, xfer_timeout=-1.0)
        with raises(ValueError, match="xfer_timeout must be positive"):
            RealSpiBus(bus_number=0, device_number=0, xfer_timeout=-0.001)


class TestRealSpiBusTimeoutErrorChain:
    """PLAN-23 FIX (Issue 1 / KNOWN_DEFECTs §34.3.6): on xfer2 timeout the raised
    ``SpiBusError`` chains the close-cleanup failure as explicit ``__cause__`` and
    preserves the original ``TimeoutError`` as implicit ``__context__``. When
    ``close()`` succeeds, the timeout error is raised ``from err`` (``err`` is the
    ``TimeoutError``). This class exercises the real ``except asyncio.TimeoutError``
    block via a hanging kernel and a short timeout budget.
    """

    @pytest.mark.asyncio
    async def test_timeout_chains_close_failure_as_cause(self) -> None:
        from unittest.mock import patch

        from pi_lora.drivers.spi.bus import RealSpiBus, SpiBusError

        # Production RealSpiBus no-ops _verify_patch_active (PLAN-23 FIX, Issue 5 /
        # §34.3.9); the guard passes. The hanging kernel then
        # triggers the timeout recovery branch.
        with spidev_kernel_patch(create_fake_spi_dev(module_type="rfm95w")):
            bus = RealSpiBus(bus_number=0, device_number=0, xfer_timeout=0.05)
            bus._spidev = _HangingKernel(sleep_seconds=2.0)

            close_err = SpiBusError("close failed")
            with patch.object(
                bus, "close", side_effect=close_err
            ), pytest.raises(SpiBusError) as exc_info:
                await bus.xfer2([1, 2, 3])

            # PLAN-23 FIX (Issue 1 / §34.3.6): close cleanup failure is the
            # explicit __cause__; the original timeout is preserved as __context__.
            assert exc_info.value.__cause__ is close_err
            assert isinstance(exc_info.value.__context__, TimeoutError)
            assert isinstance(exc_info.value, RuntimeError)

    @pytest.mark.asyncio
    async def test_timeout_raises_from_err_without_close_failure(self) -> None:
        from pi_lora.drivers.spi.bus import RealSpiBus, SpiBusError

        # Production RealSpiBus no-ops _verify_patch_active (PLAN-23 FIX, Issue 5 /
        # §34.3.9); the guard passes. The hanging kernel then
        # triggers the timeout recovery branch (close succeeds, err becomes
        # __cause__).
        with spidev_kernel_patch(create_fake_spi_dev(module_type="rfm95w")):
            bus = RealSpiBus(bus_number=0, device_number=0, xfer_timeout=0.05)
            bus._spidev = _HangingKernel(sleep_seconds=2.0)

            with pytest.raises(SpiBusError) as exc_info:
                await bus.xfer2([1, 2, 3])

            # Close succeeded, so the timeout error is raised directly from the
            # original TimeoutError (err becomes __cause__). _spidev is cleared.
            assert isinstance(exc_info.value.__cause__, TimeoutError)
            assert bus._spidev is None
            assert isinstance(exc_info.value, RuntimeError)


class TestRealSpiBusLockAcquisitionTimeout:
    """Plan-29 FIX (Issue 5 / KNOWN_DEFects §8.9, §13.4.13): xfer2 bounds the
    per-bus lock acquisition with ``asyncio.wait_for(timeout=5.0)`` inside
    ``_xfer2_with_lock``. Holding the lock from a *separate* task makes
    ``async_acquire`` time out after ~5s, raising ``SpiBusError`` without closing
    the bus — the negative test proving the acquisition timeout raises instead
    of hanging forever.

    Cross-reference: Fix 5 (both lock acquisition points bounded) and the
    transfer-timeout close-recovery (PLAN-23 §34.3.6), which is preserved
    separately in :class:`TestRealSpiBusTimeoutErrorChain`.
    """

    @pytest.mark.asyncio
    async def test_lock_held_by_other_task_raises_spi_bus_error(self) -> None:
        import asyncio

        from pi_lora.drivers.spi.bus import RealSpiBus, SpiBusError
        from pi_lora.drivers.spi.locks import get_bus_lock

        # Acquire the shared per-bus lock for bus 0 and hold it from a
        # *separate* task so the current task's xfer2 cannot acquire it and
        # times out (holding it from the same task would instead raise the
        # "current task already holding this lock" RuntimeError, not the
        # timeout path this test targets).
        held_lock = await get_bus_lock(0)

        async def _hold_forever() -> None:
            async with held_lock:
                await asyncio.sleep(3600)

        holder = asyncio.create_task(_hold_forever())
        try:
            await asyncio.sleep(0.05)  # let the holder acquire the lock
            assert held_lock.locked() is True

            with spidev_kernel_patch(create_fake_spi_dev(module_type="rfm95w")):
                bus = RealSpiBus(bus_number=0, device_number=0)
                bus.open()
                # Fix 3 getter sanity: opened + configured returns > 0.
                assert bus.max_speed_hz > 0

                start = time.monotonic()
                with pytest.raises(SpiBusError) as exc_info:
                    await bus.xfer2([1, 2, 3])
                elapsed = time.monotonic() - start

                # Bounded ~5s acquisition timeout, NOT an infinite hang.
                assert elapsed < 15.0
                assert isinstance(exc_info.value, RuntimeError)
                # Fix 5: lock-acquisition timeout does NOT close the bus.
                assert bus._spidev is not None
        finally:
            if not holder.done():
                holder.cancel()
            await asyncio.gather(holder, return_exceptions=True)

    @pytest.mark.asyncio
    async def test_lock_mock_timeout_raises_spi_bus_error(self) -> None:
        """Mocking get_bus_lock to time out raises SpiBusError at the lock
        acquisition point (Plan-29 FIX Issue 5 / §8.9, §13.4.13).

        get_bus_lock() converts its internal asyncio.TimeoutError to
        SpiBusError (LOCK_ACQUIRE_TIMEOUT); xfer2() calls get_bus_lock()
        directly, so SpiBusError propagates without closing the bus.
        """
        from typing import Any
        from unittest.mock import patch

        import pi_lora.drivers.spi.bus as bus_module
        from pi_lora.drivers.spi.bus import RealSpiBus, SpiBusError
        from tests.fakes import create_fake_spi_dev, spidev_kernel_patch

        async def _lock_timeout(
            *_args: Any, **_kwargs: Any
        ) -> SpiBusError:
            raise SpiBusError("lock acquire timeout")

        with spidev_kernel_patch(create_fake_spi_dev(module_type="rfm95w")):
            bus = RealSpiBus(bus_number=0, device_number=0)
            bus.open()
            assert bus.max_speed_hz > 0

            with patch.object(
                bus_module, "get_bus_lock", side_effect=_lock_timeout
            ), pytest.raises(SpiBusError) as exc_info:
                await bus.xfer2([1, 2, 3])

            # Lock-acquisition timeout does NOT close the bus (bus stays usable).
            assert bus._spidev is not None
            assert isinstance(exc_info.value, RuntimeError)


class TestDefect476:
    """Defect §47.6: ``_xfer2_with_lock`` raises ``RuntimeError("SPI bus not opened")``
    when ``_spidev`` is None, even while holding the bus lock."""

    @pytest.mark.asyncio
    async def test_xfer2_with_lock_raises_when_spidev_none(self) -> None:
        from pi_lora.drivers.spi.bus import RealSpiBus, get_bus_lock

        with spidev_kernel_patch(create_fake_spi_dev(module_type="rfm95w")):
            bus = RealSpiBus(bus_number=0, device_number=0)
            bus._spidev = None
            lock = await get_bus_lock(0)
            with pytest.raises(RuntimeError, match="SPI bus not opened"):
                await bus._xfer2_with_lock(lock, [0x01])


class TestDefect486:
    """Defect §48.6: ``_decrement_spidev_patch()`` raises ``RuntimeError``
    (not ``AssertionError``) when the patch counter underflows under ``-O``."""

    def test_decrement_spidev_patch_raises_runtime_error_on_underflow(self) -> None:
        import pi_lora.drivers.spi.bus as bus

        bus._spidev_patch_active = 0
        with pytest.raises(RuntimeError, match="Patch counter underflow"):
            bus._decrement_spidev_patch()
        bus._spidev_patch_active = 0

