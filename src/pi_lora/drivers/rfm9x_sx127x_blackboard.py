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
from typing import TypeVar, cast

logger = logging.getLogger(__name__)

# PLAN-37 FIX (Fix 5 / KNOWN_DEFECTs §46.1.8): module-level TypeVar is public API
# surface (importable as `from rfm9x_sx127x_blackboard import T`); renamed to private
# `_T` for namespace hygiene. Type-only change, zero runtime effect. `T` is not
# imported anywhere in src/ or tests/. Cross-reference: docs/coding_culture.md (private
# prefix), KNOWN_DEFECTs §46.1.8.
_T = TypeVar("_T")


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

    def get_typed(self, key: str, type_: type[_T]) -> _T:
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

        Deep container inspection (iterating elements and calling ``isinstance()``
        on each) is an O(n) algorithm; ``get_typed`` performs a single O(1)
        container-type check and does NOT descend into containers. Such deep
        element-wise validation belongs in a DIFFERENT function (e.g. a dedicated
        ``validate_deep_typed`` helper or a caller-side explicit loop/assertion),
        not in ``get_typed``. ``get_typed`` deliberately remains surface-level only
        (container type check) to preserve the O(1) speed of operation; it must not
        be used for generic element validation.

        PLAN-16 FIX (§46.1.6): Missing key and wrong type are fundamentally
        different failure modes. Missing key raises KeyError (forces explicit
        handling); wrong type raises TypeError (signals data corruption). This
        is a breaking change — all callers must handle KeyError/TypeError or
        check `key in blackboard` first. Cross-reference: KNOWN_DEFECTS §46.1.6,
        docs/patterns/exception_handling.md.
        """
        # PLAN-37 FIX (Fix 3 / KNOWN_DEFECTs §46.1 Item 5): documented that deep
        # container inspection (iterating elements with isinstance()) is an O(n)
        # algorithm and belongs in a different function, not get_typed. get_typed
        # stays surface-level only (single O(1) container-type check) for speed.
        # Doc-only — zero runtime behavior; get_typed body unchanged. Cross-reference:
        # docs/patterns/exception_handling.md (KeyError/TypeError contract),
        # plan-36_spike_review.md §13.3, KNOWN_DEFECTs §46.1 Item 5. No semgrep rule
        # required (docstring limitation is not code-detectable).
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

    # PLAN-37 FIX (Fix 4 / KNOWN_DEFECTs §46.1.7): `pop()` return type `object` was
    # misleading and `default: object = None` inaccurate (None is not an object
    # instance). Refined to the stored value type `_T | None`. Type-only change,
    # zero runtime effect — `cast()` is a runtime no-op. `_store.pop()` returns
    # `object` under mypy --strict, so `cast(_T | None, ...)` is required to satisfy
    # the return-value check (no isinstance narrowing here). `_T` in scope from prior
    # Fix 5 rename. Cross-reference: docs/coding_culture.md (type hinting standards),
    # KNOWN_DEFECTs §46.1.7.
    def pop(self, key: str, default: _T | None = None) -> _T | None:
        """Remove and return value, or default if missing."""
        return cast(_T | None, self._store.pop(key, default))

    def clear(self) -> None:
        """Remove all entries."""
        self._store.clear()

    def __contains__(self, key: str) -> bool:
        return key in self._store

    def __len__(self) -> int:
        return len(self._store)

    def keys(self) -> list[str]:
        return list(self._store.keys())
