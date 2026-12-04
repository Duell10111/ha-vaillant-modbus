"""Tests for borrowing Home Assistant-owned Modbus connections."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from custom_components.vaillant_modbus.const import (
    CONF_CONNECTION,
    CONF_UNIT_ID,
    DOMAIN,
)
from custom_components.vaillant_modbus.modbus_api import (
    LegacyModbusUnit,
    ModernModbusUnit,
    async_gateway_key,
    async_get_unit_handle,
    is_legacy_entry,
)
from homeassistant.components.modbus.const import (
    CALL_TYPE_REGISTER_HOLDING,
    CALL_TYPE_WRITE_REGISTER,
    DATA_MODBUS_HUBS,
)
from homeassistant.const import CONF_HOST, CONF_PORT
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryError
from modbus_connection import ModbusTcpParams
from pytest_homeassistant.common import MockConfigEntry

MODULE = "custom_components.vaillant_modbus.modbus_api"


def _entry(hass: HomeAssistant, data: dict[str, object]) -> MockConfigEntry:
    entry = MockConfigEntry(domain=DOMAIN, data=data)
    entry.add_to_hass(hass)
    return entry


async def test_tcp_entry_holds_a_shared_unit(hass: HomeAssistant) -> None:
    """A TCP entry asks Home Assistant for a unit on the shared connection."""
    entry = _entry(hass, {CONF_HOST: "192.0.2.10", CONF_PORT: 5020, CONF_UNIT_ID: 3})
    shared_unit = MagicMock()
    with patch(f"{MODULE}.async_get_unit", return_value=shared_unit) as get_unit:
        handle = async_get_unit_handle(hass, entry, 3)

    get_unit.assert_called_once_with(
        hass, entry, ModbusTcpParams(host="192.0.2.10", port=5020), 3
    )
    assert isinstance(handle, ModernModbusUnit)
    handle.set_message_spacing(1.0)
    shared_unit.set_message_spacing.assert_called_once_with(1.0)


async def test_legacy_entry_borrows_the_yaml_hub(hass: HomeAssistant) -> None:
    """An entry on a YAML hub keeps using that hub."""
    entry = _entry(hass, {CONF_CONNECTION: "legacy:heating", CONF_UNIT_ID: 1})
    hub = SimpleNamespace(
        async_pb_call=AsyncMock(return_value=SimpleNamespace(registers=[1, 2]))
    )
    with (
        patch(f"{MODULE}.get_hub", return_value=hub) as get_hub,
        patch(f"{MODULE}.async_get_unit") as get_unit,
    ):
        handle = async_get_unit_handle(hass, entry, 1)

    get_hub.assert_called_once_with(hass, "heating")
    get_unit.assert_not_called()
    assert isinstance(handle, LegacyModbusUnit)
    assert await handle.read_holding_registers(3000, 2) == [1, 2]
    await handle.write_register(1, 5)
    assert hub.async_pb_call.await_args_list[0].args == (
        1,
        3000,
        2,
        CALL_TYPE_REGISTER_HOLDING,
    )
    assert hub.async_pb_call.await_args_list[1].args == (
        1,
        1,
        5,
        CALL_TYPE_WRITE_REGISTER,
    )


async def test_entry_without_endpoint_requires_reconfiguration(
    hass: HomeAssistant,
) -> None:
    """Entries for the never-shipped connection integration cannot set up."""
    entry = _entry(hass, {CONF_CONNECTION: "some-entry-id", CONF_UNIT_ID: 1})
    with (
        patch(f"{MODULE}.async_get_unit") as get_unit,
        patch(f"{MODULE}.get_hub") as get_hub,
        pytest.raises(ConfigEntryError) as err,
    ):
        async_get_unit_handle(hass, entry, 1)

    assert err.value.translation_key == "reconfigure_required"
    get_unit.assert_not_called()
    get_hub.assert_not_called()


async def test_modern_unit_normalizes_backend_errors() -> None:
    """Backend exceptions surface as ConnectionError for the coordinator."""
    unit = MagicMock()
    unit.read_holding_registers = AsyncMock(side_effect=RuntimeError("timeout"))
    unit.write_register = AsyncMock(side_effect=RuntimeError("closed"))
    handle = ModernModbusUnit(unit)
    with pytest.raises(ConnectionError):
        await handle.read_holding_registers(3000, 6)
    with pytest.raises(ConnectionError):
        await handle.write_register(1, 1)


@pytest.mark.parametrize(
    ("data", "legacy"),
    [
        ({CONF_CONNECTION: "legacy:heating"}, True),
        ({CONF_HOST: "192.0.2.10", CONF_PORT: 502}, False),
        ({CONF_CONNECTION: "some-entry-id"}, False),
    ],
)
def test_is_legacy_entry(data: dict[str, object], legacy: bool) -> None:
    """Only hub references count as legacy entries."""
    assert is_legacy_entry(data) is legacy


async def test_gateway_key_of_tcp_entry(hass: HomeAssistant) -> None:
    """A TCP entry is keyed by its normalized endpoint and unit ID."""
    key = async_gateway_key(
        hass, {CONF_HOST: " Gateway.Example ", CONF_PORT: 502, CONF_UNIT_ID: 1}
    )
    assert key == (("tcp", "gateway.example", 502), 1)


async def test_gateway_key_of_legacy_entry_uses_hub_endpoint(
    hass: HomeAssistant,
) -> None:
    """A YAML hub entry takes the hub's endpoint without calling get_hub."""
    hass.data[DATA_MODBUS_HUBS] = {
        "heating": SimpleNamespace(endpoint=("tcp", "192.0.2.10", 502))
    }
    with patch(f"{MODULE}.get_hub") as get_hub:
        key = async_gateway_key(
            hass, {CONF_CONNECTION: "legacy:heating", CONF_UNIT_ID: 2}
        )
    assert key == (("tcp", "192.0.2.10", 502), 2)
    get_hub.assert_not_called()


@pytest.mark.parametrize(
    "data",
    [
        {CONF_CONNECTION: "legacy:missing", CONF_UNIT_ID: 1},
        {CONF_CONNECTION: "legacy:no_endpoint", CONF_UNIT_ID: 1},
        {CONF_CONNECTION: "modbus_connection:abc", CONF_UNIT_ID: 1},
        {CONF_HOST: "192.0.2.10", CONF_PORT: "invalid", CONF_UNIT_ID: 1},
        {CONF_HOST: "192.0.2.10", CONF_PORT: 502},
    ],
)
async def test_gateway_key_is_unknown(
    hass: HomeAssistant, data: dict[str, object]
) -> None:
    """Entries without an established endpoint never count as duplicates."""
    hass.data[DATA_MODBUS_HUBS] = {"no_endpoint": SimpleNamespace()}
    assert async_gateway_key(hass, data) is None
