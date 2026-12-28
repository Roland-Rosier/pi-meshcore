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

"""RFM9x/SX127x device mode classes using the GoF State pattern.

Defines immutable device operating modes for LoRa modules on Raspberry Pi.
Each mode class stores its bit pattern at the class level via a metaclass,
preventing runtime modification or monkey-patching.

Bit layout of RegOpMode:
  - Bits 0-2: Mode value (SLEEP, STANDBY, FSTX, etc.)
  - Bit 3: LF mode flag
  - Bit 4-5: Housekeeping states
  - Bit 7: LoRa mode flag (0x80 = LoRa, 0x00 = FSK/OOK)
"""

import logging
from enum import Enum, IntFlag
from typing import TYPE_CHECKING, Any

# PLAN-15 FIX (Issue B): centralized blackboard keys in blackboard_keys.py for DRY compliance.
# These three constants are now imported (not redefined) from blackboard_keys.py to
# enforce single source of truth across the driver layer. Cross-reference:
# blackboard_keys.py, rfm9x_sx127x_module.py. Behavior-neutral (pure DRY consolidation).
from .blackboard_keys import (
    _INIT_DONE_NOTIFIER_KEY,
    _PENDING_VERIFICATION_READ_KEY,
    _SCHEDULER_REGISTRATION_KEY,
)
from .rfm9x_sx127x_blackboard import VerificationState
from ..framework.protocols import SchedulerRegistration

if TYPE_CHECKING:
    from .rfm9x_sx127x_blackboard import Blackboard

    # PLAN-3 FIX (Issue 2): Blackboard added to lifecycle signatures. Breaking
    # public API change — all production callers and all mock/fake implementations
    # must accept the new `blackboard` param (handled in later fixes). Root cause:
    # state instances previously had no access to shared mutable module state.
    # Cross-reference: rfm9x_sx127x_blackboard.py, rfm9x_sx127x_module.py dispatch sites.
    from .rfm9x_sx127x_module import Rfm9xSx127xModule
    from ..framework.events import ModuleEvent  # noqa: F401
    # retained: forward-quoted "ModuleEvent[Any]" hints require the name
    # resolvable under mypy --strict (F821); plan-2 intended removal but
    # static analyzers need it here. Behavior-neutral (TYPE_CHECKING is
    # False at runtime).

from ..types import LoraMode, MetaModeBits, ModeBits, StateBits

logger = logging.getLogger(__name__)

__all__: list[str] = [
    "RegisterLayout",
    "StateBits",
    "ModeBits",
    "MetaModeBits",
    "LoraMode",
    "Rfm9xSx127xMode",
    "StateBitsMapping",
    # Concrete state classes (alphabetical)
    "ErrorState",
    "FskOokFsrxState",
    "FskOokFstxState",
    "FskOokRxState",
    "FskOokSleepState",
    "FskOokStandbyState",
    "FskOokTxState",
    "LoraCadState",
    "LoraFsrxState",
    "LoraFstxState",
    "LoraRxContinuousState",
    "LoraRxSingleState",
    "LoraSleepState",
    "LoraStandbyState",
    "LoraTxState",
    "NotARfm9xSx127xDeviceState",
    "ResetState",
    "UndefinedState",
    "UnknownState",
]


class RegisterLayout:
    """Comprehensive SX127x register map per datasheet.

    Each nested class is an IntFlag defining bit fields for one hardware register.
    Values are masks/shift targets matching the Semtech/SX127x spec.
    """

    # Register addresses (single source of truth)
    REG_OP_MODE: int = 0x01
    REG_FRF: int = 0x06
    REG_FRF_MSB: int = 0x06
    REG_FRF_MID: int = 0x07
    REG_FRF_LSB: int = 0x08
    REG_PA_CONFIG: int = 0x09
    REG_OCP: int = 0x0A
    REG_LNA: int = 0x0B
    REG_FIFO_ADDR_PTR: int = 0x0C
    REG_FIFO_TX_BASE_ADDR: int = 0x0D
    REG_FIFO_RX_BASE_ADDR: int = 0x12
    REG_FIFO_RX_CURRENT_ADDR: int = 0x13
    REG_IRQ_FLAGS_MASK: int = 0x1F
    REG_IRQ_FLAGS: int = 0x27
    REG_RX_NB_BYTES: int = 0x28
    REG_RX_HEADER_CNT_VALUE_MSB: int = 0x29
    REG_RX_HEADER_CNT_VALUE_LSB: int = 0x2A
    REG_RX_PACKET_CNT_VALUE_MSB: int = 0x2B
    REG_RX_PACKET_CNT_VALUE_LSB: int = 0x2C
    REG_MODEM_STAT: int = 0x2D
    REG_PKT_SNR_VALUE: int = 0x35
    REG_PKT_RSSI_VALUE: int = 0x36
    REG_RSSI_VALUE: int = 0x37
    REG_HOP_CHANNEL: int = 0x38
    REG_MODEM_CONFIG1: int = 0x39
    REG_MODEM_CONFIG2: int = 0x3A
    REG_SymbTimeoutLsb: int = 0x3B
    REG_PREAMBLE_MSB: int = 0x3C
    REG_PREAMBLE_LSB: int = 0x3D
    REG_PAYLOAD_LENGTH: int = 0x3E
    REG_MAX_PAYLOAD_LENGTH: int = 0x3F
    REG_HOP_PERIOD: int = 0x40
    REG_FIFO_RX_BYTE_ADDR: int = 0x41
    REG_MODEM_CONFIG3: int = 0x42
    REG_FEI_MSB: int = 0x43
    REG_FEI_MIB: int = 0x44
    REG_FEI_LSB: int = 0x45
    REG_DETECT_OPTIMIZE: int = 0x46
    REG_INVERT_IQ: int = 0x47
    REG_DETECTION_THRESHOLD: int = 0x48
    REG_SYNC_WORD: int = 0x49
    REG_DIO_MAPPING1: int = 0x52
    REG_DIO_MAPPING2: int = 0x53
    REG_VERSION: int = 0x54
    REG_TCXO: int = 0x55
    REG_PA_DAC: int = 0x56
    REG_FORMER_TEMP: int = 0x57
    REG_BIT_RATE_FRAC: int = 0x58
    REG_AGC_REF: int = 0x59
    REG_AGC_THRESH1: int = 0x5A
    REG_AGC_THRESH2: int = 0x5B
    REG_AGC_THRESH3: int = 0x5C
    REG_PLL: int = 0x5D

    class RegOpMode(IntFlag):
        """Register OpMode -- bits 0-7 of the operation mode register."""

        MASK_MODE = 0x07
        MASK_META = 0x70
        MASK_LORA = 0x80
        BIT_LF = 0x08

    class RegFrf(IntFlag):
        """Register Frf -- frequency configuration."""

        MASK_FRF = 0xFFFFFFFF

    class RegPaConfig(IntFlag):
        """Register PaConfig -- pause configuration."""

        MASK_PA = 0xFFFF

    class RegOcp(IntFlag):
        """Register Ocp -- operating control parameter."""

        MASK_OCP = 0xFFFF

    class RegLna(IntFlag):
        """Register Lna -- line number address."""

        MASK_LNA = 0xFFFF

    class RegFifoAddrPtr(IntFlag):
        """Register FifoAddrPtr -- FIFO address pointer."""

        MASK_PTR = 0xFFFF

    class RegFifoTxBaseAddr(IntFlag):
        """Register FifoTxBaseAddr -- TX base address."""

        MASK_BASE = 0xFFFFFFFF

    class RegFifoRxBaseAddr(IntFlag):
        """Register FifoRxBaseAddr -- RX base address."""

        MASK_BASE = 0xFFFFFFFF

    class RegFifoRxCurrentAddr(IntFlag):
        """Register FifoRxCurrentAddr -- RX current address."""

        MASK_CURR_ADDR = 0xFFFFFFFF

    class RegIrqFlagsMask(IntFlag):
        """Register IrqFlagsMask -- interrupt request flags mask."""

        MASK_IRQ = 0xFFFF

    class RegIrqFlags(IntFlag):
        """Register IrqFlags -- interrupt request flags."""

        MASK_IRQ = 0xFFFF

    class RegRxNbBytes(IntFlag):
        """Register RxNbBytes -- RX number of bytes."""

        MASK_NB_BYTES = 0xFFFF

    class RegRxHeaderCntValueMsb(IntFlag):
        """Register RxHeaderCntValueMsb -- RX header count MSB."""

        MASK_MSB = 0xFFFF

    class RegRxHeaderCntValueLsb(IntFlag):
        """Register RxHeaderCntValueLsb -- RX header count LSB."""

        MASK_LSB = 0xFFFF

    class RegRxPacketCntValueMsb(IntFlag):
        """Register RxPacketCntValueMsb -- RX packet count MSB."""

        MASK_MSB = 0xFFFF

    class RegRxPacketCntValueLsb(IntFlag):
        """Register RxPacketCntValueLsb -- RX packet count LSB."""

        MASK_LSB = 0xFFFF

    class RegModemStat(IntFlag):
        """Register ModemStat -- modulation status."""

        MASK_STAT = 0xFFFF

    class RegPktSnrValue(IntFlag):
        """Register PktSnrValue -- packet SNR value."""

        MASK_SNR = 0xFFFFFFFF

    class RegPktRssiValue(IntFlag):
        """Register PktRssiValue -- packet RSSI value."""

        MASK_RSSI = 0xFFFFFFFF

    class RegRssiValue(IntFlag):
        """Register RssiValue -- RSSI value."""

        MASK_RSSI = 0xFFFFFFFF

    class RegHopChannel(IntFlag):
        """Register HopChannel -- hop channel."""

        MASK_CHANNEL = 0xFFFF

    class RegModemConfig1(IntFlag):
        """Register ModemConfig1 -- modulation config 1."""

        MASK_CFG = 0xFFFFFFFF

    class RegModemConfig2(IntFlag):
        """Register ModemConfig2 -- modulation config 2."""

        MASK_CFG = 0xFFFFFFFF

    class RegSymbTimeoutLsb(IntFlag):
        """Register SymbTimeoutLsb -- symbol timeout LSB."""

        MASK_LSB = 0xFFFF

    class RegPreambleMsb(IntFlag):
        """Register PreambleMsb -- preamble MSB."""

        MASK_MSB = 0xFFFF

    class RegPreambleLsb(IntFlag):
        """Register PreambleLsb -- preamble LSB."""

        MASK_LSB = 0xFFFF

    class RegPayloadLength(IntFlag):
        """Register PayloadLength -- payload length."""

        MASK_LEN = 0xFFFF

    class RegMaxPayloadLength(IntFlag):
        """Register MaxPayloadLength -- max payload length."""

        MASK_MAX_LEN = 0xFFFF

    class RegHopPeriod(IntFlag):
        """Register HopPeriod -- hop period."""

        MASK_PERIOD = 0xFFFFFFFF

    class RegFifoRxByteAddr(IntFlag):
        """Register FifoRxByteAddr -- RX byte address."""

        MASK_ADDR = 0xFFFFFFFF

    class RegModemConfig3(IntFlag):
        """Register ModemConfig3 -- modulation config 3."""

        MASK_CFG = 0xFFFFFFFF

    class RegFeiMsb(IntFlag):
        """Register FeiMsb -- FEI MSB."""

        MASK_MSB = 0xFFFF

    class RegFeiMib(IntFlag):
        """Register FeiMib -- FEI MIB."""

        MASK_MIB = 0xFFFF

    class RegFeiLsb(IntFlag):
        """Register FeiLsb -- FEI LSB."""

        MASK_LSB = 0xFFFF

    class RegDetectOptimize(IntFlag):
        """Register DetectOptimize -- detection optimize."""

        MASK_OPT = 0xFFFF

    class RegInvertIQ(IntFlag):
        """Register InvertIQ -- invert IQ."""

        MASK_INVERT = 0x01

    class RegDetectionThreshold(IntFlag):
        """Register DetectionThreshold -- detection threshold."""

        MASK_THRESH = 0xFFFFFFFF

    class RegSyncWord(IntFlag):
        """Register SyncWord -- sync word."""

        MASK_WORD = 0xFFFFFFFF

    class RegDioMapping1(IntFlag):
        """Register DioMapping1 -- DIO mapping 1."""

        MASK_MAP = 0xFFFFFFFF

    class RegDioMapping2(IntFlag):
        """Register DioMapping2 -- DIO mapping 2."""

        MASK_MAP = 0xFFFFFFFF

    class RegVersion(IntFlag):
        """Register Version -- device version."""

        MASK_VER = 0xFFFF

    class RegTcxo(IntFlag):
        """Register Tcxo -- TCXO."""

        MASK_TCXO = 0xFFFFFFFF

    class RegPaDac(IntFlag):
        """Register PaDac -- PA DAC."""

        MASK_DAC = 0xFFFFFFFF

    class RegFormerTemp(IntFlag):
        """Register FormerTemp -- former temperature."""

        MASK_TEMP = 0xFFFFFFFF

    class RegBitRateFrac(IntFlag):
        """Register BitRateFrac -- bit rate fraction."""

        MASK_RATE = 0xFFFF

    class RegAgcRef(IntFlag):
        """Register AgcRef -- AGC reference."""

        MASK_REF = 0xFFFFFFFF

    class RegAgcThresh1(IntFlag):
        """Register AgcThresh1 -- AGC threshold 1."""

        MASK_THRESH = 0xFFFFFFFF

    class RegAgcThresh2(IntFlag):
        """Register AgcThresh2 -- AGC threshold 2."""

        MASK_THRESH = 0xFFFFFFFF

    class RegAgcThresh3(IntFlag):
        """Register AgcThresh3 -- AGC threshold 3."""

        MASK_THRESH = 0xFFFFFFFF

    class RegPll(IntFlag):
        """Register Pll -- PLL."""

        MASK_PLL = 0xFFFFFFFF


