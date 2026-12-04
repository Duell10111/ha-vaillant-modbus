"""Config and options flows for Vaillant Modbus Gateway."""

from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import Any, override

import probatio as vol
from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlowWithReload,
)
from homeassistant.const import CONF_HOST, CONF_PORT
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.selector import (
    BooleanSelector,
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
    TextSelector,
)
from modbus_connection import ModbusTcpParams

from .const import (
    ACCESS_MODES,
    CONF_ACCESS_MODE,
    CONF_SCAN_INTERVAL,
    CONF_UNIT_ID,
    DEFAULT_ACCESS_MODE,
    DEFAULT_HEATING_CIRCUIT_ENABLED,
    DEFAULT_PORT,
    DEFAULT_SCAN_INTERVAL,
    DEFAULT_UNIT_ID,
    DOMAIN,
    HEATING_CIRCUIT_OPTIONS,
    LEGACY_ACCESS_MODE,
    MAX_PORT,
    MAX_UNIT_ID,
    MESSAGE_SPACING_SECONDS,
    MIN_PORT,
    NAME,
    SCAN_INTERVAL_OPTIONS,
)
from .coordinator import async_validate_gateway
from .modbus_api import (
    async_gateway_key,
    async_temporary_unit_handle,
    is_legacy_entry,
    tcp_params,
)

_LOGGER = logging.getLogger(__name__)


def _endpoint_schema(defaults: Mapping[str, Any]) -> dict[vol.Marker, Any]:
    """Return the gateway endpoint and unit fields shared by both flows."""
    return {
        vol.Required(CONF_HOST, default=defaults.get(CONF_HOST, vol.UNDEFINED)): (
            TextSelector()
        ),
        vol.Required(CONF_PORT, default=defaults.get(CONF_PORT, DEFAULT_PORT)): (
            NumberSelector(
                NumberSelectorConfig(
                    min=MIN_PORT,
                    max=MAX_PORT,
                    step=1,
                    mode=NumberSelectorMode.BOX,
                )
            )
        ),
        vol.Required(
            CONF_UNIT_ID, default=defaults.get(CONF_UNIT_ID, DEFAULT_UNIT_ID)
        ): NumberSelector(
            NumberSelectorConfig(
                min=1,
                max=MAX_UNIT_ID,
                step=1,
                mode=NumberSelectorMode.BOX,
            )
        ),
    }


def _user_schema() -> vol.Schema:
    """Return the setup form schema."""
    return vol.Schema(
        {
            **_endpoint_schema({}),
            vol.Required(
                CONF_ACCESS_MODE, default=DEFAULT_ACCESS_MODE
            ): _access_mode_selector(),
            **_heating_circuit_schema({}),
        }
    )


def _heating_circuit_schema(
    options: Mapping[str, Any],
) -> dict[vol.Marker, BooleanSelector]:
    """Return one opt-in toggle per optional heating circuit."""
    return {
        vol.Required(
            key,
            default=bool(options.get(key, DEFAULT_HEATING_CIRCUIT_ENABLED)),
        ): BooleanSelector()
        for key in HEATING_CIRCUIT_OPTIONS.values()
    }


def _heating_circuit_input(user_input: Mapping[str, Any]) -> dict[str, bool]:
    """Return the submitted heating-circuit toggles as plain booleans."""
    return {
        key: bool(user_input.get(key, DEFAULT_HEATING_CIRCUIT_ENABLED))
        for key in HEATING_CIRCUIT_OPTIONS.values()
    }


def _access_mode_selector() -> SelectSelector:
    """Return the shared access-mode selector used by both flows."""
    return SelectSelector(
        SelectSelectorConfig(
            options=list(ACCESS_MODES),
            mode=SelectSelectorMode.LIST,
            translation_key="access_mode",
        )
    )


def _parse_endpoint(
    user_input: Mapping[str, Any], errors: dict[str, str]
) -> tuple[ModbusTcpParams, int] | None:
    """Validate the submitted endpoint and unit, recording the first error."""
    try:
        unit_id = int(user_input[CONF_UNIT_ID])
    except KeyError, TypeError, ValueError:
        errors["base"] = "invalid_unit_id"
        return None
    if not 1 <= unit_id <= MAX_UNIT_ID:
        errors["base"] = "invalid_unit_id"
        return None

    host = str(user_input.get(CONF_HOST, "")).strip()
    if not host or any(char.isspace() for char in host):
        errors["base"] = "invalid_host"
        return None

    try:
        port = int(user_input.get(CONF_PORT, DEFAULT_PORT))
    except TypeError, ValueError:
        errors["base"] = "invalid_port"
        return None
    if not MIN_PORT <= port <= MAX_PORT:
        errors["base"] = "invalid_port"
        return None

    return tcp_params(host, port), unit_id


def _unique_id(params: ModbusTcpParams, unit_id: int) -> str:
    """Return the unique ID of a gateway endpoint and unit."""
    return f"{params.host}:{params.port}:{unit_id}"


async def _async_validate_input(
    hass: HomeAssistant, params: ModbusTcpParams, unit_id: int
) -> str:
    """Validate the endpoint by reading the SV2 gateway identification block."""
    async with async_temporary_unit_handle(hass, params, unit_id) as unit:
        unit.set_message_spacing(MESSAGE_SPACING_SECONDS)
        return await async_validate_gateway(unit)


async def _async_try_validate(
    hass: HomeAssistant,
    params: ModbusTcpParams,
    unit_id: int,
    errors: dict[str, str],
) -> str | None:
    """Return the gateway version, or record why validation failed."""
    try:
        return await _async_validate_input(hass, params, unit_id)
    except HomeAssistantError, OSError, TimeoutError, ValueError:
        errors["base"] = "cannot_connect"
    except Exception:  # pragma: no cover - defensive HA boundary
        _LOGGER.exception("Unexpected error while validating Vaillant gateway")
        errors["base"] = "unknown"
    return None


