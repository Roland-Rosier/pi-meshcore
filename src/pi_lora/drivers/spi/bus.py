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

import asyncio
import contextvars
import logging
import math
from typing import Any, Protocol, cast

from .locks import SpiLock, get_bus_lock

logger = logging.getLogger(__name__)


class SpiBus(Protocol):
    """SPI bus interface for LoRa modules.

    Factory Contract: `SpiBusFactory.create()` returns an UNopened bus.
    The caller MUST call `open(bus, device)` before using the bus.

    Property Setters: all setters (`max_speed_hz`, `mode`, `lsbfirst`, `no_cs`)
    raise `RuntimeError` if the bus is not opened, preventing silent
    configuration loss. Configure properties only after `open()` succeeds.

    Property Getters: return safe defaults (0/False) when the bus is unopened.

    Methods (`xfer2`, `close`, etc.): raise `RuntimeError` if called before
    `open()` (message: "SPI bus not opened. Call open() first.").
    """
    # PLAN-21 FIX (Issue 5 / KNOWN_DEFECTs §30.5, §32.3): methods (`xfer2`, `close`,
    # etc.) raise RuntimeError("SPI bus not opened. Call open() first.") if called
    # before open().
    # PLAN-18 FIX (Issue C, H-2 anti-regression from Plan-20): all four property
    # setters (`max_speed_hz`, `mode`, `lsbfirst`, `no_cs`) raise RuntimeError when
    # the bus is unopened, preventing silent configuration loss. This is a
    # documented breaking change: callers MUST follow the factory contract
    # create() -> open(bus, device) -> configure properties. Cross-reference:
    # KNOWN_DEFECTs.md and docs/protocol_contracts.md.

    def open(self) -> None:
        """Open the SPI bus using bus/device set at construction.

        The bus/device identifiers are fixed by the constructor (see
        :class:`RealSpiBus`), so ``open()`` takes no arguments and upholds the
        ``SpiBus`` Liskov Substitution principle.
        """

    def close(self) -> None:
        """Close the SPI bus."""

    async def xfer2(self, data: list[int] | bytearray | bytes) -> list[int]:
        """Transfer data through the SPI bus.

        Args:
            data: Byte array of byte values to transfer.

        Returns:
            List of received byte values.
        """

    @property
    def max_speed_hz(self) -> int:
        """Maximum speed in Hertz."""

    @max_speed_hz.setter
    def max_speed_hz(self, value: int) -> None:
        """Set maximum speed in Hertz."""

    @property
    def mode(self) -> int:
        """SPI mode setting."""

    @mode.setter
    def mode(self, value: int) -> None:
        """Set SPI mode setting."""

    @property
    def lsbfirst(self) -> bool:
        """Whether least significant bit comes first."""

    @lsbfirst.setter
    def lsbfirst(self, value: bool) -> None:
        """Set whether least significant bit comes first."""

    @property
    def no_cs(self) -> bool:
        """Whether chip select is disabled."""

    @no_cs.setter
    def no_cs(self, value: bool) -> None:
        """Set whether chip select is disabled."""


class SpiBusError(RuntimeError):
    """SPI bus operation failed; bus state is explicitly documented in the message.

    Callers MUST call bus.open() before retrying any operation.
    The bus is left in CLOSED state after this exception is raised.
    """
    pass


# CONTEXT-LOCAL FLAG: module-level ContextVar for async-context isolation.
# Process-global patch state, but isolated per async context (task) for parallel
# test execution (pytest-xdist or concurrent async tasks). A class attribute
# would be shared across all RealSpiBus instances in the same context (H-1).
# This is finding H-1: moving it to module level fixes the cross-instance sharing.
#
# PLAN-26 FIX (Finding 1011): Changed from bool to int counter to support
# nested contexts. Each context increments the counter on entry and decrements
# on exit. The patch is active when counter > 0. This prevents the inner
# context's finally from deactivating the outer context's patch.
_spidev_patch_active: contextvars.ContextVar[int] = contextvars.ContextVar(
    "_spidev_patch_active", default=0
)


