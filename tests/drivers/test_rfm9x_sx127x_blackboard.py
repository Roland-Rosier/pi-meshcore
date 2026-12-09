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

"""Deterministic verification of ``Blackboard`` shared state container.

Plan-3 Fix introduced a Blackboard GoF pattern for shared mutable module state
accessible to every ``Rfm9xSx127xMode`` instance. These tests exercise the
dict-like surface (set/get/get_typed/delete/pop/clear/keys/contains/len) plus
the ``VerificationState`` enum used to seed ``pending_verification_read``.
"""

import asyncio

import pytest

from pi_lora.drivers.rfm9x_sx127x_blackboard import Blackboard, VerificationState


class TestBlackboard:
    """Unit tests for the Blackboard dict-like surface."""

    def test_default_empty(self) -> None:
        bb = Blackboard()
        assert len(bb) == 0
        assert "any_key" not in bb

    def test_set_get(self) -> None:
        bb = Blackboard()
        bb.set("key1", "value1")
        assert bb.get("key1") == "value1"
        assert bb.get("missing", "default") == "default"

    def test_get_typed_runtime_check(self) -> None:
        bb = Blackboard()
        bb.set("count", 42)
        bb.set("name", "test")
        assert bb.get_typed("count", int) == 42
        with pytest.raises(TypeError):
            bb.get_typed("name", int)
        with pytest.raises(KeyError):
            bb.get_typed("missing", int)

    def test_delete_pop_clear(self) -> None:
        bb = Blackboard()
        bb.set("a", 1)
        bb.set("b", 2)
        assert bb.pop("a") == 1
        assert "a" not in bb
        bb.delete("b")
        assert "b" not in bb
        bb.clear()
        assert len(bb) == 0

    def test_keys(self) -> None:
        bb = Blackboard()
        bb.set("x", 1)
        bb.set("y", 2)
        assert set(bb.keys()) == {"x", "y"}

    def test_get_missing_returns_none(self) -> None:
        bb = Blackboard()
        assert bb.get("missing") is None


class TestVerificationState:
    """VerificationState enum seeds the pending_verification_read key."""

    def test_enum_values(self) -> None:
        assert VerificationState.VERIFICATION_IDLE.value == "verification_idle"
        assert VerificationState.VERIFICATION_PENDING.value == "verification_pending"
        assert VerificationState.VERIFICATION_FAILED_TRY_1.value == "verification_failed_try_1"
        assert VerificationState.VERIFICATION_FAILED_TRY_2.value == "verification_failed_try_2"
        assert VerificationState.VERIFICATION_FAILED_TRY_3.value == "verification_failed_try_3"
        assert VerificationState.VERIFICATION_FAILED_TRY_4.value == "verification_failed_try_4"
        assert VerificationState.VERIFICATION_FAILED.value == "verification_failed"
        assert VerificationState.VERIFICATION_COMPLETE.value == "verification_complete"


class TestBlackboardConcurrency:
    """Concurrency stress test for asyncio single-threaded access."""

    @pytest.mark.asyncio
    async def test_concurrent_set_get_no_corruption(self) -> None:
        bb = Blackboard()
        iterations = 1000

        async def writer(key: str, value: int) -> None:
            for i in range(iterations):
                bb.set(key, value + i)
                await asyncio.sleep(0)

        async def reader(key: str, results: list[int]) -> None:
            for _ in range(iterations):
                val = bb.get(key)
                if val is not None:
                    results.append(val)
                await asyncio.sleep(0)

        results: list[int] = []
        await asyncio.gather(
            writer("counter", 0),
            writer("counter", 10000),
            reader("counter", results),
            reader("counter", results),
        )
        for v in results:
            assert isinstance(v, int)

    @pytest.mark.asyncio
    async def test_pop_atomicity_under_contention(self) -> None:
        bb = Blackboard()
        bb.set("token", "available")
        results: list[str | None] = []

        async def try_pop() -> None:
            val = bb.pop("token", "missing")
            results.append(val)

        await asyncio.gather(*[try_pop() for _ in range(100)])
        assert results.count("available") == 1
        assert results.count("missing") == 99