class _ConstantsMeta(type):
    """Metaclass providing read-only class-level getters for mode constants.

    Each subclass defines a locally-scoped _Constants(Enum) with STATE_BITS set
    to the appropriate StateBits member. The metaclass provides immutable
    class-level accessors: STATE_BITS, MODE_BITS, META_MODE_BITS, and LORA_MODE.
    Bit patterns (STATE_BITS, MODE_BITS, META_MODE_BITS, LORA_MODE) live at the
    class level via _Constants(Enum).

    Design decision (immutability): mode classes are singleton immutable
    classes with no instance-specific state; all durable state lives in the
    blackboard (Blackboard). __setattr__ therefore blocks ALL class attribute
    assignment by design to guarantee immutability. This is intentional, not an
    oversight: it is not limited to STATE_BITS, MODE_BITS, META_MODE_BITS, or
    LORA_MODE — any class attribute assignment raises AttributeError.
    """

    # PLAN-39 FIX (Issue B / KNOWN_DEFECTs §46.1.11): Extracted duplicated
    # getattr(cls, '_Constants').STATE_BITS.value pattern into _get_raw_state_bits()
    # helper; all four properties delegate. DRY — single source of truth for the
    # attribute access pattern. Behavior identical. Cross-reference: plan-39.md §3.
    # NOTE: this is a plain (undecorated) function, not @classmethod. A @classmethod
    # on a metaclass binds to the metaclass itself (type(X) when accessed via subclass
    # X), so X._get_raw_state_bits() would receive _ConstantsMeta (no _Constants) and
    # raise. The undecorated function binds to the mode class X, preserving the
    # property getter's original cls semantics.
    def _get_raw_state_bits(cls: type) -> int:
        """Centralized read-only access to _Constants.STATE_BITS.value."""
        raw: Any = getattr(cls, "_Constants").STATE_BITS.value  # noqa: B009
        return raw.value if isinstance(raw, StateBits) else raw

    @property
    def STATE_BITS(cls) -> StateBits:
        return StateBits(cls._get_raw_state_bits())

    @property
    def MODE_BITS(cls) -> ModeBits:
        bits: int = cls._get_raw_state_bits()
        raw_mode: int = bits & RegisterLayout.RegOpMode.MASK_MODE
        return ModeBits(raw_mode)

    @property
    def META_MODE_BITS(cls) -> MetaModeBits:
        bits: int = cls._get_raw_state_bits()
        raw_meta: int = (bits & RegisterLayout.RegOpMode.MASK_META) >> 4
        return MetaModeBits(raw_meta)

    @property
    def LORA_MODE(cls) -> LoraMode:
        bits: int = cls._get_raw_state_bits()
        mask_result: int = bits & LoraMode.LORA_STATE_BIT.value
        return LoraMode.LORA if mask_result else LoraMode.FSK_OOK

    # PLAN-39 FIX (Issue A / KNOWN_DEFECTs §46.1.10): _ConstantsMeta.__new__ validates
    # that each subclass defines a nested _Constants(Enum) with a STATE_BITS member at
    # class-definition time. Previously a missing _Constants/STATE_BITS raised an unclear
    # AttributeError at property access; now a descriptive TypeError fires immediately at
    # import/class-definition time. "Make it impossible to write the wrong code."
    # Cross-reference: plan-39.md §2, KNOWN_DEFECTs §46.1.10.
    def __new__(
        mcs: type["_ConstantsMeta"],
        name: str,
        bases: tuple[type, ...],
        namespace: dict[str, Any],
    ) -> "_ConstantsMeta":
        cls = super().__new__(mcs, name, bases, namespace)
        constants = getattr(cls, "_Constants", None)
        if constants is None:
            raise TypeError(
                f"{name} must define a nested _Constants(Enum) class with STATE_BITS member"
            )
        if not hasattr(constants, "STATE_BITS"):
            raise TypeError(
                f"{name}._Constants must define a STATE_BITS enum member"
            )
        return cls

    # PLAN-27 FIX (§46.1.9 / KNOWN_DEFECTS §46.1.9): documented that `_ConstantsMeta.__setattr__` blocks ALL class attribute assignment by design — mode classes are immutable singletons; all state lives in the blackboard.
    def __setattr__(self, name: str, value: Any) -> None:
        raise AttributeError(
            f"Cannot set {name} on class {self.__name__}; all mode constants are immutable."
        )


