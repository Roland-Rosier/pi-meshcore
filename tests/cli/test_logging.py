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

"""Tests for ``pi_lora.cli._logging`` — concurrent ``setup_logging()`` idempotency."""

import logging
import threading

from pi_lora.cli._logging import setup_logging


def test_setup_logging_concurrent_single_reconfiguration(monkeypatch):
    """Concurrent setup_logging() calls from multiple threads must not
    reconfigure the root logger more than once (idempotency under concurrency)."""
    import pi_lora.cli._logging as lg

    call_count = 0
    count_lock = threading.Lock()
    original_basic_config = logging.basicConfig

    def counting_basic_config(*args, **kwargs):
        nonlocal call_count
        with count_lock:
            call_count += 1
        return original_basic_config(*args, **kwargs)

    monkeypatch.setattr(logging, "basicConfig", counting_basic_config)

    # Reset module-level state
    lg._INITIALIZED = False
    lg._LAST_LOG_LEVEL = ""

    results = []

    def worker():
        setup_logging()
        results.append(lg._INITIALIZED)

    threads = [threading.Thread(target=worker) for _ in range(20)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert call_count == 1, f"basicConfig called {call_count} times, expected 1"
    assert all(results), "Not all threads observed _INITIALIZED == True"
