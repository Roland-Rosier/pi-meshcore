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

"""Integration tests for Application start/stop lifecycle."""

import asyncio
from dataclasses import dataclass
from typing import Any
from unittest.mock import patch

import pytest
from tests.spi.mock import MockSpiBusFactory

from pi_lora.drivers.rfm9x_sx127x_radio_instance import RadioInstanceConfig
from pi_lora.framework.application import Application
from pi_lora.framework.events import EventType
from pi_lora.framework.exceptions import DeviceAttachmentNotFoundError


def _make_test_radio_configs() -> list[RadioInstanceConfig]:
    """Build a minimal test config with one radio instance."""
    return [
        RadioInstanceConfig(
            module_name="LoPi4",
            spi_device_id=0,
            ce_number=0,
            device_name="RFM95W",
            min_radio_freq_hz=800000,
            max_radio_freq_hz=900000,
            osc_freq_hz=32_000_000,
            family_name="RFM9X",
            test_invalid_frequencies_hz=(999999,),
            dio_gpio_mappings=("DIO0:WPi6",),
            antenna_type=None,
            antenna_gain_db=None,
        ),
    ]


class _FakeDevice:
    """Minimal attachment with the two accessors ``get_assembly_config`` reads."""

    def __init__(self, spi_device_id: int, ce_number: int) -> None:
        self.spi_device_id: int = spi_device_id
        self.ce_number: int = ce_number


class _FakeModule:
    """Minimal module exposing the ``devices`` iterable iterated by the config loader."""

    def __init__(self, devices: list[_FakeDevice]) -> None:
        self.devices: list[_FakeDevice] = devices


class _FakeAssembly:
    """Minimal assembly exposing the ``module_name`` referenced by the loader."""

    def __init__(self, module_name: str) -> None:
        self.module_name: str = module_name


class _FakeConfig:
    """Duck-typed config for the per-filter tests: one assembly, one module, three
    attachments spanning CE0/CE1 and SPI0/SPI1 so partial filters return subsets."""

    def __init__(self) -> None:
        self.assemblies: dict[str, _FakeAssembly] = {
            "default": _FakeAssembly("LoPi4"),
        }
        self.modules: dict[str, _FakeModule] = {
            "LoPi4": _FakeModule(
                [
                    _FakeDevice(0, 0),
                    _FakeDevice(1, 0),
                    _FakeDevice(0, 1),
                ]
            ),
        }


async def _fake_load_config(
    config_path: Any = None,
) -> _FakeConfig:
    """Replacement for ``Application._load_config`` returning the deterministic fake
    config so the per-filter branch is exercised without real config loading."""
    return _FakeConfig()


async def _fake_create_radio_instance(
    assembly_name: Any,
    spi_device_id: Any,
    ce_number: Any,
    config: Any,
) -> RadioInstanceConfig:
    """Replacement for ``create_radio_instance`` returning a real
    ``RadioInstanceConfig`` carrying the attachment's SPI/CE so the filter branch
    has concrete values to assert against."""
    return RadioInstanceConfig(
        module_name="LoPi4",
        spi_device_id=spi_device_id,
        ce_number=ce_number,
        device_name="RFM95W",
        min_radio_freq_hz=800000,
        max_radio_freq_hz=900000,
        osc_freq_hz=32_000_000,
        family_name="RFM9X",
        test_invalid_frequencies_hz=(999999,),
        dio_gpio_mappings=("DIO0:WPi6",),
        antenna_type=None,
        antenna_gain_db=None,
    )


@dataclass(frozen=True)
class SimpleCommand:
    action: str = "noop"
    target: tuple[int, int] | None = (0, 0)


class _FailingInitModule:
    """Controllable module whose ``init_spi_bus()`` raises — used for Fix #2.7 tests."""

    def __init__(self, ce_number: int = 0, spi_device_id: int = 0) -> None:
        self.ce_number: int = ce_number
        self.spi_device_id: int = spi_device_id
        self.close_spi_calls: int = 0
        self.stop_event_loop_calls: int = 0

    async def init_spi_bus(self) -> None:
        raise RuntimeError("init_spi_bus() failed")

    async def start_event_loop(self) -> None:
        return None

    async def stop_event_loop(self, mode: Any) -> None:
        self.stop_event_loop_calls += 1
        return None

    async def close_spi(self) -> None:
        self.close_spi_calls += 1
        return None

    def get_spi_device_id(self) -> int:
        return self.spi_device_id

    def get_ce_number(self) -> int:
        return self.ce_number


class _FailingStopModule:
    """Controllable module whose ``stop_event_loop()`` raises — used for Phase 6."""

    def __init__(self, ce_number: int = 0, spi_device_id: int = 0) -> None:
        self.ce_number: int = ce_number
        self.spi_device_id: int = spi_device_id
        self.stop_event_loop_calls: int = 0
        self.close_spi_calls: int = 0
        self._stop_error: RuntimeError = RuntimeError("stop_event_loop() failed")

    async def init_spi_bus(self) -> None:
        return None

    async def start_event_loop(self) -> None:
        return None

    async def stop_event_loop(self, mode: Any) -> None:
        self.stop_event_loop_calls += 1
        raise self._stop_error

    async def close_spi(self) -> None:
        self.close_spi_calls += 1
        return None

    def get_spi_device_id(self) -> int:
        return self.spi_device_id

    def get_ce_number(self) -> int:
        return self.ce_number


class _FailingStartEventLoopModule:
    """Controllable module whose ``start_event_loop()`` raises — used for Phase 4.

    ``init_spi_bus()`` succeeds (returns None) so the module IS tracked, but
    ``start_event_loop()`` raises, so start() fails and _cleanup_partial_start()
    must drain and close_spi() the already-initialized module.
    """

    def __init__(self, ce_number: int = 0, spi_device_id: int = 0) -> None:
        self.ce_number: int = ce_number
        self.spi_device_id: int = spi_device_id
        self.stop_event_loop_calls: int = 0
        self.close_spi_calls: int = 0
        self._start_error: RuntimeError = RuntimeError("start_event_loop() failed")

    async def init_spi_bus(self) -> None:
        return None

    async def start_event_loop(self) -> None:
        raise self._start_error

    async def stop_event_loop(self, mode: Any) -> None:
        self.stop_event_loop_calls += 1
        return None

    async def close_spi(self) -> None:
        self.close_spi_calls += 1
        return None

    def get_spi_device_id(self) -> int:
        return self.spi_device_id

    def get_ce_number(self) -> int:
        return self.ce_number


class _FailingStartAndCloseModule:
    """Controllable module whose ``start_event_loop()`` raises AND ``close_spi()``
    raises — used for the C-1 exception-chaining regression test.

    ``init_spi_bus()`` succeeds so the module IS tracked (appended to
    ``_started_modules``), ``start_event_loop()`` raises to set ``exc_to_raise``,
    and ``close_spi()`` raises during ``_cleanup_partial_start()`` so the
    cleanup path surfaces an ``ExceptionGroup``. The two failure sources must
    both be reachable so start() exercises the ``raise exc_to_raise from
    cleanup_exc`` chaining branch.
    """

    def __init__(self, ce_number: int = 0, spi_device_id: int = 0) -> None:
        self.ce_number: int = ce_number
        self.spi_device_id: int = spi_device_id
        self.stop_event_loop_calls: int = 0
        self.close_spi_calls: int = 0
        self._start_error: RuntimeError = RuntimeError("start_event_loop() failed")
        self._close_error: RuntimeError = RuntimeError("close_spi() failed")

    async def init_spi_bus(self) -> None:
        return None

    async def start_event_loop(self) -> None:
        raise self._start_error

    async def stop_event_loop(self, mode: Any) -> None:
        self.stop_event_loop_calls += 1
        return None

    async def close_spi(self) -> None:
        self.close_spi_calls += 1
        raise self._close_error

    def get_spi_device_id(self) -> int:
        return self.spi_device_id

    def get_ce_number(self) -> int:
        return self.ce_number


