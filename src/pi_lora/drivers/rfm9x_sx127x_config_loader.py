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

"""Configuration loader for RFM9x/SX127x device configurations."""

from __future__ import annotations

import importlib.resources
from pathlib import Path

# PLAN-23 FIX (Issue 3 / KNOWN_DEFECTs §34.3.1, §34.3.2): add ValidationError import for docstring contract. Without it, any except ValidationError would fail with NameError.
from pydantic import ValidationError  # noqa: F401 (referenced only in docstrings)
from ruamel.yaml import YAML

from pi_lora.drivers.rfm9x_sx127x_config_model import (
    Rfm9xSx127xConfig,
    Rfm9xSx127xFamilyConfig,
)
from pi_lora.framework.lazy_async_lock import LazyAsyncLock

# PLAN-22 FIX (Item 1): Anti-regression guard at the import site.
# Fix rationale: the explicit `import importlib.resources` guarantees that the
# `resources` submodule is bound, so `importlib.resources.files()` (called in
# _resolve_default_path()) is always available.
# Why the issue could regress: a bare `import importlib` does NOT bind the
# `resources` submodule; relying on implicit submodule import is fragile — a
# reviewer could remove the explicit import and the `importlib.resources.files()`
# call would fail. This explicit import protects against that regression.
# Cross-reference: Plan-22 Section 6, Anti-Regression Documentation for Item 1.

# Default config resource path as configuration string (not magic).
_DEFAULT_CONFIG_RESOURCE: str = "pi_lora.drivers.configs:rfm9x_sx127x_config.yaml"

# CONFIG LOCK: LazyAsyncLock wraps aiologic.Lock with a persisted holder guard.
# Rationale:
# - LazyAsyncLock handles the aiologic import internally and creates exactly
#   ONE aiologic.Lock per instance (see framework/lazy_async_lock.py)
# - No sentinel object → no sentinel race possible
# - Single code path in get_preloaded_config() — no init/else branches
# - aiologic import is deferred to the async coroutine, so the sync
#   load_config/load_family_config paths never import aiologic at import time
_config_lock: LazyAsyncLock = LazyAsyncLock()
_config_cache: Rfm9xSx127xConfig | None = None


def _resolve_default_path() -> Path:
    """Resolve the default config path via importlib.resources from package data.

    Returns:
        The resolved Path to the default configuration YAML file.
    """
    pkg_name: str = _DEFAULT_CONFIG_RESOURCE.split(":")[0]
    resource_name: str = _DEFAULT_CONFIG_RESOURCE.split(":")[1]
    return Path(str(
        importlib.resources.files(pkg_name).joinpath(resource_name)
    ))


# PLAN-18 FIX (§5.7): Add force_reload parameter for API symmetry with get_preloaded_config.
# load_config always reads from disk (no cache), so force_reload is accepted but ignored.
# Prevents TypeError for callers passing force_reload=True. Cross-reference: KNOWN_DEFECTs §5.7.
def load_config(
    config_path: Path | None = None,
    config_name: str | None = None,
    force_reload: bool = False,  # Accepted for API symmetry with get_preloaded_config; ignored since load_config always reads from disk
) -> Rfm9xSx127xConfig:
    """Load and validate a full RFM9x/SX127x configuration.

    Args:
        config_path: Explicit YAML file path. Defaults to the built-in default.
        config_name: Name key to look up in the YAML (e.g., "devices", "families").
        force_reload: Accepted for API symmetry with `get_preloaded_config`; ignored since `load_config` always reads from disk.

    Returns:
        Validated Rfm9xSx127xConfig instance.

    Raises:
        pydantic.ValidationError: If the configuration data fails Pydantic validation.
        FileNotFoundError: If the config file does not exist.
        ValueError: If config_name is provided but not found in YAML.
    """
    path: Path = config_path or _resolve_default_path()
    if not path.exists():
        raise FileNotFoundError(f"Configuration file not found: {path}")

    yaml_instance: YAML = YAML(typ='rt')
    yaml_data: dict[str, object] = yaml_instance.load(path)
    if not isinstance(yaml_data, dict):
        raise ValueError("YAML root must be a mapping (dict).")

    config: Rfm9xSx127xConfig = Rfm9xSx127xConfig.model_validate(yaml_data)

    if config_name is not None:
        key_map: dict[str, object] = {
            "devices": config.devices,
            "families": config.families,
            "modules": config.modules,
            # Plan-17 / H-16-4: assemblies was validated here but had no explicit
            # handling branch, so it fell through to the families return and
            # populated families instead of assemblies. Added below.
            "assemblies": config.assemblies,
        }
        if config_name not in key_map:
            raise ValueError(
                f"config_name '{config_name}' not recognized. "
                f"Valid keys: {list(key_map.keys())}"
            )
        if config_name == "devices":
            return Rfm9xSx127xConfig(devices=config.devices)
        if config_name == "modules":
            return Rfm9xSx127xConfig(modules=config.modules)
        # Plan-17 / H-16-4: explicit assemblies branch mirroring devices/modules.
        # Previously missing; fell through to families (wrong section populated).
        if config_name == "assemblies":
            return Rfm9xSx127xConfig(assemblies=config.assemblies)
        return Rfm9xSx127xConfig(families=config.families)

    return config