def _entry_data(
    params: ModbusTcpParams, unit_id: int, gateway_version: str
) -> dict[str, Any]:
    """Return config entry data for a gateway reached over shared Modbus TCP."""
    return {
        CONF_HOST: params.host,
        CONF_PORT: params.port,
        CONF_UNIT_ID: unit_id,
        "gateway_version": gateway_version,
    }


def _duplicate_abort_reason(
    hass: HomeAssistant,
    entries: list[ConfigEntry],
    params: ModbusTcpParams,
    unit_id: int,
) -> str | None:
    """Return why another entry already reads this gateway, if one does.

    This catches entries on a YAML hub that point at the same endpoint, which
    the endpoint-based unique ID cannot see.
    """
    key = (params.endpoint, unit_id)
    duplicates = [
        entry for entry in entries if async_gateway_key(hass, entry.data) == key
    ]
    if not duplicates:
        return None
    if any(is_legacy_entry(entry.data) for entry in duplicates):
        return "already_configured_yaml_hub"
    return "already_configured"


class VaillantOptionsFlow(OptionsFlowWithReload):
    """Manage polling options and reload the entry after changes."""

    @override
    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Configure the coordinator polling interval and the access mode."""
        if user_input is not None:
            scan_interval = int(user_input[CONF_SCAN_INTERVAL])
            access_mode = str(user_input[CONF_ACCESS_MODE])
            # Options are replaced wholesale, so always write every key.
            return self.async_create_entry(
                title="",
                data={
                    CONF_SCAN_INTERVAL: scan_interval,
                    CONF_ACCESS_MODE: access_mode,
                    **_heating_circuit_input(user_input),
                },
            )

        current = int(
            self.config_entry.options.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL)
        )
        current_access_mode = str(
            self.config_entry.options.get(CONF_ACCESS_MODE, LEGACY_ACCESS_MODE)
        )
        return self.async_show_form(
            step_id="init",
            data_schema=vol.Schema(
                {
                    vol.Required(
                        CONF_SCAN_INTERVAL, default=str(current)
                    ): SelectSelector(
                        SelectSelectorConfig(
                            options=[
                                str(interval) for interval in SCAN_INTERVAL_OPTIONS
                            ],
                            mode=SelectSelectorMode.DROPDOWN,
                            translation_key="scan_interval",
                        )
                    ),
                    vol.Required(
                        CONF_ACCESS_MODE, default=current_access_mode
                    ): _access_mode_selector(),
                    **_heating_circuit_schema(self.config_entry.options),
                }
            ),
        )


class VaillantConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle setup of a Vaillant gateway on a shared Modbus connection."""

    VERSION = 1

    @staticmethod
    @callback
    @override
    def async_get_options_flow(
        _config_entry: Any,
    ) -> VaillantOptionsFlow:
        """Return the options flow."""
        return VaillantOptionsFlow()

    @override
    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Enter the gateway endpoint and unit ID, then validate the gateway."""
        errors: dict[str, str] = {}

        if user_input is not None:
            access_mode = str(user_input.get(CONF_ACCESS_MODE, DEFAULT_ACCESS_MODE))
            endpoint = _parse_endpoint(user_input, errors)
            if endpoint is not None and access_mode not in ACCESS_MODES:
                errors["base"] = "invalid_access_mode"
            elif endpoint is not None:
                params, unit_id = endpoint
                await self.async_set_unique_id(_unique_id(params, unit_id))
                self._abort_if_unique_id_configured()
                if reason := _duplicate_abort_reason(
                    self.hass,
                    self._async_current_entries(include_ignore=False),
                    params,
                    unit_id,
                ):
                    return self.async_abort(reason=reason)

                gateway_version = await _async_try_validate(
                    self.hass, params, unit_id, errors
                )
                if gateway_version is not None:
                    existing = self._async_current_entries()
                    title = NAME if not existing else f"{NAME} {unit_id}"
                    return self.async_create_entry(
                        title=title,
                        data=_entry_data(params, unit_id, gateway_version),
                        options={
                            CONF_ACCESS_MODE: access_mode,
                            **_heating_circuit_input(user_input),
                        },
                    )

        return self.async_show_form(
            step_id="user",
            data_schema=self.add_suggested_values_to_schema(
                _user_schema(), user_input or {}
            ),
            errors=errors,
        )

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Move an entry to another endpoint or off a legacy YAML hub."""
        entry = self._get_reconfigure_entry()
        errors: dict[str, str] = {}

        if user_input is not None:
            endpoint = _parse_endpoint(user_input, errors)
            if endpoint is not None:
                params, unit_id = endpoint
                unique_id = _unique_id(params, unit_id)
                others = [
                    other
                    for other in self._async_current_entries(include_ignore=False)
                    if other.entry_id != entry.entry_id
                ]
                if any(other.unique_id == unique_id for other in others):
                    return self.async_abort(reason="already_configured")
                if reason := _duplicate_abort_reason(
                    self.hass, others, params, unit_id
                ):
                    return self.async_abort(reason=reason)

                gateway_version = await _async_try_validate(
                    self.hass, params, unit_id, errors
                )
                if gateway_version is not None:
                    return self.async_update_reload_and_abort(
                        entry,
                        unique_id=unique_id,
                        data=_entry_data(params, unit_id, gateway_version),
                    )

        return self.async_show_form(
            step_id="reconfigure",
            data_schema=self.add_suggested_values_to_schema(
                vol.Schema(_endpoint_schema(entry.data)), user_input or {}
            ),
            errors=errors,
        )