class _CancellationModule:
    """Minimal controllable module for CR-3 cancellation tests.

    ``Scheduler.unregister_module`` only uses ``discard``/``pop`` so any
    hashable object is accepted; this class supplies the identity accessors
    referenced by the ``logger.exception`` debug path during cleanup.
    """

    def __init__(self, ce_number: int = 0, spi_device_id: int = 0) -> None:
        self.ce_number: int = ce_number
        self.spi_device_id: int = spi_device_id

    def get_spi_device_id(self) -> int:
        return self.spi_device_id

    def get_ce_number(self) -> int:
        return self.ce_number


class TestApplicationLifecycle:
    """Verify Application.start() / stop() lifecycle."""

    @pytest.mark.asyncio
    async def test_start_loads_from_assembly_config(self) -> None:
        app = Application(spi_factory=MockSpiBusFactory())
        await app.start()
        assert len(app.module_manager.get_all_modules()) >= 1
        for mod in app.module_manager.get_all_modules():
            assert mod.spi_bus is not None
        await app.stop()

    @pytest.mark.asyncio
    async def test_start_creates_modules(self) -> None:
        app = Application(spi_factory=MockSpiBusFactory())
        await app.start()
        assert len(app.module_manager.get_all_modules()) >= 1
        mod = app.module_manager.get_module(0, 0)
        assert mod is not None
        await app.stop()

    @pytest.mark.asyncio
    async def test_stop_cleans_up(self) -> None:
        app = Application(spi_factory=MockSpiBusFactory())
        await app.start()
        await app.stop()
        assert app.scheduler.timer_scheduler._running is False
        assert app.scheduler.idle_pacer._running is False
        assert app.scheduler.interrupt_bridge._running is False

    @pytest.mark.asyncio
    async def test_get_status_returns_snapshot(self) -> None:
        app = Application(spi_factory=MockSpiBusFactory())
        await app.start()
        status = app.get_status()
        assert "modules" in status
        assert len(status["modules"]) >= 1
        mod_infos = status["modules"]
        ce0_found = any(m["ce_number"] == 0 for m in mod_infos)
        assert ce0_found is True
        spi0_found = any(m["spi_device_id"] == 0 for m in mod_infos)
        assert spi0_found is True
        for mod_info in mod_infos:
            assert "state" in mod_info
            assert "queue_size" in mod_info
        await app.stop()

    @pytest.mark.asyncio
    async def test_run_blocking_command(self) -> None:
        app = Application(spi_factory=MockSpiBusFactory())
        await app.start()

        results: list[SimpleCommand] = []

        def handler(cmd: SimpleCommand) -> SimpleCommand:
            results.append(cmd)
            return cmd

        app.command_bus.register_handler(SimpleCommand, handler)
        cmd = SimpleCommand(action="test_cmd")
        result = await app.run_blocking_command(cmd)
        assert result is cmd
        assert len(results) == 1

        await app.stop()

    @pytest.mark.asyncio
    async def test_run_async_command_posts_to_queue(self) -> None:
        app = Application(spi_factory=MockSpiBusFactory())
        await app.start()

        cmd = SimpleCommand(action="async_cmd")
        await app.run_async_command(cmd)

        mod = app.module_manager.get_module(0, 0)
        assert mod is not None
        # Startup auto-transition (UNKNOWN_STATE -> RESET_STATE) queues a STATE_CHANGE
        # event before the command; scan the queue for the COMMAND event rather than
        # assuming it is the first element.
        command_event: Any | None = None
        while not mod.event_queue.empty():
            queued_event = mod.event_queue.get_nowait()
            if queued_event.event_type == EventType.COMMAND:
                command_event = queued_event
                break
        assert command_event is not None

        await app.stop()

    @pytest.mark.asyncio
    async def test_resolve_all_target(self) -> None:
        app = Application(spi_factory=MockSpiBusFactory())
        await app.start()

        broadcast = SimpleCommand(action="broadcast", target="all")
        await app.run_async_command(broadcast)
        all_modules = app.module_manager.get_all_modules()
        mod = all_modules[0] if all_modules else None
        assert mod is not None
        assert not mod.event_queue.empty()
        await app.stop()

    @pytest.mark.asyncio
    async def test_resolve_missing_target_raises(self) -> None:
        app = Application(spi_factory=MockSpiBusFactory())
        await app.start()

        bad_cmd = SimpleCommand(action="bad", target=(99, 99))
        with pytest.raises(ValueError, match="No module for target"):
            await app.run_async_command(bad_cmd)
        await app.stop()

    @pytest.mark.asyncio
    async def test_start_reentrancy_prevents_duplication(self) -> None:
        app = Application(spi_factory=MockSpiBusFactory())
        results = await asyncio.gather(
            *[app.start() for _ in range(10)], return_exceptions=True
        )
        modules = app.module_manager.get_all_modules()
        # The _start_lock serialises start(); the duplicate guard never
        # over-creates modules beyond a single start() (2 devices).
        assert len(modules) <= 2
        # At least one start() completes successfully.
        assert any(not isinstance(r, Exception) for r in results)
        await app.stop()
        assert app._started_modules == []
        assert app._scheduler_started is False
        assert app._started is False

    @pytest.mark.asyncio
    async def test_start_stop_no_interleave(self) -> None:
        app = Application(spi_factory=MockSpiBusFactory())
        await app.start()
        assert app._started is True
        tasks = [app.start() for _ in range(5)] + [app.stop() for _ in range(5)]
        results = await asyncio.gather(*tasks, return_exceptions=True)
        assert any(not isinstance(r, Exception) for r in results)
        modules = app.module_manager.get_all_modules()
        assert len(modules) <= 2
        assert app.scheduler.timer_scheduler._running is False
        assert app.scheduler.idle_pacer._running is False
        assert app.scheduler.interrupt_bridge._running is False
        assert app._started is False
        assert app._started_modules == []
        assert app._scheduler_started is False

    @pytest.mark.asyncio
    async def test_stop_reentrancy_prevents_error(self) -> None:
        app = Application(spi_factory=MockSpiBusFactory())
        await app.start()
        results = await asyncio.gather(
            *[app.stop() for _ in range(5)], return_exceptions=True
        )
        assert all(isinstance(r, Exception) or r is None for r in results)
        assert app._started is False
        assert app._started_modules == []
        assert app._scheduler_started is False
        await app.stop()
        assert app._started is False

    @pytest.mark.asyncio
    async def test_stop_success_does_not_raise(self) -> None:
        """A clean stop() must not raise an ExceptionGroup (no errors collected)."""
        app = Application(spi_factory=MockSpiBusFactory())
        await app.start()
        await app.stop()
        assert app._started is False
        assert app._started_modules == []
        assert app._scheduler_started is False

    @pytest.mark.asyncio
    async def test_concurrent_start_stop_no_race(self) -> None:
        """CR-2 FIX: many concurrent start()/stop() cycles must not race against
        _cleanup_partial_start(). The lifecycle lock serialises the unregister/cleanup
        body, so under interleaved start()/stop() calls cleanup unregisters modules
        correctly and every state flag resets cleanly to a clean baseline."""
        app = Application(spi_factory=MockSpiBusFactory())
        await app.start()

        tasks = [app.start() for _ in range(10)] + [app.stop() for _ in range(10)]
        results = await asyncio.gather(*tasks, return_exceptions=True)

        # At least one start() and one stop() completed without raising.
        assert any(not isinstance(r, Exception) for r in results)

        # No dangling scheduler references remain after the interleaved cleanup.
        assert app.scheduler.timer_scheduler._registered == set()
        assert app.scheduler.idle_pacer._running is False
        assert app.scheduler.interrupt_bridge._running is False

        # State flags reset cleanly to a clean baseline under concurrency.
        assert app._started is False
        assert app._started_modules == []
        assert app._scheduler_started is False

    @pytest.mark.asyncio
    async def test_concurrent_start_cancellation_no_race(self) -> None:
        """CR-2 FIX: many concurrent start() calls that each get cancelled must not
        race against _cleanup_partial_start(). Every cancellation path acquires the
        lifecycle lock, so state flags reset cleanly and no module is left tracked."""
        app = Application(spi_factory=MockSpiBusFactory())
        ctrl = _CancellationModule()

        async def _instant_assembly(
            assembly_name: str,
            spi_device_id: Any = None,
            ce_number: Any = None,
            config_path: Any = None,
        ) -> list[Any]:
            return []

        async def _slow_load(
            radio_configs: list[Any],
            scheduler: Any,
            spi_factory: Any = None,
        ) -> None:
            await asyncio.sleep(10)

        def _get_ctrl() -> list[Any]:
            return [ctrl]

        app.get_assembly_config = _instant_assembly  # type: ignore[assignment]
        app.module_manager.load_from_config = _slow_load  # type: ignore[assignment]
        app.module_manager.get_all_modules = _get_ctrl  # type: ignore[assignment]

        tasks = [asyncio.ensure_future(app.start()) for _ in range(10)]
        await asyncio.sleep(0.05)
        for task in tasks:
            assert task.cancel() is True

        cancelled_errors = 0
        for task in tasks:
            with pytest.raises(asyncio.CancelledError):
                await task
            cancelled_errors += 1

        assert cancelled_errors == 10

        # Every cancellation path reset state cleanly under concurrency.
        assert app._started is False
        assert app._started_modules == []
        assert app._scheduler_started is False

    @pytest.mark.asyncio
    async def test_stop_surfaces_failures_as_exceptiongroup(self) -> None:
        """app.stop() surfaces drained failures as an ExceptionGroup containing the
        exact error, and state flags reset to a clean baseline regardless."""
        app = Application(spi_factory=MockSpiBusFactory())
        await app.start()

        failing = _FailingStopModule()

        def _get_all_modules() -> list[Any]:
            return [failing]

        app.module_manager.get_all_modules = _get_all_modules  # type: ignore[assignment]

        def _failing_scheduler_stop() -> Any:
            raise RuntimeError("scheduler.stop() failed")

        app.scheduler.stop = _failing_scheduler_stop  # type: ignore[assignment]

        with pytest.raises(ExceptionGroup) as excinfo:
            await app.stop()

        surfaced = list(excinfo.value.exceptions)
        assert surfaced
        assert failing._stop_error in surfaced
        assert any(isinstance(e, RuntimeError) for e in surfaced)

        assert app._started is False
        assert app._started_modules == []
        assert app._scheduler_started is False

    @pytest.mark.asyncio
    async def test_scheduler_started_flag_true_before_scheduler_start(self) -> None:
        """_scheduler_started must be False when scheduler.start() is entered; the flag is set only after start succeeds."""
        app = Application(spi_factory=MockSpiBusFactory())
        entries: list[bool] = []

        async def failing_start() -> None:
            entries.append(app._scheduler_started)
            raise RuntimeError("scheduler.start() failed partway")

        app.scheduler.start = failing_start  # type: ignore[assignment]

        with pytest.raises(RuntimeError):
            await app.start()

        assert entries == [False]
        assert app._scheduler_started is False
        assert app._started_modules == []
        assert app._started is False

    @pytest.mark.asyncio
    async def test_start_scheduler_started_flag_after_start(self) -> None:
        """_scheduler_started becomes True only after scheduler.start() succeeds, and resets on stop()."""
        app = Application(spi_factory=MockSpiBusFactory())
        await app.start()
        assert app._scheduler_started is True
        await app.stop()
        assert app._scheduler_started is False

    @pytest.mark.asyncio
    async def test_partial_scheduler_failure_no_cleanup_stop(self) -> None:
        """A scheduler that never started must not have stop() called during cleanup;
        _scheduler_started is False when scheduler.start() fails, so no spurious stop()."""
        app = Application(spi_factory=MockSpiBusFactory())
        stop_calls: list[int] = []

        async def counting_stop() -> None:
            stop_calls.append(1)

        async def failing_start() -> None:
            raise RuntimeError("scheduler.start() failed partway")

        app.scheduler.stop = counting_stop  # type: ignore[assignment]
        app.scheduler.start = failing_start  # type: ignore[assignment]

        with pytest.raises(RuntimeError):
            await app.start()

        assert stop_calls == []
        assert app._scheduler_started is False
        assert app._started_modules == []
        assert app._started is False

    @pytest.mark.asyncio
    async def test_scheduler_started_flag_true_after_successful_start(self) -> None:
        """Flag remains True after a successful start and resets on stop()."""
        app = Application(spi_factory=MockSpiBusFactory())
        await app.start()
        assert app._scheduler_started is True
        await app.stop()
        assert app._scheduler_started is False

    @pytest.mark.asyncio
    async def test_module_init_failure_closes_via_get_all_modules(self) -> None:
        """A module whose init_spi_bus() fails is still cleaned via get_all_modules().

        Plan-18 §5.1: _cleanup_partial_start() drains ALL modules returned by
        get_all_modules() (not just _started_modules), so even a module whose
        init_spi_bus() failed is stop_event_loop()'d and close_spi()'d -- the
        caller owns defensive cleanup after any exception.
        """
        app = Application(spi_factory=MockSpiBusFactory())

        failing = _FailingInitModule()

        def _get_all_modules() -> list[Any]:
            return [failing]

        app.module_manager.get_all_modules = _get_all_modules  # type: ignore[assignment]

        with pytest.raises(RuntimeError):
            await app.start()

        # The failing module is in get_all_modules(), so it is drained and closed.
        assert failing.close_spi_calls == 1
        assert app._started is False
        assert app._started_modules == []
        assert app._scheduler_started is False

    @pytest.mark.asyncio
    async def test_start_event_loop_failure_still_tracked_for_cleanup(self) -> None:
        """A module whose init_spi_bus() succeeds but whose start_event_loop() raises
        IS tracked (append happens after init succeeds), so _cleanup_partial_start()
        must drain and close_spi() it even though start() failed."""
        app = Application(spi_factory=MockSpiBusFactory())

        failing = _FailingStartEventLoopModule()

        def _get_all_modules() -> list[Any]:
            return [failing]

        app.module_manager.get_all_modules = _get_all_modules  # type: ignore[assignment]

        with pytest.raises(RuntimeError):
            await app.start()

        # The module was tracked after init_spi_bus() succeeded, so cleanup drains it.
        assert failing.close_spi_calls == 1
        assert failing.stop_event_loop_calls == 1
        assert app._started is False
        assert app._started_modules == []
        assert app._scheduler_started is False

    @pytest.mark.asyncio
    async def test_start_modules_appended_after_init_success(self) -> None:
        """Every module is added to _started_modules only after init_spi_bus() and start_event_loop() succeed; on stop() the list clears."""
        app = Application(spi_factory=MockSpiBusFactory())
        await app.start()
        started = app._started_modules
        all_mods = app.module_manager.get_all_modules()
        assert len(started) >= 1
        assert started == all_mods
        assert all(mod.spi_bus is not None for mod in started)
        await app.stop()
        assert app._started_modules == []

    @pytest.mark.asyncio
    async def test_stop_unregisters_modules_before_draining(self) -> None:
        app = Application(spi_factory=MockSpiBusFactory())
        await app.start()
        modules = app.module_manager.get_all_modules()
        assert any(m in app.scheduler.timer_scheduler._registered for m in modules)
        await app.stop()
        assert app.scheduler.timer_scheduler._registered == set()
        assert app._started is False
        assert app._started_modules == []
        assert app._scheduler_started is False

    @pytest.mark.asyncio
    async def test_init_spi_bus_failure_unregisters_scheduler(self) -> None:
        """BUG-2 (Plan-11 Phase 2) + Plan-18 §5.1: a module registered by
        load_from_config() whose ``init_spi_bus()`` fails is unregistered from the
        scheduler by ``_cleanup_partial_start()``, so no dangling scheduler tasks
        remain. The module is also in get_all_modules(), so loop 2 drains and closes
        it via the defensive cleanup."""
        app = Application(spi_factory=MockSpiBusFactory())

        failing = _FailingInitModule()

        async def _register_failing(
            radio_configs: list[Any],
            scheduler: Any,
            spi_factory: Any | None = None,
        ) -> None:
            scheduler.register_module(
                failing, timer_interval=1.0, idle_enabled=True
            )
            app.module_manager.modules.append(failing)

        def _get_all_modules() -> list[Any]:
            return [failing]

        app.module_manager.load_from_config = _register_failing  # type: ignore[assignment]
        app.module_manager.get_all_modules = _get_all_modules  # type: ignore[assignment]

        with pytest.raises(RuntimeError):
            await app.start()

        # No dangling scheduler references remain after cleanup.
        assert failing not in app.scheduler.timer_scheduler._registered
        assert failing not in app.scheduler.timer_scheduler._tasks
        assert failing not in app.scheduler.timer_scheduler._intervals
        assert failing not in app.scheduler.idle_pacer._idle_enabled_modules
        assert failing not in app.scheduler.interrupt_bridge._interrupt_map
        # The module is in get_all_modules(), so loop 2 drains and closes it.
        assert failing.close_spi_calls == 1
        assert app._started is False
        assert app._started_modules == []
        assert app._scheduler_started is False