class Rfm9xSx127xMode(metaclass=_ConstantsMeta):
    """Base class for RFM9x/SX127x device operating modes.

    Each concrete subclass defines a locally-scoped _Constants(Enum) with
    STATE_BITS set to the appropriate StateBits member. The metaclass provides
    immutable class-level accessors: STATE_BITS, MODE_BITS, META_MODE_BITS,
    and LORA_MODE.
    """

    class _Constants(Enum):
        STATE_BITS = StateBits.UNDEFINED_STATE

    def on_entry(self, module: "Rfm9xSx127xModule", blackboard: "Blackboard") -> None:
        """Called when the device is entered into this mode.

        NOTE: super().on_entry() is called FIRST in this base implementation.
        Operational subclasses call super().on_entry() FIRST, then opt-in to the
        scheduler via blackboard.get(_SCHEDULER_REGISTRATION_KEY) -> set_timer_interval()
        /set_idle_enabled(). This order ensures base logging happens before
        state-specific setup.

        PLAN-8 FIX (Issue §14.12): Documentation of the intentional super() call
        order contract. Root cause: the entry sequence order (base logging vs.
        scheduler opt-in) is behavior-sensitive but was never documented at the
        base class, so subclasses could silently diverge from the contract.
        Cross-reference: framework/scheduler.py SchedulerRegistration opt-in/blackboard
        key, operational subclass on_entry overrides. Behavior-neutral (documentation
        only; no code behavior or signature change).
        """
        logger.info(
            "[SPI:%s CE:%s] Entering state: %s",
            module.get_spi_device_id(),
            module.get_ce_number(),
            type(self).__name__,
        )

    def on_exit(self, module: "Rfm9xSx127xModule", blackboard: "Blackboard") -> None:
        """Called when the device is exited from this mode.

        NOTE: super().on_exit() is called LAST in operational subclasses.
        Operational subclasses perform scheduler opt-out FIRST (via
        blackboard.get(_SCHEDULER_REGISTRATION_KEY) -> set_timer_interval(None)/
        set_idle_enabled(False)), then call super().on_exit(). This intentional
        order difference ensures scheduler cleanup happens before base logging,
        preventing stray timer/idle events during transition.

        PLAN-8 FIX (Issue §14.12): Documentation of the intentional super() call
        order contract. Root cause: the exit sequence order (scheduler opt-out
        vs. base logging) is behavior-sensitive but was never documented at the
        base class, so subclasses could silently diverge from the contract and
        emit stray scheduler events during transitions. Cross-reference:
        framework/scheduler.py SchedulerRegistration opt-out/blackboard key,
        operational subclass on_exit overrides. Behavior-neutral (documentation
        only; no code behavior or signature change).
        """
        logger.info(
            "[SPI:%s CE:%s] Exiting state: %s",
            module.get_spi_device_id(),
            module.get_ce_number(),
            type(self).__name__,
        )

    async def on_event(
        self, event: "ModuleEvent[Any]", module: "Rfm9xSx127xModule", blackboard: "Blackboard"
    ) -> None:
        """Default no-op handler. Concrete states override."""
        pass

    # PLAN-4 FIX (Issue 4): on_jiffy/on_idle/on_interrupt dispatched by
    # Rfm9xSx127xModule._event_loop() based on event type (TIMER/IDLE/INTERRUPT).
    # Root cause: base signatures gained a `blackboard` param; the hooks are now
    # real dispatch targets, not dead code. Cross-reference:
    # rfm9x_sx127x_module.py _event_loop(), rfm9x_sx127x_blackboard.py.
    async def on_jiffy(
        self, module: "Rfm9xSx127xModule", blackboard: "Blackboard"
    ) -> None:
        """Placeholder lifecycle hook for TIMER events.

        This hook is intentionally overridden by operational state subclasses,
        which currently implement it as a no-op / NotImplementedError placeholder.
        Reserved for future state-specific behavior (e.g. frequency verification
        per the TODO in modes.py). The larger DRY refactor (a shared
        OperationalStateBase parametrized by INTERVAL / IDLE_ENABLED) is deferred
        to a future plan when state-specific logic is actually needed.

        Dispatched by Rfm9xSx127xModule._event_loop() based on EventType.TIMER; a
        raised NotImplementedError is caught by the loop's except Exception handler
        and logged. Cross-reference: docs/patterns/module_event_queue.md,
        KNOWN_DEFECTs.md §40.3 Finding 7 / §46.1 code_review-12.1 finding 7.
        """
        raise NotImplementedError(f"{type(self).__name__}.on_jiffy not implemented")

    async def on_idle(
        self, module: "Rfm9xSx127xModule", blackboard: "Blackboard"
    ) -> None:
        """Placeholder lifecycle hook for IDLE events.

        This hook is intentionally overridden by operational state subclasses,
        which currently implement it as a no-op / NotImplementedError placeholder.
        Reserved for future state-specific behavior (e.g. background housekeeping
        per the TODO in modes.py). The larger DRY refactor (a shared
        OperationalStateBase parametrized by INTERVAL / IDLE_ENABLED) is deferred
        to a future plan when state-specific logic is actually needed.

        Dispatched by Rfm9xSx127xModule._event_loop() based on EventType.IDLE; a
        raised NotImplementedError is caught by the loop's except Exception handler
        and logged. Cross-reference: docs/patterns/module_event_queue.md,
        KNOWN_DEFECTs.md §40.3 Finding 7 / §46.1 code_review-12.1 finding 7.
        """
        raise NotImplementedError(f"{type(self).__name__}.on_idle not implemented")

    async def on_interrupt(
        self, gpio_pin: int, module: "Rfm9xSx127xModule", blackboard: "Blackboard"
    ) -> None:
        """Placeholder lifecycle hook for INTERRUPT events.

        This hook is intentionally overridden by operational state subclasses,
        which currently implement it as a no-op / NotImplementedError placeholder.
        Reserved for future state-specific behavior (e.g. DIO pin dispatch
        per the TODO in modes.py). The larger DRY refactor (a shared
        OperationalStateBase parametrized by INTERVAL / IDLE_ENABLED) is deferred
        to a future plan when state-specific logic is actually needed.

        Takes the triggered DIO `gpio_pin` (this hook takes a gpio_pin param) and is
        dispatched by Rfm9xSx127xModule._event_loop() based on EventType.INTERRUPT;
        a raised NotImplementedError is caught by the loop's except Exception handler
        and logged. Cross-reference: docs/patterns/module_event_queue.md,
        KNOWN_DEFECTs.md §40.3 Finding 7 / §46.1 code_review-12.1 finding 7.
        """
        raise NotImplementedError(f"{type(self).__name__}.on_interrupt not implemented")

    def _opt_in_to_scheduler(
        self,
        module: "Rfm9xSx127xModule",
        blackboard: "Blackboard",
        interval: float | None,
        idle_enabled: bool,
    ) -> None:
        """Opt in to timer/idle events via scheduler registration.

        Helper to eliminate boilerplate in operational state classes.

        Args:
            module: The module instance.
            blackboard: The module's blackboard.
            interval: Timer interval in seconds (None to skip timer opt-in).
            idle_enabled: Whether to enable IDLE events.
        """
        # PLAN-32 FIX (Issue 4 / KNOWN_DEFECTs §38.4.5 / code_review-10.1 findings 3-4):
        # cast() is a compile-time mypy hint only — it performs no runtime check.
        # SchedulerRegistration is @runtime_checkable, so isinstance() guards against
        # non-conforming blackboard values that would raise AttributeError at runtime.
        sched = blackboard.get(_SCHEDULER_REGISTRATION_KEY)
        if sched is not None and isinstance(sched, SchedulerRegistration):
            if interval is not None:
                sched.set_timer_interval(module, interval)
            if idle_enabled:
                sched.set_idle_enabled(module, True)

    def _opt_out_from_scheduler(
        self,
        module: "Rfm9xSx127xModule",
        blackboard: "Blackboard",
    ) -> None:
        """Opt out from timer/idle events via scheduler registration.

        Helper to eliminate boilerplate in operational state classes.

        Args:
            module: The module instance.
            blackboard: The module's blackboard.
        """
        # PLAN-33 FIX (Issue 1 / KNOWN_DEFECTs §38.4.5 / code_review-14.3 finding 4):
        # cast() is a compile-time mypy hint only — it performs no runtime check.
        # SchedulerRegistration is @runtime_checkable, so isinstance() guards against
        # non-conforming blackboard values that would raise AttributeError at runtime.
        sched = blackboard.get(_SCHEDULER_REGISTRATION_KEY)
        if sched is not None and isinstance(sched, SchedulerRegistration):
            sched.set_timer_interval(module, None)
            sched.set_idle_enabled(module, False)


    # PLAN-4 FIX (Issue 4): on_jiffy/on_idle/on_interrupt are dispatched by the
    # module's _event_loop() based on event type. Callers pass the module-owned
    # `blackboard` as the last positional argument. Hooks raising
    # NotImplementedError (e.g. ResetState) are caught by the event loop's
    # except block and logged; the loop continues. Cross-reference:
    # rfm9x_sx127x_module.py _event_loop(), rfm9x_sx127x_blackboard.py.


class ErrorState(Rfm9xSx127xMode):
    """Pseudo-state indicating unrecoverable error (0x10).

    PLAN-8 FIX (Issue §14.12): This pseudo-state does not handle TIMER/IDLE/INTERRUPT
    events. The base class on_jiffy/on_idle/on_interrupt raise NotImplementedError,
    which is a subclass of Exception (not BaseException); the event loop's standard
    `except Exception:` handler catches and logs it. This is expected/intentional
    behavior for pseudo-states.
    """

    class _Constants(Enum):
        STATE_BITS = StateBits.ERROR_STATE


class NotARfm9xSx127xDeviceState(Rfm9xSx127xMode):
    """Pseudo-state indicating device is not RFM9X/SX127X (0x20).

    PLAN-8 FIX (Issue §14.12): This pseudo-state does not handle TIMER/IDLE/INTERRUPT
    events. The base class on_jiffy/on_idle/on_interrupt raise NotImplementedError,
    which is a subclass of Exception (not BaseException); the event loop's standard
    `except Exception:` handler catches and logs it. This is expected/intentional
    behavior for pseudo-states.
    """

    class _Constants(Enum):
        STATE_BITS = StateBits.NOT_A_RFM9X_SX127X_DEVICE


