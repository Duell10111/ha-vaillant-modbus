"""Diagnostics for Vaillant Modbus Gateway."""

from __future__ import annotations

from dataclasses import asdict
from typing import Any

from homeassistant.core import HomeAssistant

from .const import (
    CONF_UNIT_ID,
    DEFAULT_HEATING_CIRCUIT_ENABLED,
    HEATING_CIRCUIT_OPTIONS,
    VERSION,
)
from .coordinator import VaillantConfigEntry
from .modbus_api import is_legacy_entry


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: VaillantConfigEntry
) -> dict[str, Any]:
    """Return safe diagnostics without transport addresses or credentials."""
    coordinator = entry.runtime_data
    values = coordinator.data.values
    connection_kind = (
        "home_assistant_modbus_hub"
        if is_legacy_entry(entry.data)
        else "home_assistant_modbus_tcp"
    )
    return {
        "integration_version": VERSION,
        "connection": {
            "kind": connection_kind,
            "identifier": "**REDACTED**",
        },
        "unit_id": int(entry.data[CONF_UNIT_ID]),
        "access_mode": coordinator.access_mode,
        "heating_circuit_options": {
            key: bool(entry.options.get(key, DEFAULT_HEATING_CIRCUIT_ENABLED))
            for key in HEATING_CIRCUIT_OPTIONS.values()
        },
        "gateway_version": values.get("gateway_version"),
        "controller_version": values.get("controller_version"),
        "ebus_active": values.get("ebus_active"),
        "controller_active": values.get("controller_active"),
        "vr71_available": values.get("vr71_available"),
        "capabilities": asdict(coordinator.data.capabilities),
        "last_successful_poll": coordinator.data.last_successful_poll,
        "failed_optional_blocks": coordinator.data.failed_optional_blocks,
    }
