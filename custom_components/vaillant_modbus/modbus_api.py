"""Use Home Assistant-owned shared Modbus connections.

New entries hold a unit on Home Assistant's shared connection through
``modbus.async_get_unit``: the entry names the TCP endpoint, and Home Assistant
creates, shares, reconnects, and closes the transport. Entries created on a
YAML ``modbus`` hub keep borrowing that hub until they are reconfigured, because
Home Assistant removes ``modbus.get_hub`` in 2027.10. This module never
constructs, configures, closes, or reconnects a transport itself.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable, Hashable, Mapping
from contextlib import asynccontextmanager
from time import monotonic
from typing import Any, Protocol

from homeassistant.components.modbus import (
    async_get_temporary_unit,
    async_get_unit,
    get_hub,
)
from homeassistant.components.modbus.const import (
    CALL_TYPE_REGISTER_HOLDING,
    CALL_TYPE_WRITE_REGISTER,
)
from homeassistant.components.modbus.const import DOMAIN as MODBUS_DOMAIN
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST, CONF_PORT
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryError
from modbus_connection import ModbusTcpParams

from .const import CONF_CONNECTION, CONF_UNIT_ID, DOMAIN

LEGACY_PREFIX = "legacy:"

type GatewayKey = tuple[Hashable, int]
"""Modbus endpoint and unit ID that identify one gateway."""


class ModbusUnitHandle(Protocol):
    """Subset of the per-unit Modbus API used by this integration."""

    async def read_holding_registers(self, address: int, count: int) -> list[int]: ...

    async def write_register(self, address: int, value: int) -> None: ...

    def set_message_spacing(self, seconds: float) -> None: ...

    def on_connection_lost(
        self, callback: Callable[[], None]
    ) -> Callable[[], None]: ...


class LegacyModbusUnit:
    """Adapt one Home Assistant-owned legacy ModbusHub to a unit handle."""

    def __init__(self, hub: Any, unit_id: int) -> None:
        self._hub = hub
        self._unit_id = unit_id
        self._spacing = 0.0
        self._last_request = 0.0
        self._spacing_lock = asyncio.Lock()

    def set_message_spacing(self, seconds: float) -> None:
        """Set minimum request spacing for this consumer."""
        self._spacing = max(0.0, seconds)

    async def _wait_for_spacing(self) -> None:
        async with self._spacing_lock:
            remaining = self._spacing - (monotonic() - self._last_request)
            if remaining > 0:
                await asyncio.sleep(remaining)
            self._last_request = monotonic()

    async def read_holding_registers(self, address: int, count: int) -> list[int]:
        """Read through the existing serialized Home Assistant hub."""
        await self._wait_for_spacing()
        result = await self._hub.async_pb_call(
            self._unit_id,
            address,
            count,
            CALL_TYPE_REGISTER_HOLDING,
        )
        if result is None or not hasattr(result, "registers"):
            raise ConnectionError(
                f"legacy Modbus hub returned no registers for {address}:{count}"
            )
        return list(result.registers)

    async def write_register(self, address: int, value: int) -> None:
        """Write one holding register via function 0x06 on the existing hub."""
        await self._wait_for_spacing()
        result = await self._hub.async_pb_call(
            self._unit_id,
            address,
            value,
            CALL_TYPE_WRITE_REGISTER,
        )
        if result is None:
            raise ConnectionError(
                f"legacy Modbus hub rejected write to register {address}"
            )

    def on_connection_lost(self, callback: Callable[[], None]) -> Callable[[], None]:
        """Return a no-op unsubscribe; the legacy hub reconnects itself."""

        def _unsubscribe() -> None:
            return None

        return _unsubscribe


class ModernModbusUnit:
    """Normalize errors from the official backend-neutral unit handle."""

    def __init__(self, unit: Any) -> None:
        self._unit = unit

    async def read_holding_registers(self, address: int, count: int) -> list[int]:
        """Read holding registers and normalize backend exceptions."""
        try:
            return list(await self._unit.read_holding_registers(address, count))
        except Exception as err:
            raise ConnectionError(str(err)) from err

    async def write_register(self, address: int, value: int) -> None:
        """Write a register and normalize backend exceptions."""
        try:
            await self._unit.write_register(address, value)
        except Exception as err:
            raise ConnectionError(str(err)) from err

    def set_message_spacing(self, seconds: float) -> None:
        """Delegate minimum request spacing."""
        self._unit.set_message_spacing(seconds)

    def on_connection_lost(self, callback: Callable[[], None]) -> Callable[[], None]:
        """Delegate the connection-lost subscription."""
        return self._unit.on_connection_lost(callback)


def tcp_params(host: str, port: int) -> ModbusTcpParams:
    """Return normalized Modbus TCP parameters for a gateway endpoint."""
    return ModbusTcpParams(host=host.strip(), port=int(port))


def is_legacy_entry(data: Mapping[str, Any]) -> bool:
    """Return whether entry data still borrows a YAML ``modbus`` hub."""
    return CONF_HOST not in data and str(data.get(CONF_CONNECTION, "")).startswith(
        LEGACY_PREFIX
    )


@callback
def async_gateway_key(
    hass: HomeAssistant, data: Mapping[str, Any]
) -> GatewayKey | None:
    """Return the endpoint and unit ID an entry reads, or ``None`` if unknown.

    A YAML hub entry takes the endpoint of its hub without the deprecated
    ``get_hub`` call. Hubs expose ``endpoint`` from Home Assistant 2026.10 on,
    and Home Assistant stores them under the ``modbus`` domain key. An entry
    whose endpoint cannot be established returns ``None`` and therefore never
    counts as a duplicate.
    """
    try:
        unit_id = int(data[CONF_UNIT_ID])
        if CONF_HOST in data:
            params = tcp_params(str(data[CONF_HOST]), int(data[CONF_PORT]))
            return params.endpoint, unit_id
    except KeyError, TypeError, ValueError:
        return None
    if not is_legacy_entry(data):
        return None
    hub_name = str(data[CONF_CONNECTION]).removeprefix(LEGACY_PREFIX)
    hub = hass.data.get(MODBUS_DOMAIN, {}).get(hub_name)
    endpoint = getattr(hub, "endpoint", None)
    return None if endpoint is None else (endpoint, unit_id)


@callback
def async_get_unit_handle(
    hass: HomeAssistant, entry: ConfigEntry, unit_id: int
) -> ModbusUnitHandle:
    """Hold a unit on the shared connection, or adapt a legacy YAML hub.

    The shared connection is released automatically when the entry unloads.
    """
    data = entry.data
    if CONF_HOST in data:
        params = tcp_params(str(data[CONF_HOST]), int(data[CONF_PORT]))
        return ModernModbusUnit(async_get_unit(hass, entry, params, unit_id))
    if is_legacy_entry(data):
        hub_name = str(data[CONF_CONNECTION]).removeprefix(LEGACY_PREFIX)
        return LegacyModbusUnit(get_hub(hass, hub_name), unit_id)
    # Entries made for the never-shipped ``modbus_connection`` integration name
    # no endpoint, so only the user can supply one.
    raise ConfigEntryError(
        translation_domain=DOMAIN, translation_key="reconfigure_required"
    )


@asynccontextmanager
async def async_temporary_unit_handle(
    hass: HomeAssistant, params: ModbusTcpParams, unit_id: int
) -> AsyncIterator[ModbusUnitHandle]:
    """Hold a unit on the shared connection for the duration of a config flow."""
    async with async_get_temporary_unit(hass, params, unit_id) as unit:
        yield ModernModbusUnit(unit)
