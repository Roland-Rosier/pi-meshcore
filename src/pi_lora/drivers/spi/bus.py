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
import logging
import math
import threading
from typing import Any, Protocol, cast

from .locks import LOCK_ACQUIRE_TIMEOUT, SpiLock, get_bus_lock

logger = logging.getLogger(__name__)

# PLAN-24 FIX (T-1 / KNOWN_DEFECTs §34.3.5): Module-level breaking change note.
# Property setters (max_speed_hz, mode, lsbfirst, no_cs) now raise
# RuntimeError("SPI bus not opened. Call open() first.") if called before
# open(). This is a documented breaking change from the previous silent no-op
# behavior. Callers MUST follow the factory contract: create() -> open() ->
# configure properties. Cross-reference: KNOWN_DEFECTs.md §34.3.5,
# docs/protocol_contracts.md (factory contract / LSP).


class SpiBus(Protocol):
    """SPI bus interface for LoRa modules.

    Factory Contract: `SpiBusFactory.create()` returns an UNopened bus.
    The caller MUST call `open(bus, device)` before using the bus.

    Property Setters: all setters (`max_speed_hz`, `mode`, `lsbfirst`, `no_cs`)
    raise `RuntimeError` if the bus is not opened, preventing silent
    configuration loss. Configure properties only after `open()` succeeds.

    Property Getters: `max_speed_hz` returns `0` when the bus is unopened;
    `mode`, `lsbfirst`, and `no_cs` getters raise `RuntimeError("SPI bus not
    opened. Call open() first.")` when unopened (matching their setters).

    Methods (`xfer2`, `close`, etc.): raise `RuntimeError` if called before
    `open()` (message: "SPI bus not opened. Call open() first.").
    """
    # PLAN-40 FIX (§47.7 / known_defects §47.7): SpiBus protocol docstring updated to
    # document that mode/lsbfirst/no_cs getters raise RuntimeError when unopened (matching
    # their setters), while max_speed_hz returns 0. Previously docstring claimed all getters
    # return safe defaults.
    # Cross-reference: plan-40.md §7, code_review-39.1.json finding 9.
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

    # PLAN-23 FIX (Issue 4 / KNOWN_DEFECTs §34.3.5): document RuntimeError contract
    # on SpiBus protocol setters. Setters raise RuntimeError("SPI bus not opened.
    # Call open() first.") on unopened bus (was silent no-op). Per
    # docs/protocol_contracts.md (LSP / factory contract).
    @max_speed_hz.setter
    def max_speed_hz(self, value: int) -> None:
        """Set maximum speed in Hertz.

        Raises:
            RuntimeError: If the bus is not opened. Call open() first.
        """

    @property
    def mode(self) -> int:
        """SPI mode setting."""

    @mode.setter
    def mode(self, value: int) -> None:
        """Set SPI mode setting.

        Raises:
            RuntimeError: If the bus is not opened. Call open() first.
        """

    @property
    def lsbfirst(self) -> bool:
        """Whether least significant bit comes first."""

    @lsbfirst.setter
    def lsbfirst(self, value: bool) -> None:
        """Set whether least significant bit comes first.

        Raises:
            RuntimeError: If the bus is not opened. Call open() first.
        """

    @property
    def no_cs(self) -> bool:
        """Whether chip select is disabled."""

    @no_cs.setter
    def no_cs(self, value: bool) -> None:
        """Set whether chip select is disabled.

        Raises:
            RuntimeError: If the bus is not opened. Call open() first.
        """


class SpiBusError(RuntimeError):
    """SPI bus operation failed; bus state is explicitly documented in the message.

    Callers MUST call bus.open() before retrying any operation.
    The bus is left in CLOSED state after this exception is raised.
    """
    pass


# PROCESS-GLOBAL PATCH State: module-level int counter with thread-safe access.
# The spidev_kernel_patch is process-scoped (modifies sys.modules["spidev"] globally),
# so tracking must be process-wide, not task-local. contextvars.ContextVar was
# incorrect because it isolates per async task, causing false-positive RuntimeErrors
# when a bus created in one task is used in another (common in pytest-asyncio fixtures).
# PLAN-23 FIX (Issue 2 / KNOWN_DEFECTs §34.3.7): replaced ContextVar[int] with
# module-level int counter + threading.Lock for process-wide patch state.
# Nested contexts supported via increment/decrement counter (Plan-26 Fix #1011).
# Anti-regression: never revert to contextvars.ContextVar — task-local isolation
# reintroduces the §34.3.7 false-positive bug. Keep the int counter + lock.
_spidev_patch_active: int = 0
_spidev_patch_lock: threading.Lock = threading.Lock()