class UndefinedState(Rfm9xSx127xMode):
    """Pseudo-state for completely undefined state (0x30).

    PLAN-8 FIX (Issue §14.12): This pseudo-state does not handle TIMER/IDLE/INTERRUPT
    events. The base class on_jiffy/on_idle/on_interrupt raise NotImplementedError,
    which is a subclass of Exception (not BaseException); the event loop's standard
    `except Exception:` handler catches and logs it. This is expected/intentional
    behavior for pseudo-states.
    """

    class _Constants(Enum):
        STATE_BITS = StateBits.UNDEFINED_STATE


class UnknownState(Rfm9xSx127xMode):
    """Pseudo-state for lost track of device state (0x40).

    PLAN-8 FIX (Issue §14.12): This pseudo-state does not handle TIMER/IDLE/INTERRUPT
    events. The base class on_jiffy/on_idle/on_interrupt raise NotImplementedError,
    which is a subclass of Exception (not BaseException); the event loop's standard
    `except Exception:` handler catches and logs it. This is expected/intentional
    behavior for pseudo-states. on_entry (below) is the sole override: it delegates
    the reset side-effect to module.request_reset_transition() rather than raising,
    so entry into UNKNOWN_STATE always recovers via reset.
    """

    class _Constants(Enum):
        STATE_BITS = StateBits.UNKNOWN_STATE

    # PLAN-02 FIX (Issue 2): UnknownState fires a reset on entry by delegating to
    # module.request_reset_transition(). Root cause: state classes must not
    # reference EventType/StateChangeEvent/ModuleEvent at runtime; the reset
    # transition is a module context side-effect, not a state knowledge concern.
    # Cross-reference: rfm9x_sx127x_module.py request_reset_transition() (fix #1),
    # framework/events.py EventType.STATE_CHANGE, StateBits.RESET_STATE.
    # PLAN-3 FIX (Issue 3): UnknownState.on_entry widened to accept `blackboard` to
    # match the base Rfm9xSx127xMode signature. Root cause: base lifecycle signatures
    # gained a `blackboard` param (breaking API); overriding subclasses must widen
    # identically or mypy --strict + LSP contract tests flag a signature mismatch.
    # Cross-reference: rfm9x_sx127x_modes.py base class, rfm9x_sx127x_blackboard.py.
    def on_entry(self, module: "Rfm9xSx127xModule", blackboard: "Blackboard") -> None:
        """Called when entering UNKNOWN_STATE - request automatic reset via module."""
        super().on_entry(module, blackboard)  # Parent logs the entry
        # Delegate transition side-effect to module context
        module.request_reset_transition(reason="initial_reset")


class ResetState(Rfm9xSx127xMode):
    """Pseudo-state for resetting device to known state (0x50).

    PLAN-8 FIX (Issue §14.12): This pseudo-state does not handle TIMER/IDLE/INTERRUPT
    events. The base class on_jiffy/on_idle/on_interrupt raise NotImplementedError,
    which is a subclass of Exception (not BaseException); the event loop's standard
    `except Exception:` handler catches and logs it. This is expected/intentional
    behavior for pseudo-states. on_event is an intentional async no-op (not a raise):
    the event loop must survive dispatch into RESET_STATE without raising.
    """

    class _Constants(Enum):
        STATE_BITS = StateBits.RESET_STATE

    def on_entry(
        self, module: "Rfm9xSx127xModule", blackboard: "Blackboard"
    ) -> None:
        """Called when entering RESET_STATE - emit INIT_DONE event via blackboard notifier.

        super-first contract (documented in Rfm9xSx127xMode base): parent logs the
        entry first, then state-specific work. Cross-reference: rfm9x_sx127x_module.py
        _notify_init_done, framework/events.py InitDoneEvent, EventType.INIT_DONE.
        """
        super().on_entry(module, blackboard)  # Parent logs the entry (super-first)

        # PLAN-9 FIX (Step 3): emit INIT_DONE via the blackboard notifier closure
        # installed in Rfm9xSx127xModule.__init__. blackboard.get() returns `object`,
        # which is not callable under mypy --strict, so cast to the callable closure
        # shape (same idiom as _opt_in_to_scheduler). The is-not-None guard covers the
        # theoretical uninstalled edge case. Single source of truth key
        # _INIT_DONE_NOTIFIER_KEY (DRY). Cross-reference: rfm9x_sx127x_module.py,
        # framework/events.py InitDoneEvent, EventType.INIT_DONE.
        # PLAN-20 FIX (Issue 2 / KNOWN_DEFECTs §40.3 item 5): get the notifier
        # directly and guard with callable() before invoking. The prior cast() only
        # satisfied mypy; it performed no runtime callability check, so a non-callable
        # object in the blackboard (e.g. a test misconfiguration holding a str/int)
        # would raise TypeError at the call site instead of being handled gracefully.
        # callable() is the runtime guard; the existing try/except still covers notifier
        # runtime failures. Cross-reference: docs/patterns/cli_async_patterns.md
        # ("cast for mypy, runtime guard for safety").
        notifier = blackboard.get(_INIT_DONE_NOTIFIER_KEY)
        if notifier is not None and callable(notifier):
            # Emit INIT_DONE with current state (RESET_STATE), success=True, detail.
            # current_state_instance is already ResetState (set by set_current_state()).
            try:
                notifier(module, StateBits.RESET_STATE, True, "reset_complete")
            except Exception as e:
                # PLAN-16 FIX (§46.1.12): Notifier is best-effort; failure shouldn't
                # break the state transition. The event queue is unbounded so
                # put_nowait() only fails on programming errors (queue closed).
                # Log and continue — module reaches RESET_STATE regardless.
                logger.exception("Failed to emit INIT_DONE event: %s", e)

    async def on_event(
        self, event: "ModuleEvent[Any]", module: "Rfm9xSx127xModule", blackboard: "Blackboard"
    ) -> None:
        """No-op by design: the event loop must survive dispatch into RESET_STATE.

        Buffering and waiter notification happen BEFORE this dispatch, so they are not lost even if dispatch fails.
        """
        pass

    async def on_jiffy(
        self, module: "Rfm9xSx127xModule", blackboard: "Blackboard"
    ) -> None:
        raise NotImplementedError("ResetState does not handle jiffy events")

    async def on_idle(
        self, module: "Rfm9xSx127xModule", blackboard: "Blackboard"
    ) -> None:
        raise NotImplementedError("ResetState does not handle idle events")

    async def on_interrupt(
        self, gpio_pin: int, module: "Rfm9xSx127xModule", blackboard: "Blackboard"
    ) -> None:
        raise NotImplementedError("ResetState does not handle interrupt events")


class FskOokSleepState(Rfm9xSx127xMode):
    """FSK/OOK Sleep mode (0x00).

    PLAN-8 FIX (Issue §14.12): This pseudo-state does not handle TIMER/IDLE/INTERRUPT
    events. The base class on_jiffy/on_idle/on_interrupt raise NotImplementedError,
    which is a subclass of Exception (not BaseException); the event loop's standard
    `except Exception:` handler catches and logs it. This is expected/intentional
    behavior for pseudo-states.
    """

    class _Constants(Enum):
        STATE_BITS = StateBits.FSK_OOK_SLEEP


class LoraSleepState(Rfm9xSx127xMode):
    """LoRa Sleep mode (0x08).

    PLAN-8 FIX (Issue §14.12): This pseudo-state does not handle TIMER/IDLE/INTERRUPT
    events. The base class on_jiffy/on_idle/on_interrupt raise NotImplementedError,
    which is a subclass of Exception (not BaseException); the event loop's standard
    `except Exception:` handler catches and logs it. This is expected/intentional
    behavior for pseudo-states.
    """

    class _Constants(Enum):
        STATE_BITS = StateBits.LORA_SLEEP


class FskOokStandbyState(Rfm9xSx127xMode):
    """FSK/OOK Standby mode (0x01)."""
# PLAN-14 NOTE: This class intentionally duplicates the standard operational
# state boilerplate (on_entry/on_exit/on_jiffy/on_idle/on_interrupt) as a
# placeholder for future state-specific behavior. The only current differences
# are INTERVAL (1.0s for standby, 0.1s for active states) and IDLE_ENABLED
# (True for standby/RX, False for TX/FSTX/FSRX/CAD). If state-specific logic
# is needed, refactor to OperationalStateBase with INTERVAL/IDLE_ENABLED
# class attributes. See code_review-12.1 finding 7.

    class _Constants(Enum):
        STATE_BITS = StateBits.FSK_OOK_STANDBY

    # PLAN-5 FIX (Issue 4): FskOokStandbyState opt-in to timer/idle per state via
    # SchedulerRegistration (1.0s timer, idle enabled). Root cause: base
    # on_jiffy/on_idle/on_interrupt raised NotImplementedError, so the event loop
    # dispatch logged ERROR logs and never ran housekeeping. Cross-reference:
    # rfm9x_sx127x_module.py _event_loop(), rfm9x_sx127x_blackboard.py.
    def on_entry(
        self, module: "Rfm9xSx127xModule", blackboard: "Blackboard"
    ) -> None:
        super().on_entry(module, blackboard)
        self._opt_in_to_scheduler(module, blackboard, interval=1.0, idle_enabled=True)

    def on_exit(
        self, module: "Rfm9xSx127xModule", blackboard: "Blackboard"
    ) -> None:
        self._opt_out_from_scheduler(module, blackboard)
        super().on_exit(module, blackboard)

    async def on_jiffy(
        self, module: "Rfm9xSx127xModule", blackboard: "Blackboard"
    ) -> None:
        # TODO (PLAN-14): Implement frequency verification logic.
        # Intended flow:
        # 1. On first TIMER (VERIFICATION_IDLE): Read frequency registers via SPI,
        #    set pending_verification_read = VERIFICATION_PENDING
        # 2. On subsequent TIMER (VERIFICATION_PENDING): Read back frequency,
        #    verify matches expected, set to VERIFICATION_COMPLETE or VERIFICATION_FAILED
        # 3. Handle retry logic via VERIFICATION_FAILED_TRY_1..4 states
        # Tracked in KNOWN_DEFECTS.md as HIGH severity (code_review-12.1 finding 4).
        pending = blackboard.get(_PENDING_VERIFICATION_READ_KEY)  # PLAN-14 FIX (code_review-12.1 finding 5): use _PENDING_VERIFICATION_READ_KEY constant.
        if pending is None or pending != VerificationState.VERIFICATION_PENDING:
            return None
        return None

    async def on_idle(
        self, module: "Rfm9xSx127xModule", blackboard: "Blackboard"
    ) -> None:
        # PLAN-5 FIX (Issue 4): IDLE handler — background housekeeping.
        return None

    async def on_interrupt(
        self, gpio_pin: int, module: "Rfm9xSx127xModule", blackboard: "Blackboard"
    ) -> None:
        # PLAN-5 FIX (Issue 4): INTERRUPT handler — DIO pin triggered. Dispatch by gpio_pin.
        return None


