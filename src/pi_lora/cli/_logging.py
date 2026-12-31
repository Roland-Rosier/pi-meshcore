# Copyright 2026 Roland Rosier
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Shared logging setup for the ``pi_lora.cli`` sub-apps.

This module is the single source of truth for CLI logging configuration. It
intentionally imports nothing from ``main``, ``test``, ``check_hardware``, or
``config`` so that those sub-apps can import :func:`setup_logging` without
creating a circular import.
"""

from __future__ import annotations

import logging
import os
import threading

_LOG_LEVELs: frozenset[str] = frozenset(
    {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}
)
_DEFAULT_LOG_LEVEL: str = "WARNING"
_INITIALIZED: bool = False
_LAST_LOG_LEVEL: str = ""
_logging_setup_lock: threading.Lock = threading.Lock()


def setup_logging() -> None:
    """Configure root logger using ``PI_LORA_LOG_LEVEL`` environment variable. Idempotent per level."""
    # PLAN-41 FIX (§48.1 / known_defects §48.1): Module-level mutable globals
    # _INITIALIZED and _LAST_LOG_LEVEL held shared state across calls to
    # setup_logging() without any locking, so concurrent threads could both
    # observe _INITIALIZED == False and redundantly reconfigure the root logger
    # via logging.basicConfig(force=True). A module-level threading.Lock
    # (_logging_setup_lock) serializes the check-and-set of _INITIALIZED /
    # _LAST_LOG_LEVEL and the basicConfig call using double-checked locking
    # (safe for one-time False→True init; _INITIALIZED never cycles back to
    # False). setup_logging() is called from sync CLI context via _run_app(),
    # so threading.Lock (not asyncio.Lock) is the sanctioned primitive.
    global _INITIALIZED, _LAST_LOG_LEVEL
    log_level = os.environ.get("PI_LORA_LOG_LEVEL", _DEFAULT_LOG_LEVEL).upper()
    effective_log_level: str
    if log_level not in _LOG_LEVELs:
        import sys

        sys.stderr.write(
            f"Warning: Invalid log level '{log_level}'; valid levels: "
              f"{', '.join(sorted(_LOG_LEVELs))}. Defaulting to "
            f"{_DEFAULT_LOG_LEVEL}.\n"
        )
        effective_log_level = _DEFAULT_LOG_LEVEL
    else:
        effective_log_level = log_level
    with _logging_setup_lock:
        if _INITIALIZED and effective_log_level == _LAST_LOG_LEVEL:
            return
        # Intentional: force=True ensures consistent log format across all CLI entry points
        logging.basicConfig(
            level=getattr(logging, effective_log_level),
            format="%(asctime)s %(levelname)s %(name)s: %(message)s",
            force=True,
        )
        _LAST_LOG_LEVEL = effective_log_level
        _INITIALIZED = True
