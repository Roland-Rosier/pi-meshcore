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

"""Tests for the Plan-19 SPI bus double-open guard on ``RealSpiBus.open``.

``RealSpiBus.open`` refuses a second ``open()`` without an intervening
``close()`` by raising ``RuntimeError`` containing "already open". The
complementary test proves the guard lifts once the bus has been closed.
"""

import asyncio
import contextlib
import threading
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from pi_lora.drivers.spi.bus import RealSpiBus, SpiBusError
from tests.fakes import create_fake_spi_dev, spidev_kernel_patch
from tests.spi.mock import FakeSpiBusKernelFactory


async def _timeout_kernel(*_args: Any) -> None:
    """Simulate a blocking ``spidev.xfer2`` that exceeds the timeout budget.

    ``asyncio.wait_for`` surfaces this as ``asyncio.TimeoutError``, exercising the
    hardware-reset recovery branch of :meth:`RealSpiBus.xfer2`.
    """
    raise TimeoutError("xfer exceeded budget")


def _fake_to_thread(_callable_: Any, *args: Any) -> Any:
    """Return a coroutine that raises ``asyncio.TimeoutError`` (mirrors a timeout)."""
    return _timeout_kernel(*args)


class TestRealSpiBusOpenGuard:
    """Plan-19 Fix 5: ``open()`` guards against a second open without close()."""

    def test_spi_bus_open_twice_raises(self) -> None:
        """A second ``open()`` inside the opened block raises "already open".

        ``FakeSpiBusKernelFactory.create_bus`` yields an opened
        :class:`RealSpiBus` whose ``_spidev`` is set, so the Plan-19 guard fires
        on the second ``open()`` before it reaches ``import spidev``.
        """
        with FakeSpiBusKernelFactory().create_bus(bus=0, device=0) as bus, pytest.raises(
            RuntimeError, match="already open"
        ):
            bus.open()

    def test_spi_bus_reopen_after_close(self) -> None:
        """After ``close()``, ``open()`` reopens without raising.

        The guard only fires while ``_spidev`` is set. Closing clears it, so a
        subsequent ``open()`` inside the active patch block succeeds.
        """
        with FakeSpiBusKernelFactory().create_bus(bus=0, device=0) as bus:
            bus.close()
            bus.open()


class TestRealSpiBusTimeoutRecovery:
    """CR-1 Fix: ``xfer2`` hardware reset recovery on ``asyncio.TimeoutError``."""

    @pytest.mark.asyncio
    async def test_spi_bus_timeout_resets_hardware(self) -> None:
        """On timeout, ``xfer2`` closes the bus and raises ``SpiBusError`` with no reopen."""
        # Production RealSpiBus no-ops _verify_patch_active (PLAN-23 FIX, Issue 5 /
        # §34.3.9); the guard passes. The bus._spidev MagicMock then
        # exercises the timeout recovery branch via the patched to_thread.
        with spidev_kernel_patch(create_fake_spi_dev(module_type="rfm95w")):
            bus = RealSpiBus(bus_number=0, device_number=0)
            bus._spidev = MagicMock()
            bus._spidev.xfer2 = MagicMock(return_value=[1, 2, 3])

            with patch.object(bus, "close") as mock_close, patch.object(
                bus, "open"
            ) as mock_open, patch("asyncio.to_thread", _fake_to_thread), pytest.raises(
                SpiBusError
            ):
                await bus.xfer2([1, 2, 3])

            mock_close.assert_called_once()
            mock_open.assert_not_called()

    @pytest.mark.asyncio
    async def test_spi_bus_timeout_recovery_failure(self) -> None:
        """If ``close()`` fails, its ``RuntimeError`` propagates out of ``xfer2`` rather than the timeout."""
        # Production RealSpiBus no-ops _verify_patch_active (PLAN-23 FIX, Issue 5 /
        # §34.3.9); the guard passes. The bus._spidev MagicMock then
        # exercises the close-failure propagation branch.
        with spidev_kernel_patch(create_fake_spi_dev(module_type="rfm95w")):
            bus = RealSpiBus(bus_number=0, device_number=0)
            bus._spidev = MagicMock()
            bus._spidev.xfer2 = MagicMock(return_value=[1, 2, 3])

            with patch.object(bus, "close") as mock_close, patch.object(
                bus, "open"
            ) as mock_open:
                mock_close.side_effect = RuntimeError("hardware reset failed")

                with patch(
                    "asyncio.to_thread", _fake_to_thread
                ), pytest.raises(RuntimeError) as exc_info:
                    await bus.xfer2([1, 2, 3])

            assert exc_info.value is not None
            mock_close.assert_called_once()
            mock_open.assert_not_called()

    @pytest.mark.asyncio
    async def test_spi_bus_timeout_chains_original_error(self) -> None:
        """On timeout, the raised ``SpiBusError`` chains the original
        ``asyncio.TimeoutError`` via ``from err``.

        Verifies the anti-regression fix (Issue 24.2): the timeout traceback is
        preserved on ``__cause__`` so debuggers see the real hang source instead
        of a bare ``SpiBusError`` raised with ``from None``.
        """
        # Production RealSpiBus no-ops _verify_patch_active (PLAN-23 FIX, Issue 5 /
        # §34.3.9); the guard passes. The bus._spidev MagicMock then
        # exercises the timeout chain branch.
        with spidev_kernel_patch(create_fake_spi_dev(module_type="rfm95w")):
            bus = RealSpiBus(bus_number=0, device_number=0)
            bus._spidev = MagicMock()
            bus._spidev.xfer2 = MagicMock(return_value=[1, 2, 3])

            with patch.object(bus, "close"), patch(
                "asyncio.to_thread", _fake_to_thread
            ), pytest.raises(SpiBusError) as exc_info:
                await bus.xfer2([1, 2, 3])

            assert isinstance(exc_info.value.__cause__, asyncio.TimeoutError)


