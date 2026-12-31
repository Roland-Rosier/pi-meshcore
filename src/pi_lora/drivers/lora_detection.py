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

import logging
from dataclasses import dataclass
from types import TracebackType
from typing import Any, Literal

logger = logging.getLogger(__name__)

# PLAN-16 FIX (§46.1.2): Removed sys.path manipulation. The absolute import
# works via editable install (pip install -e . / uv pip install -e .); the
# sys.path hack + print() was a temporary workaround that polluted test
# output (import-time side effect). Cross-reference: docs/patterns/cli_async_patterns.md.
from pi_lora.drivers.lora_module import LoRaModule, LoRaModuleTypes


def _normalise_expected_type(raw_value: str | None) -> Literal["rfm95w", "rfm98w", "none"] | None:
    """Normalise a raw user-supplied module type string to its canonical form.

    Accepts case-insensitive aliases:
      - rfm95w, sx1276  → "rfm95w"
      - rfm98w, sx1278  → "rfm98w"
      - none            → "none"
    """
    if raw_value is None:
        return None
    canonical = raw_value.strip().lower()
    if canonical in ("rfm95w", "sx1276"):
        return "rfm95w"
    if canonical in ("rfm98w", "sx1278"):
        return "rfm98w"
    if canonical == "none":
        return "none"
    raise ValueError(
        f"Unsupported module type '{raw_value}'. Expected one of: rfm95w, sx1276, rfm98w, sx1278, none."
    )


@dataclass
class LoRaModuleConfig:
    """Configuration describing expected LoRa modules on CE lines.

    This class allows a user to describe what they expect to be attached
    to each CE line on the SPI bus. The LoRaModuleDetector can then
    validate this configuration against actual hardware detection results.
    """

    ce0_expected_module_type: Literal["rfm95w", "rfm98w", "none", "sx1276", "sx1278"] | None = None
    ce1_expected_module_type: Literal["rfm95w", "rfm98w", "none", "sx1276", "sx1278"] | None = None

    def __post_init__(self) -> None:
        """Validate that at least one CE line has a non-None expectation."""
        if self.ce0_expected_module_type is not None:
            self.ce0_expected_module_type = _normalise_expected_type(self.ce0_expected_module_type)
        if self.ce1_expected_module_type is not None:
            self.ce1_expected_module_type = _normalise_expected_type(self.ce1_expected_module_type)
        if self.ce0_expected_module_type is None and self.ce1_expected_module_type is None:
            raise ValueError("At least one CE line must have an expected module type specified.")


@dataclass
class ValidationResult:
    """Result of validating a configuration against detected hardware."""

    ce_pin: int
    passed: bool
    message: str
    expected_type: str | None
    detected_type: str | None