class LoraStandbyState(Rfm9xSx127xMode):
    """LoRa Standby mode (0x09)."""
# PLAN-14 NOTE: This class intentionally duplicates the standard operational
# state boilerplate (on_entry/on_exit/on_jiffy/on_idle/on_interrupt) as a
# placeholder for future state-specific behavior. The only current differences
# are INTERVAL (1.0s for standby, 0.1s for active states) and IDLE_ENABLED
# (True for standby/RX, False for TX/FSTX/FSRX/CAD). If state-specific logic
# is needed, refactor to OperationalStateBase with INTERVAL/IDLE_ENABLED
# class attributes. See code_review-12.1 finding 7.

    class _Constants(Enum):
        STATE_BITS = StateBits.LORA_STANDBY

    # PLAN-5 FIX (Issue 4): LoraStandbyState opt-in to timer/idle per state via
    # SchedulerRegistration (1.0s timer, idle enabled). Root cause: base
    # on_jiffy/on_idle/on_interrupt raised NotImplementedError, so the event loop
    # dispatch logged ERROR logs and never ran housekeeping. Cross-reference:
    # rfm9x_sx127x_module.py _event_loop(), rfm9x_sx127x_blackboard.py.
    def on_entry(
        self, module: "Rfm9xSx127xModule", blackboard: "Blackboard"
    ) -> None:
        super().on_entry(module, blackboard)
        self._opt_in_to_scheduler(module, blackboard, interval=1.0, idle_enabled=True)

    def on_exit(
        self, module: "Rfm9xSx127xModule", blackboard: "Blackboard"
    ) -> None:
        self._opt_out_from_scheduler(module, blackboard)
        super().on_exit(module, blackboard)

    async def on_jiffy(
        self, module: "Rfm9xSx127xModule", blackboard: "Blackboard"
    ) -> None:
        # TODO (PLAN-14): Implement frequency verification logic.
        # Intended flow:
        # 1. On first TIMER (VERIFICATION_IDLE): Read frequency registers via SPI,
        #    set pending_verification_read = VERIFICATION_PENDING
        # 2. On subsequent TIMER (VERIFICATION_PENDING): Read back frequency,
        #    verify matches expected, set to VERIFICATION_COMPLETE or VERIFICATION_FAILED
        # 3. Handle retry logic via VERIFICATION_FAILED_TRY_1..4 states
        # Tracked in KNOWN_DEFECTS.md as HIGH severity (code_review-12.1 finding 4).
        pending = blackboard.get(_PENDING_VERIFICATION_READ_KEY)  # PLAN-14 FIX (code_review-12.1 finding 5): use _PENDING_VERIFICATION_READ_KEY constant.
        if pending is None or pending != VerificationState.VERIFICATION_PENDING:
            return None
        return None

    async def on_idle(
        self, module: "Rfm9xSx127xModule", blackboard: "Blackboard"
    ) -> None:
        # PLAN-5 FIX (Issue 4): IDLE handler — background housekeeping.
        return None

    async def on_interrupt(
        self, gpio_pin: int, module: "Rfm9xSx127xModule", blackboard: "Blackboard"
    ) -> None:
        # PLAN-5 FIX (Issue 4): INTERRUPT handler — DIO pin triggered. Dispatch by gpio_pin.
        return None


class FskOokFstxState(Rfm9xSx127xMode):
    """FSK/OOK FSTX mode (0x02)."""
# PLAN-14 NOTE: This class intentionally duplicates the standard operational
# state boilerplate (on_entry/on_exit/on_jiffy/on_idle/on_interrupt) as a
# placeholder for future state-specific behavior. The only current differences
# are INTERVAL (1.0s for standby, 0.1s for active states) and IDLE_ENABLED
# (True for standby/RX, False for TX/FSTX/FSRX/CAD). If state-specific logic
# is needed, refactor to OperationalStateBase with INTERVAL/IDLE_ENABLED
# class attributes. See code_review-12.1 finding 7.

    class _Constants(Enum):
        STATE_BITS = StateBits.FSK_OOK_FSTX

    # PLAN-5 FIX (Issue 4): FskOokFstxState opt-in to timer/idle per state via
    # SchedulerRegistration (0.1s timer, idle disabled). Root cause: base
    # on_jiffy/on_idle/on_interrupt raised NotImplementedError, so the event loop
    # dispatch logged ERROR logs and never ran housekeeping. Cross-reference:
    # rfm9x_sx127x_module.py _event_loop(), rfm9x_sx127x_blackboard.py.
    def on_entry(
        self, module: "Rfm9xSx127xModule", blackboard: "Blackboard"
    ) -> None:
        super().on_entry(module, blackboard)
        self._opt_in_to_scheduler(module, blackboard, interval=0.1, idle_enabled=False)

    def on_exit(
        self, module: "Rfm9xSx127xModule", blackboard: "Blackboard"
    ) -> None:
        self._opt_out_from_scheduler(module, blackboard)
        super().on_exit(module, blackboard)

    async def on_jiffy(
        self, module: "Rfm9xSx127xModule", blackboard: "Blackboard"
    ) -> None:
        # TODO (PLAN-14): Implement frequency verification logic.
        # Intended flow:
        # 1. On first TIMER (VERIFICATION_IDLE): Read frequency registers via SPI,
        #    set pending_verification_read = VERIFICATION_PENDING
        # 2. On subsequent TIMER (VERIFICATION_PENDING): Read back frequency,
        #    verify matches expected, set to VERIFICATION_COMPLETE or VERIFICATION_FAILED
        # 3. Handle retry logic via VERIFICATION_FAILED_TRY_1..4 states
        # Tracked in KNOWN_DEFECTS.md as HIGH severity (code_review-12.1 finding 4).
        pending = blackboard.get(_PENDING_VERIFICATION_READ_KEY)  # PLAN-14 FIX (code_review-12.1 finding 5): use _PENDING_VERIFICATION_READ_KEY constant.
        if pending is None or pending != VerificationState.VERIFICATION_PENDING:
            return None
        return None

    async def on_idle(
        self, module: "Rfm9xSx127xModule", blackboard: "Blackboard"
    ) -> None:
        # PLAN-5 FIX (Issue 4): IDLE handler — background housekeeping.
        return None

    async def on_interrupt(
        self, gpio_pin: int, module: "Rfm9xSx127xModule", blackboard: "Blackboard"
    ) -> None:
        # PLAN-5 FIX (Issue 4): INTERRUPT handler — DIO pin triggered. Dispatch by gpio_pin.
        return None


class LoraFstxState(Rfm9xSx127xMode):
    """LoRa FSTX mode (0x0A)."""
# PLAN-14 NOTE: This class intentionally duplicates the standard operational
# state boilerplate (on_entry/on_exit/on_jiffy/on_idle/on_interrupt) as a
# placeholder for future state-specific behavior. The only current differences
# are INTERVAL (1.0s for standby, 0.1s for active states) and IDLE_ENABLED
# (True for standby/RX, False for TX/FSTX/FSRX/CAD). If state-specific logic
# is needed, refactor to OperationalStateBase with INTERVAL/IDLE_ENABLED
# class attributes. See code_review-12.1 finding 7.

    class _Constants(Enum):
        STATE_BITS = StateBits.LORA_FSTX

    # PLAN-5 FIX (Issue 4): LoraFstxState opt-in to timer/idle per state via
    # SchedulerRegistration (0.1s timer, idle disabled). Root cause: base
    # on_jiffy/on_idle/on_interrupt raised NotImplementedError, so the event loop
    # dispatch logged ERROR logs and never ran housekeeping. Cross-reference:
    # rfm9x_sx127x_module.py _event_loop(), rfm9x_sx127x_blackboard.py.
    def on_entry(
        self, module: "Rfm9xSx127xModule", blackboard: "Blackboard"
    ) -> None:
        super().on_entry(module, blackboard)
        self._opt_in_to_scheduler(module, blackboard, interval=0.1, idle_enabled=False)

    def on_exit(
        self, module: "Rfm9xSx127xModule", blackboard: "Blackboard"
    ) -> None:
        self._opt_out_from_scheduler(module, blackboard)
        super().on_exit(module, blackboard)

    async def on_jiffy(
        self, module: "Rfm9xSx127xModule", blackboard: "Blackboard"
    ) -> None:
        # TODO (PLAN-14): Implement frequency verification logic.
        # Intended flow:
        # 1. On first TIMER (VERIFICATION_IDLE): Read frequency registers via SPI,
        #    set pending_verification_read = VERIFICATION_PENDING
        # 2. On subsequent TIMER (VERIFICATION_PENDING): Read back frequency,
        #    verify matches expected, set to VERIFICATION_COMPLETE or VERIFICATION_FAILED
        # 3. Handle retry logic via VERIFICATION_FAILED_TRY_1..4 states
        # Tracked in KNOWN_DEFECTS.md as HIGH severity (code_review-12.1 finding 4).
        pending = blackboard.get(_PENDING_VERIFICATION_READ_KEY)  # PLAN-14 FIX (code_review-12.1 finding 5): use _PENDING_VERIFICATION_READ_KEY constant.
        if pending is None or pending != VerificationState.VERIFICATION_PENDING:
            return None
        return None

    async def on_idle(
        self, module: "Rfm9xSx127xModule", blackboard: "Blackboard"
    ) -> None:
        # PLAN-5 FIX (Issue 4): IDLE handler — background housekeeping.
        return None

    async def on_interrupt(
        self, gpio_pin: int, module: "Rfm9xSx127xModule", blackboard: "Blackboard"
    ) -> None:
        # PLAN-5 FIX (Issue 4): INTERRUPT handler — DIO pin triggered. Dispatch by gpio_pin.
        return None