class TestRealSpiBusSetters:
    """H-2 Fix: setters raise ``RuntimeError`` on an unopened bus."""

    def test_setters_raise_on_unopened_bus(self) -> None:
        """Setting ``max_speed_hz``, ``mode``, ``lsbfirst``, ``no_cs`` raises when closed."""
        bus = RealSpiBus(bus_number=0, device_number=0)
        assert bus._spidev is None
        with pytest.raises(RuntimeError):
            bus.max_speed_hz = 1000
        with pytest.raises(RuntimeError):
            bus.mode = 1
        with pytest.raises(RuntimeError):
            bus.lsbfirst = True
        with pytest.raises(RuntimeError):
            bus.no_cs = True


class TestFactoryOwnedFlag:
    """Issue 5 / KNOWN_DEFECTs §34.3.9: negative test proving ``factory_owned``
    does NOT exist in production :class:`RealSpiBus`.

    The ``factory_owned`` parameter and ``_factory_owned`` field were test
    infrastructure that leaked into the production class. This negative test pins
    their absence (coding_culture.md negative-tests requirement).
    """

    def test_factory_owned_absent_from_production(self) -> None:
        """``factory_owned`` / ``_factory_owned`` do NOT appear as *code* in
        :class:`RealSpiBus` (negative test per coding_culture.md).

        The anti-regression comments intentionally mention ``factory_owned`` to
        document the removal, so the check parses the AST (which excludes
        comments) and confirms the identifier is absent from constructor args and
        attribute assignments. The constructor signature omits ``factory_owned``
        and construction with it raises ``TypeError``.
        """
        import ast
        import inspect

        source: str = inspect.getsource(RealSpiBus)
        tree: ast.AST = ast.parse(source)
        code_names: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Name):
                code_names.add(node.id)
            elif isinstance(node, ast.arg):
                code_names.add(node.arg)
            elif isinstance(node, ast.Attribute):
                attr: str = getattr(node, "attr", "")
                if attr:
                    code_names.add(attr)
        assert "factory_owned" not in code_names
        assert "_factory_owned" not in code_names
        # Production constructor no longer accepts factory_owned -> TypeError.
        with pytest.raises(TypeError):
            RealSpiBus(bus_number=0, device_number=0, factory_owned=True)


class TestConstructorRequirements:
    """H-4 Fix: ``bus_number`` and ``device_number`` are required positional args."""

    def test_constructor_requires_bus_device(self) -> None:
        """``RealSpiBus()`` with no args raises; explicit bus/device constructs."""
        with pytest.raises(TypeError):
            RealSpiBus()
        bus = RealSpiBus(bus_number=1, device_number=2)
        assert bus.bus_number == 1
        assert bus.device_number == 2


