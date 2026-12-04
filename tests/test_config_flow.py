"""Tests for Vaillant Modbus config flow."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from custom_components.vaillant_modbus.const import (
    ACCESS_MODE_READ_ONLY,
    ACCESS_MODE_READ_WRITE,
    CONF_ACCESS_MODE,
    CONF_CONNECTION,
    CONF_HEATING_CIRCUIT_2,
    CONF_HEATING_CIRCUIT_3,
    CONF_SCAN_INTERVAL,
    CONF_UNIT_ID,
    DOMAIN,
)
from homeassistant import config_entries
from homeassistant.components.modbus.const import DATA_MODBUS_HUBS
from homeassistant.const import CONF_HOST, CONF_PORT
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.data_entry_flow import _BaseFlowManagerView
from modbus_connection import ModbusTcpParams
from pytest_homeassistant.common import MockConfigEntry

from .test_coordinator import MockUnit, _active_responses

VALIDATE = "custom_components.vaillant_modbus.config_flow._async_validate_input"
TEMPORARY_UNIT = "custom_components.vaillant_modbus.modbus_api.async_get_temporary_unit"
ENDPOINT = {CONF_HOST: "192.0.2.10", CONF_PORT: 502}


async def _start_user_flow(
    hass: HomeAssistant, user_input: dict[str, object]
) -> config_entries.ConfigFlowResult:
    """Submit the user step directly with raw input.

    Entry setup is stubbed so a created entry never opens a real connection.
    """
    with patch(
        "custom_components.vaillant_modbus.async_setup_entry",
        AsyncMock(return_value=True),
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": config_entries.SOURCE_USER},
            data=user_input,
        )
        await hass.async_block_till_done()
    return result


async def test_user_form_schema_serializes(hass: HomeAssistant) -> None:
    """The setup form must be serializable for the frontend."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    serialized = _BaseFlowManagerView._prepare_result_json(None, result)
    names = [field["name"] for field in serialized["data_schema"]]
    assert names[:3] == [CONF_HOST, CONF_PORT, CONF_UNIT_ID]


async def test_successful_setup(hass: HomeAssistant) -> None:
    """Validate gateway registers and store the normalized TCP endpoint."""
    with patch(VALIDATE, AsyncMock(return_value="1.20.0")) as validate:
        result = await _start_user_flow(
            hass, {CONF_HOST: " Gateway.LAN ", CONF_PORT: 5020, CONF_UNIT_ID: 1}
        )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {
        CONF_HOST: "gateway.lan",
        CONF_PORT: 5020,
        CONF_UNIT_ID: 1,
        "gateway_version": "1.20.0",
    }
    assert result["result"].unique_id == "gateway.lan:5020:1"
    validate.assert_awaited_once()
    assert validate.await_args.args[1] == ModbusTcpParams(host="gateway.lan", port=5020)


async def test_validation_uses_a_temporary_shared_unit(hass: HomeAssistant) -> None:
    """The config flow borrows a temporary unit and reads registers 3000-3005."""
    unit = MockUnit(_active_responses())
    held: list[tuple[ModbusTcpParams, int]] = []

    @asynccontextmanager
    async def _temporary_unit(
        _hass: HomeAssistant, params: ModbusTcpParams, unit_id: int
    ) -> AsyncIterator[MockUnit]:
        held.append((params, unit_id))
        yield unit

    with patch(TEMPORARY_UNIT, _temporary_unit):
        result = await _start_user_flow(hass, {**ENDPOINT, CONF_UNIT_ID: 1})

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert held == [(ModbusTcpParams(host="192.0.2.10", port=502), 1)]
    assert unit.calls == [(3000, 6)]
    assert unit.writes == []


@pytest.mark.parametrize(
    "error", [TimeoutError, ConnectionError("down"), HomeAssistantError("in use")]
)
async def test_connection_not_reachable(
    hass: HomeAssistant, error: BaseException | type[BaseException]
) -> None:
    """Show a meaningful connection error."""
    with patch(VALIDATE, AsyncMock(side_effect=error)):
        result = await _start_user_flow(hass, {**ENDPOINT, CONF_UNIT_ID: 1})
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "cannot_connect"}


