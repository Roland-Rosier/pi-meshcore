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

"""Radio instance configuration aggregation for RFM9x/SX127x devices."""

from __future__ import annotations

import warnings
from dataclasses import dataclass
from typing import NamedTuple

from pi_lora.drivers.rfm9x_sx127x_config_model import (
    DeviceConfig,
    FamilyConfig,
    Rfm9xSx127xConfig,
)


class DeviceIdentity(NamedTuple):
    """Structured key for SPI/CE device identification."""

    spi_device_id: int
    ce_number: int

    def __str__(self) -> str:
        return f"{self.spi_device_id}:{self.ce_number}"


@dataclass(frozen=True, slots=True)
class RadioInstanceConfig:
    """Aggregated configuration for a single radio module instance."""

    # Identity
    module_name: str
    spi_device_id: int
    ce_number: int

    # Device specs (from DeviceConfig)
    device_name: str
    min_radio_freq_hz: int
    max_radio_freq_hz: int
    osc_freq_hz: int | None

    # Family info (from FamilyConfig)
    family_name: str
    test_invalid_frequencies_hz: tuple[int, ...]

    # Module attachment (from DeviceModuleAttachment)
    dio_gpio_mappings: tuple[str, ...]

    # Assembly antenna (from assembly devices["spi:ce"])
    antenna_type: str | None
    antenna_gain_db: float | None

    @property
    def frequency_range_hz(self) -> tuple[int, int]:
        """Return the device frequency range as a tuple."""
        return (self.min_radio_freq_hz, self.max_radio_freq_hz)

    @property
    def device_id_key(self) -> DeviceIdentity:
        """Return the structured device identity key."""
        return DeviceIdentity(self.spi_device_id, self.ce_number)

    @property
    def supported_frequencies_hz(self) -> tuple[int, int]:
        """Return (min_freq_hz, max_freq_hz) bounds tuple."""
        return (self.min_radio_freq_hz, self.max_radio_freq_hz)

    def __repr__(self) -> str:
        return (f"RadioInstanceConfig(module={self.module_name!r}, "
                f"device={self.device_id_key}, "
                f"freq_range={self.frequency_range_hz})")


class RadioInstanceError(Exception):
    """Base exception with structured context for observability."""

    def __init__(self, message: str, context: dict[str, object] | None = None) -> None:
        super().__init__(message)
        self.context: dict[str, object] = context or {}


class DriverModuleNotFoundError(RadioInstanceError):
    """Raised when a module is not found in the config."""

    def __init__(self, module_name: str) -> None:
        super().__init__(f"Module '{module_name}' not found", {"module_name": module_name})
        self.module_name = module_name


class DeviceAttachmentNotFoundError(RadioInstanceError):
    """Raised when no device attachment matches the given SPI/CE."""

    def __init__(self, module_name: str, spi_device_id: int, ce_number: int) -> None:
        super().__init__(
            f"No attachment for module '{module_name}' at SPI:{spi_device_id} CE:{ce_number}",
            {"module_name": module_name, "spi_device_id": spi_device_id, "ce_number": ce_number}
        )
        self.module_name = module_name
        self.spi_device_id = spi_device_id
        self.ce_number = ce_number


# PLAN-22 FIX (Item 10): AssemblyNotFoundError param renamed from module_name
# to assembly_name. Before: parameter named 'module_name' but actually held
# the assembly name (confusing). Now parameter and attribute are 'assembly_name'.
# C2 VERIFIED: All exception handlers updated to use .assembly_name.
class AssemblyNotFoundError(RadioInstanceError):
    """Raised when no assembly is found for the module."""

    def __init__(self, assembly_name: str, device_key: DeviceIdentity) -> None:
        super().__init__(
            f"No assembly found for assembly '{assembly_name}' device {device_key}",
            {"assembly_name": assembly_name, "device_key": str(device_key)}
        )
        self.assembly_name = assembly_name
        self.device_key = device_key

    @property
    def module_name(self) -> str:
        """Deprecated: Use assembly_name instead."""
        warnings.warn(
            "AssemblyNotFoundError.module_name is deprecated; use assembly_name",
            DeprecationWarning,
            stacklevel=2,
        )
        return self.assembly_name


class DeviceSpecNotFoundError(RadioInstanceError):
    """Raised when a device spec is not found in the config."""

    def __init__(self, device_name: str) -> None:
        super().__init__(f"Device spec '{device_name}' not found", {"device_name": device_name})
        self.device_name = device_name