class TestVerifyPatchActive:
    """Issue 5 / KNOWN_DEFECTs §34.3.9: the enforce-guard lives on
    :class:`TestRealSpiBus`, not on production :class:`RealSpiBus` (which no-ops
    the test-only patch guard)."""

    def test_verify_patch_after_bus_device_resolve(self) -> None:
        """TestRealSpiBus (no active spidev patch) raises via the enforce guard.

        Production RealSpiBus no-ops the patch guard (PLAN-23 FIX, Issue 5 /
        §34.3.9); TestRealSpiBus enforces it. With the process-wide counter at 0
        the enforce guard raises ``RuntimeError``. ``factory_owned`` is gone.
        """
        from pi_lora.drivers.spi.bus import (
            _decrement_spidev_patch,
            _is_spidev_patch_active,
        )
        from tests.spi.mock import TestRealSpiBus

        # Ensure the process-wide int counter is inactive (== 0); decrement safely
        # to 0 (no underflow).
        while _is_spidev_patch_active():
            _decrement_spidev_patch()
        try:
            bus = TestRealSpiBus(bus_number=5, device_number=3)
            assert bus.bus_number == 5
            assert bus.device_number == 3
            # TestRealSpiBus enforces the test-only patch guard (Issue 5,
            # KNOWN_DEFECTs §34.3.9); raises when the counter is 0.
            with pytest.raises(RuntimeError):
                bus._verify_patch_active()
        finally:
            while _is_spidev_patch_active():
                _decrement_spidev_patch()


class TestRealSpiBusOpenResourceLeak:
    """Issue 24.3 Fix: ``open()`` only assigns ``_spidev`` after a successful open."""

    def test_open_failure_leaves_bus_closed(self) -> None:
        """If ``spidev.SpiDev().open`` raises, ``_spidev`` stays ``None`` after open()."""
        with FakeSpiBusKernelFactory().create_bus(bus=0, device=0) as bus:
            bus.close()
            with patch("spidev.SpiDev") as mock_spiddev:
                mock_instance = MagicMock()
                mock_instance.open.side_effect = RuntimeError("fake open failed")
                mock_spiddev.return_value = mock_instance
                with pytest.raises(RuntimeError) as exc_info:
                    bus.open()
                # Assignment order: _spidev is only assigned once open() succeeds.
                assert bus._spidev is None
                assert "already open" not in str(exc_info.value)


class TestRealSpiBusCloseResourceLeak:
    """Issue 24.4 Fix + PLAN-21 FIX (Issue 2): ``close()`` raises ``SpiBusError``
    and chains the failure on ``__cause__``. On failure the ``_spidev`` handle is
    preserved (NOT nulled) so the caller can retry close(); it is only cleared on
    a successful close. The old behavior nulled the handle but left the bus
    unopenable (stuck with "already open").
    """

    def test_close_failure_chains_and_preserves_handle_for_retry(self) -> None:
        """If ``spidev.close`` raises, ``SpiBusError`` is chained and ``_spidev`` is
        preserved (not nulled) to allow retrying close (PLAN-21 FIX: Issue 2).
        """
        with FakeSpiBusKernelFactory().create_bus(bus=0, device=0) as bus:
            assert bus._spidev is not None
            failure = RuntimeError("hardware close failed")
            with patch.object(
                bus._spidev, "close", side_effect=failure
            ), pytest.raises(SpiBusError) as exc_info:
                bus.close()
            # PLAN-21 FIX (Issue 2): _spidev is preserved on failure to allow
            # retrying close(); clearing it would leak the OS file descriptor.
            assert bus._spidev is not None
            assert exc_info.value.__cause__ is failure


class TestRealSpiBusXfer2AcceptsBytes:
    """Issue 1 §3.4 Fix: ``xfer2`` accepts ``bytes`` in addition to
    ``list[int] | bytearray``.

    The spidev C API only accepts ``list[int]``, so ``bytes`` must be converted
    via ``list(data)`` before the underlying call. This test pins the widened
    protocol union and the widened mock union (LSP compliance).
    """

    @pytest.mark.asyncio
    async def test_xfer2_accepts_bytes(self) -> None:
        """Passing ``bytes`` is accepted and converted to ``list[int]`` before the kernel call."""
        with FakeSpiBusKernelFactory().create_bus(bus=0, device=0) as bus:
            received = await bus.xfer2(bytes([0x00, 0x42]))
            assert isinstance(received, list)
            assert all(isinstance(b, int) for b in received)

    @pytest.mark.asyncio
    async def test_xfer2_accepts_bytearray(self) -> None:
        """Passing ``bytearray`` remains accepted (pre-existing contract)."""
        with FakeSpiBusKernelFactory().create_bus(bus=0, device=0) as bus:
            received = await bus.xfer2(bytearray([0x00, 0x42]))
            assert isinstance(received, list)
            assert all(isinstance(b, int) for b in received)


