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

"""CLI tests for config.py — list-assemblies and show-config commands."""

from __future__ import annotations

import io
import json
import sys
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import typer

from pi_lora.cli.config import (
    list_assemblies,
    show_config,
)
from pi_lora.drivers.rfm9x_sx127x_radio_instance import RadioInstanceConfig
from pi_lora.framework.exceptions import (
    AssemblyNotFoundError,
    DeviceAttachmentNotFoundError,
)


async def _run_list_assemblies(
    capture: io.StringIO,
    mock_application: MagicMock,
    **kwargs: Any,
) -> int:
    """Invoke ``list_assemblies`` directly with a mocked Application.

    ``typer.testing.CliRunner`` does not await async commands, so the command
    body is exercised by calling ``list_assemblies`` directly after
    patching ``Application``. Output is captured by swapping ``sys.stdout`` /
    ``sys.stderr`` to ``capture`` (rich ``Console`` and ``typer.echo`` both write
    to ``sys.stdout``). Returns the exit code produced (0 on success, 1 on error).
    """
    _old_stdout: object = sys.stdout
    _old_stderr: object = sys.stderr
    sys.stdout = capture
    sys.stderr = capture
    exit_code: int = 0
    with patch("pi_lora.cli.config.Application", return_value=mock_application):
        try:
            await list_assemblies(**kwargs)
        except (SystemExit, typer.Exit) as exc:
            exit_code = getattr(exc, "code", 1)
        finally:
            sys.stdout = _old_stdout
            sys.stderr = _old_stderr
    return exit_code


async def _run_show_config(
    capture: io.StringIO,
    mock_application: MagicMock,
    **kwargs: Any,
) -> int:
    """Invoke ``show_config`` directly with a mocked Application.

    Patches ``pi_lora.cli.config.Application`` and swaps ``sys.stdout`` /
    ``sys.stderr`` to ``capture`` so the rich ``Console`` output and the
    ``typer.echo(..., file=sys.stderr)`` error path are both captured. Returns
    the exit code produced (0 on success, 1 on error).
    """
    _old_stdout: object = sys.stdout
    _old_stderr: object = sys.stderr
    sys.stdout = capture
    sys.stderr = capture
    exit_code: int = 0
    with patch("pi_lora.cli.config.Application", return_value=mock_application):
        try:
            await show_config(**kwargs)
        except (SystemExit, typer.Exit) as exc:
            exit_code = getattr(exc, "code", 1)
        finally:
            sys.stdout = _old_stdout
            sys.stderr = _old_stderr
    return exit_code


class TestListAssembliesCli:
    """Tests for the list-assemblies CLI command."""

    @pytest.mark.asyncio
    async def test_list_assemblies_basic(self) -> None:
        """Verify list-assemblies returns assembly names."""
        capture = io.StringIO()
        mock_application = MagicMock()
        mock_application.list_assemblies = AsyncMock(return_value=[
            {"assembly_name": "default"},
        ])
        exit_code = await _run_list_assemblies(
            capture, mock_application, verbose=False, json_output=False, config_file=None
        )
        assert exit_code == 0
        assert "default" in capture.getvalue()

    @pytest.mark.asyncio
    async def test_list_assemblies_verbose(self) -> None:
        """Verify list-assemblies --verbose shows module name and device count."""
        capture = io.StringIO()
        mock_application = MagicMock()
        mock_application.list_assemblies = AsyncMock(return_value=[
            {
                "assembly_name": "default",
                "module_name": "lora_pi_434_868",
                "device_count": 2,
            },
        ])
        exit_code = await _run_list_assemblies(
            capture, mock_application, verbose=True, json_output=False, config_file=None
        )
        assert exit_code == 0
        assert "default" in capture.getvalue()
        assert "lora_pi_434_868" in capture.getvalue()

    @pytest.mark.asyncio
    async def test_list_assemblies_json(self) -> None:
        """Verify list-assemblies --json outputs valid JSON."""
        capture = io.StringIO()
        mock_application = MagicMock()
        mock_application.list_assemblies = AsyncMock(return_value=[
            {"assembly_name": "default"},
        ])
        exit_code = await _run_list_assemblies(
            capture, mock_application, verbose=False, json_output=True, config_file=None
        )
        assert exit_code == 0
        parsed = json.loads(capture.getvalue())
        assert isinstance(parsed, list)
        assert parsed[0]["assembly_name"] == "default"