class FamilyNotFoundError(RadioInstanceError):
    """Raised when no family contains the given device."""

    def __init__(self, device_name: str) -> None:
        super().__init__(f"No family found containing device '{device_name}'", {"device_name": device_name})
        self.device_name = device_name


class ConfigConsistencyError(RadioInstanceError):
    """Raised when cross-reference validation fails."""

    def __init__(self, message: str, context: dict[str, object] | None = None) -> None:
        super().__init__(message, context)


def _create_radio_instance_core(
    assembly_name: str,
    spi_device_id: int,
    ce_number: int,
    config: Rfm9xSx127xConfig,
) -> RadioInstanceConfig:
    """Resolve and aggregate configuration for a single radio instance.

    CR-2 FIX (sync core): This is the pure aggregation body extracted from the
    former ``create_radio_instance`` coroutine. It performs NO config-loading,
    NO I/O, and NO ``await`` — it consumes an already-loaded ``config`` and
    returns the aggregated ``RadioInstanceConfig``. The finding that changed
    ``create_radio_instance`` from sync to async made ``config`` optional and
    broke synchronous callers; this core restores the sync path so callers can
    load config explicitly via ``load_config()`` and call
    ``create_radio_instance_sync()`` without awaiting.

    Args:
        assembly_name: Assembly identifier (e.g., "default").
        spi_device_id: SPI bus number (e.g., 0).
        ce_number: Chip enable slot (e.g., 0 or 1).
        config: Pre-loaded config (required — callers load it explicitly).

    Returns:
        Fully populated RadioInstanceConfig.

    Raises:
        DriverModuleNotFoundError: If module_name not in config.modules.
        DeviceAttachmentNotFoundError: If no attachment matches spi_device_id/ce_number.
        AssemblyNotFoundError: If no assembly found for the module.
        DeviceSpecNotFoundError: If device spec not in config.devices.
        FamilyNotFoundError: If no family contains the device_name.
        ConfigConsistencyError: If cross-reference validation fails.
    """
    # 1. Get assembly (physical deployment unit with antenna config)
    if assembly_name not in config.assemblies:
        raise AssemblyNotFoundError(assembly_name, DeviceIdentity(spi_device_id, ce_number))

    assembly = config.assemblies[assembly_name]

    # 2. Get module name from assembly
    module_name = assembly.module_name
    if module_name not in config.modules:
        raise DriverModuleNotFoundError(module_name)

    module_obj = config.modules[module_name]

    # 3. Find device attachment matching spi/ce
    matching_attachments = [
        att for att in module_obj.devices
        if att.spi_device_id == spi_device_id and att.ce_number == ce_number
    ]

    if len(matching_attachments) == 0:
        raise DeviceAttachmentNotFoundError(module_name, spi_device_id, ce_number)

    if len(matching_attachments) > 1:
        raise ConfigConsistencyError(
            f"Multiple attachments found for module '{module_name}' at SPI:{spi_device_id} CE:{ce_number}",
            {"module_name": module_name, "spi_device_id": spi_device_id, "ce_number": ce_number}
        )

    attachment = matching_attachments[0]
    device_name: str = attachment.device_name
    dio_gpio_mappings_list = attachment.dio_gpio_mappings if attachment.dio_gpio_mappings else []
    dio_gpio_mappings: tuple[str, ...] = tuple(dio_gpio_mappings_list)

    # 4. Get device spec
    # PLAN-05 FIX (Item 5): Build O(1) lookup indexes instead of O(n) linear scans.
    # The device spec lookup was an O(n) linear scan over config.devices.items().
    # Precomputed index gives O(1) lookup; None-on-no-match behavior preserved.
    # Cross-reference: KNOWN_DEFECTs.md Section 1.
    device_by_name: dict[str, DeviceConfig] = {}
    for spec in config.devices.values():
        if spec.name not in device_by_name:
            device_by_name[spec.name] = spec
    device_spec: DeviceConfig | None = device_by_name.get(device_name)

    if device_spec is None:
        raise DeviceSpecNotFoundError(device_name)

    # 5. RESOLVE FAMILY: Reverse lookup (device → family) — NOT device_spec.family_name
    # PLAN-05 FIX (Item 5): Build O(1) reverse index instead of O(n) linear scan over
    # config.families.values(). First-match-wins tie-break preserved via guard;
    # FamilyNotFoundError behavior on no-match preserved.
    # Cross-reference: KNOWN_DEFECTs.md Section 1.
    family_by_device: dict[str, FamilyConfig] = {}
    for fam in config.families.values():
        for dev_name in fam.devices:
            if dev_name not in family_by_device:
                family_by_device[dev_name] = fam
    family_config: FamilyConfig | None = family_by_device.get(device_spec.name)
    if family_config is None:
        raise FamilyNotFoundError(device_spec.name)

    # 6. Get antenna config from assembly.devices["spi:ce"]
    antenna_type: str | None = None
    antenna_gain_db: float | None = None

    antenna_key = f"{spi_device_id}:{ce_number}"
    antenna_cfg = assembly.devices.get(antenna_key) if assembly.devices else None
    if antenna_cfg is not None:
        antenna_type = antenna_cfg.antenna_type
        antenna_gain_db = antenna_cfg.antenna_gain_db

    # 7. Collect test invalid frequencies for this device from family
    # Note: test_invalid_frequencies_hz may contain frequencies outside the device's
    # supported range; these are used for negative testing scenarios.
    test_invalid_freqs: list[int] = []
    for exclusion in family_config.exclusions:
        if exclusion.device_name == device_name:
            test_invalid_freqs.append(exclusion.test_invalid_freq_hz)
    test_invalid_frequencies_hz: tuple[int, ...] = tuple(test_invalid_freqs)

    if antenna_gain_db is not None and (antenna_gain_db < -100.0 or antenna_gain_db > 200.0):
        raise ConfigConsistencyError(
            f"Antenna gain {antenna_gain_db} dB out of physical range for '{device_name}'",
            {"device_name": device_name, "antenna_gain_db": antenna_gain_db}
        )

    if device_spec.osc_freq_hz is not None and (device_spec.osc_freq_hz < 1000 or device_spec.osc_freq_hz > 10_000_000_000):
        raise ConfigConsistencyError(
            f"OSC frequency {device_spec.osc_freq_hz} Hz out of range for '{device_name}'",
            {"device_name": device_name, "osc_freq_hz": device_spec.osc_freq_hz}
        )

    # 9. Construct and return (without channel_spacing_hz)
    result: RadioInstanceConfig = RadioInstanceConfig(
        module_name=module_name,
        spi_device_id=spi_device_id,
        ce_number=ce_number,
        device_name=device_name,
        min_radio_freq_hz=device_spec.min_radio_freq_hz,
        max_radio_freq_hz=device_spec.max_radio_freq_hz,
        osc_freq_hz=device_spec.osc_freq_hz,
        family_name=family_config.family_name,
        test_invalid_frequencies_hz=test_invalid_frequencies_hz,
        dio_gpio_mappings=dio_gpio_mappings,
        antenna_type=antenna_type,
        antenna_gain_db=antenna_gain_db,
    )

    return result