@pytest.mark.parametrize(
    ("user_input", "error"),
    [
        ({**ENDPOINT, CONF_UNIT_ID: 248}, "invalid_unit_id"),
        ({CONF_HOST: "", CONF_PORT: 502, CONF_UNIT_ID: 1}, "invalid_host"),
        ({CONF_HOST: "gate way", CONF_PORT: 502, CONF_UNIT_ID: 1}, "invalid_host"),
        ({CONF_HOST: "192.0.2.10", CONF_PORT: 0, CONF_UNIT_ID: 1}, "invalid_port"),
        ({CONF_HOST: "192.0.2.10", CONF_PORT: 65536, CONF_UNIT_ID: 1}, "invalid_port"),
        (
            {**ENDPOINT, CONF_UNIT_ID: 1, CONF_ACCESS_MODE: "write_only"},
            "invalid_access_mode",
        ),
    ],
)
async def test_invalid_input_is_rejected_before_traffic(
    hass: HomeAssistant, user_input: dict[str, object], error: str
) -> None:
    """Reject invalid raw input without touching the gateway."""
    with patch(VALIDATE, AsyncMock()) as validate:
        result = await _start_user_flow(hass, user_input)
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": error}
    validate.assert_not_awaited()


async def test_duplicate_entry(hass: HomeAssistant) -> None:
    """Prevent duplicate endpoint and Unit ID pairs."""
    MockConfigEntry(
        domain=DOMAIN,
        unique_id="192.0.2.10:502:1",
        data={**ENDPOINT, CONF_UNIT_ID: 1},
    ).add_to_hass(hass)
    with patch(VALIDATE, AsyncMock()) as validate:
        result = await _start_user_flow(hass, {**ENDPOINT, CONF_UNIT_ID: 1})
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    validate.assert_not_awaited()


async def test_setup_defaults_to_read_only(hass: HomeAssistant) -> None:
    """A new entry never writes until the user opts in."""
    with patch(VALIDATE, AsyncMock(return_value="1.20.0")):
        result = await _start_user_flow(hass, {**ENDPOINT, CONF_UNIT_ID: 1})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["options"] == {
        CONF_ACCESS_MODE: ACCESS_MODE_READ_ONLY,
        CONF_HEATING_CIRCUIT_2: False,
        CONF_HEATING_CIRCUIT_3: False,
    }


async def test_setup_with_write_access(hass: HomeAssistant) -> None:
    """The chosen access mode is stored as an option, not as entry data."""
    with patch(VALIDATE, AsyncMock(return_value="1.20.0")):
        result = await _start_user_flow(
            hass,
            {**ENDPOINT, CONF_UNIT_ID: 1, CONF_ACCESS_MODE: ACCESS_MODE_READ_WRITE},
        )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["options"] == {
        CONF_ACCESS_MODE: ACCESS_MODE_READ_WRITE,
        CONF_HEATING_CIRCUIT_2: False,
        CONF_HEATING_CIRCUIT_3: False,
    }
    assert CONF_ACCESS_MODE not in result["data"]


async def test_setup_can_enable_one_heating_circuit(hass: HomeAssistant) -> None:
    """Optional circuits are opt-in and can be enabled one at a time."""
    with patch(VALIDATE, AsyncMock(return_value="1.20.0")):
        result = await _start_user_flow(
            hass, {**ENDPOINT, CONF_UNIT_ID: 1, CONF_HEATING_CIRCUIT_2: True}
        )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["options"][CONF_HEATING_CIRCUIT_2] is True
    assert result["options"][CONF_HEATING_CIRCUIT_3] is False


def _legacy_entry(hass: HomeAssistant) -> MockConfigEntry:
    """Add an entry that still borrows a YAML Modbus hub."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Vaillant Modbus Gateway",
        unique_id="legacy:heating:1",
        data={CONF_CONNECTION: "legacy:heating", CONF_UNIT_ID: 1},
        options={CONF_ACCESS_MODE: ACCESS_MODE_READ_ONLY},
    )
    entry.add_to_hass(hass)
    return entry


async def test_reconfigure_moves_legacy_entry_to_tcp(hass: HomeAssistant) -> None:
    """Reconfiguring replaces the hub reference with the TCP endpoint."""
    entry = _legacy_entry(hass)
    result = await entry.start_reconfigure_flow(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure"

    with (
        patch(VALIDATE, AsyncMock(return_value="1.21.0")),
        patch(
            "custom_components.vaillant_modbus.async_get_unit_handle",
            return_value=MockUnit(_active_responses()),
        ),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {CONF_HOST: "192.0.2.20", CONF_PORT: 5020, CONF_UNIT_ID: 1},
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert entry.data == {
        CONF_HOST: "192.0.2.20",
        CONF_PORT: 5020,
        CONF_UNIT_ID: 1,
        "gateway_version": "1.21.0",
    }
    assert entry.unique_id == "192.0.2.20:5020:1"
    assert entry.options[CONF_ACCESS_MODE] == ACCESS_MODE_READ_ONLY


async def test_reconfigure_rejects_endpoint_of_another_entry(
    hass: HomeAssistant,
) -> None:
    """An entry cannot be moved onto another entry's endpoint and unit."""
    MockConfigEntry(
        domain=DOMAIN,
        unique_id="192.0.2.10:502:1",
        data={**ENDPOINT, CONF_UNIT_ID: 1},
    ).add_to_hass(hass)
    entry = _legacy_entry(hass)
    result = await entry.start_reconfigure_flow(hass)

    with patch(VALIDATE, AsyncMock()) as validate:
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {**ENDPOINT, CONF_UNIT_ID: 1}
        )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    validate.assert_not_awaited()
    assert entry.data[CONF_CONNECTION] == "legacy:heating"