class TestShowConfigCli:
    """Tests for the show-config CLI command."""

    @pytest.mark.asyncio
    async def test_show_config_valid_assembly(self) -> None:
        """Verify show-config works with valid assembly name."""
        capture = io.StringIO()
        mock_application = MagicMock()
        mock_result = MagicMock()
        mock_result.module_name = "lora_pi_434_868"
        mock_result.spi_device_id = 0
        mock_result.ce_number = 0
        mock_result.device_name = "RFM95"
        mock_application.get_assembly_config = AsyncMock(return_value=[mock_result])
        exit_code = await _run_show_config(
            capture, mock_application, assembly_name="default", spi=None, ce=None, json_output=False, config_file=None
        )
        assert exit_code == 0
        assert "RFM95" in capture.getvalue()

    @pytest.mark.asyncio
    async def test_show_config_with_spi_ce(self) -> None:
        """Verify show-config --spi --ce filters to single device."""
        capture = io.StringIO()
        mock_application = MagicMock()
        mock_result = MagicMock()
        mock_result.module_name = "lora_pi_434_868"
        mock_result.spi_device_id = 0
        mock_result.ce_number = 0
        mock_result.device_name = "RFM95"
        mock_application.get_assembly_config = AsyncMock(return_value=[mock_result])
        exit_code = await _run_show_config(
            capture, mock_application, assembly_name="default", spi=0, ce=0, json_output=False, config_file=None
        )
        assert exit_code == 0
        mock_application.get_assembly_config.assert_called_with(
            assembly_name="default",
            spi_device_id=0,
            ce_number=0,
            config_path=None,
        )
        assert "RFM95" in capture.getvalue()

    @pytest.mark.asyncio
    async def test_show_config_invalid_assembly(self) -> None:
        """Verify show-config exits with code 1 for invalid assembly."""
        capture = io.StringIO()
        mock_application = MagicMock()
        mock_application.get_assembly_config = AsyncMock(
            side_effect=AssemblyNotFoundError("test")
        )
        exit_code = await _run_show_config(
            capture, mock_application, assembly_name="nonexistent", spi=None, ce=None, json_output=False, config_file=None
        )
        assert exit_code == 1

    @pytest.mark.asyncio
    async def test_show_config_invalid_spi_ce(self) -> None:
        """Verify show-config exits with code 1 for invalid SPI/CE."""
        capture = io.StringIO()
        mock_application = MagicMock()
        mock_application.get_assembly_config = AsyncMock(
            side_effect=DeviceAttachmentNotFoundError("mod", 99, 99)
        )
        exit_code = await _run_show_config(
            capture, mock_application, assembly_name="default", spi=99, ce=99, json_output=False, config_file=None
        )
        assert exit_code == 1

    @pytest.mark.asyncio
    async def test_show_config_json(self) -> None:
        """Verify show-config --json outputs valid JSON for a RadioInstanceConfig.

        PLAN-30 FIX (Issue 5 / KNOWN_DEFECTs §33.4.13): _serialize() now only
        serialises RadioInstanceConfig; any other dataclass falls through to
        `return obj`, so json.dumps raises TypeError on it. This test therefore
        constructs a real RadioInstanceConfig (the type show-config actually
        returns) to exercise the allowlisted path, replacing the stale
        MockRadioConfig dataclass that encoded the old insecure behavior.
        """
        capture = io.StringIO()
        mock_application = MagicMock()

        mock_result = RadioInstanceConfig(
            module_name="lora_pi_434_868",
            spi_device_id=0,
            ce_number=0,
            device_name="RFM95",
            min_radio_freq_hz=868000000,
            max_radio_freq_hz=915000000,
            osc_freq_hz=32000000,
            family_name="RFM9X",
            test_invalid_frequencies_hz=(434000000,),
            dio_gpio_mappings=("DIO0:GPIO25", "DIO5:GPIO24"),
            antenna_type="parabolic",
            antenna_gain_db=25.0,
        )
        mock_application.get_assembly_config = AsyncMock(return_value=mock_result)
        exit_code = await _run_show_config(
            capture, mock_application, assembly_name="default", spi=None, ce=None, json_output=True, config_file=None
        )
        assert exit_code == 0
        parsed = json.loads(capture.getvalue())
        assert isinstance(parsed, dict)
        assert parsed["module_name"] == "lora_pi_434_868"
        assert parsed["device_name"] == "RFM95"

    def test_format_config_json_passthrough_non_allowlist_dataclass(self) -> None:
        """A non-allowlisted dataclass passes through _serialize unchanged.

        PLAN-30 FIX (Issue 5 / KNOWN_DEFECTs §33.4.13): _serialize() only
        serialises RadioInstanceConfig; any other dataclass falls through to
        ``return obj`` unchanged, so ``json.dumps`` raises TypeError on it. This
        proves the opaque passthrough contract at the public entry point.
        """
        from dataclasses import dataclass

        from pi_lora.cli.config import _format_config_json

        @dataclass
        class _UnlistedDataclass:
            secret: str = "leak"

        with pytest.raises(TypeError):
            _format_config_json(_UnlistedDataclass())


