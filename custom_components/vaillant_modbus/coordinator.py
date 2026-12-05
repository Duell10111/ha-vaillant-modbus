"""Coordinator and shared Modbus I/O for the Vaillant SV2 gateway."""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .const import (
    ACCESS_MODE_READ_ONLY,
    CONF_ACCESS_MODE,
    CONF_HEATING_CIRCUIT_2,
    CONF_HEATING_CIRCUIT_3,
    CONF_SCAN_INTERVAL,
    DEFAULT_HEATING_CIRCUIT_ENABLED,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
    ENERGY_COUNTER_CONFIRMATIONS,
    ENERGY_COUNTER_MAX_POWER_W,
    ENERGY_COUNTER_MAX_STEP_WH,
    HEATING_CIRCUIT_OPTIONS,
    LEGACY_ACCESS_MODE,
    MIN_SCAN_INTERVAL,
)
from .modbus_api import ModbusUnitHandle
from .register import (
    POLL_BLOCK_BY_KEY,
    POLL_BLOCKS,
    REGISTER_BY_KEY,
    REGISTER_DEFINITIONS,
    RegisterBlock,
    RegisterDefinition,
    decode_registers,
    encode_register,
)

_LOGGER = logging.getLogger(__name__)

# Re-probe conservative optional capabilities every 30 minutes at the default
# interval. This permits hardware added later to be discovered after a reload
# without hammering a gateway that does not have that component.
_OPTIONAL_PROBE_INTERVAL = timedelta(minutes=30)

_WH_PER_UNIT = {"Wh": 1, "kWh": 1000}
_COUNTER_DEFINITIONS = tuple(
    definition
    for definition in REGISTER_DEFINITIONS
    if definition.state_class == "total_increasing" and definition.unit in _WH_PER_UNIT
)


@dataclass(slots=True)
class _CounterState:
    """Last accepted reading of an energy counter and any pending candidate."""

    value: float
    time: datetime
    pending: float | None = None
    pending_time: datetime | None = None
    pending_count: int = 0


def _counter_step_plausible(
    previous: float, value: float, elapsed: timedelta, unit: str
) -> bool:
    """Return whether a counter may move from previous to value in elapsed."""
    step_wh = (value - previous) * _WH_PER_UNIT[unit]
    allowed_wh = max(
        ENERGY_COUNTER_MAX_STEP_WH,
        ENERGY_COUNTER_MAX_POWER_W * elapsed.total_seconds() / 3600,
    )
    return 0 <= step_wh <= allowed_wh


@dataclass(frozen=True, slots=True)
class VaillantCapabilities:
    """Capabilities from configuration, gateway status, and valid reads."""

    has_vr71: bool = False
    # Circuits 2 and 3 are configured, not detected: an operator may run them
    # without the gateway reporting a VR71, and may switch off circuits that
    # exist but are unused.
    heating_circuits: tuple[int, ...] = (1,)
    has_heat_pump: bool = False
    has_heater_1: bool = False
    has_heater_2: bool = False


@dataclass(frozen=True, slots=True)
class VaillantData:
    """One coherent coordinator snapshot."""

    values: dict[str, Any] = field(default_factory=dict)
    raw_registers: dict[int, int] = field(default_factory=dict)
    available_blocks: frozenset[str] = frozenset()
    failed_optional_blocks: dict[str, str] = field(default_factory=dict)
    capabilities: VaillantCapabilities = VaillantCapabilities()
    last_successful_poll: datetime | None = None


type VaillantConfigEntry = ConfigEntry["VaillantCoordinator"]


