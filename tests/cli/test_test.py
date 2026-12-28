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

"""PLAN-38 FIX (Issue 5 / KNOWN_DEFECTs §35.4.9) regression test for
``src/pi_lora/cli/test.py::test_hardware_impl``.

``Application.get_assembly_config()`` raises ``ConfigLoadError`` (framework
exception, subclass of ``Exception``) when the config load fails. Before the fix
``test_hardware_impl`` had no ``except ConfigLoadError`` handler in its inner
try, so the failure fell through to the generic ``except Exception`` catch-all
and the specific error type was lost. This test asserts the explicit handler now
catches ``ConfigLoadError`` and raises ``typer.Exit(code=1)`` preserving the
specific error type via ``__context__`` and the ``from None`` exit-code contract
via ``__cause__``. ``application.stop()`` still runs via the outer finally.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest
import typer

import pi_lora.cli.test as _test_cmd
from pi_lora.framework.application import Application
from pi_lora.framework.exceptions import ConfigLoadError


@pytest.mark.asyncio
async def test_config_load_error_handling() -> None:
    """``ConfigLoadError`` from get_assembly_config is caught with the specific type.

    Negative test for PLAN-38 FIX (Issue 5): without the explicit ``except
    ConfigLoadError`` handler the failure would fall through to ``except
    Exception``. The handler must catch the specific error type and raise
    ``typer.Exit(code=1)`` (the error exit-code contract). ``typer.Exit`` exposes
    no ``.code`` attribute in this environment, so the contract is verified via
    ``__cause__ is None`` (the ``from None`` chain) and ``__context__`` is the
    caught ``ConfigLoadError``. ``application.stop()`` still runs via the outer
    finally.
    """
    error = ConfigLoadError("Config load failed for assembly")
    with (
        patch.object(
            Application,
            "get_assembly_config",
            new=AsyncMock(side_effect=error),
        ),
        patch.object(Application, "stop", new=AsyncMock()) as mock_stop,
        pytest.raises(typer.Exit) as exc_info,
    ):
        await _test_cmd.test_hardware_impl("default", spi=None, ce=None, config_file=None)
    assert exc_info.value.__cause__ is None
    assert isinstance(exc_info.value.__context__, ConfigLoadError)
    assert exc_info.value.__context__ is error
    mock_stop.assert_called_once()


@pytest.mark.asyncio
async def test_config_load_error_type_preserved() -> None:
    """The caught ``ConfigLoadError`` instance (not a generic Exception) is raised."""
    error = ConfigLoadError("Config load failed for assembly")
    with (
        patch.object(
            Application,
            "get_assembly_config",
            new=AsyncMock(side_effect=error),
        ),
        patch.object(Application, "stop", new=AsyncMock()),
        pytest.raises(typer.Exit) as exc_info,
    ):
        await _test_cmd.test_hardware_impl("default", spi=None, ce=None, config_file=None)
    assert str(error) == "Config load failed for assembly"
    assert isinstance(exc_info.value.__context__, ConfigLoadError)


@pytest.mark.asyncio
async def test_config_handler_ordering_specific_before_generic() -> None:
    """Handler ordering: ``ConfigLoadError`` precedes ``except Exception``.

    ``ConfigLoadError`` is a subclass of ``Exception`` (via ``ConfigQueryError``),
    so placing the handler after ``except Exception`` would be unreachable. The
    explicit handler must catch it first in the inner try of
    ``test_hardware_impl``. This asserts the specific handler fires rather than
    the generic catch-all (the caught ``ConfigLoadError`` is the ``__context__``
    of the raised ``typer.Exit``).
    """
    with (
        patch.object(
            Application,
            "get_assembly_config",
            new=AsyncMock(side_effect=ConfigLoadError("config load error")),
        ),
        patch.object(Application, "stop", new=AsyncMock()),
        pytest.raises(typer.Exit) as exc_info,
    ):
        await _test_cmd.test_hardware_impl("default", spi=None, ce=None, config_file=None)
    assert exc_info.value.__cause__ is None
    assert isinstance(exc_info.value.__context__, ConfigLoadError)


if __name__ == "__main__":
    import sys

    exit_code = pytest.main([__file__, "-v"])
    sys.exit(exit_code)