class LoRaModuleDetector:
    """Class to detect LoRa modules connected via SPI using LoRaModule class."""

    # Mapping from config module type to detected module type strings
    _MODULE_TYPE_MAP: dict[str, list[str]] = {
        "rfm95w": [
            "RFM95W (High-Band 868MHz / Semtech SX1276)",
            "RFM9XW/SX127X family series",
            "Multi-band - Likely RFM95W (High-Band 868MHz and/or Low-Band 433Mhz / Semtech SX1276)",
        ],
        "rfm98w": [
            "RFM98W (Low-Band 433Mhz / Semtech SX1278)",
            "RFM9XW/SX127X family series",
            "Multi-band - Likely RFM95W (High-Band 868MHz and/or Low-Band 433Mhz / Semtech SX1276)",
        ],
        "none": [
            "Unknown / Communication Error",
            "Unknown"
        ],
    }

    def __init__(self, ce_pins: list[int] | None = None):
        """
        Initialize LoRaModule instances for CE pins.

        :param ce_pins: List of CE pins (e.g., [0, 1])
        """
        if ce_pins is None:
            ce_pins = [0, 1]
        self.modules = [LoRaModule(ce_pin) for ce_pin in ce_pins]

    def __enter__(self) -> LoRaModuleDetector:
        # CR-37 FIX (see docs/plan_summaries/2026_10_08_hardening_spike.md).
        # LoRaModule.__init__ opens SPI devices (LoRaModule._initialize ->
        # self.spi_device.open(...)). The old detect_modules CLI never closed them,
        # relying on the unreliable __del__. Making LoRaModuleDetector a context manager
        # guarantees SPI.close() runs on exit even if detect_modules() raises. The
        # detection sequence itself (Init SPI -> Return status) stays strictly read-only;
        # closing happens only in __exit__ after detection completes.
        # Anti-regression: SPI devices must be deterministically closed — do not rely on __del__ alone.
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> None:
        # Best-effort SPI cleanup for every module. Log failures but don't raise.
        # Clear spi_device reference to prevent double-close in LoRaModule.__del__
        # (see docs/plan_summaries/2026_10_08_hardening_spike.md)
        for module in self.modules:
            spi_dev = module.spi_device
            if spi_dev is not None:
                # PLAN-8 FIX (§14.10): Replace hasattr with try/except (EAFP).
                # The hasattr check was a duck-typing guard for test doubles.
                # PLAN-32 FIX (§48.5 / known_defects §48.5): Catch only OSError.
                # spidev.close() raises OSError on OS-level failures; programming
                # errors (TypeError, RuntimeError, etc.) must propagate rather than be masked.
                # PLAN-41 FIX (§48.5 / known_defects §48.5): Anti-regression — this comment
                # block must stay above the try block; a comment between except clauses
                # visually breaks the try/except chain.
                try:
                    spi_dev.close()
                except AttributeError:
                    # Test double without close method — ignore
                    pass
                except OSError as e:
                    logger.warning(
                        "Failed to close SPI device for CE %s: %s", module.ce_pin, e
                    )
            module.spi_device = None  # Prevent double-close in LoRaModule.__del__

    def detect_modules(
        self,
        config: LoRaModuleConfig | None = None,
        extended: bool = False,
    ) -> list[dict[str, Any]]:
        """Detect LoRa modules connected to the CE pins using LoRaModule instances.

        If both CE0 and CE1 are detected, performs extended verification to determine
        if they are the same physical module.

        :param config: Optional user configuration for validation.
        :param extended: When True, run PLL lock test to distinguish RFM95W from RFM98W.
        :return: List of detection results with additional verification status when applicable
        """
        # First, run standard detection
        results: list[dict[str, Any]] = []

        for module in self.modules:
            result: dict[str, Any] = {
                "ce_pin": module.ce_pin,
                "module_type": module.module_type,
                "Silicon Revision": f"0x{module.silicon_revision:02X}" if module.silicon_revision is not None else "None detected",
                "extended_detection": False,
            }
            results.append(result)

        if extended:
            # Perform extended detection on family-type modules
            for module in self.modules:
                # if "RFM9XW/SX127X family series" in module.module_type or \
                if LoRaModuleTypes.RFM9XW_SX127X_FAMILY.value in module.module_type or \
                   "Multi-band" in module.module_type:
                    extended_result: Literal[
                        "RFM95W (High-Band 868MHz / Semtech SX1276)",
                        "RFM98W (Low-Band 433Mhz / Semtech SX1278)",
                        "Unknown",
                        "RFM9XW/SX127X family series",
                    ] | None = module._perform_extended_detection()
                    # if extended_result == "rfm95w":
                    if extended_result == LoRaModuleTypes.RFM95W_SX1276.value:
                        module.module_type = (
                            # "RFM95W (High-Band 868MHz / Semtech SX1276)"
                            LoRaModuleTypes.RFM95W_SX1276.value
                        )
                    # elif extended_result == "rfm98w":
                    elif extended_result == LoRaModuleTypes.RFM98W_SX1278.value:
                        module.module_type = (
                            # "RFM98W (Low-Band 433Mhz / Semtech SX1278)"
                            LoRaModuleTypes.RFM98W_SX1278.value
                        )
                    elif extended_result == LoRaModuleTypes.RFM9XW_SX127X_FAMILY.value:
                        module.module_type = (
                            # "RFM9XW/SX127X family series"
                            LoRaModuleTypes.RFM9XW_SX127X_FAMILY.value
                        )
                    elif extended_result == LoRaModuleTypes.UNKNOWN.value:
                        module.module_type = LoRaModuleTypes.UNKNOWN.value

            # Rebuild results after extended detection updated module types
            results = []
            for module in self.modules:
                result_rebuilt: dict[str, Any] = {
                    "ce_pin": module.ce_pin,
                    "module_type": module.module_type,
                    "Silicon Revision": (
                        f"0x{module.silicon_revision:02X}"
                        if module.silicon_revision is not None
                        else "None detected"
                    ),
                    "extended_detection": True,
                }
                results.append(result_rebuilt)

        # Check if both CE0 and CE1 have modules attached before running extended detection
        ce0_result: dict[str, Any] | None = None
        ce1_result: dict[str, Any] | None = None

        for result in results:
            if result["ce_pin"] == 0:
                ce0_result = result
            elif result["ce_pin"] == 1:
                ce1_result = result

        # Only run extended detection if both CE pins have detected modules
        if ce0_result is not None and ce1_result is not None:
            # Check if this module is RFM95W or RFM98W (to determine frequency)

            if ce0_result["module_type"] == "RFM95W (High-Band 868MHz / Semtech SX1276)":
                pass
            elif "RFM9XW/SX127X family series" in ce0_result["module_type"] or "Multi-band" in ce0_result["module_type"]:
                # For multi-band, assume RFM95W for CE0 as default
                pass

            if ce1_result["module_type"] == "RFM95W (High-Band 868MHz / Semtech SX1276)":
                pass
            elif "RFM9XW/SX127X family series" in ce1_result["module_type"] or "Multi-band" in ce1_result["module_type"]:
                # For multi-band, assume RFM98W for CE1 as default
                pass  # ce1_is_rfm95w remains False

            # Calculate frequencies based on module types
            # freq_ce0: int = 960000 if ce0_is_rfm95w else 480000
            # freq_ce1: int = 862000 if ce1_is_rfm95w else 410000

            # Verify unique values were written correctly
            ce0_module: LoRaModule | None = None
            ce1_module: LoRaModule | None = None

            for module in self.modules:
                if module.ce_pin == 0:
                    ce0_module = module
                elif module.ce_pin == 1:
                    ce1_module = module

            # Initialize results with pre-verification status
            for result in results:
                result["is_single_module_dual_spi"] = False
                result["unique_value_written"] = False
                result["unique_value_verified"] = False

            if ce0_module is not None and ce1_module is not None:
                # print(f'Calling _extended_detect_modules')
                results = self._extended_detect_modules(results, config)

        return results

    def calculate_unique_frequency(self, ce_pin: int, detected_type: str, config: LoRaModuleConfig | None = None) -> int:
        """
        Calculate the unique frequency to use for a module based on detection and configuration.

        :param ce_pin: The CE pin number (0 or 1)
        :param detected_type: The detected module type string
        :param config: Optional user configuration
        :return: Frequency in kHz
        """
        # Determine if this module is assumed to be RFM95W or RFM98W

        is_rfm95w = False
        is_rfm98w = False

        if detected_type == "RFM95W (High-Band 868MHz / Semtech SX1276)":
            is_rfm95w = True
        elif detected_type == "RFM98W (Low-Band 433Mhz / Semtech SX1278)":
            is_rfm98w = True
        elif "RFM9XW/SX127X family series" in detected_type or "Multi-band" in detected_type:
            # Multi-band logic
            if config is not None:
                if ce_pin == 0:
                    expected = config.ce0_expected_module_type
                else:
                    expected = config.ce1_expected_module_type

                if expected == "rfm95w":
                    is_rfm95w = True
                elif expected == "rfm98w":
                    is_rfm98w = True
                else:
                    # No specific config for this pin, default based on CE pin
                    if ce_pin == 0:
                        is_rfm95w = True
                    else:
                        is_rfm98w = True
            else:
                # No user configuration, default based on CE pin
                if ce_pin == 0:
                    is_rfm95w = True
                else:
                    is_rfm98w = True

        if is_rfm95w:
            if ce_pin == 0:
                return 960000
            else:
                return 862000
        elif is_rfm98w:
            if ce_pin == 0:
                return 480000
            else:
                return 410000
        else:
            # Default to a safe frequency if detection is ambiguous
            # This should not happen if detection is working, but just in case
            return 433000

    def _extended_detect_modules(self, raw_results: list[dict[str, Any]], config: LoRaModuleConfig | None = None) -> list[dict[str, Any]]:
        """
        Extended detection that verifies if CE0 and CE1 are the same physical module.
        This is a private method that takes pre-computed detection results as input.

        :param raw_results: Pre-computed detection results from detect_modules
        :param config: Optional user configuration
        :return: List of detection results with additional verification status
        """
        # Check if both CE0 and CE1 have modules attached
        ce0_result: dict[str, Any] | None = None
        ce1_result: dict[str, Any] | None = None

        # PLAN-27 FIX (§46.1.3 / KNOWN_DEFECTs §46.1.3): replaced duplicate O(n) loops over raw_results and self.modules with dict-based O(1) ce_pin lookups.
        ce_results: dict[int, dict[str, Any]] = {r["ce_pin"]: r for r in raw_results}
        ce0_result = ce_results.get(0)
        ce1_result = ce_results.get(1)

        # If either is missing, no need for dual verification
        if ce0_result is None or ce1_result is None:
            # Add a flag indicating no dual verification was needed
            for result in raw_results:
                result["is_single_module_dual_spi"] = False
            return raw_results

        # Both modules are detected. Perform unique value retention test.
        ce0_module: LoRaModule | None = None
        ce1_module: LoRaModule | None = None

        # PLAN-27 FIX (§46.1.3 / KNOWN_DEFECTs §46.1.3): replaced duplicate O(n) loops over raw_results and self.modules with dict-based O(1) ce_pin lookups.
        ce_modules: dict[int, LoRaModule] = {m.ce_pin: m for m in self.modules}
        ce0_module = ce_modules.get(0)
        ce1_module = ce_modules.get(1)

        if ce0_module is None or ce1_module is None:
            for result in raw_results:
                result["is_single_module_dual_spi"] = False
            return raw_results

        # Step 1: Write unique value to CE0
        freq_ce0: int = self.calculate_unique_frequency(0, ce0_result["module_type"], config)
        ce0_written: bool = ce0_module.test_unique_value_retention(freq_ce0)

        # Step 2: Write unique value to CE1
        freq_ce1: int = self.calculate_unique_frequency(1, ce1_result["module_type"], config)
        ce1_written: bool = ce1_module.test_unique_value_retention(freq_ce1)

        # If unique values were not written successfully, invalidate those results
        if not ce0_written or not ce1_written:
            for result in raw_results:
                result["is_single_module_dual_spi"] = False
                result["unique_value_written"] = False
                result["unique_value_verified"] = False
            return raw_results

        # Step 3: Verify CE0
        ce0_verified: bool = ce0_module.verify_unique_value_retention()

        # Step 4: Verify CE1
        ce1_verified: bool = ce1_module.verify_unique_value_retention()

        # Determine if they are the same module
        is_single_module: bool = not (ce0_verified and ce1_verified)

        # Update results with verification status
        for result in raw_results:
            if result["ce_pin"] == 0:
                result["is_single_module_dual_spi"] = is_single_module
                result["unique_value_written"] = ce0_written
                result["unique_value_verified"] = ce0_verified
            elif result["ce_pin"] == 1:
                result["is_single_module_dual_spi"] = is_single_module
                result["unique_value_written"] = ce1_written
                result["unique_value_verified"] = ce1_verified

        return raw_results

    def validate_config(self, config: LoRaModuleConfig) -> list[ValidationResult]:
        """Validate the given configuration against the currently detected hardware.

        :param config: The user-specified configuration.
        :return: A list of ValidationResult objects for each CE pin.
        """
        results = []

        # Map CE pin index to config field
        ce_pin_to_config = {
            0: config.ce0_expected_module_type,
            1: config.ce1_expected_module_type,
        }

        for _i, module in enumerate(self.modules):
            ce_pin = module.ce_pin
            expected_type = ce_pin_to_config.get(ce_pin)

            # If no expectation for this CE pin, skip validation
            if expected_type is None:
                continue

            detected_type = module.module_type

            # Check if the detected type is in the list of valid types for the expected type
            valid_detected_types = self._MODULE_TYPE_MAP.get(expected_type, [])

            # Special case for 'none': also accept if communication failed entirely
            # The module might still report 'Unknown' but communication_success is False
            passed = False
            if expected_type == "none":
                # If we expect 'none', we want to ensure no valid module is detected
                # 'Unknown / Communication Error' is the expected detected type for 'none'
                passed = detected_type in valid_detected_types
            else:
                passed = detected_type in valid_detected_types

            message = f"Expected: {expected_type}, Detected: {detected_type}"
            if passed:
                message += " (Match)"
            else:
                message += " (Mismatch)"

            results.append(ValidationResult(
                ce_pin=ce_pin,
                passed=passed,
                message=message,
                expected_type=expected_type,
                detected_type=detected_type
            ))

        return results
