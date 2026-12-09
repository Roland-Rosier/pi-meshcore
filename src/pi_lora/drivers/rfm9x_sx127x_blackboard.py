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

"""Blackboard pattern for shared state data across Rfm9xSx127xMode instances."""

from __future__ import annotations

import logging
from enum import Enum
from typing import TypeVar

logger = logging.getLogger(__name__)

T = TypeVar("T")


class VerificationState(Enum):
    """Verification states for pending_verification_read tracking.

    Used in production code:
      - VERIFICATION_IDLE: set once at blackboard init (module __init__).
      - VERIFICATION_PENDING: checked in the 12 operational state on_jiffy methods.

    Reserved (defined for future implementation, currently dead/unreferenced in src/):
      - VERIFICATION_FAILED_TRY_1 .. VERIFICATION_FAILED_TRY_4: retry logic.
      - VERIFICATION_FAILED: terminal failure state.
      - VERIFICATION_COMPLETE: terminal success state.

    TODO (PLAN-14): frequency verification logic not yet implemented; the on_jiffy
    check against VERIFICATION_PENDING is currently always-false because the
    blackboard initializes VERIFICATION_IDLE. Tracked in KNOWN_DEFECTS.md as HIGH
    severity (code_review-12.1 finding 4). No enum member or code logic changed.
    """

    VERIFICATION_IDLE = "verification_idle"
    VERIFICATION_PENDING = "verification_pending"
    VERIFICATION_FAILED_TRY_1 = "verification_failed_try_1"
    VERIFICATION_FAILED_TRY_2 = "verification_failed_try_2"
    VERIFICATION_FAILED_TRY_3 = "verification_failed_try_3"
    VERIFICATION_FAILED_TRY_4 = "verification_failed_try_4"
    VERIFICATION_FAILED = "verification_failed"
    VERIFICATION_COMPLETE = "verification_complete"


class Blackboard:
    """Mutable shared data container for state machine.

    Provides dict-like interface. Owned by Rfm9xSx127xModule, passed to state
    lifecycle methods. Single-threaded asyncio model means no locks needed.

    PLAN-3 FIX (Issue X): Blackboard pattern for shared state data. Root cause:
    state instances previously had no access to shared mutable state keyed by
    module. Fix: a module-owned Blackboard passed explicitly to lifecycle methods.
    Cross-reference: rfm9x_sx127x_module.py, rfm9x_sx127x_modes.py.
    """

    def __init__(self) -> None:
        self._store: dict[str, object] = {}

    def set(self, key: str, value: object) -> None:
        """Store a value under key."""
        self._store[key] = value

    def get(self, key: str, default: object = None) -> object:
        """Retrieve value by key, return default if missing."""
        return self._store.get(key, default)

    def get_typed(self, key: str, type_: type[T]) -> T:
        """Retrieve value by key with runtime type check.

        Raises:
            KeyError: If key is not present in the blackboard.
            TypeError: If key exists but value is not an instance of type_.

        Note: This method does NOT validate generic type arguments due to
        Python type erasure. ``isinstance([1, 2], list[str])`` returns ``True``
        even though the elements are ints, not strings. The blackboard is
        designed for simple state tracking (enum values, ints, strings) and
        callers should restrict stored values to non-generic types.

        WARNING: this method does NOT validate generic type arguments. Passing
        ``list[str]`` as ``type_`` will only verify the value is a ``list``,
        NOT that its elements are strings. For type-safe generic validation,
        use explicit assertions after retrieval.

        PLAN-16 FIX (§46.1.6): Missing key and wrong type are fundamentally
        different failure modes. Missing key raises KeyError (forces explicit
        handling); wrong type raises TypeError (signals data corruption). This
        is a breaking change — all callers must handle KeyError/TypeError or
        check `key in blackboard` first. Cross-reference: KNOWN_DEFECTS §46.1.6,
        docs/patterns/exception_handling.md.
        """
        try:
            value = self._store[key]
        except KeyError:
            raise KeyError(key) from None

        if not isinstance(value, type_):
            raise TypeError(
                f"Blackboard key {key!r} has type {type(value).__name__}, "
                f"expected {type_.__name__}"
            )
        return value

    def delete(self, key: str) -> None:
        """Remove key and value if present."""
        self._store.pop(key, None)

    def pop(self, key: str, default: object = None) -> object:
        """Remove and return value, or default if missing."""
        return self._store.pop(key, default)

    def clear(self) -> None:
        """Remove all entries."""
        self._store.clear()

    def __contains__(self, key: str) -> bool:
        return key in self._store

    def __len__(self) -> int:
        return len(self._store)

    def keys(self) -> list[str]:
        return list(self._store.keys())