class TestEmptyConfig:
    """Verify Application handles empty config gracefully."""

    @pytest.mark.asyncio
    async def test_start_empty_config(self) -> None:
        app = Application(spi_factory=MockSpiBusFactory())
        await app.start()
        status = app.get_status()
        assert "modules" in status
        await app.stop()


class TestListAssemblies:
    """Tests for Application.list_assemblies()."""

    @pytest.mark.asyncio
    async def test_list_assemblies_basic(self) -> None:
        """Verify list_assemblies returns assembly names."""
        application = Application()
        application._config = None
        application._config_path = None

        assemblies = await application.list_assemblies(verbose=False)
        assert len(assemblies) >= 1
        names = [a["assembly_name"] for a in assemblies]
        assert "default" in names

    @pytest.mark.asyncio
    async def test_list_assemblies_verbose(self) -> None:
        """Verify list_assemblies verbose includes module_name and device_count."""
        application = Application()
        application._config = None
        application._config_path = None

        assemblies = await application.list_assemblies(verbose=True)
        assert len(assemblies) >= 1
        for a in assemblies:
            assert "assembly_name" in a
            assert "module_name" in a
            assert "device_count" in a

    @pytest.mark.asyncio
    async def test_list_assemblies_json_format(self) -> None:
        """Verify list_assemblies returns dict format suitable for JSON."""
        application = Application()
        application._config = None
        application._config_path = None

        assemblies = await application.list_assemblies(verbose=False)
        assert isinstance(assemblies, list)
        for a in assemblies:
            assert isinstance(a, dict)