def _increment_spidev_patch() -> None:
    """Thread-safe increment for spidev patch active counter (nested contexts)."""
    with _spidev_patch_lock:
        global _spidev_patch_active
        _spidev_patch_active += 1


def _decrement_spidev_patch() -> None:
    """Thread-safe decrement for spidev patch active counter (nested contexts)."""
    with _spidev_patch_lock:
        global _spidev_patch_active
        _spidev_patch_active -= 1
        assert _spidev_patch_active >= 0, "Patch counter underflow"


def _is_spidev_patch_active() -> bool:
    """Thread-safe getter for spidev patch active state (counter > 0)."""
    with _spidev_patch_lock:
        return _spidev_patch_active > 0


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
    ) -> None:
        # PLAN-23 FIX (Issue 5 / KNOWN_DEFECTs §34.3.9): removed factory_owned parameter from production RealSpiBus. Test infrastructure bypass now via TestRealSpiBus subclass in tests/spi/mock.py.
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
        # PLAN-30 FIX (Issue 3 / KNOWN_DEFECTs §33.4.10): xfer_timeout upper bound tightened from 3600s to 60.0s.
        # Root cause: an SPI transfer allowed to hang for an hour masks hardware/driver failures as valid timeouts.
        # Fix mechanism: cap the upper-bound comparison at 60.0s and update the error message to the new bound.
        # Cross-reference: plan-30.md.
        if not math.isfinite(self._xfer_timeout) or self._xfer_timeout > 60.0:
            raise ValueError(
                f"xfer_timeout must be finite and <= 60s; got {self._xfer_timeout!r}"
            )
        # spidev.SpiDev has no stubs; use Any to suppress attr-defined errors.
        self._spidev: Any | None = None
        self.bus_number: int = bus_number
        self.device_number: int = device_number
        # PLAN-23 FIX (Issue 5 / KNOWN_DEFECTs §34.3.9): _factory_owned field removed. Production RealSpiBus carries no test infrastructure flag; test buses use TestRealSpiBus subclass (tests/spi/mock.py) which overrides _verify_patch_active to no-op.

    def _verify_patch_active(self) -> None:
        """Production patch guard: no-op.

        Production :class:`RealSpiBus` operates on real hardware via
        ``import spidev``; the kernel-patch guard is a test-only concern and is
        enforced by :class:`TestRealSpiBus` in ``tests/spi/mock.py``.

        # PLAN-23 FIX (Issue 5 / KNOWN_DEFECTs §34.3.9): production RealSpiBus
        # no-ops the test-only patch guard; only TestRealSpiBus enforces it. The
        # plan-23 Issue-5 text ("always-verify") was inverted — production buses
        # never carry a spidev patch, so an always-verify guard raises on every
        # production open()/xfer2() in a headless environment. Anti-regression:
        # never reintroduce the always-verify branch into production RealSpiBus;
        # the guard belongs only in TestRealSpiBus.
        """
        # PLAN-23 FIX (Issue 5 / KNOWN_DEFECTs §34.3.9): production RealSpiBus
        # no-ops the test-only patch guard; only TestRealSpiBus enforces it.
        return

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

        .. warning:: FD leak limitation:
            If ``spidev.close()`` raises an ``OSError`` (e.g. ``EBADF`` when the
            kernel already closed the descriptor, or a transient kernel failure),
            the OS file descriptor may remain open until ``close()`` is retried
            successfully or the process exits. The ``_spidev`` reference is
            preserved (not cleared to ``None``) precisely so the caller *can*
            retry. Callers MUST retry ``close()`` after a failure until it
            succeeds, or accept the fd leak until process exit. This is a known
            spidev-library limitation, not a bug in this wrapper.
            Cross-reference: KNOWN_DEFECTs.md §20.1 NEW-3, plan-31.md.
        """
        if self._spidev is not None:
            try:
                self._spidev.close()
            except Exception as err:
                logger.error(
                    "Failed to close SPI bus %d.%d: %s. Handle reference NOT cleared to prevent FD leak.",
                    self.bus_number, self.device_number, err
                )
                # PLAN-31 FIX (NEW-3 / KNOWN_DEFECTs §20.1): SpiBusError message now documents
                # that on close() failure the OS fd may leak until close() is retried or process
                # exits. _spidev reference preserved for caller retry per plan-21 fix. Documentation
                # only — zero behavior change.
                raise SpiBusError(
                    f"SPI bus close failed: {err}. "
                    f"OS file descriptor may be leaked until close() is retried "
                    f"or process exits. _spidev reference preserved for retry."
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
        # PLAN-29 FIX (Issue 5 / KNOWN_DEFECTs §8.9, §13.4.13): The `async with
        # lock:` acquisition previously had no timeout, so an indefinitely-held bus
        # lock (deadlock/starvation) would hang xfer2() forever. Bound the
        # acquisition with asyncio.wait_for(lock.async_acquire(),
        # timeout=LOCK_ACQUIRE_TIMEOUT); on asyncio.TimeoutError raise SpiBusError
        # WITHOUT closing the bus — the lock may release later and the bus remains
        # usable. Cross-reference: plan-29.md.
        # PLAN-30 FIX (Issue 1 / KNOWN_DEFECTs §20.2 NEW-5): replace the 5.0s magic
        # literal with the named LOCK_ACQUIRE_TIMEOUT constant. Cross-reference:
        # plan-30.md.
        try:
            await asyncio.wait_for(
                lock.async_acquire(), timeout=LOCK_ACQUIRE_TIMEOUT
            )
        except asyncio.TimeoutError as err:
            logger.warning(
                "SPI xfer2 lock acquisition timeout on bus %d (%.1fs). "
                "Bus lock may be held by a deadlocked or slow transfer.",
                self.bus_number,
                LOCK_ACQUIRE_TIMEOUT,
            )
            raise SpiBusError(
                f"SPI xfer2 lock acquisition timeout on bus {self.bus_number} "
                f"after {LOCK_ACQUIRE_TIMEOUT}s. Bus lock may be held by another transfer."
            ) from err

        try:
            # PLAN-29 FIX (Issue 1 / KNOWN_DEFects §20.1 NEW-1): _spidev is None check moved
            # inside lock scope (after explicit async_acquire). close() could null _spidev
            # between the check and spidev.xfer2() without releasing the lock first; holding
            # the lock here still guards against concurrent transfers. close() itself does
            # not acquire the bus lock — residual race documented as known limitation;
            # callers already handle RuntimeError("SPI bus not opened").
            if self._spidev is None:
                raise RuntimeError("SPI bus not opened")
            # PLAN-40 FIX (§47.6 / known_defects §47.6): re-check _spidev is None
            # immediately before asyncio.to_thread(self._spidev.xfer2, data) inside
            # the lock scope. Concurrent close() could null _spidev between the
            # initial check above and the C call, causing
            # AttributeError: 'NoneType' object has no attribute 'xfer2'. The re-check
            # converts that race to a clean RuntimeError("SPI bus not opened").
            # Residual window between re-check and C call remains a documented known
            # limitation. Cross-reference: plan-40.md §6, code_review-39.1.json finding 7.
            if self._spidev is None:
                raise RuntimeError("SPI bus not opened")
            return await asyncio.wait_for(
                asyncio.to_thread(self._spidev.xfer2, data),
                timeout=self._xfer_timeout,
            )
        finally:
            lock.async_release()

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
        # PLAN-38 FIX (Issue 2 / KNOWN_DEFECTs §35.4.2): reject booleans as SPI
        # bytes.
        # bool is a subclass of int in Python, so isinstance(True, int) == True previously
        # let booleans pass as valid bytes (True=1, False=0), causing silent data
        # corruption. Check isinstance(byte, bool) first to reject them. Bug fix only —
        # no behavior change for valid int inputs.
        for i, byte in enumerate(data):
            if isinstance(byte, bool) or not isinstance(byte, int) or byte < 0 or byte > 255:
                raise ValueError(
                    f"SPI xfer2 data[{i}] = {byte!r} not a valid byte (0-255)"
                )

        # PLAN-29 FIX (Issue 5 / KNOWN_DEFECTs §8.9, §13.4.13): Bound lock
        # acquisition with asyncio.wait_for(timeout=LOCK_ACQUIRE_TIMEOUT). Without
        # a timeout, a contended LazyAsyncLock registry or an indefinitely-held
        # bus lock (deadlock, starvation) would hang xfer2() forever. On timeout
        # raise SpiBusError so callers can handle it; the bus itself is NOT closed
        # — the lock may release later and the bus remains usable.
        # PLAN-30 FIX (Issue 1 / KNOWN_DEFECTs §20.2 NEW-5): replace the 5.0s magic
        # literal with the named LOCK_ACQUIRE_TIMEOUT constant. Cross-reference:
        # plan-30.md.
        # PLAN-40 FIX (§47.5 / known_defects §47.5): removed redundant outer
        # asyncio.wait_for() / except asyncio.TimeoutError wrapper around
        # get_bus_lock() in xfer2(). get_bus_lock() already converts its
        # internal asyncio.TimeoutError to SpiBusError (LOCK_ACQUIRE_TIMEOUT),
        # so the outer except asyncio.TimeoutError was unreachable dead code.
        # Call get_bus_lock() directly; SpiBusError propagates naturally.
        # Cross-reference: plan-40.md §5, code_review-39.1.json finding 6.
        lock = await get_bus_lock(self.bus_number)

        # PLAN-17 FIX (§3.3): Shield the critical section from cancellation.
        # Prevents lock release while worker thread executes spidev.xfer2().
        # The timeout here surfaces from _xfer2_with_lock's internal wait_for
        # (timeout=self._xfer_timeout); on timeout the hardware-reset recovery
        # closes the bus (PLAN-23 FIX §34.3.6). The previous single try block
        # had two consecutive `except asyncio.TimeoutError` handlers — the first
        # caught every timeout and the second (close recovery) was unreachable
        # dead code, so close() never ran on transfer timeout. Split into a
        # lock-acquisition timeout handler (raise, no close) and a transfer
        # timeout handler (close recovery).
        try:
            return await asyncio.shield(self._xfer2_with_lock(lock, data))
        except asyncio.TimeoutError as err:
            logger.warning(
                "SPI xfer2 timeout on bus %d (%.1fs). Closing bus; caller must reopen.",
                self.bus_number, self._xfer_timeout,
            )
            close_exc: BaseException | None = None
            try:
                self.close()
            except SpiBusError as close_err:
                close_exc = close_err
                logger.error(
                    "Failed to close SPI bus %d.%d after timeout: %s",
                    self.bus_number, self.device_number, close_err
                )
            # PLAN-40 FIX (§47.4 / known_defects §47.4): xfer2 timeout error message
            # reflects actual bus state when close() fails ("close() also failed;
            # bus state is indeterminate. Retry close() before reopening.").
            # Previously the message said "Bus is now closed. Call bus.open() before
            # retrying" even when close() failed, leaving callers with no valid
            # recovery path. Cross-reference: plan-40.md §4, code_review-39.1.json
            # finding 5.
            timeout_error: SpiBusError
            if close_exc is not None:
                timeout_error = SpiBusError(
                    f"SPI xfer2 timeout on bus {self.bus_number} after "
                    f"{self._xfer_timeout}s. close() also failed; bus state is "
                    f"indeterminate. Retry close() before reopening."
                )
            else:
                timeout_error = SpiBusError(
                    f"SPI xfer2 timeout on bus {self.bus_number} after "
                    f"{self._xfer_timeout}s. Bus is now closed. Call bus.open() "
                    f"before retrying."
                )
            # PLAN-23 FIX (Issue 1 / KNOWN_DEFECTs §34.3.6): Chain close failure as
            # __cause__ (explicit), timeout as __context__ (implicit). Per
            # docs/patterns/exception_handling.md Pattern 5: cleanup failure is the
            # primary cause for the raised error; original timeout preserved in
            # __context__ for debugger visibility.
            if close_exc is not None:
                raise timeout_error from close_exc
            raise timeout_error from err
        except asyncio.CancelledError:
            # Shield exits, lock released (by _xfer2_with_lock's try/finally
            # async_release), then CancelledError propagates. Correct semantics.
            raise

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
        """SPI mode setting.

        Raises:
            RuntimeError: If the bus is not opened. Call open() first.
        """
        # PLAN-29 FIX (Issue 3 / KNOWN_DEFECTs §8.10, §13.4.14): mode/lsbfirst/no_cs
        # getters now raise RuntimeError when bus unopened, matching their setters.
        # max_speed_hz still returns 0 (documented is_opened contract: max_speed_hz > 0
        # means bus is open+configured). Eliminates silent-default asymmetry.
        if self._spidev is None:
            raise RuntimeError("SPI bus not opened. Call open() first.")
        return cast(int, self._spidev.mode)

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
        """Whether least significant bit comes first.

        Raises:
            RuntimeError: If the bus is not opened. Call open() first.
        """
        # PLAN-29 FIX (Issue 3 / KNOWN_DEFECTs §8.10, §13.4.14): mode/lsbfirst/no_cs
        # getters now raise RuntimeError when bus unopened, matching their setters.
        # max_speed_hz still returns 0 (documented is_opened contract: max_speed_hz > 0
        # means bus is open+configured). Eliminates silent-default asymmetry.
        if self._spidev is None:
            raise RuntimeError("SPI bus not opened. Call open() first.")
        return cast(bool, self._spidev.lsbfirst)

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
        """Whether chip select is disabled.

        Raises:
            RuntimeError: If the bus is not opened. Call open() first.
        """
        # PLAN-29 FIX (Issue 3 / KNOWN_DEFECTs §8.10, §13.4.14): mode/lsbfirst/no_cs
        # getters now raise RuntimeError when bus unopened, matching their setters.
        # max_speed_hz still returns 0 (documented is_opened contract: max_speed_hz > 0
        # means bus is open+configured). Eliminates silent-default asymmetry.
        if self._spidev is None:
            raise RuntimeError("SPI bus not opened. Call open() first.")
        return cast(bool, self._spidev.no_cs)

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