def load_family_config(
    config_path: Path | None = None,
) -> Rfm9xSx127xFamilyConfig:
    """Load and validate a family-only configuration.

    Args:
        config_path: Explicit YAML file path. Defaults to the built-in default.

    Returns:
        Validated Rfm9xSx127xFamilyConfig instance.

    Raises:
        pydantic.ValidationError: If the configuration data fails Pydantic validation.
        FileNotFoundError: If the config file does not exist.
    """
    path: Path = config_path or _resolve_default_path()
    if not path.exists():
        raise FileNotFoundError(f"Configuration file not found: {path}")

    yaml_instance: YAML = YAML(typ='rt')
    yaml_data: dict[str, object] = yaml_instance.load(path)
    if "families" not in yaml_data:
        raise ValueError("YAML data missing 'families' key.")

    family_data: dict[str, object] = {"families": yaml_data["families"]}
    config: Rfm9xSx127xFamilyConfig = Rfm9xSx127xFamilyConfig.model_validate(family_data)

    return config


async def get_preloaded_config(
    force_reload: bool = False,
    config_path: Path | None = None,
) -> Rfm9xSx127xConfig:
    """Return the pre-loaded default configuration with lazy singleton support.

    This coroutine guards the singleton cache with an ``aiologic.Lock`` so the
    first load is performed safely under concurrency.

    Args:
        force_reload: If True, forces re-reading from disk regardless of cache.
        config_path: If provided, bypasses cache and loads from this path.

    Returns:
        A validated Rfm9xSx127xConfig instance.

    .. note::
        The sync ``load_config()`` always reads from disk and does not use the
        internal cache. This async coroutine caches the default config on first
        load; use ``force_reload=True`` to bypass the cache and refresh from disk.
        When ``config_path`` is provided, the loaded configuration updates the
        internal cache so subsequent calls without ``config_path`` return the
        freshly loaded config.
    """
    global _config_cache

    # NOT a double-lock. LazyAsyncLock.acquire() returns the underlying aiologic.Lock
    # WITHOUT acquiring it; the actual acquisition happens here in `async with config_lock:`.
    # This is the correct pattern from Plan 29. It replaced the buggy version that used
    # __aenter__/__aexit__ on the holder lock, which DID deadlock by acquiring the holder.
    # Identical pattern: src/pi_lora/drivers/spi/locks.py:113-114.
    config_lock = await _config_lock.acquire()

    # SINGLE CODE PATH — no init/else branches, no sentinel race possible
    async with config_lock:
        # Fast-path: return cached default if no override requested
        if _config_cache is not None and not force_reload and config_path is None:
            return _config_cache

        # Determine config to load
        if config_path is not None:
            config = load_config(config_path=config_path)
        else:
            config = load_config()

        # Update cache if: force_reload requested OR cache empty OR config_path provided
        # PLAN-2 FIX (Cache Coherence): config_path loads now update _config_cache.
        # Previously, custom config_path bypassed cache (KNOWN_DEFECTs §3.1), causing
        # subsequent default loads to return stale data. Now any explicit config load
        # refreshes the singleton cache. Callers: Application uses own cache layer,
        # radio_instance uses no-args only. Safe to update globally.
        if force_reload or _config_cache is None or config_path is not None:
            _config_cache = config

        return config
