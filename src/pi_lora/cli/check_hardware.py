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

from __future__ import annotations

from typing import Literal, cast

import typer
from async_typer import AsyncTyper

from pi_lora.drivers.lora_detection import (
    LoRaModuleConfig,
    LoRaModuleDetector,
    ValidationResult,
)


# PLAN-17 FIX (§5.2): Callback returns Literal[...] | None; parameter annotations
# updated to match so mypy/pyright don't flag type mismatch. Typer passes callback
# return value as final option value. Cross-reference: KNOWN_DEFECTs §5.2.
def _normalise_module_type(value: str | None) -> Literal["rfm95w", "rfm98w", "none"] | None:
    """Typer callback to normalise module type input to canonical form.

    Accepts case-insensitive aliases:
      - rfm95w, sx1276  → "rfm95w"
      - rfm98w, sx1278  → "rfm98w"
      - none            → "none"
    """
    if value is None:
        return None
    canonical = value.strip().lower()
    # PLAN-19: Mapping key type includes all CLI aliases (sx1276/sx1278); cast matches LoRaModuleConfig field type which normalizes in __post_init__.
    mapping: dict[
        Literal["rfm95w", "sx1276", "rfm98w", "sx1278", "none"],
        Literal["rfm95w", "rfm98w", "none"]
    ] = {
        "rfm95w": "rfm95w",
        "sx1276": "rfm95w",
        "rfm98w": "rfm98w",
        "sx1278": "rfm98w",
        "none":   "none",
    }
    if canonical not in mapping:
        raise typer.BadParameter(
            f"Invalid module type '{value}'. Expected one of: rfm95w/sx1276, rfm98w/sx1278, none."
        )
    return mapping[canonical]


# FIX CR-7: migrated from a sync ``typer.Typer`` to ``async_typer.AsyncTyper``.
#
# With the sync Typer, ``typer.BadParameter`` raised inside the ``--ce0``/``--ce1``
# callback aborted option parsing, but ``_entry_points.check_hardware()`` performed
# ``cast(int, app())`` -- a sync Typer returns ``None`` on error, so the wrapper
# yielded exit code ``0`` and rejected input was silently accepted.
#
# ``async_typer.AsyncTyper`` subclasses ``typer.Typer`` and drives each async command
# body through a synchronous runner, so ``app()`` returns a genuine Click exit code
# (``1`` on rejected input). The rejected alternative -- forcing exit code ``1`` via a
# ``cast`` hack in the wrapper -- would not change the underlying sync Typer behaviour
# and would leave this CLI inconsistent with the other async entry points.
app = AsyncTyper(
    name="check-hardware",
    help="Check LoRa hardware modules on the MeshCore Pi4 Hat.",
)