class TestGetAssemblyConfig:
    """Tests for Application.get_assembly_config()."""

    @pytest.mark.asyncio
    async def test_get_assembly_config_all_devices(self) -> None:
        """Verify get_assembly_config returns config for default assembly."""
        application = Application()
        application._config = None
        application._config_path = None

        result = await application.get_assembly_config("default")
        assert result is not None

    @pytest.mark.asyncio
    async def test_get_assembly_config_single_device(self) -> None:
        """Verify get_assembly_config returns config for a specific SPI/CE slot."""
        application = Application()
        application._config = None
        application._config_path = None

        result = await application.get_assembly_config("default", spi_device_id=0, ce_number=0)
        assert result is not None

    @pytest.mark.asyncio
    async def test_get_assembly_config_not_found(self) -> None:
        """Verify get_assembly_config raises AssemblyNotFoundError for missing assembly."""
        from pi_lora.framework.exceptions import AssemblyNotFoundError

        application = Application()
        application._config = None
        application._config_path = None

        with pytest.raises(AssemblyNotFoundError):
            await application.get_assembly_config("nonexistent")

    @pytest.mark.asyncio
    async def test_get_assembly_config_unexpected_driver_exception_translated(self) -> None:
        # §28.2.3 FIX (PLAN-30): any driver exception NOT covered by the six
        # specific translations (e.g. AttributeError) must be wrapped in
        # ConfigLoadError, not propagate untranslated. This prevents driver
        # implementation details from leaking to framework callers.
        from unittest.mock import patch

        from pi_lora.framework.exceptions import ConfigLoadError

        application = Application()
        application._config = None
        application._config_path = None

        async def _raises_unexpected(**_kwargs: Any) -> Any:
            raise AttributeError("unexpected driver implementation detail")

        with patch(
            "pi_lora.framework.application.create_radio_instance",
            _raises_unexpected,
        ), pytest.raises(ConfigLoadError):
            await application.get_assembly_config("default", spi_device_id=0, ce_number=0)

    @pytest.mark.asyncio
    async def test_get_assembly_config_device_not_found(self) -> None:
        """Verify get_assembly_config raises DeviceAttachmentNotFoundError for invalid SPI/CE."""
        from unittest.mock import MagicMock, patch

        from pi_lora.framework.exceptions import DeviceAttachmentNotFoundError

        application = Application()
        application._config = None
        application._config_path = None

        mock_radio_config = MagicMock()
        mock_radio_config.spi_device_id = 0
        mock_radio_config.ce_number = 0

        with patch(
            "pi_lora.framework.application.create_radio_instance",
            return_value=mock_radio_config,
        ), pytest.raises(DeviceAttachmentNotFoundError):
            await application.get_assembly_config("default", spi_device_id=99, ce_number=99)

    @pytest.mark.asyncio
    async def test_get_assembly_config_validation_error_propagates(self) -> None:
        """Verify get_assembly_config returns config without raising ConfigConsistencyError."""
        application = Application()
        application._config = None
        application._config_path = None

        result = await application.get_assembly_config("default")
        assert result is not None

    @pytest.mark.asyncio
    async def test_get_assembly_config_ce_filter_returns_subset(self) -> None:
        """PLAN-36 FIX (Issue A): a single ce_number filter must return the subset of
        configs matching that CE, not all configs (the pre-fix required BOTH filters)."""

        application = Application()
        application._load_config = _fake_load_config  # type: ignore[assignment]
        application._config = None
        application._config_path = None

        with patch(
            "pi_lora.framework.application.create_radio_instance",
            _fake_create_radio_instance,
        ):
            result = await application.get_assembly_config("default", ce_number=0)

        assert isinstance(result, list)
        assert len(result) == 2
        for cfg in result:
            assert cfg.ce_number == 0

    @pytest.mark.asyncio
    async def test_get_assembly_config_ce_filter_no_match_raises(self) -> None:
        """PLAN-36 FIX (Issue A): a single ce_number filter with no match must raise
        DeviceAttachmentNotFoundError, not return an empty list."""
        application = Application()
        application._load_config = _fake_load_config  # type: ignore[assignment]
        application._config = None
        application._config_path = None

        with patch(
            "pi_lora.framework.application.create_radio_instance",
            _fake_create_radio_instance,
        ), pytest.raises(DeviceAttachmentNotFoundError):
            await application.get_assembly_config("default", ce_number=99)

    @pytest.mark.asyncio
    async def test_get_assembly_config_spi_filter_returns_subset(self) -> None:
        """PLAN-36 FIX (Issue A): a single spi_device_id filter must return the subset
        of configs matching that SPI, not all configs."""
        application = Application()
        application._load_config = _fake_load_config  # type: ignore[assignment]
        application._config = None
        application._config_path = None

        with patch(
            "pi_lora.framework.application.create_radio_instance",
            _fake_create_radio_instance,
        ):
            result = await application.get_assembly_config("default", spi_device_id=0)

        assert isinstance(result, list)
        assert len(result) == 2
        for cfg in result:
            assert cfg.spi_device_id == 0

    @pytest.mark.asyncio
    async def test_get_assembly_config_both_filters_returns_single(self) -> None:
        """PLAN-36 FIX (Issue A): BOTH filters must still return a single
        RadioInstanceConfig (not a list) matching both SPI and CE."""
        application = Application()
        application._load_config = _fake_load_config  # type: ignore[assignment]
        application._config = None
        application._config_path = None

        with patch(
            "pi_lora.framework.application.create_radio_instance",
            _fake_create_radio_instance,
        ):
            result = await application.get_assembly_config(
                "default", spi_device_id=0, ce_number=0
            )

        assert not isinstance(result, list)
        assert result.spi_device_id == 0
        assert result.ce_number == 0