class TestRealSpiBusCancellationRace:
    """Issue 5 §3.3 Fix: the SPI critical-section lock is not released while the
    worker thread is still executing xfer2 after the calling task is cancelled.

    Two buses on the same bus number share a single per-bus lock. Task 1's
    ``xfer2`` worker is blocked on a ``threading.Barrier`` (modeling the blocking
    ``spidev.xfer2`` C call) and task 1 is cancelled shortly after starting. With
    the ``asyncio.shield`` fix the lock stays held until the worker completes; a
    leaked lock (old behavior) would release on cancellation, letting a second
    transfer on the same bus run concurrently.
    """

    @pytest.mark.asyncio
    async def test_spi_cancellation_race(self) -> None:
        """No concurrent SPI transfers on one bus after cancellation (PLAN-17 shield)."""
        release = threading.Event()
        active_lock = threading.Lock()
        active = 0
        max_active = 0

        def slow_xfer(*_args: Any) -> list[int]:
            nonlocal active, max_active
            with active_lock:
                active += 1
                if active > max_active:
                    max_active = active
            # Blocks the worker thread (models the blocking spidev.xfer2 C call)
            # until the event is set, so worker1 stays active across task1's
            # cancellation.
            release.wait()
            return [42]

        with (
            FakeSpiBusKernelFactory().create_bus(bus=1, device=0) as bus_a,
            FakeSpiBusKernelFactory().create_bus(bus=1, device=1) as bus_b,
        ):
            assert bus_a._spidev is not None
            assert bus_b._spidev is not None
            bus_a._spidev.xfer2 = slow_xfer
            bus_b._spidev.xfer2 = slow_xfer

            task1 = asyncio.create_task(bus_a.xfer2([0x7f, 0x42]))
            await asyncio.sleep(0.02)
            with active_lock:
                assert active == 1, "worker1 must have started before cancel"

            task1.cancel()
            # Worker thread is uninterruptible; it keeps running to completion
            # while task1's coroutine raises CancelledError. The cancellation is
            # absorbed so the test can observe contention.
            with contextlib.suppress(asyncio.CancelledError):
                await task1

            # worker1 is still active (blocked on the event). Start task2 on the
            # same bus number. With the shield fix the lock stays held while
            # worker1 runs, so task2's worker cannot begin; a leaked lock would
            # let both workers run concurrently.
            task2 = asyncio.create_task(bus_b.xfer2([0x7f, 0x42]))
            await asyncio.sleep(0.05)
            with active_lock:
                observed_max = max_active

            assert observed_max == 1, (
                "no concurrent SPI transfers on one bus (PLAN-17 shield prevents "
                "the §3.3 cancellation race)"
            )

            # Release the blocked workers so they complete.
            release.set()
            await asyncio.wait_for(task2, timeout=1.0)


class TestRealSpiBusXfer2BooleanRejection:
    """Issue 2 / KNOWN_DEFECTs §35.4.2 FIX: ``xfer2`` rejects booleans as bytes.

    ``bool`` is a subclass of ``int`` in Python, so ``isinstance(True, int)`` is
    ``True``. The pre-fix byte check
    ``not isinstance(byte, int) or byte < 0 or byte > 255`` therefore accepted
    ``True`` (== 1) and ``False`` (== 0) as valid bytes, silently corrupting the
    SPI transfer. The PLAN-38 fix inserts an ``isinstance(byte, bool)`` check
    *before* the int check so booleans raise ``ValueError`` instead of passing.

    These negative tests pin the rejection: ``xfer2([True])`` and
    ``xfer2([False])`` must raise ``ValueError`` before reaching the kernel.
    """

    @pytest.mark.asyncio
    async def test_xfer2_rejects_boolean_true(self) -> None:
        """``xfer2([True])`` raises ``ValueError`` (True is not a valid byte)."""
        with FakeSpiBusKernelFactory().create_bus(bus=0, device=0) as bus:
            with pytest.raises(ValueError) as exc_info:
                await bus.xfer2([True])
            assert "data[0]" in str(exc_info.value)

    @pytest.mark.asyncio
    async def test_xfer2_rejects_boolean_false(self) -> None:
        """``xfer2([False])`` raises ``ValueError`` (False is not a valid byte)."""
        with FakeSpiBusKernelFactory().create_bus(bus=0, device=0) as bus:
            with pytest.raises(ValueError) as exc_info:
                await bus.xfer2([False])
            assert "data[0]" in str(exc_info.value)
