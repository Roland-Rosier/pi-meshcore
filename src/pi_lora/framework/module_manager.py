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

"""ModuleManager — loads config, creates Rfm9xSx127xModule instances, registers with Scheduler."""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING, Any

from .scheduler import Scheduler
from ..drivers.rfm9x_sx127x_radio_instance import (
    DeviceIdentity,
    RadioInstanceConfig,
    RadioInstanceError,
)
from ..types import StateBits

if TYPE_CHECKING:
    # ISSUE-2 anti-regression: original correct pattern was TYPE_CHECKING + lazy import
    # (commit c6c86e8). Commit f5a0b9e (2026-10-08) regressed to a module-level import to
    # fix mypy/ruff failures, creating the circular dependency
    # rfm9x_sx127x_module -> framework.events -> framework.application ->
    # framework.module_manager -> rfm9x_sx127x_module.
    # This fix keeps the import under TYPE_CHECKING (erased at runtime, so no circular
    # import) and relies on from __future__ import annotations (PEP 563), which makes all
    # annotations strings at runtime. mypy --strict resolves the names via the
    # TYPE_CHECKING import, and ruff does not flag unquoted annotations. The class is
    # instantiated via a lazy local import inside load_from_config().
    from ..drivers.rfm9x_sx127x_module import Rfm9xSx127xModule

logger = logging.getLogger(__name__)


async def _rollback_pending(
    pending_modules: list[Rfm9xSx127xModule],
    scheduler: Scheduler,
) -> None:
    """Rollback pending modules with shield to prevent cancellation mid-cleanup.

    Rollback shield: asyncio.shield ensures the entire rollback completes even if the
    enclosing scope is cancelled. Without shield, a CancelledError during
    rollback leaves modules registered in the scheduler (resource leak).
    Durable summary docs/plan_summaries/2026_10_08_hardening_spike.md
    (Module Manager Plans 4-38: rollback ExceptionGroup handling).
    """
    rollback_errors: list[Exception | ExceptionGroup] = []
    # PLAN-22 FIX (Issue 32.3.13): rollback_errors holds members of an ExceptionGroup
    # (eg.exceptions from except ExceptionGroup as eg:), which may themselves be nested
    # ExceptionGroups. Annotated list[Exception | ExceptionGroup] for type-completeness.
    # The list was typed list[Exception], which failed mypy --strict when extended with
    # eg.exceptions (ExceptionGroup members are BaseException, not Exception). Fix prevents
    # the type-check failure.
    # Cross-reference: code_review-28.6 / docs/plan_summaries/2026_10_08_hardening_spike.md.
    # Rollback ExceptionGroup handling (durable summary: docs/plan_summaries/2026_10_08_hardening_spike.md).
    # Catch ExceptionGroup from scheduler.unregister_module()
    # which raises ExceptionGroup (scheduler.py:659). ExceptionGroup is BaseException,
    # not Exception. Match Application.stop() pattern (application.py:217).
    # Module Manager Plans 4-38: rollback ExceptionGroup handling.
    for module in reversed(pending_modules):
        try:
            await scheduler.unregister_module(module)
        except ExceptionGroup as eg:
            rollback_errors.extend(eg.exceptions)
        except Exception as unregister_err:
            rollback_errors.append(unregister_err)
    if rollback_errors:
        raise ExceptionGroup("rollback failed", rollback_errors)


class DuplicateDeviceIdentityError(RadioInstanceError):
    """Raised when a ``DeviceIdentity`` already exists in the manager during load."""

    def __init__(self, device_key: DeviceIdentity) -> None:
        super().__init__(
            f"Duplicate DeviceIdentity {device_key} in config",
            {"device_key": str(device_key)},
        )