async def test_reconfigure_shows_connection_error(hass: HomeAssistant) -> None:
    """A failed validation keeps the entry unchanged and shows the form again."""
    entry = _legacy_entry(hass)
    result = await entry.start_reconfigure_flow(hass)

    with patch(VALIDATE, AsyncMock(side_effect=TimeoutError)):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {**ENDPOINT, CONF_UNIT_ID: 1}
        )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "cannot_connect"}
    assert entry.data[CONF_CONNECTION] == "legacy:heating"


async def _change_access_mode(
    hass: HomeAssistant, options: dict[str, object], new_mode: str
) -> MockConfigEntry:
    """Load an entry, run the options flow, and return the updated entry."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Vaillant Modbus Gateway",
        unique_id="192.0.2.10:502:1",
        data={**ENDPOINT, CONF_UNIT_ID: 1},
        options=options,
    )
    entry.add_to_hass(hass)

    with patch(
        "custom_components.vaillant_modbus.async_get_unit_handle",
        return_value=MockUnit(_active_responses()),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

        result = await hass.config_entries.options.async_init(entry.entry_id)
        assert result["type"] is FlowResultType.FORM
        result = await hass.config_entries.options.async_configure(
            result["flow_id"],
            user_input={
                CONF_SCAN_INTERVAL: str(options[CONF_SCAN_INTERVAL]),
                CONF_ACCESS_MODE: new_mode,
            },
        )
        assert result["type"] is FlowResultType.CREATE_ENTRY
        await hass.async_block_till_done()

    return entry


async def test_options_enable_single_heating_circuit(hass: HomeAssistant) -> None:
    """Enabling circuit 3 alone must leave circuit 2 and the other options alone."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Vaillant Modbus Gateway",
        unique_id="192.0.2.10:502:1",
        data={**ENDPOINT, CONF_UNIT_ID: 1},
        options={
            CONF_SCAN_INTERVAL: 30,
            CONF_ACCESS_MODE: ACCESS_MODE_READ_ONLY,
        },
    )
    entry.add_to_hass(hass)

    with patch(
        "custom_components.vaillant_modbus.async_get_unit_handle",
        return_value=MockUnit(_active_responses()),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        assert entry.runtime_data.data.capabilities.heating_circuits == (1,)

        result = await hass.config_entries.options.async_init(entry.entry_id)
        assert result["type"] is FlowResultType.FORM
        result = await hass.config_entries.options.async_configure(
            result["flow_id"],
            user_input={
                CONF_SCAN_INTERVAL: "30",
                CONF_ACCESS_MODE: ACCESS_MODE_READ_ONLY,
                CONF_HEATING_CIRCUIT_2: False,
                CONF_HEATING_CIRCUIT_3: True,
            },
        )
        assert result["type"] is FlowResultType.CREATE_ENTRY
        await hass.async_block_till_done()

    assert entry.options[CONF_HEATING_CIRCUIT_2] is False
    assert entry.options[CONF_HEATING_CIRCUIT_3] is True
    assert entry.options[CONF_ACCESS_MODE] == ACCESS_MODE_READ_ONLY
    assert int(entry.options[CONF_SCAN_INTERVAL]) == 30
    assert entry.runtime_data.data.capabilities.heating_circuits == (1, 3)
    assert hass.states.get("select.vaillant_heating_circuit_3_mode") is not None
    assert hass.states.get("select.vaillant_heating_circuit_2_mode") is None


async def test_options_switch_to_read_only_keeps_scan_interval(
    hass: HomeAssistant,
) -> None:
    """Changing the access mode must not drop the polling interval."""
    entry = await _change_access_mode(
        hass,
        {CONF_SCAN_INTERVAL: 30, CONF_ACCESS_MODE: ACCESS_MODE_READ_WRITE},
        ACCESS_MODE_READ_ONLY,
    )
    assert entry.options[CONF_ACCESS_MODE] == ACCESS_MODE_READ_ONLY
    assert int(entry.options[CONF_SCAN_INTERVAL]) == 30
    assert entry.runtime_data.read_only is True


async def test_options_switch_back_to_read_write(hass: HomeAssistant) -> None:
    """The way back to writing is a single options change."""
    entry = await _change_access_mode(
        hass,
        {CONF_SCAN_INTERVAL: 10, CONF_ACCESS_MODE: ACCESS_MODE_READ_ONLY},
        ACCESS_MODE_READ_WRITE,
    )
    assert entry.options[CONF_ACCESS_MODE] == ACCESS_MODE_READ_WRITE
    assert int(entry.options[CONF_SCAN_INTERVAL]) == 10
    assert entry.runtime_data.read_only is False


def _yaml_hub_at(hass: HomeAssistant, host: str, port: int) -> None:
    """Register the YAML hub of the legacy entry at a TCP endpoint."""
    hass.data[DATA_MODBUS_HUBS] = {
        "heating": SimpleNamespace(endpoint=("tcp", host, port))
    }


async def test_user_flow_rejects_gateway_of_yaml_hub_entry(
    hass: HomeAssistant,
) -> None:
    """A new entry cannot duplicate a YAML hub entry on the same gateway."""
    _legacy_entry(hass)
    _yaml_hub_at(hass, "192.0.2.10", 502)

    with patch(VALIDATE, AsyncMock()) as validate:
        result = await _start_user_flow(
            hass,
            {
                CONF_HOST: "192.0.2.10",
                CONF_PORT: 502,
                CONF_UNIT_ID: 1,
                CONF_ACCESS_MODE: ACCESS_MODE_READ_ONLY,
            },
        )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured_yaml_hub"
    validate.assert_not_awaited()


async def test_user_flow_allows_other_unit_on_yaml_hub_gateway(
    hass: HomeAssistant,
) -> None:
    """Another unit ID behind the same gateway is not a duplicate."""
    _legacy_entry(hass)
    _yaml_hub_at(hass, "192.0.2.10", 502)

    with patch(VALIDATE, AsyncMock(return_value="1.21.0")):
        result = await _start_user_flow(
            hass,
            {
                CONF_HOST: "192.0.2.10",
                CONF_PORT: 502,
                CONF_UNIT_ID: 2,
                CONF_ACCESS_MODE: ACCESS_MODE_READ_ONLY,
            },
        )
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_reconfigure_moves_legacy_entry_onto_its_own_hub_endpoint(
    hass: HomeAssistant,
) -> None:
    """A YAML hub entry may move to the endpoint its own hub uses."""
    entry = _legacy_entry(hass)
    _yaml_hub_at(hass, "192.0.2.10", 502)
    result = await entry.start_reconfigure_flow(hass)

    with (
        patch(VALIDATE, AsyncMock(return_value="1.21.0")),
        patch(
            "custom_components.vaillant_modbus.async_get_unit_handle",
            return_value=MockUnit(_active_responses()),
        ),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {**ENDPOINT, CONF_UNIT_ID: 1}
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert entry.unique_id == "192.0.2.10:502:1"


async def test_reconfigure_rejects_gateway_of_yaml_hub_entry(
    hass: HomeAssistant,
) -> None:
    """A TCP entry cannot be moved onto the gateway of a YAML hub entry."""
    _legacy_entry(hass)
    _yaml_hub_at(hass, "192.0.2.10", 502)
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="192.0.2.20:502:1",
        data={CONF_HOST: "192.0.2.20", CONF_PORT: 502, CONF_UNIT_ID: 1},
    )
    entry.add_to_hass(hass)
    result = await entry.start_reconfigure_flow(hass)

    with patch(VALIDATE, AsyncMock()) as validate:
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {**ENDPOINT, CONF_UNIT_ID: 1}
        )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured_yaml_hub"
    validate.assert_not_awaited()
    assert entry.data[CONF_HOST] == "192.0.2.20"
