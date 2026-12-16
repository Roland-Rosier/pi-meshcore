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

"""Tests for the RFM9x/SX127x config loader singleton cache and force_reload.

The loader exposes a module-level ``_config_cache`` that ``get_preloaded_config``
populates on first load and shares across concurrent calls. Any call with an
explicit ``config_path`` or ``force_reload=True`` updates the cache, so a
subsequent non-forced call returns the freshly loaded configuration instead of
the stale default. Module-level globals are read through the module object, never
through ``from``-imports, which would bind a stale value.
"""

import asyncio
from contextlib import suppress
from pathlib import Path

import pytest

import pi_lora.drivers.rfm9x_sx127x_config_loader as _loader
from pi_lora.drivers.rfm9x_sx127x_config_model import Rfm9xSx127xConfig


def _is_present(value: object) -> bool:
    """Return whether the module-level global was populated (not None)."""
    return value is not None


def _device_name(config: Rfm9xSx127xConfig, key: str) -> str:
    """Return the device name for the given key as a concrete string."""
    return str(config.devices[key].name)


def _make_custom_yaml(device_name: str) -> str:
    """Return a minimal valid RFM9x/SX127x YAML root with the given device name."""
    return (
        "devices:\n"
        f"  rfm95:\n"
        f"    name: \"{device_name}\"\n"
        "    min_radio_freq_hz: 868000000\n"
        "    max_radio_freq_hz: 915000000\n"
        "families:\n"
        "  rfm9x:\n"
        f"    family_name: \"{device_name}X\"\n"
        f"    devices:\n"
        f"      - \"{device_name}\"\n"
        "    exclusions:\n"
        f"      - device_name: \"{device_name}\"\n"
        "        test_invalid_freq_hz: 434000000\n"
        "modules:\n"
        "  lora_pi_434_868:\n"
        "    module_name: \"lora_pi_434_868\"\n"
        f"    devices:\n"
        f"      - device_name: \"{device_name}\"\n"
        "        spi_device_id: 0\n"
        "        ce_number: 0\n"
    )


@pytest.mark.asyncio
async def test_config_loader_force_reload_updates_cache() -> None:
    """force_reload=True with a path updates the module-level cache (Fix 4)."""
    _loader._config_cache = None

    custom_yaml: str = _make_custom_yaml("CUSTOM95")
    custom_path: Path = Path("/tmp/sandbox/config_loader_custom.yaml")
    with suppress(OSError):
        custom_path.write_text(custom_yaml)

    try:
        loaded = await _loader.get_preloaded_config(
            force_reload=True,
            config_path=custom_path,
        )
    finally:
        with suppress(OSError):
            custom_path.unlink()

    assert isinstance(loaded, Rfm9xSx127xConfig)
    assert _loader._config_cache is loaded
    assert _device_name(loaded, "rfm95") == "CUSTOM95"  # type: ignore[unreachable]


@pytest.mark.asyncio
async def test_config_loader_concurrent_import_race() -> None:
    """100 concurrent default loads share one cached object (singleton)."""
    _loader._config_cache = None

    results = await asyncio.gather(
        *(_loader.get_preloaded_config() for _ in range(100))
    )

    assert len(results) == 100
    for result in results:
        assert result is results[0]

    assert _is_present(_loader._config_lock)


@pytest.mark.asyncio
async def test_config_loader_single_shared_lock_guard() -> None:
    """100 concurrent loads fabricate exactly ONE real lock (Item 7).

    The module-level ``threading.Lock`` guard plus the double-checked lock inside
    the async holder serialises the one-time ``aiologic.Lock`` creation so, even
    under a 100-way race, exactly one real lock is fabricated and the cached
    config remains a singleton.
    """
    import aiologic

    _loader._config_cache = None
    _loader._config_lock._lock = None  # force a fresh aiologic.Lock creation

    _lock_creations: list[int] = []
    _real_lock_cls: type = aiologic.Lock

    def _counting_lock() -> object:
        _lock_creations.append(1)
        return _real_lock_cls()

    _original_lock_cls: type = aiologic.Lock
    aiologic.Lock = _counting_lock  # type: ignore[assignment]

    try:
        results = await asyncio.gather(
            *(_loader.get_preloaded_config() for _ in range(100))
        )

        assert len(results) == 100
        for result in results:
            assert result is results[0]

        assert len(_lock_creations) == 1
        assert _loader._config_lock is not None
    finally:
        aiologic.Lock = _original_lock_cls  # type: ignore[assignment]


@pytest.mark.asyncio
async def test_config_loader_full_lifecycle() -> None:
    """Default load, force-reload custom, then non-force returns custom (Fix 4)."""
    _original_cache = _loader._config_cache
    _loader._config_cache = None

    try:
        first = await _loader.get_preloaded_config()
        assert isinstance(first, Rfm9xSx127xConfig)
        assert _device_name(first, "rfm95") == "RFM95"

        custom_yaml: str = _make_custom_yaml("CUSTOM95")
        custom_path: Path = Path("/tmp/sandbox/config_loader_custom.yaml")
        with suppress(OSError):
            custom_path.write_text(custom_yaml)

        try:
            second = await _loader.get_preloaded_config(
                force_reload=True,
                config_path=custom_path,
            )
        finally:
            with suppress(OSError):
                custom_path.unlink()

        third = await _loader.get_preloaded_config()

        assert third is second
        assert third != first
        assert _device_name(third, "rfm95") == "CUSTOM95"
    finally:
        _loader._config_cache = _original_cache