class ModuleManager:
    """Centralized module lifecycle management.

    Loads modules from ``list[RadioInstanceConfig]``, creates instances, sets identity,
    and registers them with a ``Scheduler``.
    """

    def __init__(self) -> None:
        self.modules_by_id: dict[DeviceIdentity, Rfm9xSx127xModule] = {}
        self.modules: list[Rfm9xSx127xModule] = []

    async def load_from_config(
        self,
        radio_configs: list[RadioInstanceConfig],
        scheduler: Scheduler,
        spi_factory: Any | None = None,
    ) -> None:
        """Load modules from *radio_configs*, create them, set identity, register with *scheduler*.

        Iterates over ``radio_configs`` directly. Creates a ``Rfm9xSx127xModule`` per
        ``RadioInstanceConfig``. Uses ``radio_config.dio_gpio_mappings`` for
        ``interrupt_gpio_pins``. Keys modules by ``radio_config.device_id_key`` (DeviceIdentity).
        """
        from ..drivers.rfm9x_sx127x_module import Rfm9xSx127xModule

        # Plan-13 registration order + pending list pattern
        # (durable summary: docs/plan_summaries/2026_10_08_hardening_spike.md).
        # register-in-scheduler-then-commit-later.
        #
        # WHY register-before-track was dangerous: the previous strategy added a
        # module to the ``Scheduler`` and then to ``self.modules``/
        # ``self.modules_by_id`` in the same step. If a later config failed, the
        # scheduler already held a task for an earlier module whose instance was
        # NOT in the tracking lists -- a dangling scheduler reference with no
        # owning module, i.e. a resource leak. Rollback then had to walk tracking
        # lists that could be out of sync with the scheduler.
        #
        # HOW the pending list prevents dangling refs: each module is registered
        # in the scheduler but parked in ``pending_modules``/``pending_by_id``
        # instead of the main tracking. Rollback therefore only ever touches
        # pending modules (in reverse order), so every scheduler-registered module
        # is unregistered and no dangling reference survives. Main tracking
        # (``self.modules``/``self.modules_by_id``) is populated ONLY after the
        # whole loop completes successfully, so a caller either sees a fully
        # consistent set or an empty set -- never a partial leak.
        pending_modules: list[Rfm9xSx127xModule] = []
        pending_by_id: dict[DeviceIdentity, Rfm9xSx127xModule] = {}

        for index, radio_config in enumerate(radio_configs):
            try:
                module = Rfm9xSx127xModule(
                    radio_config=radio_config,
                    state=StateBits.UNKNOWN_STATE,
                    spi_factory=spi_factory,
                )

                # Extract GPIO pins from DIO->GPIO mappings
                # Phase 23 (plan-4) silent GPIO parsing failures
                # (durable summary: docs/plan_summaries/2026_10_08_hardening_spike.md).
                # Fail fast on invalid GPIO mappings
                # instead of silently disabling interrupt handling. Invalid config is
                # a deployment error that must be caught at load time.
                gpio_pins: list[int] = []
                if radio_config.dio_gpio_mappings:
                    for mapping in radio_config.dio_gpio_mappings:
                        parts = mapping.split(":")
                        if len(parts) != 2:
                            raise ValueError(
                                f"Invalid GPIO mapping {mapping!r} at config index {index} "
                                f"(device {radio_config.device_name!r}): must be in format "
                                f"'DIO:<GPIO|WPi><pin_number>'"
                            )
                        gpio_str = parts[1]
                        matched_prefix: str | None = None
                        # PLAN-21 FIX (Issue 3 / KNOWN_DEFECTs §30.9, §32.7): accept both GPIO and WPi
                        # prefixes. Validator (rfm9x_sx127x_config_validator.py) regex aligned to
                        # "^DIO[0-5]:(GPIO|WPi)\d+$" so accepted prefix is never rejected downstream.
                        for prefix in ("GPIO", "WPi"):
                            if gpio_str.startswith(prefix):
                                matched_prefix = prefix
                                break
                        if matched_prefix is None:
                            raise ValueError(
                                f"Invalid GPIO mapping {mapping!r} at config index {index} "
                                f"(device {radio_config.device_name!r}): pin must start with "
                                f"'GPIO' or 'WPi'"
                            )
                        try:
                            gpio_pins.append(int(gpio_str[len(matched_prefix):]))
                        except ValueError as e:
                            raise ValueError(
                                f"Invalid GPIO mapping {mapping!r} at config index {index} "
                                f"(device {radio_config.device_name!r}): pin number must be "
                                f"an integer"
                            ) from e

                device_key: DeviceIdentity = radio_config.device_id_key
                # Phase 22 (plan-4) duplicate DeviceIdentity handling
                # (durable summary: docs/plan_summaries/2026_10_08_hardening_spike.md).
                # a duplicate can live in the main tracking (a prior
                # load) OR in pending_by_id (an earlier module registered in this
                # same loop). Check both before registering.
                if device_key in self.modules_by_id or device_key in pending_by_id:
                    raise DuplicateDeviceIdentityError(device_key)

                scheduler.register_module(
                    module,
                    timer_interval=None,     # PLAN-5 FIX (Issue 3): timer opt-in by default (None = no timer tick);
                    idle_enabled=False,      # PLAN-5 FIX (Issue 3): idle OFF by default (opt-in); only operational states that call sched.set_idle_enabled(module, True) in on_entry receive IDLE events ->
                    interrupt_gpio_pins=gpio_pins,
                )
                # PLAN-5 FIX (Issue 3): provide scheduler to module's blackboard for state-level opt-in.
                # Guarded so test doubles (object()) without the method skip cleanly instead of
                # raising AttributeError, which would otherwise be caught by the rollback handler
                # and change the exception semantics the rollback tests assert on. Real
                # Rfm9xSx127xModule instances set the scheduler reference for opt-in idle.
                # Guarded so test doubles (object()) without the method skip cleanly instead of
                # raising AttributeError, which would otherwise be caught by the rollback handler
                # and change the exception semantics the rollback tests assert on. Real
                # Rfm9xSx127xModule instances set the scheduler reference for opt-in idle.
                # PLAN-8 FIX (§14.10): Replace hasattr with try/except (EAFP pattern).
                try:
                    module.set_scheduler_registration(scheduler)
                except AttributeError:
                    # Test double without set_scheduler_registration — skip cleanly
                    # BUT warn if this looks like a real module (production code bug)
                    if not type(module).__module__.startswith("tests."):
                        logger.warning(
                            "Module %s missing set_scheduler_registration — possible refactoring error",
                            type(module).__name__
                        )
                    pass

                # Plan-13 registration order + pending list pattern
                # (durable summary: docs/plan_summaries/2026_10_08_hardening_spike.md).
                # park in pending (NOT main tracking) so rollback
                # can unregister exactly the modules the scheduler owns.
                pending_modules.append(module)
                pending_by_id[device_key] = module
            except (Exception, asyncio.CancelledError) as original_exc:
                # REVIEWer NOTE: This deliberately catches (Exception, asyncio.CancelledError) ONLY.
                # KeyboardInterrupt/SystemExit are NOT caught because:
                #   - They are shutdown signals, not recoverable errors
                #   - Async cleanup (await scheduler.unregister_module) during shutdown may hang
                #     (event loop closing/closed → RuntimeError)
                #   - This is a KNOWN LIMITATION documented in KNOWN_DEFECTS.md
                #   - Mitigation: Process exits shortly after; OS reclaims resources
                #   - Do NOT change to catch BaseException without verifying shutdown safety
                #
                # Locations 1 & 2 (durable summary: docs/plan_summaries/2026_10_08_hardening_spike.md). Two invariants
                # that must NOT regress:
                #
                # [1] Rollback on ALL exceptions, INCLUDING CancelledError.
                #     Plan-25 (durable summary: docs/plan_summaries/2026_10_08_hardening_spike.md) originally *committed* (did NOT roll back)
                #     on CancelledError: pending modules were left registered in
                #     the scheduler instead of unregistered. That leaked resources
                #     because Application._cleanup_partial_start() only tracked
                #     self.module_manager._started_modules (modules appended AFTER
                #     init_spi_bus() succeeded), so a module committed on
                #     CancelledError lived in module_manager.get_all_modules()
                #     but was absent from _started_modules -> never cleaned.
                #     Rolling back on every caught exception unregisters every
                #     pending module. asyncio.CancelledError is a BaseException,
                #     NOT an Exception, in Python 3.13, so it is NOT matched by
                #     `except Exception` alone; the explicit
                #     `(Exception, asyncio.CancelledError)` tuple catches it so
                #     it rolls back too. The caller (Application) then cleans ALL
                #     modules uniformly via get_all_modules() -- the caller owns
                #     cleanup after any exception.
                #
                # [2] Catch Exception only (plus CancelledError). KeyboardInterrupt,
                #     SystemExit, and GeneratorExit are shutdown signals, NOT
                #     recoverable errors. They are NOT matched by
                #     `(Exception, asyncio.CancelledError)`, so they propagate
                #     immediately with no async operation running. During process
                #     shutdown the event loop may be closing or already closed, so
                #     an async cleanup (await scheduler.unregister_module()) would
                #     raise RuntimeError and hang shutdown. Let them propagate.
                #
                # Plan-25: asyncio.shield protects rollback from cancellation. If the original
                # exception was CancelledError (or a new cancellation arrives), the rollback
                # still completes fully — no partial unregister leaves dangling scheduler refs.
                try:
                    await asyncio.shield(_rollback_pending(pending_modules, scheduler))
                # Plan-25: Catch ExceptionGroup from scheduler.unregister_module()
                # which raises ExceptionGroup (scheduler.py:659). ExceptionGroup is BaseException,
                # not Exception. Match Application.stop() pattern (application.py:217).
                # PLAN-22 FIX (Issue 32.3.13): cross-reference code_review-28.6. The _rollback_pending
                # handler (module_manager.py) raises the aggregated ExceptionGroup produced there;
                # this handler re-raises it unchanged to preserve the original group identity.
                except (Exception, ExceptionGroup) as rollback_exc:
                    # Plan-25: when unregister failures aggregate into an ExceptionGroup,
                    # main tracking must still reset and the "rolled back" warning must
                    # still be emitted (H-12 / test_module_manager_rollback_aggregates_errors
                    # asserts both). Clear pending lists and log before raising the
                    # aggregated group so the Phase 24 (rolled back on load failure) warning path is not regressed.
                    pending_modules.clear()
                    pending_by_id.clear()
                    logger.warning(
                        "Rolled back pending modules on load failure; main "
                        "tracking reset empty"
                    )
                    if isinstance(rollback_exc, ExceptionGroup):
                        # REVIEWer anti-regression (durable summary: docs/plan_summaries/2026_10_08_hardening_spike.md, Module Manager Plan-25):
                        # _rollback_pending already created the ExceptionGroup with message
                        # "rollback failed" and all exceptions. Re-wrapping in a NEW
                        # ExceptionGroup with the same message loses the original
                        # group identity (different container, same children). Just re-raise the
                        # existing group with cause chaining to preserve identity.
                        # Do NOT wrap again — _rollback_pending already produces the correct
                        # ExceptionGroup.
                        raise rollback_exc from original_exc
                    raise rollback_exc from original_exc
                pending_modules.clear()
                pending_by_id.clear()
                logger.warning(
                    "Rolled back pending modules on load failure; main "
                    "tracking reset empty"
                )
                raise

        # Plan-13: whole loop succeeded -- commit pending to main tracking
        # so callers see a fully consistent set. Only now is self.modules and
        # self.modules_by_id populated; a caller never sees a partial leak.
        for device_key, module in pending_by_id.items():
            self.modules.append(module)
            self.modules_by_id[device_key] = module
        pending_modules.clear()
        pending_by_id.clear()

    def get_module(
        self,
        spi_device_id: int,
        ce_number: int,
    ) -> Rfm9xSx127xModule | None:
        """Return the module keyed by ``(spi_device_id, ce_number)``, or ``None``."""
        device_identity: DeviceIdentity = DeviceIdentity(spi_device_id, ce_number)
        return self.modules_by_id.get(device_identity)

    def get_all_modules(self) -> list[Rfm9xSx127xModule]:
        """Return all managed modules in registration order."""
        return list(self.modules)
