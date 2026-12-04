"""Vaillant Modbus Gateway integration."""

from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import issue_registry as ir

from .const import (
    CONF_ACCESS_MODE,
    CONF_UNIT_ID,
    DOMAIN,
    HEATING_CIRCUIT_OPTIONS,
    LEGACY_ACCESS_MODE,
    MANUFACTURER,
    MESSAGE_SPACING_SECONDS,
    MODEL,
    PLATFORMS,
)
from .coordinator import VaillantConfigEntry, VaillantCoordinator
from .modbus_api import (
    GatewayKey,
    async_gateway_key,
    async_get_unit_handle,
    is_legacy_entry,
)
from .register import REGISTER_DEFINITIONS


@callback
def _async_remove_disabled_heating_circuits(
    hass: HomeAssistant, entry: VaillantConfigEntry, coordinator: VaillantCoordinator
) -> None:
    """Drop registry leftovers of heating circuits that are switched off.

    A disabled circuit follows from the configuration alone and never from a
    register read, so a temporary eBUS or controller outage can never remove
    entities here. Without this, entities of a circuit that is switched off
    would linger unavailable forever, because a reload simply stops recreating
    them.
    """
    enabled = coordinator.data.capabilities.heating_circuits
    entity_registry = er.async_get(hass)
    device_registry = dr.async_get(hass)
    prefix = f"{entry.entry_id}/{coordinator.unit_id}/"

    for number, component in HEATING_CIRCUIT_OPTIONS.items():
        if number in enabled:
            continue
        keys = {
            definition.key
            for definition in REGISTER_DEFINITIONS
            if definition.component == component
        }
        for registry_entry in er.async_entries_for_config_entry(
            entity_registry, entry.entry_id
        ):
            unique_id = registry_entry.unique_id
            if unique_id.startswith(prefix) and unique_id[len(prefix) :] in keys:
                entity_registry.async_remove(registry_entry.entity_id)
        device = device_registry.async_get_device_by_identifier(
            (DOMAIN, f"{prefix}{component}"), entry.entry_id
        )
        if device is not None:
            device_registry.async_update_device(
                device.id, remove_config_entry_id=entry.entry_id
            )


@callback
def _async_register_gateway_device(
    hass: HomeAssistant, entry: VaillantConfigEntry, coordinator: VaillantCoordinator
) -> str:
    """Register the gateway device and return its registry id.

    Component devices reference the gateway by registry id, so it must exist
    before any platform adds entities.
    """
    gateway_version = coordinator.data.values.get("gateway_version")
    device = dr.async_get(hass).async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={(DOMAIN, f"{entry.entry_id}/{coordinator.unit_id}")},
        manufacturer=MANUFACTURER,
        model=MODEL,
        name=entry.title,
        sw_version=str(gateway_version) if gateway_version is not None else None,
    )
    return device.id


def _legacy_hub_issue_id(entry: VaillantConfigEntry) -> str:
    """Return the repair issue ID warning about one entry's legacy YAML hub."""
    return f"legacy_modbus_hub_{entry.entry_id}"


@callback
def _async_update_legacy_hub_issue(
    hass: HomeAssistant, entry: VaillantConfigEntry
) -> None:
    """Raise or clear the repair issue for an entry on a legacy YAML hub."""
    issue_id = _legacy_hub_issue_id(entry)
    if not is_legacy_entry(entry.data):
        ir.async_delete_issue(hass, DOMAIN, issue_id)
        return
    ir.async_create_issue(
        hass,
        DOMAIN,
        issue_id,
        breaks_in_ha_version="2027.10.0",
        is_fixable=False,
        severity=ir.IssueSeverity.WARNING,
        translation_key="legacy_modbus_hub",
        translation_placeholders={"title": entry.title},
    )


DUPLICATE_GATEWAY_ISSUE_PREFIX = "duplicate_gateway_"


@callback
def _async_update_duplicate_gateway_issues(
    hass: HomeAssistant, removed_entry_id: str | None = None
) -> None:
    """Warn about enabled entries that read the same gateway and unit ID.

    Each such entry polls the gateway separately, which multiplies the bus load
    and creates every entity more than once. This typically happens when a new
    TCP entry is added next to an older entry on a YAML hub. One issue covers
    each group of duplicates; issues of resolved groups are removed.
    """
    groups: dict[GatewayKey, list[ConfigEntry]] = {}
    for entry in hass.config_entries.async_entries(
        DOMAIN, include_ignore=False, include_disabled=False
    ):
        if entry.entry_id == removed_entry_id:
            continue
        if (key := async_gateway_key(hass, entry.data)) is not None:
            groups.setdefault(key, []).append(entry)

    wanted: dict[str, str] = {}
    for entries in groups.values():
        if len(entries) < 2:
            continue
        entries.sort(key=lambda entry: entry.entry_id)
        issue_id = DUPLICATE_GATEWAY_ISSUE_PREFIX + "_".join(
            entry.entry_id for entry in entries
        )
        wanted[issue_id] = ", ".join(f'"{entry.title}"' for entry in entries)

    for domain, issue_id in list(ir.async_get(hass).issues):
        if (
            domain == DOMAIN
            and issue_id.startswith(DUPLICATE_GATEWAY_ISSUE_PREFIX)
            and issue_id not in wanted
        ):
            ir.async_delete_issue(hass, DOMAIN, issue_id)
    for issue_id, titles in wanted.items():
        ir.async_create_issue(
            hass,
            DOMAIN,
            issue_id,
            is_fixable=False,
            severity=ir.IssueSeverity.WARNING,
            translation_key="duplicate_gateway",
            translation_placeholders={"entries": titles},
        )


async def async_setup_entry(hass: HomeAssistant, entry: VaillantConfigEntry) -> bool:
    """Set up a Vaillant gateway on a Home Assistant-owned Modbus connection."""
    # Entries created before the access mode existed keep writing as before.
    if CONF_ACCESS_MODE not in entry.options:
        hass.config_entries.async_update_entry(
            entry,
            options={**entry.options, CONF_ACCESS_MODE: LEGACY_ACCESS_MODE},
        )

    _async_update_legacy_hub_issue(hass, entry)
    _async_update_duplicate_gateway_issues(hass)

    unit_id = int(entry.data[CONF_UNIT_ID])
    unit = async_get_unit_handle(hass, entry, unit_id)
    unit.set_message_spacing(MESSAGE_SPACING_SECONDS)

    coordinator = VaillantCoordinator(hass, entry, unit, unit_id)
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator
    coordinator.gateway_device_id = _async_register_gateway_device(
        hass, entry, coordinator
    )

    _async_remove_disabled_heating_circuits(hass, entry, coordinator)

    entry.async_on_unload(
        unit.on_connection_lost(
            lambda: hass.config_entries.async_schedule_reload(entry.entry_id)
        )
    )
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: VaillantConfigEntry) -> bool:
    """Unload a config entry; Home Assistant releases its shared connection hold."""
    unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    # A disabled entry no longer polls, so it no longer counts as a duplicate.
    _async_update_duplicate_gateway_issues(hass)
    return unloaded


async def async_remove_entry(hass: HomeAssistant, entry: VaillantConfigEntry) -> None:
    """Drop the repair issues that a removed entry raised or took part in."""
    ir.async_delete_issue(hass, DOMAIN, _legacy_hub_issue_id(entry))
    _async_update_duplicate_gateway_issues(hass, removed_entry_id=entry.entry_id)
