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
    # PLAN-40 FIX (8.18 / known_defects 8.18): rollback loop now catches ExceptionGroup
    # and Exception from scheduler.unregister_module(). Previously unregister errors were
    # not caught, leaving remaining modules unregistered and scheduler holding references.
    # Cross-reference: plan-40.md §12, code_review-27.2.
    for module in reversed(pending_modules):
        try:
            await scheduler.unregister_module(module)
        except ExceptionGroup as eg:
            rollback_errors.extend(eg.exceptions)
        except Exception as unregister_err:
            rollback_errors.append(unregister_err)
    if rollback_errors:
        raise ExceptionGroup("rollback failed", rollback_errors)


async def _rollback_on_load_failure(
    pending_modules: list[Rfm9xSx127xModule],
    pending_by_id: dict[DeviceIdentity, Rfm9xSx127xModule],
    scheduler: Scheduler,
    original_exc: BaseException,
) -> None:
    """Shared rollback-and-reset logic for the load_from_config failure handlers.

    Called by the three ``except`` clauses (CancelledError, ExceptionGroup,
    Exception) so a load failure unregisters every pending module, resets the main
    tracking to empty, and re-raises the caller's caught exception to preserve
    cancellation / exception-group semantics for the caller.

    Rollback shield: ``asyncio.shield`` ensures the rollback completes even if the
    enclosing scope is cancelled. Without shield, a CancelledError during rollback
    leaves modules registered in the scheduler (resource leak).
    """
    try:
        await asyncio.shield(_rollback_pending(pending_modules, scheduler))
    except (Exception, ExceptionGroup) as rollback_exc:
        # _rollback_pending raises the aggregated ExceptionGroup (scheduler
        # unregister failures). Re-raise it chained to the caller's caught
        # exception to preserve group identity (CR-29-3 / Plan-22).
        pending_modules.clear()
        pending_by_id.clear()
        logger.warning(
            "Rolled back pending modules on load failure; main "
            "tracking reset empty"
        )
        # PLAN-42 FIX (§49.9 / code_review-41.1.json finding 9): when original_exc is
        # asyncio.CancelledError and rollback fails, re-raise original_exc (chaining
        # rollback_exc as __cause__) instead of substituting rollback_exc. Preserves
        # cancellation semantics so callers' except asyncio.CancelledError branches fire.
        # Cross-reference: code_review-41.1.json finding 9, docs/coding_culture.md,
        # docs/exception_handling.md.
        if isinstance(original_exc, asyncio.CancelledError):
            raise original_exc from rollback_exc
        elif isinstance(rollback_exc, asyncio.CancelledError):
            raise rollback_exc
        raise rollback_exc from original_exc
    pending_modules.clear()
    pending_by_id.clear()
    logger.warning(
        "Rolled back pending modules on load failure; main "
        "tracking reset empty"
    )
    raise original_exc from None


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
                # PLAN-8 FIX (§14.10): Replace hasattr with try/except (EAFP pattern).
                # PLAN-41 FIX (§48.10 / known_defects §48.10): Remove fragile tests. namespace
                # heuristic — warn always when set_scheduler_registration is missing so genuine
                # refactoring errors surface regardless of how the module was defined.
                try:
                    module.set_scheduler_registration(scheduler)
                except AttributeError:
                    # Test double without set_scheduler_registration — skip cleanly
                    # Warning always emitted per PLAN-41 FIX (§48.10).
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
            except asyncio.CancelledError as original_exc:
                # PLAN-31 FIX (CR-29-3): split the combined
                # `except (Exception, asyncio.CancelledError)` handler into three
                # separate clauses so an ExceptionGroup raised by
                # scheduler.register_module() / module.set_scheduler_registration()
                # during the load loop is caught and rolled back instead of
                # propagating uncaught (resource leak).
                # Root cause: ExceptionGroup is a BaseException (not an Exception)
                # in Python 3.11+, so the combined handler never matched it.
                # Fix: separate `except asyncio.CancelledError`,
                # `except ExceptionGroup`, `except Exception` handlers in canonical
                # ordering per docs/exception_handling.md Pattern 3; ExceptionGroup
                # precedes Exception. Shared rollback-and-reset logic extracted to
                # _rollback_on_load_failure for DRY.
                # Cross-reference: KNOWN_DEFECTs.md §13.1.3, §20.1;
                # docs/exception_handling.md, docs/coding_culture.md.
                await _rollback_on_load_failure(
                    pending_modules, pending_by_id, scheduler, original_exc
                )
            except ExceptionGroup as original_exc:
                await _rollback_on_load_failure(
                    pending_modules, pending_by_id, scheduler, original_exc
                )
            except Exception as original_exc:
                await _rollback_on_load_failure(
                    pending_modules, pending_by_id, scheduler, original_exc
                )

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