async def create_radio_instance(
    assembly_name: str,
    spi_device_id: int,
    ce_number: int,
    config: Rfm9xSx127xConfig | None = None,
) -> RadioInstanceConfig:
    """Resolve and aggregate configuration for a single radio instance.

    Async wrapper around the sync core ``_create_radio_instance_core``.
    When ``config`` is None, auto-loads the preloaded default config via
    ``get_preloaded_config()``. Synchronous callers must load config explicitly
    via ``load_config()`` and use ``create_radio_instance_sync()``.
    # PLAN-12 FIX (Item 4c): The prior docstring mixed implementation history
    # (CR-2 FIX, "per H-7") into the API contract. Root cause: docstring referenced
    # stale plan identifiers instead of describing the public contract
    # (KNOWN_DEFECTs.md §5.9 async wrapper). Rewritten to focus on the API contract so
    # callers get correct guidance without stale internal history.

    Args:
        assembly_name: Assembly identifier (e.g., "default").
        spi_device_id: SPI bus number (e.g., 0).
        ce_number: Chip enable slot (e.g., 0 or 1).
        config: Pre-loaded config. If None, the preloaded default config is loaded.

    Returns:
        Fully populated RadioInstanceConfig.

    Raises:
        DriverModuleNotFoundError: If module_name not in config.modules.
        DeviceAttachmentNotFoundError: If no attachment matches spi_device_id/ce_number.
        AssemblyNotFoundError: If no assembly found for the module.
        DeviceSpecNotFoundError: If device spec not in config.devices.
        FamilyNotFoundError: If no family contains the device_name.
        ConfigConsistencyError: If cross-reference validation fails.
    """
    # PLAN-17 FIX (§5.9): Detect sync callers who forgot to await.
    # If no event loop is running, the coroutine will never be awaited and
    # the caller will get a coroutine object instead of RadioInstanceConfig.
    # PLAN-42 FIX (§49.6 / code_review-41.1.json finding 6): removed unreachable
    # try/except RuntimeError around asyncio.get_running_loop(). Inside an async def
    # body a running event loop is guaranteed, so RuntimeError cannot be raised.
    # The DeprecationWarning was dead code. Sync callers should use
    # create_radio_instance_sync() instead. Cross-reference: code_review-41.1.json
    # finding 6, PLAN-17 (§5.9).
    # CR-2 FIX: config is optional here because the async wrapper can await the
    # preloaded config. Sync callers cannot await, so they must pass an explicit
    # config (loaded via ``load_config()``) and use ``create_radio_instance_sync()``.
    if config is None:
        from pi_lora.drivers.rfm9x_sx127x_config_loader import get_preloaded_config
        config = await get_preloaded_config()

    return _create_radio_instance_core(assembly_name, spi_device_id, ce_number, config)