class FskOokFsrxState(Rfm9xSx127xMode):
    """FSK/OOK FSRX mode (0x04)."""
# PLAN-14 NOTE: This class intentionally duplicates the standard operational
# state boilerplate (on_entry/on_exit/on_jiffy/on_idle/on_interrupt) as a
# placeholder for future state-specific behavior. The only current differences
# are INTERVAL (1.0s for standby, 0.1s for active states) and IDLE_ENABLED
# (True for standby/RX, False for TX/FSTX/FSRX/CAD). If state-specific logic
# is needed, refactor to OperationalStateBase with INTERVAL/IDLE_ENABLED
# class attributes. See code_review-12.1 finding 7.

    class _Constants(Enum):
        STATE_BITS = StateBits.FSK_OOK_FSRX

    # PLAN-5 FIX (Issue 4): FskOokFsrxState opt-in to timer/idle per state via
    # SchedulerRegistration (0.1s timer, idle disabled). Root cause: base
    # on_jiffy/on_idle/on_interrupt raised NotImplementedError, so the event loop
    # dispatch logged ERROR logs and never ran housekeeping. Cross-reference:
    # rfm9x_sx127x_module.py _event_loop(), rfm9x_sx127x_blackboard.py.
    def on_entry(
        self, module: "Rfm9xSx127xModule", blackboard: "Blackboard"
    ) -> None:
        super().on_entry(module, blackboard)
        self._opt_in_to_scheduler(module, blackboard, interval=0.1, idle_enabled=False)

    def on_exit(
        self, module: "Rfm9xSx127xModule", blackboard: "Blackboard"
    ) -> None:
        self._opt_out_from_scheduler(module, blackboard)
        super().on_exit(module, blackboard)

    async def on_jiffy(
        self, module: "Rfm9xSx127xModule", blackboard: "Blackboard"
    ) -> None:
        # TODO (PLAN-14): Implement frequency verification logic.
        # Intended flow:
        # 1. On first TIMER (VERIFICATION_IDLE): Read frequency registers via SPI,
        #    set pending_verification_read = VERIFICATION_PENDING
        # 2. On subsequent TIMER (VERIFICATION_PENDING): Read back frequency,
        #    verify matches expected, set to VERIFICATION_COMPLETE or VERIFICATION_FAILED
        # 3. Handle retry logic via VERIFICATION_FAILED_TRY_1..4 states
        # Tracked in KNOWN_DEFECTS.md as HIGH severity (code_review-12.1 finding 4).
        pending = blackboard.get(_PENDING_VERIFICATION_READ_KEY)  # PLAN-14 FIX (code_review-12.1 finding 5): use _PENDING_VERIFICATION_READ_KEY constant.
        if pending is None or pending != VerificationState.VERIFICATION_PENDING:
            return None
        return None

    async def on_idle(
        self, module: "Rfm9xSx127xModule", blackboard: "Blackboard"
    ) -> None:
        # PLAN-5 FIX (Issue 4): IDLE handler — background housekeeping.
        return None

    async def on_interrupt(
        self, gpio_pin: int, module: "Rfm9xSx127xModule", blackboard: "Blackboard"
    ) -> None:
        # PLAN-5 FIX (Issue 4): INTERRUPT handler — DIO pin triggered. Dispatch by gpio_pin.
        return None


class LoraFsrxState(Rfm9xSx127xMode):
    """LoRa FSRX mode (0x0C)."""
# PLAN-14 NOTE: This class intentionally duplicates the standard operational
# state boilerplate (on_entry/on_exit/on_jiffy/on_idle/on_interrupt) as a
# placeholder for future state-specific behavior. The only current differences
# are INTERVAL (1.0s for standby, 0.1s for active states) and IDLE_ENABLED
# (True for standby/RX, False for TX/FSTX/FSRX/CAD). If state-specific logic
# is needed, refactor to OperationalStateBase with INTERVAL/IDLE_ENABLED
# class attributes. See code_review-12.1 finding 7.

    class _Constants(Enum):
        STATE_BITS = StateBits.LORA_FSRX

    # PLAN-5 FIX (Issue 4): LoraFsrxState opt-in to timer/idle per state via
    # SchedulerRegistration (0.1s timer, idle disabled). Root cause: base
    # on_jiffy/on_idle/on_interrupt raised NotImplementedError, so the event loop
    # dispatch logged ERROR logs and never ran housekeeping. Cross-reference:
    # rfm9x_sx127x_module.py _event_loop(), rfm9x_sx127x_blackboard.py.
    def on_entry(
        self, module: "Rfm9xSx127xModule", blackboard: "Blackboard"
    ) -> None:
        super().on_entry(module, blackboard)
        self._opt_in_to_scheduler(module, blackboard, interval=0.1, idle_enabled=False)

    def on_exit(
        self, module: "Rfm9xSx127xModule", blackboard: "Blackboard"
    ) -> None:
        self._opt_out_from_scheduler(module, blackboard)
        super().on_exit(module, blackboard)

    async def on_jiffy(
        self, module: "Rfm9xSx127xModule", blackboard: "Blackboard"
    ) -> None:
        # TODO (PLAN-14): Implement frequency verification logic.
        # Intended flow:
        # 1. On first TIMER (VERIFICATION_IDLE): Read frequency registers via SPI,
        #    set pending_verification_read = VERIFICATION_PENDING
        # 2. On subsequent TIMER (VERIFICATION_PENDING): Read back frequency,
        #    verify matches expected, set to VERIFICATION_COMPLETE or VERIFICATION_FAILED
        # 3. Handle retry logic via VERIFICATION_FAILED_TRY_1..4 states
        # Tracked in KNOWN_DEFECTS.md as HIGH severity (code_review-12.1 finding 4).
        pending = blackboard.get(_PENDING_VERIFICATION_READ_KEY)  # PLAN-14 FIX (code_review-12.1 finding 5): use _PENDING_VERIFICATION_READ_KEY constant.
        if pending is None or pending != VerificationState.VERIFICATION_PENDING:
            return None
        return None

    async def on_idle(
        self, module: "Rfm9xSx127xModule", blackboard: "Blackboard"
    ) -> None:
        # PLAN-5 FIX (Issue 4): IDLE handler — background housekeeping.
        return None

    async def on_interrupt(
        self, gpio_pin: int, module: "Rfm9xSx127xModule", blackboard: "Blackboard"
    ) -> None:
        # PLAN-5 FIX (Issue 4): INTERRUPT handler — DIO pin triggered. Dispatch by gpio_pin.
        return None


class FskOokTxState(Rfm9xSx127xMode):
    """FSK/OOK TX mode (0x03)."""
# PLAN-14 NOTE: This class intentionally duplicates the standard operational
# state boilerplate (on_entry/on_exit/on_jiffy/on_idle/on_interrupt) as a
# placeholder for future state-specific behavior. The only current differences
# are INTERVAL (1.0s for standby, 0.1s for active states) and IDLE_ENABLED
# (True for standby/RX, False for TX/FSTX/FSRX/CAD). If state-specific logic
# is needed, refactor to OperationalStateBase with INTERVAL/IDLE_ENABLED
# class attributes. See code_review-12.1 finding 7.

    class _Constants(Enum):
        STATE_BITS = StateBits.FSK_OOK_TX

    # PLAN-5 FIX (Issue 4): FskOokTxState opt-in to timer/idle per state via
    # SchedulerRegistration (0.1s timer, idle disabled). Root cause: base
    # on_jiffy/on_idle/on_interrupt raised NotImplementedError, so the event loop
    # dispatch logged ERROR logs and never ran housekeeping. Cross-reference:
    # rfm9x_sx127x_module.py _event_loop(), rfm9x_sx127x_blackboard.py.
    def on_entry(
        self, module: "Rfm9xSx127xModule", blackboard: "Blackboard"
    ) -> None:
        super().on_entry(module, blackboard)
        self._opt_in_to_scheduler(module, blackboard, interval=0.1, idle_enabled=False)

    def on_exit(
        self, module: "Rfm9xSx127xModule", blackboard: "Blackboard"
    ) -> None:
        self._opt_out_from_scheduler(module, blackboard)
        super().on_exit(module, blackboard)

    async def on_jiffy(
        self, module: "Rfm9xSx127xModule", blackboard: "Blackboard"
    ) -> None:
        # TODO (PLAN-14): Implement frequency verification logic.
        # Intended flow:
        # 1. On first TIMER (VERIFICATION_IDLE): Read frequency registers via SPI,
        #    set pending_verification_read = VERIFICATION_PENDING
        # 2. On subsequent TIMER (VERIFICATION_PENDING): Read back frequency,
        #    verify matches expected, set to VERIFICATION_COMPLETE or VERIFICATION_FAILED
        # 3. Handle retry logic via VERIFICATION_FAILED_TRY_1..4 states
        # Tracked in KNOWN_DEFECTS.md as HIGH severity (code_review-12.1 finding 4).
        pending = blackboard.get(_PENDING_VERIFICATION_READ_KEY)  # PLAN-14 FIX (code_review-12.1 finding 5): use _PENDING_VERIFICATION_READ_KEY constant.
        if pending is None or pending != VerificationState.VERIFICATION_PENDING:
            return None
        return None

    async def on_idle(
        self, module: "Rfm9xSx127xModule", blackboard: "Blackboard"
    ) -> None:
        # PLAN-5 FIX (Issue 4): IDLE handler — background housekeeping.
        return None

    async def on_interrupt(
        self, gpio_pin: int, module: "Rfm9xSx127xModule", blackboard: "Blackboard"
    ) -> None:
        # PLAN-5 FIX (Issue 4): INTERRUPT handler — DIO pin triggered. Dispatch by gpio_pin.
        return None


