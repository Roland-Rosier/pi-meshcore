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

from typing import Protocol

from .bus import SpiBus


class SpiBusFactory(Protocol):
    """Protocol defining SPI bus factory interface."""

    def create(
        self, bus: int, device: int, *, xfer_timeout: float = 5.0
    ) -> SpiBus:
        """Create an unopened SpiBus instance.

        The returned bus is UNOPENED: it has not been opened and must not be
        used directly. The caller MUST call ``open()`` on the returned bus
        before using it. This is a Liskov Substitution (LSP) contract
        requirement: the factory creates the bus, and the caller owns the
        lifecycle including the open step.

        Args:
            bus: The bus identifier.
            device: The device identifier.
            xfer_timeout: Upper bound in seconds for a single xfer2 transfer.

        Returns:
            An unopened SpiBus implementation.

        Raises:
            RuntimeError: If any method is called on the returned bus before
            ``open()`` is called (message: "SPI bus not opened. Call open() first.").
        """
        # PLAN-21 FIX (Issue 5 / KNOWN_DEFECTs §30.5, §32.3): the factory contract
        # documents that calling any method on the returned bus before open() raises
        # RuntimeError("SPI bus not opened. Call open() first.").


class RealSpiBusFactory:
    """Real implementation of SpiBusFactory."""

    def create(
        self, bus: int, device: int, *, xfer_timeout: float = 5.0
    ) -> SpiBus:
        """Create an unopened RealSpiBus instance.

        The returned bus is UNOPENED: it has not been opened and must not be
        used directly. The caller MUST call ``open()`` on the returned bus
        before using it. This is a Liskov Substitution (LSP) contract
        requirement: the factory creates the bus, and the caller owns the
        lifecycle including the open step.

        Args:
            bus: The bus identifier.
            device: The device identifier.
            xfer_timeout: Upper bound in seconds for a single xfer2 transfer.

        Returns:
            An unopened RealSpiBus instance.

        Raises:
            RuntimeError: If any method is called on the returned bus before
            ``open()`` is called (message: "SPI bus not opened. Call open() first.").
        """
        # PLAN-21 FIX (Issue 5 / KNOWN_DEFECTs §30.5, §32.3): the factory contract
        # documents that calling any method on the returned bus before open() raises
        # RuntimeError("SPI bus not opened. Call open() first.").
        from .bus import RealSpiBus

        # PLAN-23 FIX (Issue 5 / KNOWN_DEFECTs §34.3.9): factory_owned removed from
        # production RealSpiBus. RealSpiBusFactory.create no forwards it; test buses
        # use TestRealSpiBus subclass (tests/spi/mock.py). Passing factory_owned here
        # would raise TypeError against the production constructor.
        return RealSpiBus(
            bus_number=bus,
            device_number=device,
            xfer_timeout=xfer_timeout,
        )