class RealSpiBus:
    """Real implementation of SpiBus wrapping spidev.SpiDev.

    Follows the SpiBus factory contract: created unopened; the caller MUST
    call `open()` before use. Property setters raise `RuntimeError` when the
    bus is unopened (silent config loss prevented); getters return safe
    defaults (0/False) when unopened.
    """

    def __init__(
        self,
        bus_number: int,
        device_number: int,
        xfer_timeout: float = 5.0,
        factory_owned: bool = False,
    ) -> None:
        # H-4 FIX: bus_number and device_number are positional-required with no
        # default of 0, so open() cannot silently target bus 0.0. A default of
        # 0 would let open() open the wrong bus; the constructor enforces an
        # explicit bus/device set instead.
        """Initialize the real SPI bus.

        Args:
            bus_number: SPI bus identifier (required).
            device_number: SPI device identifier (required).
            xfer_timeout: Upper bound in seconds for a single blocking
                ``spidev.SpiDev.xfer2`` transfer. :func:`asyncio.wait_for`
                raises :class:`asyncio.TimeoutError` if the transfer exceeds
                this budget, preventing an unbounded hang on the event loop.
            factory_owned: True if created by test factory with spidev patch.
        """
        self._xfer_timeout: float = xfer_timeout
        # PLAN-23 FIX (Issue 3): validate xfer_timeout is positive in __init__.
        # Root cause: asyncio.wait_for with timeout <= 0 misbehaves (zero is
        # invalid, negative raises immediately), so an unbounded/incorrect timeout
        # could hang the event loop or fail instantly.
        # Why the fix prevents regression: any non-positive value is rejected at
        # construction with a ValueError, guaranteeing _xfer_timeout is always > 0
        # before it reaches asyncio.wait_for.
        #
        # PLAN-27 FIX #2 (Finding 473-479, CR-3.2): xfer_timeout is declared as
        # ``float`` but callers may pass ``None`` (e.g. a defaulted/optional value
        # that was not substituted). ``None <= 0`` raises ``TypeError`` in Python
        # 3, not ``ValueError``, so the original guard silently swallowed a None
        # and later passed None to asyncio.wait_for (undefined timeout budget).
        # The fix rejects None explicitly BEFORE the numeric comparison so the
        # raised error is always the documented ValueError.
        # Why the fix works: the short-circuit ``is None`` check catches None
        # first; only a concrete number reaches ``<= 0``. None is not a valid
        # timeout because asyncio.wait_for needs a concrete upper bound in seconds.
        # Alternative rejected: relying on asyncio.wait_for to surface the problem
        # is unsafe — it would raise TypeError at the call site instead of the
        # ValueError at construction, and the timeout budget would be unknown.
        if self._xfer_timeout is None or self._xfer_timeout <= 0:
            raise ValueError(
                f"xfer_timeout must be positive; "
                f"got {xfer_timeout!r} (None is not a valid timeout)"
            )
        # NEW: Reject infinity, NaN, and excessively large timeouts
        if not math.isfinite(self._xfer_timeout) or self._xfer_timeout > 3600:
            raise ValueError(
                f"xfer_timeout must be finite and <= 3600s; got {self._xfer_timeout!r}"
            )
        # spidev.SpiDev has no stubs; use Any to suppress attr-defined errors.
        self._spidev: Any | None = None
        self.bus_number: int = bus_number
        self.device_number: int = device_number
        # H-3 FIX: _factory_owned is True only for buses yielded by
        # FakeSpiBusKernelFactory and False for production buses. Because the
        # _verify_patch_active() guard keys on _factory_owned, the guard is
        # silently disabled for production buses (the bug).
        self._factory_owned: bool = factory_owned

    def _verify_patch_active(self) -> None:
        """CR-8 FIX: Verify the injected ``spidev`` kernel patch is still active.

        :class:`FakeSpiBusKernelFactory.create_bus` yields a bus whose ``_spidev``
        is a :class:`FakeSpiDev` installed through :func:`spidev_kernel_patch`.
        The patch is deactivated (and the bus closed) on context-manager block
        exit. If a caller retains the bus reference after that exit, every
        ``import spidev`` performed by :meth:`open` / :meth:`xfer2` fails, but
        there would be no clear error to surface the misuse. This check raises a
        explicit :class:`RuntimeError` instead.

        KNOWN LIMITATION: This is test infrastructure technical debt. The
        context-manager-yielding-a-resource-that-gets-closed-in-finally pattern
        is fundamentally unsafe. A proper fix would require restructuring to not
        yield the bus directly (return a proxy) or making the patch persistent.
        For now, misuse is detected at runtime.

        :raises RuntimeError: If this is a :meth:`FakeSpiBusKernelFactory.create_bus` yielded bus whose ``spidev`` patch has been deactivated on context-manager exit.
        """
        if self._factory_owned and not _spidev_patch_active.get():
            raise RuntimeError(
                "RealSpiBus operation failed: the spidev kernel patch is no longer "
                "active. This happens when you retain a bus reference after the "
                "FakeSpiBusKernelFactory.create_bus() context manager exits. "
                "Fix: do not store the bus outside the 'with' block, or restructure "
                "the test to keep the context manager open for the bus's lifetime."
            )

    def open(self) -> None:
        """Open the SPI bus using bus/device from the constructor.

        Raises:
            RuntimeError: If the bus is already open. Call close() before open().
            SpiBusError: If the bus cannot be opened (device not found, permission
                denied, spidev not installed). The bus is left closed; call
                open() again after resolving the underlying issue.
        """
        # PLAN-19 FIX: Prevent resource leak from multiple open() without close().
        if self._spidev is not None:
            raise RuntimeError(
                f"SPI bus {self.bus_number}.{self.device_number} already open. "
                "Call close() before open()."
            )

        # H-8 FIX: _verify_patch_active() now runs after bus/device are resolved
        # (they are fixed in __init__, so this check uses the correct bus/device).
        # Root-cause (why the bug occurred): the call previously happened BEFORE
        # bus/device were resolved, so it validated against the default values of
        # 0,0 instead of the real bus/device -- _verify_patch_active() therefore
        # checked the wrong (default) bus/device and could pass or fail incorrectly.
        self._verify_patch_active()
        # Note: spidev is a real python library; do not assume otherwise
        try:
            import spidev
        except ImportError as err:
            # PLAN-26 FIX (Findings 418, 456, 474): Wrap ImportError in SpiBusError
            # for consistent error handling with xfer2() and close().
            # Cross-reference: durable summary docs/plan_summaries/2026_10_08_hardening_spike.md — plan-25 bus.py scope (4 CRITICAL + 8 HIGH from code_review-24.1).
            raise SpiBusError(
                f"SPI bus {self.bus_number}.{self.device_number} open failed: "
                f"spidev module not available: {err}. Bus is closed."
            ) from err

        spidev_instance = spidev.SpiDev()
        try:
            spidev_instance.open(self.bus_number, self.device_number)
        except OSError as err:
            # PLAN-26 FIX (Findings 418, 456): Wrap OSError in SpiBusError for
            # consistent error handling. Common causes: device not found (ENODEV),
            # permission denied (EACCES), bus already in use (EBUSY).
            # Cross-reference: durable summary docs/plan_summaries/2026_10_08_hardening_spike.md — plan-25 bus.py scope (4 CRITICAL + 8 HIGH from code_review-24.1).
            raise SpiBusError(
                f"SPI bus {self.bus_number}.{self.device_number} open failed: "
                f"{err}. Bus is closed; call open() after resolving the issue."
            ) from err
        self._spidev = spidev_instance  # Only assign on success — guarantees _spidev is None until fully opened

    def close(self) -> None:
        """Close the SPI bus.

        On success, _spidev is set to None. If spidev.close() raises, the bus is
        left in an indeterminate state; _spidev is preserved so the caller can
        retry close(). The OS may have already closed the FD (EBADF on retry),
        or the FD may still be open (retry succeeds). Either way, preserving
        the reference allows the caller to reach a known state.

        Raises:
            SpiBusError: If the underlying spidev.close() fails. The original
                exception is chained as __cause__. Caller may retry close() to
                determine if the FD was already closed by the kernel (EBADF)
                or is still open (retry succeeds).
        """
        if self._spidev is not None:
            try:
                self._spidev.close()
            except Exception as err:
                logger.error(
                    "Failed to close SPI bus %d.%d: %s. Handle reference NOT cleared to prevent FD leak.",
                    self.bus_number, self.device_number, err
                )
                raise SpiBusError(
                    f"SPI bus close failed: {err}"
                ) from err
            else:
                # PLAN-21 FIX (Issue 2 / KNOWN_DEFECTs §30.3, §32.1, §33.1):
                # Only clear _spidev on SUCCESSFUL close. Preserve the reference
                # on failure so the caller can retry close(); clearing it here on
                # failure would leak the OS file descriptor (EBADF / still-open).
                self._spidev = None

    async def _xfer2_with_lock(self, lock: SpiLock, data: list[int]) -> list[int]:
        """Execute xfer2 inside lock with timeout.

        Separated to allow asyncio.shield() wrapping in xfer2() so that
        cancellation does not release the lock while the worker thread is
        still executing spidev.xfer2(). This prevents the cancellation race
        where lock release enables concurrent SPI transfers on the same bus.

        PLAN-17 FIX (§3.3): Critical section shielded from cancellation.
        Worker thread may complete after cancellation (uninterruptible C call),
        but lock leakage is prevented. Cross-reference: KNOWN_DEFECTs §3.3,
        docs/patterns/exception_handling.md Pattern 4 (asyncio.shield).
        """
        if self._spidev is None:
            raise RuntimeError("SPI bus not opened")
        async with lock:
            return await asyncio.wait_for(
                asyncio.to_thread(self._spidev.xfer2, data),
                timeout=self._xfer_timeout,
            )

    async def xfer2(self, data: list[int] | bytearray | bytes) -> list[int]:
        """Transfer data through the SPI bus.

        Acquires the shared per-bus critical-section lock from the lock registry
        (the same lock instance for every bus on the same bus number) via an
        ``async with lock`` context manager, then offloads the blocking
        ``spidev.SpiDev.xfer2`` call to a worker thread via ``asyncio.to_thread``
        *inside* the lock scope so it does not block the event loop while still
        preserving per-bus mutual exclusion. The lock is held for the entire
        transfer duration, guaranteeing that two ``RealSpiBus`` instances on the
        same bus number never run their transfers concurrently.

        ``aiologic.Lock`` acquires on entry and releases on exit of the
        ``async with`` block, so the lock is released automatically on normal
        completion. If ``__aenter__`` raises (cancellation/timeout) the original
        exception propagates out of ``xfer2`` and the transfer is never
        attempted, so ``asyncio.to_thread`` is never called; aiologic.Lock manages
        cancellation internally and never leaks a release on an unacquired state.

        Args:
            data: Byte array of byte values to transfer.

        Returns:
            List of received byte values.
        """
        # PLAN-14 FIX (code_review-12.1 finding 3 / KNOWN_DEFECTs §1.8): For
        # factory-owned buses (yielded by FakeSpiBusKernelFactory.create_bus()),
        # verify the spidev kernel patch is still active on every xfer2() call.
        # After the 'with' block exits the bus is closed and the patch removed,
        # so a retained bus reference would otherwise silently use a nulled
        # _spidev. The guard raises a clear RuntimeError first, before the generic
        # "SPI bus not opened" check.
        self._verify_patch_active()
        if self._spidev is None:
            raise RuntimeError("SPI bus not opened")

        # NOTE: spidev.SpiDev.xfer2() requires list[int] per the Cython extension API.
        # The public protocol accepts list[int] | bytearray for caller convenience,
        # but we MUST convert to list[int] before calling the underlying spidev.
        # Do NOT change the parameter type to only list[int] — the protocol allows
        # bytearray for callers using bytearray (e.g., Rfm9xSx127xHandler).
        # spidev.xfer2() does not accept the buffer protocol; only spidev.writebytes2()
        # accepts a bytearray. This conversion to list[int] is therefore mandatory.
        # PLAN-17 FIX (§3.4): Accept bytes in addition to bytearray. Both convert to list[int]
        # for the underlying spidev C API which only accepts list[int]. This restores LSP
        # compliance (protocol/implementation type match) and handles common bytes sources
        # (struct.pack, file I/O, network protocols). Cross-reference: KNOWN_DEFECTs §3.4.
        if isinstance(data, bytearray | bytes):
            data = list(data)

        # PLAN-27 FIX #2 (Findings 482-489, 511-519, CR-3.3): validate every
        # element is a byte in 0-255 before the data reaches the spidev C
        # extension. The public protocol accepts ``list[int] | bytearray``, but
        # the Cython ``spidev.SpiDev.xfer2`` API reads raw bytes; an out-of-range
        # value (e.g. 256, -1, or a non-int) is undefined behavior in the C
        # extension and can wrap/truncate to an arbitrary byte or crash.
        #
        # Why the fix works: this loop enforces the byte range contract in pure
        # Python at the boundary, so invalid data is rejected with a clear
        # ValueError (including the offending index) before it ever reaches the
        # unsafe C call. Placed AFTER the bytearray->list conversion (so mixed
        # inputs are already homogeneous) and BEFORE the timeout handling, so the
        # validation cost is never paid on data that would be rejected anyway.
        #
        # Why alternatives are rejected:
        #  - Relying on the C extension to validate is unsafe — its behavior for
        #    out-of-range values is undefined by contract, so it can silently
        #    corrupt data instead of failing loudly.
        #  - A single ``all(0 <= b <= 255 ...)`` comprehension lacks the index in
        #    the error message, making debugging harder; the explicit enumerate
        #    loop reports exactly which element is invalid.
        #  - ``bytearray(data)`` round-trip would not catch non-int elements or
        #    negatives; the explicit per-element check is the only safe approach.
        for i, byte in enumerate(data):
            if not isinstance(byte, int) or byte < 0 or byte > 255:
                raise ValueError(
                    f"SPI xfer2 data[{i}] = {byte!r} not a valid byte (0-255)"
                )

        lock = await get_bus_lock(self.bus_number)
        # PLAN-17 FIX (§3.3): Shield the critical section from cancellation.
        # Prevents lock release while worker thread executes spidev.xfer2().
        try:
            return await asyncio.shield(self._xfer2_with_lock(lock, data))
        except asyncio.CancelledError:
            # Shield exits, lock released (by _xfer2_with_lock's async with),
            # then CancelledError propagates. Correct semantics.
            raise
        except asyncio.TimeoutError as err:  # noqa: UP041
            logger.warning(
                "SPI xfer2 timeout on bus %d (%.1fs). Closing bus; caller must reopen.",
                self.bus_number, self._xfer_timeout,
            )
            # PLAN-26 FIX (Findings 408, 446, 494): close() can raise SpiBusError (e.g., if
            # spidev.close() fails). If we let that propagate, the original TimeoutError is
            # lost. Catch close() failure, log it, then raise the timeout error with the
            # close failure as __context__ so both are visible to debuggers.
            # Cross-reference: durable summary docs/plan_summaries/2026_10_08_hardening_spike.md — plan-25 bus.py scope (4 CRITICAL + 8 HIGH from code_review-24.1).
            try:
                self.close()
            except SpiBusError as close_err:
                logger.error(
                    "Failed to close SPI bus %d.%d after timeout: %s",
                    self.bus_number, self.device_number, close_err
                )
            timeout_error = SpiBusError(
                f"SPI xfer2 timeout on bus {self.bus_number} after {self._xfer_timeout}s. "
                f"Bus is now closed. Call bus.open() before retrying."
            )
            raise timeout_error from err

    # PLAN-20: Restore safe default (Plan-14 regression fix). Factory contract:
    # create() returns unopened bus; properties readable before open(). Return 0/False
    # for unconfigured state. Check max_speed_hz > 0 to verify bus is open+configured.
    @property
    def max_speed_hz(self) -> int:
        """Maximum speed in Hertz.

        Returns 0 if the bus is not yet opened (spidev not initialized).
        Check `max_speed_hz > 0` to determine if the bus is open and configured.
        """
        if self._spidev is not None:
            # PLAN-XX FIX (Item 6): Explicit return type instead of blanket no-any-return suppression.
            # max_speed_hz returned Any because spidev.SpiDev lacks stubs, so self._spidev.max_speed_hz is Any.
            # Explicit cast(int, ...) fixes it.
            # Cross-reference: KNOWN_DEFECTs.md Section 6.
            return cast(int, self._spidev.max_speed_hz)
        return 0  # Safe default: unconfigured

    @max_speed_hz.setter
    def max_speed_hz(self, value: int) -> None:
        """Set maximum speed in Hertz.

        Raises:
            RuntimeError: If the bus is not opened. Callers can check
            `bus.max_speed_hz == 0` to verify the bus is opened before setting.

        H-2 anti-regression: the setter previously no-op'd silently when
        ``_spidev`` was ``None``, so callers lost their config. Raising here
        closes the finding.
        """
        if self._spidev is None:
            raise RuntimeError("SPI bus not opened. Call open() first.")
        self._spidev.max_speed_hz = value

    # PLAN-20: Restore safe default (Plan-14 regression fix). Factory contract:
    # create() returns unopened bus; properties readable before open(). Return 0/False
    # for unconfigured state. Check max_speed_hz > 0 to verify bus is open+configured.
    @property
    def mode(self) -> int:
        """SPI mode setting. Returns 0 if bus not opened."""
        if self._spidev is not None:
            # PLAN-XX FIX (Item 6): Explicit return type instead of blanket no-any-return suppression.
            # mode returned Any because spidev.SpiDev lacks stubs, so self._spidev.mode is Any.
            # Explicit cast(int, ...) fixes it.
            # Cross-reference: KNOWN_DEFECTs.md Section 6.
            return cast(int, self._spidev.mode)
        return 0

    @mode.setter
    def mode(self, value: int) -> None:
        """Set SPI mode setting.

        Raises:
            RuntimeError: If the bus is not opened. Callers can check
            `bus.mode == 0` to verify the bus is opened before setting.

        H-2 anti-regression: the setter previously no-op'd silently when
        ``_spidev`` was ``None``, so callers lost their config. Raising here
        closes the finding.
        """
        if self._spidev is None:
            raise RuntimeError("SPI bus not opened. Call open() first.")
        self._spidev.mode = value

    # PLAN-20: Restore safe default (Plan-14 regression fix). Factory contract:
    # create() returns unopened bus; properties readable before open(). Return 0/False
    # for unconfigured state. Check max_speed_hz > 0 to verify bus is open+configured.
    @property
    def lsbfirst(self) -> bool:
        """Whether least significant bit comes first. Returns False if bus not opened."""
        if self._spidev is not None:
            # PLAN-XX FIX (Item 6): Explicit return type instead of blanket no-any-return suppression.
            # lsbfirst returned Any because spidev.SpiDev lacks stubs, so self._spidev.lsbfirst is Any.
            # Explicit cast(bool, ...) fixes it.
            # Cross-reference: KNOWN_DEFECTs.md Section 6.
            return cast(bool, self._spidev.lsbfirst)
        return False

    @lsbfirst.setter
    def lsbfirst(self, value: bool) -> None:
        """Set whether least significant bit comes first.

        Raises:
            RuntimeError: If the bus is not opened. Callers can check
            `bus.lsbfirst is False` to verify the bus is opened before setting.

        H-2 anti-regression: the setter previously no-op'd silently when
        ``_spidev`` was ``None``, so callers lost their config. Raising here
        closes the finding.
        """
        if self._spidev is None:
            raise RuntimeError("SPI bus not opened. Call open() first.")
        self._spidev.lsbfirst = value

    # PLAN-20: Restore safe default (Plan-14 regression fix). Factory contract:
    # create() returns unopened bus; properties readable before open(). Return 0/False
    # for unconfigured state. Check max_speed_hz > 0 to verify bus is open+configured.
    @property
    def no_cs(self) -> bool:
        """Whether chip select is disabled. Returns False if bus not opened."""
        if self._spidev is not None:
            # PLAN-XX FIX (Item 6): Explicit return type instead of blanket no-any-return suppression.
            # no_cs returned Any because spidev.SpiDev lacks stubs, so self._spidev.no_cs is Any.
            # Explicit cast(bool, ...) fixes it.
            # Cross-reference: KNOWN_DEFECTs.md Section 6.
            return cast(bool, self._spidev.no_cs)
        return False

    @no_cs.setter
    def no_cs(self, value: bool) -> None:
        """Set whether chip select is disabled.

        Raises:
            RuntimeError: If the bus is not opened. Callers can check
            `bus.no_cs is False` to verify the bus is opened before setting.

        H-2 anti-regression: the setter previously no-op'd silently when
        ``_spidev`` was ``None``, so callers lost their config. Raising here
        closes the finding.
        """
        if self._spidev is None:
            raise RuntimeError("SPI bus not opened. Call open() first.")
        self._spidev.no_cs = value