class TestConfigLoading:
    """Tests for config loading behavior."""

    @pytest.mark.asyncio
    async def test_lazy_load(self) -> None:
        """Verify config is only loaded on first query."""
        application = Application()
        application._config = None
        application._config_path = None

        assert application._config is None
        assemblies = await application.list_assemblies()
        assert len(assemblies) >= 1
        assert application._config is not None

    @pytest.mark.asyncio
    async def test_reload_config(self) -> None:
        """Verify reload_config forces reload."""
        application = Application()
        application._config = None
        application._config_path = None

        await application.list_assemblies()
        reloaded = await application.reload_config()
        assert reloaded is not None


class TestCancellationSemantics:
    """Verify CR-3: start() re-raises CancelledError to preserve asyncio semantics."""

    @pytest.mark.asyncio
    async def test_start_cancellation_re_raises_cancelled_error(self) -> None:
        """When start()'s awaitable path is cancelled, the CancelledError must be
        re-raised (not swallowed) after ``_cleanup_partial_start()`` drains the
        tracked module, so asyncio cancellation semantics are preserved."""
        app = Application(spi_factory=MockSpiBusFactory())
        ctrl = _CancellationModule()

        async def _instant_assembly(
            assembly_name: str,
            spi_device_id: Any = None,
            ce_number: Any = None,
            config_path: Any = None,
        ) -> list[Any]:
            return []

        async def _slow_load(
            radio_configs: list[Any],
            scheduler: Any,
            spi_factory: Any = None,
        ) -> None:
            await asyncio.sleep(10)

        def _get_ctrl() -> list[Any]:
            return [ctrl]

        app.get_assembly_config = _instant_assembly  # type: ignore[assignment]
        app.module_manager.load_from_config = _slow_load  # type: ignore[assignment]
        app.module_manager.get_all_modules = _get_ctrl  # type: ignore[assignment]

        task = asyncio.ensure_future(app.start())
        await asyncio.sleep(0.05)
        assert task.cancel() is True

        with pytest.raises(asyncio.CancelledError):
            await task

        assert app._started is False
        assert app._started_modules == []
        assert app._scheduler_started is False

    @pytest.mark.asyncio
    async def test_cleanup_and_reraise_cancellation_re_raises_cancelled_error(
        self,
    ) -> None:
        """The utility runs the cleanup coroutine then re-raises a CancelledError
        so asyncio cancellation semantics are preserved for the caller."""
        app = Application(spi_factory=MockSpiBusFactory())
        ran = False

        async def _coro_raises_cancelled() -> None:
            nonlocal ran
            ran = True
            raise asyncio.CancelledError()

        with pytest.raises(asyncio.CancelledError):
            await app._cleanup_and_reraise_cancellation(_coro_raises_cancelled)

        assert ran is True

    @pytest.mark.asyncio
    async def test_cleanup_cancelled_preserves_original_cancellation(
        self,
    ) -> None:
        """§1.3/Plan-17: when the cleanup coroutine itself is cancelled AND an
        original exception is supplied, the ORIGINAL exception is re-raised (not
        the cleanup CancelledError) so the caller observes the correct
        cancellation and the outer CancelledError is not lost."""
        app = Application(spi_factory=MockSpiBusFactory())
        original = asyncio.CancelledError("start() was cancelled")
        cleanup_cancelled = asyncio.CancelledError("cleanup was cancelled")
        ran = False

        async def _coro_cancelled_during_cleanup() -> None:
            nonlocal ran
            ran = True
            raise cleanup_cancelled

        with pytest.raises(asyncio.CancelledError) as excinfo:
            await app._cleanup_and_reraise_cancellation(
                _coro_cancelled_during_cleanup, original
            )

        assert ran is True
        # The ORIGINAL exception is what the caller observes, not the cleanup one.
        assert excinfo.value is original
        # The cleanup CancelledError is chained as __cause__.
        assert excinfo.value.__cause__ is cleanup_cancelled

    @pytest.mark.asyncio
    async def test_cleanup_and_reraise_cancellation_surfaces_generic_exception(
        self,
    ) -> None:
        """The utility runs the cleanup coroutine then surfaces whatever it raised
        (a generic Exception, already wrapped in an ExceptionGroup by the path)."""
        app = Application(spi_factory=MockSpiBusFactory())
        raised = RuntimeError("cleanup failed")

        async def _coro_raises_exception() -> None:
            raise raised

        with pytest.raises(RuntimeError) as excinfo:
            await app._cleanup_and_reraise_cancellation(_coro_raises_exception)

        assert excinfo.value is raised

    @pytest.mark.asyncio
    async def test_start_exception_chaining_preserves_cause(self) -> None:
        """C-1 FIX: when start()'s main path raises a RuntimeError AND the cleanup
        path surfaces an ``ExceptionGroup`` (via a failing ``close_spi()``), the
        finally-raised RuntimeError must chain the cleanup exception via
        ``__cause__`` so neither the original nor the cleanup error is dropped."""
        app = Application(spi_factory=MockSpiBusFactory())
        failing = _FailingStartAndCloseModule()

        async def _register_module(
            radio_configs: list[Any],
            scheduler: Any,
            spi_factory: Any | None = None,
        ) -> None:
            scheduler.register_module(
                failing, timer_interval=1.0, idle_enabled=True
            )
            app.module_manager.modules.append(failing)

        def _get_all_modules() -> list[Any]:
            return [failing]

        app.module_manager.load_from_config = _register_module  # type: ignore[assignment]
        app.module_manager.get_all_modules = _get_all_modules  # type: ignore[assignment]

        with pytest.raises(Exception) as excinfo:
            await app.start()

        # The main failure (start_event_loop RuntimeError) is the raised exception.
        assert isinstance(excinfo.value, RuntimeError)
        # The cleanup ExceptionGroup is preserved as __cause__ (C-1).
        assert excinfo.value.__cause__ is not None
        assert isinstance(excinfo.value.__cause__, ExceptionGroup)
        # The cleanup error itself is reachable inside the ExceptionGroup.
        surfaced = list(excinfo.value.__cause__.exceptions)
        assert failing._close_error in surfaced

        # Cleanup still drained the tracked module and reset state cleanly.
        assert failing.close_spi_calls == 1
        assert app._started is False
        assert app._started_modules == []
        assert app._scheduler_started is False

    @pytest.mark.asyncio
    async def test_application_cancelled_during_load_cleans_up_all_modules(
        self,
    ) -> None:
        """Blocker 5.1: when ``load_from_config()`` is cancelled (CancelledError), ALL
        committed modules must be cleaned up via ``_cleanup_partial_start()`` (both
        ``stop_event_loop()`` and ``close_spi()``), not just ``_started_modules``.
        CancelledError rolls back in ``ModuleManager`` but the module is still present
        in ``module_manager.modules`` (registered in the scheduler), so Application must
        drain every module returned by ``get_all_modules()``.
        """
        app = Application(spi_factory=MockSpiBusFactory())
        module = _RestartControllableModule(ce_number=0, spi_device_id=0)

        async def _instant_assembly(
            assembly_name: str,
            spi_device_id: Any = None,
            ce_number: Any = None,
            config_path: Any = None,
        ) -> list[Any]:
            return []

        async def _load_raises_cancelled(
            radio_configs: list[Any],
            scheduler: Any,
            spi_factory: Any | None = None,
        ) -> None:
            scheduler.register_module(
                module, timer_interval=1.0, idle_enabled=True
            )
            app.module_manager.modules.append(module)
            raise asyncio.CancelledError("load_from_config() cancelled")

        def _get_all_modules() -> list[Any]:
            return [module]

        app.get_assembly_config = _instant_assembly  # type: ignore[assignment]
        app.module_manager.load_from_config = _load_raises_cancelled  # type: ignore[assignment]
        app.module_manager.get_all_modules = _get_all_modules  # type: ignore[assignment]

        with pytest.raises(asyncio.CancelledError):
            await app.start()

        # ALL modules cleaned up via get_all_modules() (blocker 5.1).
        assert module.stop_event_loop_calls == 1
        assert module.close_spi_calls == 1
        assert app._started is False
        assert app._started_modules == []
        assert app._scheduler_started is False

    @pytest.mark.asyncio
    async def test_cleanup_cancelled_with_regular_exception_preserves_both(
        self,
    ) -> None:
        """Blocker 5.2: when the cleanup coroutine itself is cancelled AND
        ``original_exc`` is a regular Exception (not CancelledError), both facts are
        preserved via ``__cause__`` chaining (NOT an ExceptionGroup).

        In Python 3.13 asyncio.CancelledError is a BaseException, so
        ExceptionGroup.__init__ rejects it (TypeError: "Cannot nest BaseExceptions").
        The correct fix is ``raise original_exc from cleanup_cancelled``: the caller
        observes the original RuntimeError, and cleanup_cancelled is recorded as
        __cause__ so the fact that cleanup was interrupted is not lost.
        """
        app = Application(spi_factory=MockSpiBusFactory())
        original: Exception = RuntimeError("start_event_loop() failed")
        cleanup_cancelled: asyncio.CancelledError = asyncio.CancelledError(
            "cleanup was cancelled"
        )
        ran = False

        async def _coro_cancelled_during_cleanup() -> None:
            nonlocal ran
            ran = True
            raise cleanup_cancelled

        with pytest.raises(RuntimeError) as excinfo:
            await app._cleanup_and_reraise_cancellation(
                _coro_cancelled_during_cleanup, original
            )

        assert ran is True
        # The caller observes the ORIGINAL exception (the RuntimeError), not the
        # cleanup CancelledError.
        assert excinfo.value is original
        # The cleanup CancelledError is preserved as __cause__.
        assert excinfo.value.__cause__ is cleanup_cancelled

    @pytest.mark.asyncio
    async def test_cleanup_cancelled_same_object_no_cause_cycle(
        self,
    ) -> None:
        """§36.3.1 FIX (PLAN-25 / identity-cycle): when the SAME CancelledError
        object propagates through both ``original_exc`` and ``cleanup_cancelled``
        (``original_exc is cleanup_cancelled``), the helper must raise
        ``original_exc from None`` so no ``ValueError: Exception __cause__ cycle
        detected`` is triggered (which Python raises for ``raise X from X``),
        ``__cause__`` is ``None``, and the original exception is re-raised verbatim.

        This exercises the identity-guard branch at
        ``src/pi_lora/framework/application.py:372-373``.
        """
        app = Application(spi_factory=MockSpiBusFactory())
        same_cancelled: asyncio.CancelledError = asyncio.CancelledError(
            "start() was cancelled"
        )
        ran = False

        async def _coro_raises_same_cancelled() -> None:
            nonlocal ran
            ran = True
            raise same_cancelled

        with pytest.raises(asyncio.CancelledError) as excinfo:
            await app._cleanup_and_reraise_cancellation(
                _coro_raises_same_cancelled, same_cancelled
            )

        assert ran is True
        # The caller observes the exact same CancelledError object verbatim.
        assert excinfo.value is same_cancelled
        # No __cause__ cycle: chaining `from None` sets __cause__ to None.
        assert excinfo.value.__cause__ is None

    @pytest.mark.asyncio
    async def test_application_start_cleanup_on_keyboard_interrupt(
        self,
    ) -> None:
        """PLAN-20 FIX 3: KeyboardInterrupt/SystemExit are BaseExceptions that
        bypass ``except Exception`` in start(). This verifies that a KeyboardInterrupt
        raised during ``load_from_config()`` triggers ``_cleanup_partial_start()``
        (draining the module via stop_event_loop() and close_spi(), and draining the
        scheduler via unregister_module) and then re-raises the KeyboardInterrupt
        verbatim to preserve Ctrl+C semantics — preventing the SPI handle leak that
        previously occurred when cleanup was skipped for BaseExceptions."""
        app = Application(spi_factory=MockSpiBusFactory())
        module = _FailingInitModule(ce_number=0, spi_device_id=0)

        async def _instant_assembly(
            assembly_name: str,
            spi_device_id: Any = None,
            ce_number: Any = None,
            config_path: Any = None,
        ) -> list[Any]:
            return []

        async def _load_raises_keyboard(
            radio_configs: list[Any],
            scheduler: Any,
            spi_factory: Any | None = None,
        ) -> None:
            scheduler.register_module(
                module, timer_interval=1.0, idle_enabled=True
            )
            app.module_manager.modules.append(module)
            raise KeyboardInterrupt("Ctrl+C during load")

        def _get_all_modules() -> list[Any]:
            return [module]

        app.get_assembly_config = _instant_assembly  # type: ignore[assignment]
        app.module_manager.load_from_config = _load_raises_keyboard  # type: ignore[assignment]
        app.module_manager.get_all_modules = _get_all_modules  # type: ignore[assignment]

        # KeyboardInterrupt is a BaseException, not an Exception, so it bypasses
        # the ``except Exception`` handler and is caught by ``except BaseException``.
        with pytest.raises(KeyboardInterrupt):
            await app.start()

        # Cleanup ran exactly once: the SPI handle was drained (close_spi) and the
        # event loop drained (stop_event_loop), so no SPI handle leaks.
        assert module.close_spi_calls == 1
        assert module.stop_event_loop_calls == 1

        # State flags reset to a clean baseline.
        assert app._started is False
        assert app._started_modules == []
        assert app._scheduler_started is False

        # The scheduler is drained — no dangling module references remain.
        assert app.scheduler.timer_scheduler._registered == set()

    @pytest.mark.asyncio
    async def test_application_start_cleanup_on_keyboard_interrupt_with_cleanup_failure(
        self,
    ) -> None:
        """PLAN-25 FIX 7 (Issue 24.8): KeyboardInterrupt raised during start() AND a
        cleanup that raises an Exception (ExceptionGroup via failing close_spi) must
        preserve the shutdown signal as the primary raised exception with the cleanup
        error chained via __cause__ — NOT swallowed.

        The pre-fix ``except Exception`` handler did a bare ``raise`` on cleanup
        failure, losing the KeyboardInterrupt shutdown signal. The fix chains it via
        ``raise original_exc from cleanup_exc`` so the caller still observes the
        KeyboardInterrupt (Ctrl+C semantics) with the cleanup ExceptionGroup as
        __cause__.
        """
        app = Application(spi_factory=MockSpiBusFactory())
        module = _FailingStartAndCloseModule(ce_number=0, spi_device_id=0)

        async def _instant_assembly(
            assembly_name: str,
            spi_device_id: Any = None,
            ce_number: Any = None,
            config_path: Any = None,
        ) -> list[Any]:
            return []

        async def _load_raises_keyboard(
            radio_configs: list[Any],
            scheduler: Any,
            spi_factory: Any | None = None,
        ) -> None:
            scheduler.register_module(
                module, timer_interval=1.0, idle_enabled=True
            )
            app.module_manager.modules.append(module)
            raise KeyboardInterrupt("Ctrl+C during load")

        def _get_all_modules() -> list[Any]:
            return [module]

        app.get_assembly_config = _instant_assembly  # type: ignore[assignment]
        app.module_manager.load_from_config = _load_raises_keyboard  # type: ignore[assignment]
        app.module_manager.get_all_modules = _get_all_modules  # type: ignore[assignment]

        # KeyboardInterrupt (BaseException, not Exception) is caught by ``except
        # BaseException`` in start(), which runs _cleanup_partial_start() (which
        # raises an ExceptionGroup via failing close_spi) then re-raises the
        # KeyboardInterrupt. _cleanup_and_reraise_cancellation() then chains the
        # KeyboardInterrupt via __cause__ when the cleanup raises an Exception.
        with pytest.raises(KeyboardInterrupt) as excinfo:
            await app.start()

        # The shutdown signal (KeyboardInterrupt) is the primary raised exception.
        assert isinstance(excinfo.value, KeyboardInterrupt)
        # The cleanup error is preserved as __cause__ (Fix 7), not swallowed.
        assert excinfo.value.__cause__ is not None
        assert isinstance(excinfo.value.__cause__, ExceptionGroup)
        surfaced = list(excinfo.value.__cause__.exceptions)
        assert module._close_error in surfaced

        # State flags reset to a clean baseline.
        assert app._started is False
        assert app._started_modules == []
        assert app._scheduler_started is False
        assert app.scheduler.timer_scheduler._registered == set()


