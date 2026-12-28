"""CLI commands for testing hardware."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import typer
from async_typer import AsyncTyper
from rich.console import Console

from pi_lora.drivers.rfm9x_sx127x_radio_instance import RadioInstanceConfig
from pi_lora.framework.application import Application
from pi_lora.framework.events import (
    EventType,
    is_init_done_event,
)

# PLAN-38 FIX (Issue 5 / KNOWN_DEFECTs §35.4.9): import ConfigLoadError from
# pi_lora.framework.exceptions. get_assembly_config() raises ConfigLoadError
# (application.py); without explicit handler it falls through to
# generic except Exception, losing the specific error type.
from pi_lora.framework.exceptions import (
    AssemblyNotFoundError,
    ConfigLoadError,
    DeviceAttachmentNotFoundError,
)

app = AsyncTyper(
    name="test",
    help="Test commands for LoRa hardware.",
)

console = Console()


async def test_hardware_impl(
    assembly_name: str,
    spi: int | None = None,
    ce: int | None = None,
    config_file: str | None = None,
) -> None:
    """Test hardware by transitioning modules to RESET_STATE (async implementation)."""

    custom_path: Path | None = Path(config_file) if config_file else None
    application = Application()

    # CR-33.4 / Plan-34: the whole body is wrapped in a single try whose finally
    # always calls application.stop(), so clean shutdown runs on every path -- the
    # AssemblyNotFoundError/DeviceAttachmentNotFoundError catch (which raises
    # typer.Exit before start()) and any exception raised by start(). The narrow
    # inner try/except only catches the two legitimate "not-found" errors;
    # KeyboardInterrupt/SystemExit/GeneratorExit (PEP 3134) and any Exception from
    # start() propagate through the finally uncaught. See docs/plan_summaries/2026_10_08_hardening_spike.md (Plan-34).
    try:
        try:
            radio_configs = await application.get_assembly_config(
                assembly_name=assembly_name,
                spi_device_id=spi,
                ce_number=ce,
                config_path=custom_path,
            )
        except AssemblyNotFoundError as e:
            console.print(f"[red]Error:[/red] {e}")
            raise typer.Exit(code=1) from None
        # PLAN-38 FIX (Issue 5 / KNOWN_DEFECTs §35.4.9): explicit except ConfigLoadError
        # handler before except Exception so config load failures are caught with the
        # specific error type instead of falling through to generic handler.
        except DeviceAttachmentNotFoundError as e:
            console.print(f"[red]Error:[/red] {e}")
            raise typer.Exit(code=1) from None
        except ConfigLoadError as e:
            console.print(f"[red]Error:[/red] {e}")
            raise typer.Exit(code=1) from None
        except Exception as e:
            console.print(f"[red]Error:[/red] {e}")
            raise typer.Exit(code=1) from None

        if isinstance(radio_configs, RadioInstanceConfig):
            radio_configs = [radio_configs]

        if not radio_configs:
            console.print("[red]Error:[/red] No modules match the given filters")
            raise typer.Exit(code=1)

        # Start application (creates modules, starts event loops, registers scheduler).
        # start() is followed by a finally that always calls application.stop(),
        # guaranteeing clean shutdown even when start() fails.
        # PLAN-35 FIX (Issue 1 / KNOWN_DEFECTs §5.30): Forward spi_device_id/ce_number
        # filters captured from CLI options to Application.start() so --ce/--spi filters
        # actually restrict which modules are initialized. Defaults None = no filter =
        # all modules (backward compatible).
        await application.start(
            assembly_name=assembly_name,
            spi_device_id=spi,
            ce_number=ce,
            config_path=custom_path,
        )

        module_manager: Any = application.module_manager
        if module_manager is None:
            console.print("[red]Error:[/red] Module manager is unavailable after start")
            raise typer.Exit(code=1)

        all_modules = module_manager.get_all_modules()

        # Filter to target modules
        target_set = {(cfg.spi_device_id, cfg.ce_number) for cfg in radio_configs}
        modules = [
            m for m in all_modules
            if (m.get_spi_device_id(), m.get_ce_number()) in target_set
        ]

        # CR-34.3-1 / Plan-35 FIX: empty modules list means no targets matched the
        # SPI/CE filter. This is a user error (wrong assembly name or filter), not
        # success. Exit with error instead of silently succeeding. See docs/plan_summaries/2026_10_08_hardening_spike.md (Plan-35).
        if not modules:
            console.print("[red]Error:[/red] No modules match the given SPI/CE filters")
            raise typer.Exit(code=1)

        # PLAN-10 FIX (Issue 1): wait for INIT_DONE event instead of STATE_CHANGE->RESET_STATE.
        # The INIT_DONE event (added in Plan-9) is emitted by ResetState.on_entry() via the
        # blackboard notifier and specifically signals initialization completion. This replaces
        # the previous pattern of waiting for a STATE_CHANGE to RESET_STATE, which conflated
        # state transition with initialization done. Cross-reference: Plan-9, framework/events.py
        # EventType.INIT_DONE, rfm9x_sx127x_modes.py ResetState.on_entry.
        console.print("[cyan]Waiting for modules to complete initialization...[/cyan]")

        # Wait for all modules to confirm initialization completion
        for module in modules:
            event = await module.wait_for_event(
                EventType.INIT_DONE,
                is_init_done_event,
                timeout=5.0,
            )
            if event is None:
                console.print(f"[red]Timeout:[/red] Module SPI:{module.get_spi_device_id()} CE:{module.get_ce_number()} did not complete initialization")
                raise typer.Exit(code=1)

        console.print("[green]✓[/green] All modules initialized successfully")
        raise typer.Exit(code=0)
    finally:
        # Clean shutdown via Application -- the finally always runs, regardless of
        # the exception type. ``finally`` (not a redundant ``except Exception`` catch)
        # lets ``KeyboardInterrupt``/``SystemExit``/``GeneratorExit`` (PEP 3134
        # control-flow signals) propagate to the interpreter instead of being
        # suppressed; ``application.stop()`` still executes here.
        await application.stop()


@app.command("hardware")
async def test_hardware(
    assembly_name: str = typer.Argument(..., help="Assembly name to test"),
    spi: int | None = typer.Option(None, "--spi", help="Filter by SPI device ID"),
    ce: int | None = typer.Option(None, "--ce", help="Filter by CE number"),
    config_file: str | None = typer.Option(None, "--config", "-c", help="Custom config file path"),
) -> None:
    """Test hardware by transitioning modules to RESET_STATE."""

    await test_hardware_impl(
        assembly_name=assembly_name,
        spi=spi,
        ce=ce,
        config_file=config_file,
    )


if __name__ == "__main__":
    # CR-33.4 / Plan-34: ``app`` is an AsyncTyper that drives its own event loop and raises
    # SystemExit internally. Calling ``app()`` bare defers coroutine handling to typer; the
    # canonical ``_run_app`` helper (used by all 4 console entry points in
    # ``src/pi_lora/cli/_entry_points.py``) coerces the SystemExit/None return into a
    # consistent Click exit code. See docs/plan_summaries/2026_10_08_hardening_spike.md (Plan-34).
    from pi_lora.cli._entry_points import _run_app
    raise SystemExit(_run_app(app))