@pytest.mark.asyncio
async def test_config_loader_config_path_updates_cache() -> None:
    """config_path load (without force_reload) updates module-level cache.

    This tests the fix for KNOWN_DEFECTs §3.1: previously a custom config_path
    would not update _config_cache, causing subsequent default loads to return
    stale data. Now any explicit config_path load refreshes the singleton cache.
    """
    from contextlib import suppress
    from pathlib import Path

    import pi_lora.drivers.rfm9x_sx127x_config_loader as _loader

    _original_cache = _loader._config_cache
    _loader._config_cache = None

    try:
        # 1. Load default config (populates cache)
        first = await _loader.get_preloaded_config()
        assert isinstance(first, Rfm9xSx127xConfig)
        assert _device_name(first, "rfm95") == "RFM95"

        # 2. Load custom config via config_path (WITHOUT force_reload)
        custom_yaml: str = _make_custom_yaml("CUSTOM95")
        custom_path: Path = Path("/tmp/sandbox/config_loader_custom.yaml")
        with suppress(OSError):
            custom_path.write_text(custom_yaml)

        try:
            second = await _loader.get_preloaded_config(config_path=custom_path)
        finally:
            with suppress(OSError):
                custom_path.unlink()

        # 3. Load default again (no args) — should return custom, not stale default
        third = await _loader.get_preloaded_config()

        # Cache should now hold the custom config
        assert third is second
        assert third != first
        assert _device_name(third, "rfm95") == "CUSTOM95"
        assert _loader._config_cache is second
    finally:
        _loader._config_cache = _original_cache


def test_config_loader_sync_import() -> None:
    """``load_config()`` works in pure sync context (no running event loop).

    H-7: the async coroutine's ``asyncio.Lock()`` guard is lazily created inside
    the event loop, so importing the module and calling the sync ``load_config()``
    here never raises ``RuntimeError: no running event loop``.
    """
    assert _loader is not None
    config: Rfm9xSx127xConfig = _loader.load_config()
    assert isinstance(config, Rfm9xSx127xConfig)
    assert _device_name(config, "rfm95") == "RFM95"


def test_config_loader_importlib_resources_default_path() -> None:
    """``importlib.resources`` import resolves the default config path (Fix 1).

    Verifies the explicit ``importlib.resources`` submodule import succeeds and
    that ``_resolve_default_path()`` resolves the built-in default resource
    (``pi_lora.drivers.configs:rfm9x_sx127x_config.yaml``) to an existing file
    that loads to the expected device name for ``rfm95`` == ``RFM95``.
    """
    import importlib.resources  # noqa: F401  (explicit import required)

    resolved: Path = _loader._resolve_default_path()
    assert isinstance(resolved, Path)
    assert resolved.exists()

    config: Rfm9xSx127xConfig = _loader.load_config()
    assert isinstance(config, Rfm9xSx127xConfig)
    assert _device_name(config, "rfm95") == "RFM95"


def test_config_loader_invalid_config_raises_validation_error() -> None:
    """Invalid config raises pydantic.ValidationError (Issue 3 / KNOWN_DEFECTs §34.3.1).

    A dict with a non-positive frequency violates the DeviceConfig ``gt=0`` bound,
    so ``model_validate`` raises ``ValidationError``. The loader import of
    ``ValidationError`` must be present so this catch is not a ``NameError``.
    """
    from pydantic import ValidationError

    invalid_yaml: str = (
        "devices:\n"
        "  rfm95:\n"
        "    name: \"rfm95\"\n"
        "    min_radio_freq_hz: 0\n"
        "    max_radio_freq_hz: 915000000\n"
        "families:\n"
        "  rfm9x:\n"
        "    family_name: \"rfm9x\"\n"
        "    devices:\n"
        "      - \"rfm95\"\n"
        "    exclusions:\n"
        "      - device_name: \"rfm95\"\n"
        "        test_invalid_freq_hz: 434000000\n"
        "modules:\n"
        "  lora_pi_434_868:\n"
        "    module_name: \"lora_pi_434_868\"\n"
        "    devices:\n"
        "      - device_name: \"rfm95\"\n"
        "        spi_device_id: 0\n"
        "        ce_number: 0\n"
    )
    invalid_path: Path = Path("/tmp/sandbox/config_loader_invalid.yaml")
    with suppress(OSError):
        invalid_path.write_text(invalid_yaml)

    try:
        with pytest.raises(ValidationError):
            _loader.load_config(config_path=invalid_path)
    finally:
        with suppress(OSError):
            invalid_path.unlink()