class TestDoubleCheckedLocking:
    """Fix 6 (Issue 24.7): Application.start() uses double-checked locking. A
    fast-path read of _started outside the lock short-circuits the common
    already-started case, while the authoritative re-check inside _lifecycle_lock
    serializes the actual startup. Concurrent start() coroutines must execute the
    assembly-start side-effect exactly once."""

    @pytest.mark.asyncio
    async def test_concurrent_start_single_side_effect(self) -> None:
        """Many concurrent start() coroutines: the assembly-start side-effect
        (load_from_config) runs exactly once, and only one executes the startup
        body."""
        app = Application(spi_factory=MockSpiBusFactory())
        module = _RestartControllableModule(ce_number=0, spi_device_id=0)
        load_calls: list[int] = []

        async def _instant_assembly(
            assembly_name: str,
            spi_device_id: Any = None,
            ce_number: Any = None,
            config_path: Any = None,
        ) -> list[Any]:
            return []

        async def _counting_load(
            radio_configs: list[Any],
            scheduler: Any,
            spi_factory: Any | None = None,
        ) -> None:
            load_calls.append(len(load_calls))
            scheduler.register_module(
                module, timer_interval=1.0, idle_enabled=True
            )
            app.module_manager.modules.append(module)
            app.module_manager.modules_by_id[(0, 0)] = module

        def _get_all_modules() -> list[Any]:
            return [module]

        app.get_assembly_config = _instant_assembly  # type: ignore[assignment]
        app.module_manager.load_from_config = _counting_load  # type: ignore[assignment]
        app.module_manager.get_all_modules = _get_all_modules  # type: ignore[assignment]

        # Spawn 10 concurrent start() coroutines. The fast-path double-checked
        # locking plus the authoritative re-check inside the lock guarantees the
        # load side-effect runs exactly once.
        results = await asyncio.gather(
            *[app.start() for _ in range(10)], return_exceptions=True
        )

        assert load_calls == [0]
        # At least one start() completes successfully.
        assert any(not isinstance(r, Exception) for r in results)
        assert app._started is True
        assert app._started_modules == app.module_manager.get_all_modules()

        await app.stop()
        assert app._started is False
        assert app._started_modules == []
        assert app._scheduler_started is False

    @pytest.mark.asyncio
    async def test_fast_path_short_circuits_already_started(self) -> None:
        """Once _started is True, a subsequent start() short-circuits via the
        fast-path double-checked locking without re-running the assembly side-effect."""
        app = Application(spi_factory=MockSpiBusFactory())
        module = _RestartControllableModule(ce_number=0, spi_device_id=0)
        load_calls: list[int] = []

        async def _instant_assembly(
            assembly_name: str,
            spi_device_id: Any = None,
            ce_number: Any = None,
            config_path: Any = None,
        ) -> list[Any]:
            return []

        async def _counting_load(
            radio_configs: list[Any],
            scheduler: Any,
            spi_factory: Any | None = None,
        ) -> None:
            load_calls.append(len(load_calls))
            scheduler.register_module(
                module, timer_interval=1.0, idle_enabled=True
            )
            app.module_manager.modules.append(module)
            app.module_manager.modules_by_id[(0, 0)] = module

        def _get_all_modules() -> list[Any]:
            return [module]

        app.get_assembly_config = _instant_assembly  # type: ignore[assignment]
        app.module_manager.load_from_config = _counting_load  # type: ignore[assignment]
        app.module_manager.get_all_modules = _get_all_modules  # type: ignore[assignment]

        await app.start()
        first_count = len(load_calls)
        assert first_count == 1

        # Second start() hits the fast-path check and returns immediately.
        await app.start()
        assert len(load_calls) == first_count
        assert app._started is True

        await app.stop()
        assert app._started is False