class TestShowConfigCustomConfig:
    """Tests for custom config file option."""

    @pytest.mark.asyncio
    async def test_show_config_with_custom_config(self) -> None:
        """Verify show-config --config loads custom config."""
        capture = io.StringIO()
        mock_application = MagicMock()
        mock_result = MagicMock()
        mock_result.module_name = "test_module"
        mock_result.spi_device_id = 0
        mock_result.ce_number = 0
        mock_result.device_name = "RFM95"
        mock_application.get_assembly_config = AsyncMock(return_value=[mock_result])
        exit_code = await _run_show_config(
            capture, mock_application, assembly_name="default", spi=None, ce=None, json_output=False, config_file="/path/to/config.yaml"
        )
        assert exit_code == 0
        call_kwargs = mock_application.get_assembly_config.call_args
        assert call_kwargs.kwargs.get("config_path") is not None


class TestShowConfigPathImportRemoved:
    """Phase 42: the redundant local ``from pathlib import Path`` was removed
    from ``show_config_impl``; the module-level import still covers it."""

    @pytest.mark.asyncio
    async def test_show_config_impl_runs_with_custom_config(self) -> None:
        """show_config_impl must resolve a custom config path after removal."""
        capture = io.StringIO()
        mock_application = MagicMock()
        mock_result = MagicMock()
        mock_result.module_name = "test_module"
        mock_result.spi_device_id = 0
        mock_result.ce_number = 0
        mock_result.device_name = "RFM95"
        mock_application.get_assembly_config = AsyncMock(return_value=[mock_result])
        exit_code = await _run_show_config(
            capture, mock_application, assembly_name="default", spi=None, ce=None, json_output=False, config_file="/path/to/config.yaml"
        )
        assert exit_code == 0
        assert "RFM95" in capture.getvalue()
        call_kwargs = mock_application.get_assembly_config.call_args
        assert call_kwargs.kwargs.get("config_path") is not None


class TestEnsureLoggedRemoved:
    """Fix #2.17: ``_ensure_logged`` was removed from the CLI modules."""

    def test_ensure_logged_absent_from_config(self) -> None:
        """``pi_lora.cli.config`` must no longer expose ``_ensure_logged``."""
        import pi_lora.cli.config as _cfg

        assert not hasattr(_cfg, "_ensure_logged")
        assert "_ensure_logged" not in _cfg.__dict__

    def test_public_commands_use_typer_defaults(self) -> None:
        """The consolidated public commands use typer.Argument/Option defaults."""
        import inspect

        for fn in (list_assemblies, show_config):
            sig = inspect.signature(fn)
            typer_defaults: list[Any] = [
                param.default
                for param in sig.parameters.values()
                if param.default is not inspect._empty
            ]
            assert typer_defaults, (
                f"{fn.__name__} must have typer annotations, not plain defaults"
            )
            assert any(
                type(d).__name__ not in {"bool", "NoneType"}
                for d in typer_defaults
            ), (
                f"{fn.__name__} defaults must include typer objects, not plain values"
            )