class LoraTxState(Rfm9xSx127xMode):
    """LoRa TX mode (0x0B)."""
# PLAN-14 NOTE: This class intentionally duplicates the standard operational
# state boilerplate (on_entry/on_exit/on_jiffy/on_idle/on_interrupt) as a
# placeholder for future state-specific behavior. The only current differences
# are INTERVAL (1.0s for standby, 0.1s for active states) and IDLE_ENABLED
# (True for standby/RX, False for TX/FSTX/FSRX/CAD). If state-specific logic
# is needed, refactor to OperationalStateBase with INTERVAL/IDLE_ENABLED
# class attributes. See code_review-12.1 finding 7.

    class _Constants(Enum):
        STATE_BITS = StateBits.LORA_TX

    # PLAN-5 FIX (Issue 4): LoraTxState opt-in to timer/idle per state via
    # SchedulerRegistration (0.1s timer, idle disabled). Root cause: base
    # on_jiffy/on_idle/on_interrupt raised NotImplementedError, so the event loop
    # dispatch logged ERROR logs and never ran housekeeping. Cross-reference:
    # rfm9x_sx127x_module.py _event_loop(), rfm9x_sx127x_blackboard.py.
    def on_entry(
        self, module: "Rfm9xSx127xModule", blackboard: "Blackboard"
    ) -> None:
        super().on_entry(module, blackboard)
        self._opt_in_to_scheduler(module, blackboard, interval=0.1, idle_enabled=False)

    def on_exit(
        self, module: "Rfm9xSx127xModule", blackboard: "Blackboard"
    ) -> None:
        self._opt_out_from_scheduler(module, blackboard)
        super().on_exit(module, blackboard)

    async def on_jiffy(
        self, module: "Rfm9xSx127xModule", blackboard: "Blackboard"
    ) -> None:
        # TODO (PLAN-14): Implement frequency verification logic.
        # Intended flow:
        # 1. On first TIMER (VERIFICATION_IDLE): Read frequency registers via SPI,
        #    set pending_verification_read = VERIFICATION_PENDING
        # 2. On subsequent TIMER (VERIFICATION_PENDING): Read back frequency,
        #    verify matches expected, set to VERIFICATION_COMPLETE or VERIFICATION_FAILED
        # 3. Handle retry logic via VERIFICATION_FAILED_TRY_1..4 states
        # Tracked in KNOWN_DEFECTS.md as HIGH severity (code_review-12.1 finding 4).
        pending = blackboard.get(_PENDING_VERIFICATION_READ_KEY)  # PLAN-14 FIX (code_review-12.1 finding 5): use _PENDING_VERIFICATION_READ_KEY constant.
        if pending is None or pending != VerificationState.VERIFICATION_PENDING:
            return None
        return None

    async def on_idle(
        self, module: "Rfm9xSx127xModule", blackboard: "Blackboard"
    ) -> None:
        # PLAN-5 FIX (Issue 4): IDLE handler — background housekeeping.
        return None

    async def on_interrupt(
        self, gpio_pin: int, module: "Rfm9xSx127xModule", blackboard: "Blackboard"
    ) -> None:
        # PLAN-5 FIX (Issue 4): INTERRUPT handler — DIO pin triggered. Dispatch by gpio_pin.
        return None


class FskOokRxState(Rfm9xSx127xMode):
    """FSK/OOK RX mode (0x05)."""
# PLAN-14 NOTE: This class intentionally duplicates the standard operational
# state boilerplate (on_entry/on_exit/on_jiffy/on_idle/on_interrupt) as a
# placeholder for future state-specific behavior. The only current differences
# are INTERVAL (1.0s for standby, 0.1s for active states) and IDLE_ENABLED
# (True for standby/RX, False for TX/FSTX/FSRX/CAD). If state-specific logic
# is needed, refactor to OperationalStateBase with INTERVAL/IDLE_ENABLED
# class attributes. See code_review-12.1 finding 7.

    class _Constants(Enum):
        STATE_BITS = StateBits.FSK_OOK_RX

    # PLAN-5 FIX (Issue 4): FskOokRxState opt-in to timer/idle per state via
    # SchedulerRegistration (0.1s timer, idle enabled). Root cause: base
    # on_jiffy/on_idle/on_interrupt raised NotImplementedError, so the event loop
    # dispatch logged ERROR logs and never ran housekeeping. Cross-reference:
    # rfm9x_sx127x_module.py _event_loop(), rfm9x_sx127x_blackboard.py.
    def on_entry(
        self, module: "Rfm9xSx127xModule", blackboard: "Blackboard"
    ) -> None:
        super().on_entry(module, blackboard)
        self._opt_in_to_scheduler(module, blackboard, interval=0.1, idle_enabled=True)

    def on_exit(
        self, module: "Rfm9xSx127xModule", blackboard: "Blackboard"
    ) -> None:
        self._opt_out_from_scheduler(module, blackboard)
        super().on_exit(module, blackboard)

    async def on_jiffy(
        self, module: "Rfm9xSx127xModule", blackboard: "Blackboard"
    ) -> None:
        # TODO (PLAN-14): Implement frequency verification logic.
        # Intended flow:
        # 1. On first TIMER (VERIFICATION_IDLE): Read frequency registers via SPI,
        #    set pending_verification_read = VERIFICATION_PENDING
        # 2. On subsequent TIMER (VERIFICATION_PENDING): Read back frequency,
        #    verify matches expected, set to VERIFICATION_COMPLETE or VERIFICATION_FAILED
        # 3. Handle retry logic via VERIFICATION_FAILED_TRY_1..4 states
        # Tracked in KNOWN_DEFECTS.md as HIGH severity (code_review-12.1 finding 4).
        pending = blackboard.get(_PENDING_VERIFICATION_READ_KEY)  # PLAN-14 FIX (code_review-12.1 finding 5): use _PENDING_VERIFICATION_READ_KEY constant.
        if pending is None or pending != VerificationState.VERIFICATION_PENDING:
            return None
        return None

    async def on_idle(
        self, module: "Rfm9xSx127xModule", blackboard: "Blackboard"
    ) -> None:
        # PLAN-5 FIX (Issue 4): IDLE handler — background housekeeping.
        return None

    async def on_interrupt(
        self, gpio_pin: int, module: "Rfm9xSx127xModule", blackboard: "Blackboard"
    ) -> None:
        # PLAN-5 FIX (Issue 4): INTERRUPT handler — DIO pin triggered. Dispatch by gpio_pin.
        return None


class LoraRxContinuousState(Rfm9xSx127xMode):
    """LoRa RX continuous mode (0x0D)."""
# PLAN-14 NOTE: This class intentionally duplicates the standard operational
# state boilerplate (on_entry/on_exit/on_jiffy/on_idle/on_interrupt) as a
# placeholder for future state-specific behavior. The only current differences
# are INTERVAL (1.0s for standby, 0.1s for active states) and IDLE_ENABLED
# (True for standby/RX, False for TX/FSTX/FSRX/CAD). If state-specific logic
# is needed, refactor to OperationalStateBase with INTERVAL/IDLE_ENABLED
# class attributes. See code_review-12.1 finding 7.

    class _Constants(Enum):
        STATE_BITS = StateBits.LORA_RXCONTINUOUS

    # PLAN-5 FIX (Issue 4): LoraRxContinuousState opt-in to timer/idle per state
    # via SchedulerRegistration (0.1s timer, idle enabled). Root cause: base
    # on_jiffy/on_idle/on_interrupt raised NotImplementedError, so the event loop
    # dispatch logged ERROR logs and never ran housekeeping. Cross-reference:
    # rfm9x_sx127x_module.py _event_loop(), rfm9x_sx127x_blackboard.py.
    def on_entry(
        self, module: "Rfm9xSx127xModule", blackboard: "Blackboard"
    ) -> None:
        super().on_entry(module, blackboard)
        self._opt_in_to_scheduler(module, blackboard, interval=0.1, idle_enabled=True)

    def on_exit(
        self, module: "Rfm9xSx127xModule", blackboard: "Blackboard"
    ) -> None:
        self._opt_out_from_scheduler(module, blackboard)
        super().on_exit(module, blackboard)

    async def on_jiffy(
        self, module: "Rfm9xSx127xModule", blackboard: "Blackboard"
    ) -> None:
        # TODO (PLAN-14): Implement frequency verification logic.
        # Intended flow:
        # 1. On first TIMER (VERIFICATION_IDLE): Read frequency registers via SPI,
        #    set pending_verification_read = VERIFICATION_PENDING
        # 2. On subsequent TIMER (VERIFICATION_PENDING): Read back frequency,
        #    verify matches expected, set to VERIFICATION_COMPLETE or VERIFICATION_FAILED
        # 3. Handle retry logic via VERIFICATION_FAILED_TRY_1..4 states
        # Tracked in KNOWN_DEFECTS.md as HIGH severity (code_review-12.1 finding 4).
        pending = blackboard.get(_PENDING_VERIFICATION_READ_KEY)  # PLAN-14 FIX (code_review-12.1 finding 5): use _PENDING_VERIFICATION_READ_KEY constant.
        if pending is None or pending != VerificationState.VERIFICATION_PENDING:
            return None
        return None

    async def on_idle(
        self, module: "Rfm9xSx127xModule", blackboard: "Blackboard"
    ) -> None:
        # PLAN-5 FIX (Issue 4): IDLE handler — background housekeeping.
        return None

    async def on_interrupt(
        self, gpio_pin: int, module: "Rfm9xSx127xModule", blackboard: "Blackboard"
    ) -> None:
        # PLAN-5 FIX (Issue 4): INTERRUPT handler — DIO pin triggered. Dispatch by gpio_pin.
        return None