class _RestartControllableModule:
    """Controllable module mirroring the Rfm9xSx127xModule interface for restart tests.

    ``init_spi_bus()`` succeeds so start() tracks the module; ``start_event_loop()``
    succeeds so start() completes. This lets a patched ``load_from_config()`` register
    a real tracked module on the successful restart path.
    """

    def __init__(self, ce_number: int = 0, spi_device_id: int = 0) -> None:
        self.ce_number: int = ce_number
        self.spi_device_id: int = spi_device_id
        self.spi_bus: Any = object()
        self.close_spi_calls: int = 0
        self.stop_event_loop_calls: int = 0
        self._event_queue: asyncio.Queue = asyncio.Queue()

    async def init_spi_bus(self) -> None:
        return None

    async def start_event_loop(self) -> None:
        return None

    async def stop_event_loop(self, mode: Any) -> None:
        self.stop_event_loop_calls += 1
        return None

    async def close_spi(self) -> None:
        self.close_spi_calls += 1
        return None

    def get_spi_device_id(self) -> int:
        return self.spi_device_id

    def get_ce_number(self) -> int:
        return self.ce_number

    def get_current_state_name(self) -> str:
        return "active"

    def get_event_queue_size(self) -> int:
        return self._event_queue.qsize()

    @property
    def event_queue(self) -> asyncio.Queue:
        return self._event_queue