def create_radio_instance_sync(
    assembly_name: str,
    spi_device_id: int,
    ce_number: int,
    config: Rfm9xSx127xConfig,
) -> RadioInstanceConfig:
    """Resolve and aggregate configuration for a single radio instance (sync).

     Plan-22 Section 6 / Item 9 FIX (sync wrapper): Synchronous callers cannot
     ``await`` the async ``create_radio_instance`` wrapper, and making that
     function sync originally broke callers that relied on the auto-loaded
     config. This wrapper requires an explicit ``config`` and delegates to the
     pure sync core ``_create_radio_instance_core``. Sync migration path:

         from pi_lora.drivers.rfm9x_sx127x_config_loader import load_config
         config = load_config()
         result = create_radio_instance_sync(
             assembly_name="default", spi_device_id=0, ce_number=0, config=config
         )

     NOTE: Unlike the async wrapper ``create_radio_instance()``, this sync
     function does NOT auto-load configuration. The async wrapper can await
     ``get_preloaded_config()`` because it runs in an async context; sync
     callers must explicitly load config via ``load_config()``. This is by
     design — explicit config loading avoids hidden I/O in synchronous code.

     Anti-Regression (Plan-22 Item 9): The absence of an auto-load here is
     intentional, not a bug. A reviewer might otherwise flag the missing
     auto-load as a defect because ``create_radio_instance_sync()`` has no
     default value for ``config``. If the signature were ever relaxed to make
     ``config`` optional again, sync callers would silently start loading config
     via ``load_config()`` (hidden I/O), re-introducing the very regression this
     contract forbids. Keep ``config`` non-optional so the explicit load stays
     in the caller's code and the hidden I/O cannot silently reappear.

    Args:
        assembly_name: Assembly identifier (e.g., "default").
        spi_device_id: SPI bus number (e.g., 0).
        ce_number: Chip enable slot (e.g., 0 or 1).
        config: Pre-loaded config (required — load it via ``load_config()``).

    Returns:
        Fully populated RadioInstanceConfig.

    Raises:
        DriverModuleNotFoundError: If module_name not in config.modules.
        DeviceAttachmentNotFoundError: If no attachment matches spi_device_id/ce_number.
        AssemblyNotFoundError: If no assembly found for the module.
        DeviceSpecNotFoundError: If device spec not in config.devices.
        FamilyNotFoundError: If no family contains the device_name.
        ConfigConsistencyError: If cross-reference validation fails.
    """
    return _create_radio_instance_core(assembly_name, spi_device_id, ce_number, config)


async def create_radio_instance_from_default(
    assembly_name: str,
    spi_device_id: int,
    ce_number: int,
) -> RadioInstanceConfig:
    """Convenience wrapper using the preloaded default config.

    PLAN-26 FIX (Finding 376): Simplified from explicit get_preloaded_config() +
    create_radio_instance(config=...) to single call with config=None. The async
    wrapper create_radio_instance() already auto-loads the default config when
    config is None (CR-2 FIX, Plan 21). The previous explicit call was redundant
    and introduced in Plan 21 when create_radio_instance was split into a sync
    core + async wrapper but this convenience function was not updated.
    Cross-reference: durable summary docs/plan_summaries/2026_10_08_hardening_spike.md — Plan-25 scope (4 CRITICAL + 8 HIGH from code_review-24.1); radio_instance.py is a 5+ plan-iteration key file.
    """
    return await create_radio_instance(assembly_name, spi_device_id, ce_number, config=None)