class VaillantCoordinator(DataUpdateCoordinator[VaillantData]):
    """Poll all logical values through one shared per-unit Modbus handle."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry: VaillantConfigEntry,
        unit: ModbusUnitHandle,
        unit_id: int,
    ) -> None:
        """Initialize the coordinator."""
        scan_interval = max(
            MIN_SCAN_INTERVAL,
            int(entry.options.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL)),
        )
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=DOMAIN,
            update_interval=timedelta(seconds=scan_interval),
            always_update=False,
        )
        self.unit = unit
        self.unit_id = unit_id
        # Registry id of the gateway device, set during entry setup so component
        # devices can link to it through ``via_device_id``.
        self.gateway_device_id: str | None = None
        self._write_lock = asyncio.Lock()
        self._last_optional_probe: datetime | None = None
        self._reported_failed_blocks: set[str] = set()
        self._counters: dict[str, _CounterState] = {}

    def _enabled_heating_circuits(self) -> tuple[int, ...]:
        """Return the heating circuits enabled for this entry."""
        options = self.config_entry.options
        return (
            1,
            *(
                number
                for number, key in HEATING_CIRCUIT_OPTIONS.items()
                if bool(options.get(key, DEFAULT_HEATING_CIRCUIT_ENABLED))
            ),
        )

    async def _async_read_block(self, block: RegisterBlock) -> list[int]:
        """Read and validate a single contiguous holding-register block."""
        words = await self.unit.read_holding_registers(block.address, block.count)
        if len(words) != block.count:
            raise ValueError(
                f"block {block.key} returned {len(words)} registers, "
                f"expected {block.count}"
            )
        if any(not isinstance(word, int) or not 0 <= word <= 0xFFFF for word in words):
            raise ValueError(f"block {block.key} returned invalid register data")
        return words

    @staticmethod
    def _decode_values(
        raw_registers: dict[int, int], available_blocks: set[str]
    ) -> dict[str, Any]:
        """Decode all definitions whose complete source block is available."""
        values: dict[str, Any] = {}
        for definition in REGISTER_DEFINITIONS:
            if definition.block not in available_blocks:
                continue
            words = [
                raw_registers[address]
                for address in range(
                    definition.address, definition.address + definition.width
                )
            ]
            values[definition.key] = decode_registers(definition, words)
        return values

    def _infer_capabilities(
        self,
        values: dict[str, Any],
        raw_registers: dict[int, int],
        available_blocks: set[str],
        previous: VaillantCapabilities,
    ) -> VaillantCapabilities:
        """Infer only capabilities backed by explicit or meaningful evidence."""
        has_vr71 = values.get("vr71_available") is True
        has_heat_pump = previous.has_heat_pump or (
            "heat_pump" in available_blocks
            and any(raw_registers.get(address, 0) != 0 for address in range(500, 508))
        )
        has_heater_1 = previous.has_heater_1 or bool(
            {"heater1_status", "heater1_energy"} & available_blocks
        )
        # There is no presence register for VR32. A successful all-zero read is
        # not sufficient evidence because the gateway may return placeholders.
        has_heater_2 = previous.has_heater_2 or (
            (
                "heater2_status" in available_blocks
                and any(
                    raw_registers.get(address, 0) != 0 for address in range(1200, 1213)
                )
            )
            or (
                "heater2_energy" in available_blocks
                and any(
                    raw_registers.get(address, 0) != 0 for address in range(1250, 1266)
                )
            )
        )
        return VaillantCapabilities(
            has_vr71=has_vr71,
            heating_circuits=self._enabled_heating_circuits(),
            has_heat_pump=has_heat_pump,
            has_heater_1=has_heater_1,
            has_heater_2=has_heater_2,
        )

    def _filter_counters(self, values: dict[str, Any], now: datetime) -> None:
        """Hold back implausible energy counter readings in place.

        A rejected reading is replaced by the last accepted value. It becomes
        the new baseline only once it and the following readings have formed
        a plausible series for ENERGY_COUNTER_CONFIRMATIONS polls in a row.
        """
        for definition in _COUNTER_DEFINITIONS:
            key = definition.key
            value = values.get(key)
            if not isinstance(value, (int, float)) or isinstance(value, bool):
                continue
            state = self._counters.get(key)
            if state is None:
                self._counters[key] = _CounterState(value, now)
                continue
            unit = str(definition.unit)
            if _counter_step_plausible(state.value, value, now - state.time, unit):
                if state.pending is not None:
                    _LOGGER.debug("Energy counter %s is plausible again", key)
                self._counters[key] = _CounterState(value, now)
                continue

            if (
                state.pending is not None
                and state.pending_time is not None
                and _counter_step_plausible(
                    state.pending, value, now - state.pending_time, unit
                )
            ):
                state.pending_count += 1
            else:
                state.pending_count = 1
            state.pending = value
            state.pending_time = now

            if state.pending_count >= ENERGY_COUNTER_CONFIRMATIONS:
                _LOGGER.warning(
                    "Energy counter %s moved from %s to %s %s and stayed there "
                    "for %s polls; accepting it as the new reading",
                    key,
                    state.value,
                    value,
                    unit,
                    state.pending_count,
                )
                self._counters[key] = _CounterState(value, now)
                continue

            if state.pending_count == 1:
                _LOGGER.warning(
                    "Ignoring implausible energy counter %s: %s %s after %s %s",
                    key,
                    value,
                    unit,
                    state.value,
                    unit,
                )
            values[key] = state.value

    def _optional_probe_due(self, now: datetime) -> bool:
        return (
            self._last_optional_probe is None
            or now - self._last_optional_probe >= _OPTIONAL_PROBE_INTERVAL
        )

    @staticmethod
    def _should_read_block(
        block: RegisterBlock,
        capabilities: VaillantCapabilities,
        probe_optional: bool,
    ) -> bool:
        if block.capability is None:
            return True
        if block.capability == CONF_HEATING_CIRCUIT_2:
            return 2 in capabilities.heating_circuits
        if block.capability == CONF_HEATING_CIRCUIT_3:
            return 3 in capabilities.heating_circuits
        if block.capability == "heat_pump":
            return capabilities.has_heat_pump or probe_optional
        if block.capability == "heater_2":
            return capabilities.has_heater_2 or probe_optional
        return False

    async def _async_update_data(self) -> VaillantData:
        """Poll the gateway in blocks of no more than sixteen registers."""
        now = dt_util.utcnow()
        raw_registers: dict[int, int] = {}
        available_blocks: set[str] = set()
        failed_optional_blocks: dict[str, str] = {}

        gateway_block = POLL_BLOCK_BY_KEY["gateway"]
        try:
            gateway_words = await self._async_read_block(gateway_block)
        except (OSError, TimeoutError, ValueError) as err:
            raise UpdateFailed(
                f"Unable to read Vaillant gateway unit {self.unit_id}: {err}"
            ) from err

        raw_registers.update(
            {
                gateway_block.address + offset: word
                for offset, word in enumerate(gateway_words)
            }
        )
        available_blocks.add(gateway_block.key)
        gateway_values = self._decode_values(raw_registers, available_blocks)

        # The gateway explicitly reports eBUS and controller liveness. Do not
        # surface stale subsystem data or waste bus traffic while either is down.
        if not gateway_values["ebus_active"] or not gateway_values["controller_active"]:
            previous = (
                self.data.capabilities
                if self.data is not None
                else VaillantCapabilities()
            )
            return VaillantData(
                values=gateway_values,
                raw_registers=raw_registers,
                available_blocks=frozenset(available_blocks),
                capabilities=VaillantCapabilities(
                    has_vr71=gateway_values["vr71_available"],
                    heating_circuits=self._enabled_heating_circuits(),
                    has_heat_pump=previous.has_heat_pump,
                    has_heater_1=previous.has_heater_1,
                    has_heater_2=previous.has_heater_2,
                ),
                last_successful_poll=now,
            )

        initial_capabilities = VaillantCapabilities(
            has_vr71=gateway_values["vr71_available"],
            heating_circuits=self._enabled_heating_circuits(),
            has_heat_pump=(
                self.data.capabilities.has_heat_pump if self.data is not None else False
            ),
            has_heater_1=(
                self.data.capabilities.has_heater_1 if self.data is not None else False
            ),
            has_heater_2=(
                self.data.capabilities.has_heater_2 if self.data is not None else False
            ),
        )
        probe_optional = self._optional_probe_due(now)
        if probe_optional:
            self._last_optional_probe = now

        for block in POLL_BLOCKS:
            if block.key == gateway_block.key or not self._should_read_block(
                block, initial_capabilities, probe_optional
            ):
                continue
            try:
                words = await self._async_read_block(block)
            except (OSError, TimeoutError, ValueError) as err:
                if not block.optional:
                    raise UpdateFailed(
                        f"Required block {block.key} failed: {err}"
                    ) from err
                failed_optional_blocks[block.key] = str(err)
                continue
            raw_registers.update(
                {block.address + offset: word for offset, word in enumerate(words)}
            )
            available_blocks.add(block.key)

        values = self._decode_values(raw_registers, available_blocks)
        self._filter_counters(values, now)
        failed_keys = set(failed_optional_blocks)
        for block_key in failed_keys - self._reported_failed_blocks:
            block = POLL_BLOCK_BY_KEY[block_key]
            _LOGGER.debug(
                "Optional Modbus block %s (%s-%s) unavailable: %s",
                block.key,
                block.address,
                block.end,
                failed_optional_blocks[block_key],
            )
        for block_key in self._reported_failed_blocks - failed_keys:
            _LOGGER.debug("Optional Modbus block %s is available again", block_key)
        self._reported_failed_blocks = failed_keys

        capabilities = self._infer_capabilities(
            values, raw_registers, available_blocks, initial_capabilities
        )
        return VaillantData(
            values=values,
            raw_registers=raw_registers,
            available_blocks=frozenset(available_blocks),
            failed_optional_blocks=failed_optional_blocks,
            capabilities=capabilities,
            last_successful_poll=now,
        )

    def definition_is_supported(self, definition: RegisterDefinition) -> bool:
        """Return whether an entity should be created for the detected system."""
        component = definition.component
        capabilities = self.data.capabilities
        if component in {"gateway", "system", "hot_water", "heating_circuit_1"}:
            return True
        if component == CONF_HEATING_CIRCUIT_2:
            return 2 in capabilities.heating_circuits
        if component == CONF_HEATING_CIRCUIT_3:
            return 3 in capabilities.heating_circuits
        if component == "heat_pump":
            return capabilities.has_heat_pump
        if component == "heater_1":
            return capabilities.has_heater_1
        if component == "heater_2":
            return capabilities.has_heater_2
        return False

    def definition_is_available(self, definition: RegisterDefinition) -> bool:
        """Return whether the definition has fresh, valid source data."""
        if definition.block not in self.data.available_blocks:
            return False
        if definition.component != "gateway" and (
            self.data.values.get("ebus_active") is not True
            or self.data.values.get("controller_active") is not True
        ):
            return False
        return definition.key in self.data.values

    @property
    def access_mode(self) -> str:
        """Return the configured access mode for this entry."""
        return str(self.config_entry.options.get(CONF_ACCESS_MODE, LEGACY_ACCESS_MODE))

    @property
    def read_only(self) -> bool:
        """Return whether writes to the heating system are disabled."""
        return self.access_mode == ACCESS_MODE_READ_ONLY

    async def async_write_value(
        self, definition: RegisterDefinition, value: object
    ) -> None:
        """Safely encode, write with function 0x06, and refresh shared state."""
        # Checked before encoding so that read-only mode has no path to bus I/O.
        if self.read_only:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="read_only_mode",
                translation_placeholders={"key": definition.key},
            )
        raw = encode_register(definition, value)
        if not self.definition_is_available(definition):
            raise HomeAssistantError(
                f"{definition.key} is unavailable and cannot be written"
            )

        async with self._write_lock:
            try:
                await self.unit.write_register(definition.address, raw)
            except (OSError, TimeoutError, ValueError) as err:
                raise HomeAssistantError(
                    f"Unable to write {definition.key}: {err}"
                ) from err
        await self.async_request_refresh()


async def async_validate_gateway(unit: ModbusUnitHandle) -> str:
    """Validate a unit by reading the complete gateway identification block."""
    words = await unit.read_holding_registers(3000, 6)
    if len(words) != 6 or any(
        not isinstance(word, int) or not 0 <= word <= 0xFFFF for word in words
    ):
        raise ValueError("Invalid response for gateway registers 3000-3005")
    return str(decode_registers(REGISTER_BY_KEY["gateway_version"], words[:3]))