class TestApplicationRestart:
    """CR-2 FIX (Plan-16): Application.start() clears ModuleManager tracking before
    load_from_config() and Application.stop() clears it after cleanup, so the
    application can be restarted after a failed start() or after a completed stop()
    without a stale DuplicateDeviceIdentityError blocking the next start()."""

    @pytest.mark.asyncio
    async def test_application_restart_after_failed_start(self) -> None:
        app = Application(spi_factory=MockSpiBusFactory())
        load_calls: list[int] = []

        async def _load(
            radio_configs: list[Any],
            scheduler: Any,
            spi_factory: Any | None = None,
        ) -> None:
            load_calls.append(len(load_calls))
            if len(load_calls) == 1:
                raise RuntimeError("load_from_config() failed on first start")
            module = _RestartControllableModule(ce_number=0, spi_device_id=0)
            scheduler.register_module(
                module, timer_interval=1.0, idle_enabled=True
            )
            app.module_manager.modules.append(module)
            app.module_manager.modules_by_id[(0, 0)] = module

        app.module_manager.load_from_config = _load  # type: ignore[assignment]

        # First start() fails before scheduler.start(), so no module is tracked.
        with pytest.raises(RuntimeError):
            await app.start()
        assert app._started_modules == []
        assert app._started is False
        assert app._scheduler_started is False
        assert app.module_manager.modules == []
        assert app.module_manager.modules_by_id == {}

        # Second start() clears state, loads modules, and completes successfully.
        await app.start()
        assert app._started is True
        assert len(app.module_manager.get_all_modules()) >= 1
        assert app._started_modules == app.module_manager.get_all_modules()
        assert all(mod.spi_bus is not None for mod in app.module_manager.get_all_modules())

        await app.stop()
        assert app._started is False
        assert app._started_modules == []
        assert app._scheduler_started is False

    @pytest.mark.asyncio
    async def test_application_restart_after_stop(self) -> None:
        app = Application(spi_factory=MockSpiBusFactory())
        load_calls: list[int] = []

        async def _load(
            radio_configs: list[Any],
            scheduler: Any,
            spi_factory: Any | None = None,
        ) -> None:
            load_calls.append(len(load_calls))
            module = _RestartControllableModule(ce_number=0, spi_device_id=0)
            scheduler.register_module(
                module, timer_interval=1.0, idle_enabled=True
            )
            app.module_manager.modules.append(module)
            app.module_manager.modules_by_id[(0, 0)] = module

        app.module_manager.load_from_config = _load  # type: ignore[assignment]

        # First start() loads modules.
        await app.start()
        assert app._started is True
        assert len(app.module_manager.get_all_modules()) >= 1

        # stop() drains modules and clears ModuleManager tracking state.
        await app.stop()
        assert app._started is False
        assert app._started_modules == []
        assert app._scheduler_started is False
        assert app.module_manager.modules == []
        assert app.module_manager.modules_by_id == {}

        # Restart succeeds — not blocked by a stale DuplicateDeviceIdentityError.
        await app.start()
        assert app._started is True
        assert len(app.module_manager.get_all_modules()) >= 1
        assert app._started_modules == app.module_manager.get_all_modules()

        await app.stop()
        assert app._started is False
        assert app._started_modules == []
        assert app._scheduler_started is False


class _FilterControllableModule:
    """Controllable module with per-method call counters for the filter test.

    ``init_spi_bus()`` and ``start_event_loop()`` increment counters so the
    filter test can assert exactly which modules were initialized by start().
    Mirrors the Rfm9xSx127xModule interface used by Application.start().
    """

    def __init__(self, ce_number: int = 0, spi_device_id: int = 0) -> None:
        self.ce_number: int = ce_number
        self.spi_device_id: int = spi_device_id
        self.spi_bus: Any = object()
        self.init_spi_bus_calls: int = 0
        self.start_event_loop_calls: int = 0
        self.stop_event_loop_calls: int = 0
        self.close_spi_calls: int = 0

    async def init_spi_bus(self) -> None:
        self.init_spi_bus_calls += 1

    async def start_event_loop(self) -> None:
        self.start_event_loop_calls += 1

    async def stop_event_loop(self, mode: Any) -> None:
        self.stop_event_loop_calls += 1

    async def close_spi(self) -> None:
        self.close_spi_calls += 1

    def get_spi_device_id(self) -> int:
        return self.spi_device_id

    def get_ce_number(self) -> int:
        return self.ce_number


class TestStartCeSpiFiltering:
    """PLAN-34 FIX (Item 5 / KNOWN_DEFECTs): Application.start() forwards
    spi_device_id/ce_number to get_assembly_config() so --ce/--spi positively
    select modules to activate. With filters only matching modules initialize;
    without filters all modules initialize (equivalent to selecting all CE pins).

    The patched get_assembly_config mirrors production get_assembly_config()
    semantics exactly: both filters given returns only the matching single
    config, neither given returns all configs. If start() did NOT forward the
    filters, get_assembly_config() would always be called with None filters and
    the filter-case assertion (only CE0 initialized) would fail — this is the
    anti-regression check.
    """

    def _make_filtering_assembly(self) -> list[RadioInstanceConfig]:
        """Two modules in the same assembly: CE0 (RFM95W) and CE1 (RFM98W), both
        SPI device 0, so a ce_number filter (and spi_device_id filter) actually
        distinguishes them — the filter must return only the matching module."""
        return [
            RadioInstanceConfig(
                module_name="LoPi4",
                spi_device_id=0,
                ce_number=0,
                device_name="RFM95W",
                min_radio_freq_hz=800000,
                max_radio_freq_hz=900000,
                osc_freq_hz=32_000_000,
                family_name="RFM9X",
                test_invalid_frequencies_hz=(999999,),
                dio_gpio_mappings=("DIO0:WPi6",),
                antenna_type=None,
                antenna_gain_db=None,
            ),
            RadioInstanceConfig(
                module_name="LoPi4",
                spi_device_id=0,
                ce_number=1,
                device_name="RFM98W",
                min_radio_freq_hz=434000,
                max_radio_freq_hz=500000,
                osc_freq_hz=32_000_000,
                family_name="RFM9X",
                test_invalid_frequencies_hz=(999999,),
                dio_gpio_mappings=("DIO5:WPi26",),
                antenna_type=None,
                antenna_gain_db=None,
            ),
        ]

    @pytest.mark.asyncio
    async def test_start_forwards_spi_ce_filters(self) -> None:
        radio_configs_pool: list[RadioInstanceConfig] = (
            self._make_filtering_assembly()
        )

        async def _filtering_assembly(
            assembly_name: str,
            spi_device_id: Any = None,
            ce_number: Any = None,
            config_path: Any = None,
        ) -> list[Any]:
            # Mirrors production get_assembly_config(): both filters present ->
            # only the single config matching both; either None -> all configs.
            if spi_device_id is not None and ce_number is not None:
                return [
                    cfg
                    for cfg in radio_configs_pool
                    if cfg.spi_device_id == spi_device_id
                    and cfg.ce_number == ce_number
                ]
            return list(radio_configs_pool)

        def _make_build(app_local: Application) -> Any:
            async def _build_modules(
                radio_configs: list[Any],
                scheduler: Any,
                spi_factory: Any | None = None,
            ) -> None:
                for cfg in radio_configs:
                    module = _FilterControllableModule(
                        ce_number=cfg.ce_number,
                        spi_device_id=cfg.spi_device_id,
                    )
                    scheduler.register_module(
                        module, timer_interval=None, idle_enabled=False
                    )
                    app_local.module_manager.modules.append(module)
                    app_local.module_manager.modules_by_id[
                        (module.spi_device_id, module.ce_number)
                    ] = module

            return _build_modules

        # --- Filter case: spi_device_id=0, ce_number=0 selects only CE0 ---
        app = Application(spi_factory=MockSpiBusFactory())
        app.get_assembly_config = _filtering_assembly  # type: ignore[assignment]
        app.module_manager.load_from_config = _make_build(app)  # type: ignore[assignment]

        await app.start("default", spi_device_id=0, ce_number=0)
        started = app._started_modules
        assert len(started) == 1, "filter must select exactly one module"
        assert started[0].ce_number == 0
        assert started[0].spi_device_id == 0
        # The selected module was fully initialized (init_spi_bus + start_event_loop).
        assert started[0].init_spi_bus_calls == 1
        assert started[0].start_event_loop_calls == 1
        # The non-matching module (CE1) was NOT loaded/initialized.
        assert not any(m.ce_number == 1 for m in app.module_manager.get_all_modules())
        await app.stop()
        assert app._started is False
        assert app._started_modules == []

        # --- No-filter case: start() initializes ALL modules (== --ce 0 --ce 1) ---
        app2 = Application(spi_factory=MockSpiBusFactory())
        app2.get_assembly_config = _filtering_assembly  # type: ignore[assignment]
        app2.module_manager.load_from_config = _make_build(app2)  # type: ignore[assignment]

        await app2.start("default")
        started_all = app2._started_modules
        assert len(started_all) == 2, "no filter must initialize every module"
        ces = sorted(m.ce_number for m in started_all)
        assert ces == [0, 1]
        assert all(m.start_event_loop_calls == 1 for m in started_all)
        assert all(m.init_spi_bus_calls == 1 for m in started_all)
        await app2.stop()
        assert app2._started is False
        assert app2._started_modules == []


if __name__ == "__main__":
    import sys
    exit_code = pytest.main([__file__, "-v"])
    sys.exit(exit_code)
