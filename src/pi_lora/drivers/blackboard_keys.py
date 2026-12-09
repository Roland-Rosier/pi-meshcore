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

"""Centralized blackboard key constants for DRY compliance.

Holds the single source of truth for the private blackboard key literals used by
the RFM9x/SX127x driver layer. Every DRY driver (``rfm9x_sx127x_modes.py`` and
``rfm9x_sx127x_module.py``) must import these constants here instead of hardcoding
the matching string literals.

PLAN-15 FIX (Issue B): The three DRY constants previously lived in
``rfm9x_sx127x_modes.py`` while ``rfm9x_sx127x_module.py`` hardcoded the
``"_scheduler_registration"`` literal in ``set_scheduler_registration()`` and
``get_scheduler_registration()``. Centralizing all three keys in this standalone
module (which imports nothing from the pi_lora driver package, so no import cycle)
enforces DRY across the driver layer and prevents the scheduler key from drifting
away from its single source of truth. Cross-reference: rfm9x_sx127x_modes.py,
rfm9x_sx127x_module.py, framework/scheduler.py SchedulerRegistration blackboard key
contract.

This module imports nothing from the pi_lora driver package to avoid import
cycles: rfm9x_sx127x_modes.py and rfm9x_sx127x_module.py import these constants
back from blackboard_keys.py. Behavior-neutral (pure DRY consolidation).
"""

__all__: list[str] = [
    "_INIT_DONE_NOTIFIER_KEY",
    "_SCHEDULER_REGISTRATION_KEY",
    "_PENDING_VERIFICATION_READ_KEY",
]

# PLAN-15 FIX (Issue B): Single source of truth for the INIT_DONE notifier
# blackboard key. Root cause: rfm9x_sx127x_module.py installs the INIT_DONE
# notifier closure under this key; ResetState.on_entry() reads it back. A bare
# string literal at each site could silently diverge, causing the notifier read
# to return None and suppressing the INIT_DONE event. Centralizing here enforces
# DRY. Cross-reference: rfm9x_sx127x_module.py _notify_init_done,
# rfm9x_sx127x_modes.py ResetState.on_entry(). Behavior-neutral (pure DRY
# consolidation).
_INIT_DONE_NOTIFIER_KEY: str = "_init_done_notifier"

# PLAN-15 FIX (Issue B): Single source of truth for the scheduler registration
# blackboard key. Root cause: framework/scheduler.py defines SchedulerRegistration
# as a @runtime_checkable type; every operational state class and
# rfm9x_sx127x_module.py read it via this key. The prior DRY defect left
# rfm9x_sx127x_module.py hardcoding the "_scheduler_registration" literal in
# set_scheduler_registration()/get_scheduler_registration(), which could drift
# from the centralized constant and cause lookups to return None and silently
# disable scheduler opt-in/opt-out. Centralizing here enforces DRY so the contract
# cannot drift. Cross-reference: framework/scheduler.py, rfm9x_sx127x_modes.py,
# rfm9x_sx127x_module.py. Behavior-neutral (pure DRY consolidation).
_SCHEDULER_REGISTRATION_KEY: str = "_scheduler_registration"

# PLAN-15 FIX (Issue B): Single source of truth for the pending_verification_read
# blackboard key. Root cause: FskOokStandbyState and operational states read this
# key to gate frequency verification. A bare string literal at each site could
# silently diverge. Centralizing here enforces DRY. Cross-reference:
# rfm9x_sx127x_modes.py on_jiffy handlers, rfm9x_sx127x_blackboard.py
# VerificationState. Behavior-neutral (pure DRY consolidation).
_PENDING_VERIFICATION_READ_KEY: str = "pending_verification_read"
