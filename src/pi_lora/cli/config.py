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

"""CLI commands for querying radio instance configuration."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import typer
from async_typer import AsyncTyper
from rich.console import Console
from rich.table import Table

from pi_lora.drivers.rfm9x_sx127x_radio_instance import RadioInstanceConfig
from pi_lora.framework.application import Application

# PLAN-38 FIX (Issue 4 / KNOWN_DEFECTs §35.4.8): import ConfigLoadError from
# pi_lora.framework.exceptions. get_assembly_config() raises ConfigLoadError
# (application.py); without explicit handler it falls through to
# generic except Exception, losing the specific error type.
from pi_lora.framework.exceptions import (
    AssemblyNotFoundError,
    ConfigLoadError,
    DeviceAttachmentNotFoundError,
)

app = AsyncTyper(
    name="config",
    help="Query radio instance configuration.",
)


def _format_config_text(config: RadioInstanceConfig) -> str:
    """Return human-readable key-value format for a RadioInstanceConfig."""
    lines: list[str] = []
    lines.append(f"  Module:      {config.module_name}")
    lines.append(f"  Device:      SPI:{config.spi_device_id} CE:{config.ce_number}")
    lines.append(f"  Device Name: {config.device_name}")
    lines.append(f"  Freq Range:  {config.min_radio_freq_hz}-{config.max_radio_freq_hz} Hz")
    if config.osc_freq_hz is not None:
        lines.append(f"  OSC Freq:    {config.osc_freq_hz} Hz")
    else:
        lines.append("  OSC Freq:    N/A")
    lines.append(f"  Family:      {config.family_name}")
    if config.test_invalid_frequencies_hz:
        lines.append(f"  Test Invalid: {', '.join(str(f) for f in config.test_invalid_frequencies_hz)} Hz")
    else:
        lines.append("  Test Invalid: none")
    if config.dio_gpio_mappings:
        lines.append(f"  Mappings:    {', '.join(config.dio_gpio_mappings)}")
    else:
        lines.append("  Mappings:    N/A")
    if config.antenna_type is not None:
        lines.append(f"  Antenna:     {config.antenna_type} (gain: {config.antenna_gain_db} dB)")
    else:
        lines.append("  Antenna:     N/A")
    return '\n'.join(lines)


def _format_config_json(config: RadioInstanceConfig | list[RadioInstanceConfig]) -> str:
    """Return JSON serialization of a RadioInstanceConfig or list thereof."""
    # PLAN-30 FIX (Issue 5 / KNOWN_DEFECTs §33.4.13): _serialize must not recursively
    # serialize any dataclass other than RadioInstanceConfig, or sensitive fields
    # (API keys/credentials) in future dataclasses could leak into JSON output.
    # Root cause: the old fallback used hasattr(obj, '__dataclass_fields__'), which
    # serialises every dataclass it sees. Fix mechanism: an explicit allowlist that
    # only permits the known-safe RadioInstanceConfig (handled above); any other
    # dataclass falls through to `return obj` unchanged. Cross-reference: plan-30.md.
    def _serialize(obj: Any) -> Any:
        if isinstance(obj, RadioInstanceConfig):
            return {
                "module_name": obj.module_name,
                "spi_device_id": obj.spi_device_id,
                "ce_number": obj.ce_number,
                "device_name": obj.device_name,
                "min_radio_freq_hz": obj.min_radio_freq_hz,
                "max_radio_freq_hz": obj.max_radio_freq_hz,
                "osc_freq_hz": obj.osc_freq_hz,
                "family_name": obj.family_name,
                # PLAN-35 FIX (Issue 4 / KNOWN_DEFECTs §5.22): Guard test_invalid_frequencies_hz
                # and dio_gpio_mappings against None before list() conversion. Previously
                # list(None) raised TypeError crashing JSON output. Now returns [] for None
                # inputs, matching _format_config_text's None handling pattern.
                "test_invalid_frequencies_hz": list(obj.test_invalid_frequencies_hz) if obj.test_invalid_frequencies_hz is not None else [],
                "dio_gpio_mappings": list(obj.dio_gpio_mappings) if obj.dio_gpio_mappings is not None else [],
                "antenna_type": obj.antenna_type,
                "antenna_gain_db": obj.antenna_gain_db,
            }
        # PLAN-41 FIX (§48.4 / known_defects §48.4): removed redundant known_safe_types
        # allowlist. RadioInstanceConfig is handled by the explicit isinstance branch
        # above and returns early, so any remaining dataclass always failed the
        # allowlist check (type(obj) not in known_safe_types was always True). The
        # frozenset added complexity with no behavioural effect; root cause was dead
        # code. Fix mechanism: delete the frozenset and the dead if-block so any
        # dataclass falls through to the generic return obj below unchanged.
        if isinstance(obj, list | tuple):
            return [_serialize(item) for item in obj]
        return obj

    return json.dumps(_serialize(config), indent=2)


@app.command("list-assemblies")
async def list_assemblies(
    verbose: bool = typer.Option(False, "--verbose", "-v", help="Show module name and device count"),
    json_output: bool = typer.Option(False, "--json", help="Output as JSON"),
    config_file: str | None = typer.Option(None, "--config", "-c", help="Custom config file path"),
) -> None:
    """List available assemblies."""
    # PLAN-18 FIX (§5.3): Consolidated _impl + wrapper into single decorated function.
    # Previously each command had _impl (logic) + wrapper (typer decorators), requiring
    # manual parameter mapping sync. Now single source of truth. Cross-reference: KNOWN_DEFECTs §5.3.
    custom_path: Path | None = Path(config_file) if config_file else None

    application = Application()

    assemblies = await application.list_assemblies(verbose=verbose, config_path=custom_path)

    if json_output:
        typer.echo(json.dumps(assemblies, indent=2))
    elif verbose:
        console = Console()
        table = Table(title="Available Assemblies")
        table.add_column("Assembly Name", style="dim")
        table.add_column("Module", style="dim")
        table.add_column("Devices", style="dim")
        for a in assemblies:
            table.add_row(
                a["assembly_name"],
                a.get("module_name", ""),
                str(a.get("device_count", "")),
            )
        console.print(table)
    else:
        for a in assemblies:
            typer.echo(f"  {a['assembly_name']}")


@app.command("show-config")
async def show_config(
    assembly_name: str = typer.Argument(..., help="Assembly name to query"),
    spi: int | None = typer.Option(None, "--spi", help="SPI device ID (e.g., 0)"),
    ce: int | None = typer.Option(None, "--ce", help="CE number (e.g., 0 or 1)"),
    json_output: bool = typer.Option(False, "--json", help="Output as JSON"),
    config_file: str | None = typer.Option(None, "--config", "-c", help="Custom config file path"),
) -> None:
    """Show configuration for an assembly."""
    # PLAN-18 FIX (§5.3): Consolidated _impl + wrapper into single decorated function.
    # Previously each command had _impl (logic) + wrapper (typer decorators), requiring
    # manual parameter mapping sync. Now single source of truth. Cross-reference: KNOWN_DEFECTs §5.3.
    custom_path: Path | None = Path(config_file) if config_file else None

    application = Application()

    try:
        result = await application.get_assembly_config(
            assembly_name=assembly_name,
            spi_device_id=spi,
            ce_number=ce,
            config_path=custom_path,
        )
    except AssemblyNotFoundError as e:
        typer.echo(f"Error: {e}", file=sys.stderr)
        raise typer.Exit(code=1) from None
    # PLAN-38 FIX (Issue 4 / KNOWN_DEFECTs §35.4.8): explicit except ConfigLoadError
    # handler before except Exception so config load failures are caught with the
    # specific error type instead of falling through to generic handler.
    except DeviceAttachmentNotFoundError as e:
        typer.echo(f"Error: {e}", file=sys.stderr)
        raise typer.Exit(code=1) from None
    except ConfigLoadError as e:
        typer.echo(f"Error: {e}", file=sys.stderr)
        raise typer.Exit(code=1) from None
    except Exception as e:
        typer.echo(f"Error: {e}", file=sys.stderr)
        raise typer.Exit(code=1) from None

    if json_output:
        typer.echo(_format_config_json(result))
    else:
        if isinstance(result, list):
            for cfg in result:
                typer.echo(_format_config_text(cfg))
                typer.echo()
        else:
            typer.echo(_format_config_text(result))


if __name__ == "__main__":
    # CR-33.3 / Plan-34: bare `app()` was inconsistent with the other 3 console
    # entry points. `app` is an AsyncTyper that drives the event loop internally
    # and raises SystemExit; calling it bare leaves coroutine handling to typer.
    # `_run_app` (src/pi_lora/cli/_entry_points.py) is the canonical pattern that
    # coerces SystemExit (or a None return) into a Click exit code consistently.
    # See docs/plan_summaries/2026_10_08_hardening_spike.md (Plan-34).
    from pi_lora.cli._entry_points import _run_app
    raise SystemExit(_run_app(app))