class LoraRxSingleState(Rfm9xSx127xMode):
    """LoRa RX single mode (0x0E)."""
# PLAN-14 NOTE: This class intentionally duplicates the standard operational
# state boilerplate (on_entry/on_exit/on_jiffy/on_idle/on_interrupt) as a
# placeholder for future state-specific behavior. The only current differences
# are INTERVAL (1.0s for standby, 0.1s for active states) and IDLE_ENABLED
# (True for standby/RX, False for TX/FSTX/FSRX/CAD). If state-specific logic
# is needed, refactor to OperationalStateBase with INTERVAL/IDLE_ENABLED
# class attributes. See code_review-12.1 finding 7.

    class _Constants(Enum):
        STATE_BITS = StateBits.LORA_RXSINGLE

    # PLAN-5 FIX (Issue 4): LoraRxSingleState opt-in to timer/idle per state via
    # SchedulerRegistration (0.1s timer, idle enabled). Root cause: base
    # on_jiffy/on_idle/on_interrupt raised NotImplementedError, so the event loop
    # dispatch logged ERROR logs and never ran housekeeping. Cross-reference:
    # rfm9x_sx127x_module.py _event_loop(), rfm9x_sx127x_blackboard.py.
    def on_entry(
        self, module: "Rfm9xSx127xModule", blackboard: "Blackboard"
    ) -> None:
        super().on_entry(module, blackboard)
        self._opt_in_to_scheduler(module, blackboard, interval=0.1, idle_enabled=True)

    def on_exit(
        self, module: "Rfm9xSx127xModule", blackboard: "Blackboard"
    ) -> None:
        self._opt_out_from_scheduler(module, blackboard)
        super().on_exit(module, blackboard)

    async def on_jiffy(
        self, module: "Rfm9xSx127xModule", blackboard: "Blackboard"
    ) -> None:
        # TODO (PLAN-14): Implement frequency verification logic.
        # Intended flow:
        # 1. On first TIMER (VERIFICATION_IDLE): Read frequency registers via SPI,
        #    set pending_verification_read = VERIFICATION_PENDING
        # 2. On subsequent TIMER (VERIFICATION_PENDING): Read back frequency,
        #    verify matches expected, set to VERIFICATION_COMPLETE or VERIFICATION_FAILED
        # 3. Handle retry logic via VERIFICATION_FAILED_TRY_1..4 states
        # Tracked in KNOWN_DEFECTS.md as HIGH severity (code_review-12.1 finding 4).
        pending = blackboard.get(_PENDING_VERIFICATION_READ_KEY)  # PLAN-14 FIX (code_review-12.1 finding 5): use _PENDING_VERIFICATION_READ_KEY constant.
        if pending is None or pending != VerificationState.VERIFICATION_PENDING:
            return None
        return None

    async def on_idle(
        self, module: "Rfm9xSx127xModule", blackboard: "Blackboard"
    ) -> None:
        # PLAN-5 FIX (Issue 4): IDLE handler — background housekeeping.
        return None

    async def on_interrupt(
        self, gpio_pin: int, module: "Rfm9xSx127xModule", blackboard: "Blackboard"
    ) -> None:
        # PLAN-5 FIX (Issue 4): INTERRUPT handler — DIO pin triggered. Dispatch by gpio_pin.
        return None


class LoraCadState(Rfm9xSx127xMode):
    """LoRa CAD mode (0x0F)."""
# PLAN-14 NOTE: This class intentionally duplicates the standard operational
# state boilerplate (on_entry/on_exit/on_jiffy/on_idle/on_interrupt) as a
# placeholder for future state-specific behavior. The only current differences
# are INTERVAL (1.0s for standby, 0.1s for active states) and IDLE_ENABLED
# (True for standby/RX, False for TX/FSTX/FSRX/CAD). If state-specific logic
# is needed, refactor to OperationalStateBase with INTERVAL/IDLE_ENABLED
# class attributes. See code_review-12.1 finding 7.

    class _Constants(Enum):
        STATE_BITS = StateBits.LORA_CAD

    # PLAN-5 FIX (Issue 4): LoraCadState opt-in to timer/idle per state via
    # SchedulerRegistration (0.1s timer, idle disabled). Root cause: base
    # on_jiffy/on_idle/on_interrupt raised NotImplementedError, so the event loop
    # dispatch logged ERROR logs and never ran housekeeping. Cross-reference:
    # rfm9x_sx127x_module.py _event_loop(), rfm9x_sx127x_blackboard.py.
    def on_entry(
        self, module: "Rfm9xSx127xModule", blackboard: "Blackboard"
    ) -> None:
        super().on_entry(module, blackboard)
        self._opt_in_to_scheduler(module, blackboard, interval=0.1, idle_enabled=False)

    def on_exit(
        self, module: "Rfm9xSx127xModule", blackboard: "Blackboard"
    ) -> None:
        self._opt_out_from_scheduler(module, blackboard)
        super().on_exit(module, blackboard)

    async def on_jiffy(
        self, module: "Rfm9xSx127xModule", blackboard: "Blackboard"
    ) -> None:
        # TODO (PLAN-14): Implement frequency verification logic.
        # Intended flow:
        # 1. On first TIMER (VERIFICATION_IDLE): Read frequency registers via SPI,
        #    set pending_verification_read = VERIFICATION_PENDING
        # 2. On subsequent TIMER (VERIFICATION_PENDING): Read back frequency,
        #    verify matches expected, set to VERIFICATION_COMPLETE or VERIFICATION_FAILED
        # 3. Handle retry logic via VERIFICATION_FAILED_TRY_1..4 states
        # Tracked in KNOWN_DEFECTS.md as HIGH severity (code_review-12.1 finding 4).
        pending = blackboard.get(_PENDING_VERIFICATION_READ_KEY)  # PLAN-14 FIX (code_review-12.1 finding 5): use _PENDING_VERIFICATION_READ_KEY constant.
        if pending is None or pending != VerificationState.VERIFICATION_PENDING:
            return None
        return None

    async def on_idle(
        self, module: "Rfm9xSx127xModule", blackboard: "Blackboard"
    ) -> None:
        # PLAN-5 FIX (Issue 4): IDLE handler — background housekeeping.
        return None

    async def on_interrupt(
        self, gpio_pin: int, module: "Rfm9xSx127xModule", blackboard: "Blackboard"
    ) -> None:
        # PLAN-5 FIX (Issue 4): INTERRUPT handler — DIO pin triggered. Dispatch by gpio_pin.
        return None


class StateBitsMapping(Enum):
    FSK_OOK_SLEEP = FskOokSleepState
    LORA_SLEEP = LoraSleepState
    FSK_OOK_STANDBY = FskOokStandbyState
    LORA_STANDBY = LoraStandbyState
    FSK_OOK_FSTX = FskOokFstxState
    LORA_FSTX = LoraFstxState
    FSK_OOK_FSRX = FskOokFsrxState
    LORA_FSRX = LoraFsrxState
    FSK_OOK_TX = FskOokTxState
    LORA_TX = LoraTxState
    FSK_OOK_RX = FskOokRxState
    LORA_RXCONTINUOUS = LoraRxContinuousState
    LORA_RXSINGLE = LoraRxSingleState
    LORA_CAD = LoraCadState
    ERROR_STATE = ErrorState
    NOT_A_RFM9X_SX127X_DEVICE = NotARfm9xSx127xDeviceState
    UNDEFINED_STATE = UndefinedState
    UNKNOWN_STATE = UnknownState
    RESET_STATE = ResetState

    @classmethod
    def from_bits(cls, bits: StateBits) -> "StateBitsMapping":
        # mypy accepts looking up by .name string safely
        return cls[bits.name]


def _assert_state_bits_mapping_complete() -> None:
    mapped = {m.value.STATE_BITS for m in StateBitsMapping}
    all_bits = set(StateBits)
    missing = all_bits - mapped
    extra = mapped - all_bits
    if missing or extra:
        raise RuntimeError(f"StateBitsMapping incomplete: missing={missing}, extra={extra}")


_assert_state_bits_mapping_complete()
