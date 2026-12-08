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

"""Shared protocol definitions for framework-driver contracts.

PLAN-14 FIX (code_review-12.1 finding 8): Moved SchedulerRegistration here from
framework/scheduler.py to break the fragile local import in
rfm9x_sx127x_module.set_scheduler_registration(). This module imports the driver
type only under TYPE_CHECKing (never at runtime), so no import cycle is created:
every other module imports INTO protocols.py with no back-edge.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Protocol, runtime_checkable

if TYPE_CHECKING:
    from ..drivers.rfm9x_sx127x_module import Rfm9xSx127xModule


@runtime_checkable
class SchedulerRegistration(Protocol):
    """Sync-compatible protocol for state registration in on_entry/on_exit.

    Defines the interface that operational states use to opt in/out of
    timer and idle events via the Scheduler. Implemented by the Scheduler
    class and accessed via the module's Blackboard.

    PLAN-14 FIX (code_review-12.1 finding 8): relocated from scheduler.py to
    framework/protocols.py to keep the driver-side import graph acyclic.
    """

    def set_timer_interval(
        self, module: Rfm9xSx127xModule, interval_seconds: float | None
    ) -> None: ...

    def set_idle_enabled(self, module: Rfm9xSx127xModule, enabled: bool) -> None: ...

    def get_timer_interval(self, module: Rfm9xSx127xModule) -> float | None: ...
