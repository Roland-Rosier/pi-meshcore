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

"""Issue 2 regression: ``_spidev_patch_active`` is a process-wide int counter.

These tests prove the task-local :class:`contextvars.ContextVar` (KNOWN_DEFECTs
§34.3.7) was replaced by a module-level ``int`` counter guarded by a
``threading.Lock``, so the patch state is process-global — visible across async
tasks in the same process — and nested contexts increment/decrement the counter
(Plan-26 Fix #1011). The old ContextVar isolated per task, causing false-positive
RuntimeErrors when a bus created in one task was used in another.
"""

import asyncio

import pytest

from pi_lora.drivers.spi.bus import (
    _decrement_spidev_patch,
    _increment_spidev_patch,
    _is_spidev_patch_active,
)


class TestContextVarPatchFlag:
    """Verify the ``_spidev_patch_active`` ContextVar semantics.

    Every test that mutates the ContextVar resets it in a ``finally`` so no
    state leaks into the main context and no other test observes a stale value.
    """

    def test_process_wide_counter_default_is_zero(self) -> None:
        """The process-wide int counter default (no active patch) is ``0``."""
        assert _is_spidev_patch_active() is False

    def test_process_wide_counter_set_get_in_same_context(self) -> None:
        """Incrementing the counter is observable by ``_is_spidev_patch_active()``;
        decrementing clears it back to the default."""
        _increment_spidev_patch()
        try:
            assert _is_spidev_patch_active() is True
        finally:
            _decrement_spidev_patch()
        assert _is_spidev_patch_active() is False

    @pytest.mark.asyncio
    async def test_process_wide_patch_state_shares_across_tasks(self) -> None:
        """Process-wide patch state set in one asyncio task is visible in another.

        This is the decisive regression test for KNOWN_DEFECTs §34.3.7. The new
        module-level ``int`` counter (bus.py) is process-global: an
        ``_increment_spidev_patch()`` performed inside ``_task_a`` persists after
        ``_task_a`` completes, so ``_task_b`` (a sibling task) and the main coroutine
        observe the active patch. The old :class:`contextvars.ContextVar` discarded
        the increment when ``_task_a`` finished, so ``_task_b`` would observe the
        default ``0`` — the false-positive "patch inactive" that made a bus created
        in one task appear un-patched when used in another.
        """

        async def _task_a() -> bool:
            # Increment and do NOT decrement: the counter is process-global, so this
            # increment survives past _task_a for _task_b and the main coroutine.
            _increment_spidev_patch()
            return _is_spidev_patch_active()

        async def _task_b() -> bool:
            # No increment in this task; it observes the state left by _task_a because
            # the counter is process-global, not task-local.
            return _is_spidev_patch_active()

        observed_a, observed_b = await asyncio.gather(_task_a(), _task_b())

        assert observed_a is True
        assert observed_b is True
        # _task_a's increment persists (process-wide); reset it in the main context.
        _decrement_spidev_patch()
        assert _is_spidev_patch_active() is False


class TestPatchConcurrency:
    """CR-29-6 (Plan-30/Plan-31): ``spidev_kernel_patch`` thread-safety.

    Plan-30 added the ``threading.Lock`` around the ``sys.modules`` swap but no
    test exercised thread-safety under concurrent ``asyncio.gather``. These tests
    prove 20 concurrent workers, each with its own :class:`FakeSpiDev` instance,
    see no cross-contamination of ``sys.modules["spidev"]``.
    """

    @pytest.mark.asyncio
    async def test_spidev_kernel_patch_thread_safety_under_concurrency(self) -> None:
        """Verify spidev_kernel_patch is safe under concurrent asyncio.gather.

        Multiple concurrent tasks using spidev_kernel_patch must not cross-contaminate
        sys.modules["spidev"]. Each task should see its own FakeSpiDev instance.

        Each worker captures its own :class:`FakeSpiDev` into ``RealSpiBus._spidev``
        during ``open()`` (before its first ``await``), so even though the patched
        ``sys.modules["spidev"]`` is process-global and workers interleave on the
        ``asyncio.to_thread`` boundary inside ``xfer2``, every bus keeps its own
        device reference.         ``threading.Lock`` serializes the global ``sys.modules``
        swap; the process-wide int counter (bus.py) tracks the patch flag globally.
        """
        from pi_lora.drivers.spi.bus import RealSpiBus
        from tests.fakes import FakeSpiDev, create_fake_spi_dev, spidev_kernel_patch

        async def worker(worker_id: int) -> str:
            fake = create_fake_spi_dev(module_type="rfm95w")
            fake.set_register(FakeSpiDev.REG_OP_MODE, 0x80 | (worker_id & 0x0F))
            with spidev_kernel_patch(fake):
                bus = RealSpiBus(bus_number=0, device_number=0)
                bus.open()
                # ``bus.xfer2`` is ``async``; ``xfer2([0x01, 0x00])`` is a read of
                # REG_OP_MODE (0x01), so ``result[1]`` is the OP_MODE register value.
                result = await bus.xfer2([0x01, 0x00])
                bus.close()
                return f"worker-{worker_id}-got-{result[1]:02x}"

        results = await asyncio.gather(*[worker(i) for i in range(20)])
        for r in results:
            parts = r.split("-")
            worker_id = int(parts[1])
            expected_val = 0x80 | (worker_id & 0x0F)
            actual_val = int(parts[-1], 16)
            assert actual_val == expected_val, f"Cross-contamination detected: {r}"

    @pytest.mark.asyncio
    async def test_spidev_kernel_patch_thread_safety_mocked(self) -> None:
        """Mock-based variant: each worker sees its own fake via patched sys.modules."""
        from tests.fakes import FakeSpiDev, create_fake_spi_dev, spidev_kernel_patch

        async def worker(worker_id: int) -> str:
            fake = create_fake_spi_dev(module_type="rfm95w")
            fake.set_register(FakeSpiDev.REG_OP_MODE, 0x80 | (worker_id & 0x0F))
            with spidev_kernel_patch(fake):
                # The patched sys.modules["spidev"].SpiDev() returns THIS worker's fake
                import sys
                assert sys.modules.get("spidev") is not None
                mock_spi_dev = sys.modules["spidev"].SpiDev()
                mock_spi_dev.open(0, 0)
                result = mock_spi_dev.xfer2([0x01, 0x00])
                return f"worker-{worker_id}-got-{result[1]:02x}"

        results = await asyncio.gather(*[worker(i) for i in range(20)])
        for r in results:
            parts = r.split("-")
            worker_id = int(parts[1])
            expected_val = 0x80 | (worker_id & 0x0F)
            actual_val = int(parts[-1], 16)
            assert actual_val == expected_val, f"Cross-contamination detected: {r}"
