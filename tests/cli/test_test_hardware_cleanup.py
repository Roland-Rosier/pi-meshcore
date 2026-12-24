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

"""NR-4 regression test for ``src/pi_lora/cli/test.py::test_hardware_impl``.

``typer.Exit`` subclasses ``BaseException``, not ``Exception``. Fix NR-4 wraps
``test_hardware_impl`` in a single ``try`` whose ``finally`` always calls
``application.stop()`` and whose ``except BaseException`` re-raises any exception
after cleanup. This test asserts that ``stop()`` runs even when
``Application.start`` raises ``typer.Exit`` — the exact bug NR-4 fixes, where the
old ``except Exception`` around ``start()`` never caught ``typer.Exit`` and the
cleanup ``finally`` was skipped.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
import typer

import pi_lora.cli.test as _test_cmd
from pi_lora.drivers.rfm9x_sx127x_radio_instance import RadioInstanceConfig
from pi_lora.framework.application import Application


async def _raises_typer_exit(*_args: Any, **_kwargs: Any) -> None:
    """Coroutine that raises ``typer.Exit`` when awaited."""
    raise typer.Exit(1)


@pytest.mark.asyncio
async def test_test_hardware_cleanup_on_typer_exit() -> None:
    """application.stop() called even when typer.Exit raised during start."""
    with patch.object(
        Application, "get_assembly_config", new=AsyncMock(return_value=[object()])
    ), patch.object(Application, "start", _raises_typer_exit), patch.object(
        Application, "stop", new=AsyncMock()
    ) as mock_stop:
        with pytest.raises(typer.Exit):
            await _test_cmd.test_hardware_impl("default")
        mock_stop.assert_called_once()


def _both_ce_configs() -> list[RadioInstanceConfig]:
    """Two RadioInstanceConfig for CE0 and CE1 (used to exercise start())."""
    return [
        RadioInstanceConfig(
            module_name="lora_pi_434_868",
            spi_device_id=0,
            ce_number=0,
            device_name="RFM95",
            min_radio_freq_hz=868000000,
            max_radio_freq_hz=915000000,
            osc_freq_hz=32000000,
            family_name="RFM9X",
            test_invalid_frequencies_hz=None,
            dio_gpio_mappings=None,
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
            osc_freq_hz=32000000,
            family_name="RFM9X",
            test_invalid_frequencies_hz=None,
            dio_gpio_mappings=None,
            antenna_type=None,
            antenna_gain_db=None,
        ),
    ]


@pytest.mark.asyncio
async def _capture_start_call_args(
    assembly_name: str,
    spi: int | None,
    ce: int | None,
) -> Any:
    """Capture the kwargs passed to Application.start() by test_hardware_impl.

    get_assembly_config returns both CE pins; start() is an AsyncMock recording
    args. The function then finds no modules (load_from_config not patched) and
    raises typer.Exit(1); the captured start args are read before that.
    """
    mock_start = AsyncMock()
    with (
        patch.object(
            Application,
            "get_assembly_config",
            new=AsyncMock(return_value=_both_ce_configs()),
        ),
        patch.object(Application, "start", new=mock_start),
        pytest.raises(typer.Exit),
    ):
        await _test_cmd.test_hardware_impl(
            assembly_name=assembly_name,
            spi=spi,
            ce=ce,
            config_file=None,
        )
    return mock_start.call_args


class TestStartForwardsSpiCeFilters:
    """PLAN-35 FIX (Issue 1 / KNOWN_DEFECTs §5.30): test_hardware_impl forwards
    the captured spi/ce CLI options to Application.start() as spi_device_id/ce_number.

    Previously start() was called with only assembly_name, so --ce/--spi filters
    never restricted which modules were initialized. Each test asserts the exact
    kwargs start() receives for the given spi/ce input.
    """

    @pytest.mark.asyncio
    async def test_no_filter(self) -> None:
        """No --ce/--spi: start() called with spi_device_id=None, ce_number=None."""
        call_args = await _capture_start_call_args("default", None, None)
        assert call_args.kwargs == {
            "assembly_name": "default",
            "spi_device_id": None,
            "ce_number": None,
            "config_path": None,
        }

    @pytest.mark.asyncio
    async def test_ce_0(self) -> None:
        """--ce 0: start() called with ce_number=0."""
        call_args = await _capture_start_call_args("default", None, 0)
        assert call_args.kwargs["spi_device_id"] is None
        assert call_args.kwargs["ce_number"] == 0

    @pytest.mark.asyncio
    async def test_ce_1(self) -> None:
        """--ce 1: start() called with ce_number=1."""
        call_args = await _capture_start_call_args("default", None, 1)
        assert call_args.kwargs["spi_device_id"] is None
        assert call_args.kwargs["ce_number"] == 1

    @pytest.mark.asyncio
    async def test_both_filters_absent(self) -> None:
        """Both filters absent: start() called with spi_device_id=None, ce_number=None."""
        call_args = await _capture_start_call_args("default", None, None)
        assert call_args.kwargs["spi_device_id"] is None
        assert call_args.kwargs["ce_number"] is None


if __name__ == "__main__":
    import sys

    exit_code = pytest.main([__file__, "-v"])
    sys.exit(exit_code)