@app.command("detect-modules")
async def detect_modules(
    # ``async`` is retained for AsyncTyper API consistency (the ``app`` is an
    # ``async_typer.AsyncTyper``); no ``await`` is required and behaviour is unchanged.
    ce0: str | None = typer.Option(
        None,
        "--ce0",
        callback=_normalise_module_type,
        help="Expected module type on CE0 slot (rfm95w/sx1276, rfm98w/sx1278, or none).",
    ),
    ce1: str | None = typer.Option(
        None,
        "--ce1",
        callback=_normalise_module_type,
        help="Expected module type on CE1 slot (rfm95w/sx1276, rfm98w/sx1278, or none).",
    ),
    extended: bool = typer.Option(
        False,
        "--extended",
        help="Run extended detection to distinguish RFM95W from RFM98W via PLL lock test.",
    ),
) -> None:
    """Scan hardware and optionally validate against an expected configuration."""
    # CR-37 FIX (Plan-37 Fix 2.4, code_review-36.1 finding 9.2.1, P1). The detector is
    # now wrapped in a context manager so SPI devices opened by LoRaModule.__init__ are
    # deterministically closed via __exit__ even if detect_modules() raises. The
    # detection sequence itself (Init SPI -> Return status) stays strictly read-only;
    # closing happens only after detection completes. Cross-reference: Plan-25, Plan-26,
    # Plan-27, Plan-35, Plan-36. Anti-regression: SPI devices must be deterministically
    # closed — do not rely on __del__ alone.
    # KNOWN_DEFECTs §33.4.2 FIX (Item 4): build ce_pins from --ce0/--ce1 options
    # instead of hardcoding [0, 1]. Both → [0, 1]; only --ce0 → [0]; only --ce1 → [1];
    # neither → None (LoRaModuleDetector(None) defaults to [0, 1]).
    ce_pins: list[int] | None = None
    if ce0 is not None or ce1 is not None:
        ce_pins = []
        if ce0 is not None:
            ce_pins.append(0)
        if ce1 is not None:
            ce_pins.append(1)
    # PLAN-41 FIX (§48.2 / known_defects §48.2): ce_pins defaults to None, not [].
    # LoRaModuleDetector.__init__ applies its [0, 1] default only when ce_pins is None;
    # passing [] constructs zero modules and no hardware is detected.
    with LoRaModuleDetector(ce_pins=ce_pins) as detector:
        results = detector.detect_modules(extended=extended)

        typer.echo("\nHardware Detection Results:")
        for result in results:
            typer.echo(f"  ✅ {result}")

        if ce0 is not None or ce1 is not None:
            config = LoRaModuleConfig(
                ce0_expected_module_type=cast(
                    Literal["rfm95w", "rfm98w", "none"], ce0
                )  # PLAN-41 FIX (§48.3 / known_defects §48.3): narrow cast to match _normalise_module_type return type; sx1276/sx1278 normalise to rfm95w/rfm98w so are never returned
                if ce0 is not None
                else None,
                ce1_expected_module_type=cast(
                    Literal["rfm95w", "rfm98w", "none"], ce1
                )  # PLAN-41 FIX (§48.3 / known_defects §48.3): narrow cast to match _normalise_module_type return type; sx1276/sx1278 normalise to rfm95w/rfm98w so are never returned
                if ce1 is not None
                else None,
            )

            validation_results: list[ValidationResult] = detector.validate_config(config)

            typer.echo("\nConfiguration Validation Results:")
            all_passed = True
            for vr in validation_results:
                status = "✅ PASS" if vr.passed else "❌ FAIL"
                typer.echo(f"  {status} CE{vr.ce_pin}: {vr.message}")
                if not vr.passed:
                    all_passed = False

            if all_passed:
                typer.echo("\n✅ Configuration is valid.")
            else:
                typer.echo("❌ Configuration validation failed.")
                raise typer.Exit(code=1)


@app.callback(invoke_without_command=True)
async def main_callback(ctx: typer.Context) -> None:
    """MeshCore hardware check utility — show help when invoked without subcommand."""
    # ``async`` is retained for AsyncTyper API consistency (the ``app`` is an
    # ``async_typer.AsyncTyper``); no ``await`` is required and behaviour is unchanged.
    if ctx.invoked_subcommand is None:
        typer.echo("Usage: check-hardware [command]")
        typer.echo("Available commands:")
        typer.echo("  detect-modules   Check for LoRa modules")
        raise typer.Exit(code=0)


# FIX CR-33.2 (Plan-34): the bare ``app()`` call was inconsistent with the other
# console entry points. ``app`` is an ``async_typer.AsyncTyper`` that drives the
# event loop internally and may raise ``SystemExit`` (or return ``None``); calling
# it bare leaves the coroutine-handling and exit-code coercion to typer, so the
# resulting exit code becomes non-deterministic across entry points.
#
# ``_run_app`` in ``src/pi_lora/cli/_entry_points.py`` is the canonical pattern
# used by all 4 console entry points (see code_review-33.1.json): it coerces the
# ``SystemExit``/return value into a uniform Click exit code. Delegate to it here
# to keep this CLI consistent with the rest.
if __name__ == "__main__":
    from pi_lora.cli._entry_points import _run_app
    raise SystemExit(_run_app(app))