class TestSerializeNoneGuard:
    """PLAN-35 FIX (Issue 4 / KNOWN_DEFECTs §5.22): _format_config_json / _serialize
    guards test_invalid_frequencies_hz and dio_gpio_mappings against None, returning
    [] instead of crashing with TypeError (list(None)). These are sync tests calling
    _format_config_json directly, mirroring the existing passthrough test style."""

    def test_none_frequencies(self) -> None:
        """test_invalid_frequencies_hz=None serialises to []; mappings unchanged."""
        from pi_lora.cli.config import _format_config_json

        cfg = RadioInstanceConfig(
            module_name="lora_pi_434_868",
            spi_device_id=0,
            ce_number=0,
            device_name="RFM95",
            min_radio_freq_hz=868000000,
            max_radio_freq_hz=915000000,
            osc_freq_hz=32000000,
            family_name="RFM9X",
            test_invalid_frequencies_hz=None,
            dio_gpio_mappings=("DIO0:WPi6",),
            antenna_type=None,
            antenna_gain_db=None,
        )
        parsed = json.loads(_format_config_json(cfg))
        assert parsed["test_invalid_frequencies_hz"] == []
        assert parsed["dio_gpio_mappings"] == ["DIO0:WPi6"]

    def test_none_mappings(self) -> None:
        """dio_gpio_mappings=None serialises to []; frequencies unchanged."""
        from pi_lora.cli.config import _format_config_json

        cfg = RadioInstanceConfig(
            module_name="lora_pi_434_868",
            spi_device_id=0,
            ce_number=0,
            device_name="RFM95",
            min_radio_freq_hz=868000000,
            max_radio_freq_hz=915000000,
            osc_freq_hz=32000000,
            family_name="RFM9X",
            test_invalid_frequencies_hz=(434000000,),
            dio_gpio_mappings=None,
            antenna_type=None,
            antenna_gain_db=None,
        )
        parsed = json.loads(_format_config_json(cfg))
        assert parsed["test_invalid_frequencies_hz"] == [434000000]
        assert parsed["dio_gpio_mappings"] == []

    def test_none_both(self) -> None:
        """Both None serialises to [] for both fields (pre-fix would raise TypeError)."""
        from pi_lora.cli.config import _format_config_json

        cfg = RadioInstanceConfig(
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
        )
        parsed = json.loads(_format_config_json(cfg))
        assert parsed["test_invalid_frequencies_hz"] == []
        assert parsed["dio_gpio_mappings"] == []

    def test_non_none_regression(self) -> None:
        """Non-None inputs serialise to lists unchanged (regression baseline)."""
        from pi_lora.cli.config import _format_config_json

        cfg = RadioInstanceConfig(
            module_name="lora_pi_434_868",
            spi_device_id=0,
            ce_number=0,
            device_name="RFM95",
            min_radio_freq_hz=868000000,
            max_radio_freq_hz=915000000,
            osc_freq_hz=32000000,
            family_name="RFM9X",
            test_invalid_frequencies_hz=(434000000,),
            dio_gpio_mappings=("DIO0:GPIO25",),
            antenna_type="parabolic",
            antenna_gain_db=25.0,
        )
        parsed = json.loads(_format_config_json(cfg))
        assert parsed["test_invalid_frequencies_hz"] == [434000000]
        assert parsed["dio_gpio_mappings"] == ["DIO0:GPIO25"]


if __name__ == "__main__":
    exit_code = pytest.main([__file__, "-v"])
    sys.exit(exit_code)
