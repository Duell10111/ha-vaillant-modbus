"""End-to-end config-entry setup and unload tests."""

from types import SimpleNamespace
from unittest.mock import patch

from custom_components import vaillant_modbus
from custom_components.vaillant_modbus.const import (
    ACCESS_MODE_READ_WRITE,
    CONF_ACCESS_MODE,
    CONF_CONNECTION,
    CONF_HEATING_CIRCUIT_2,
    CONF_HEATING_CIRCUIT_3,
    CONF_UNIT_ID,
    DOMAIN,
)
from custom_components.vaillant_modbus.diagnostics import (
    async_get_config_entry_diagnostics,
)
from homeassistant.components.modbus.const import DATA_MODBUS_HUBS
from homeassistant.config_entries import ConfigEntryDisabler, ConfigEntryState
from homeassistant.const import CONF_HOST, CONF_PORT
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import issue_registry as ir
from pytest_homeassistant.common import MockConfigEntry

from .test_coordinator import MockUnit, _active_responses, _vr71_responses


async def test_setup_and_unload_entry(hass: HomeAssistant) -> None:
    """Load all platforms and cleanly unregister them on unload."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Vaillant Modbus Gateway",
        unique_id="192.0.2.10:502:1",
        data={CONF_HOST: "192.0.2.10", CONF_PORT: 502, CONF_UNIT_ID: 1},
    )
    entry.add_to_hass(hass)
    unit = MockUnit(_active_responses())

    with patch(
        "custom_components.vaillant_modbus.async_get_unit_handle",
        return_value=unit,
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED
    assert hass.states.get("sensor.vaillant_system_outdoor_temperature") is not None

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.NOT_LOADED


async def test_existing_entry_keeps_write_access(hass: HomeAssistant) -> None:
    """An entry without a stored access mode is migrated to read-write once."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Vaillant Modbus Gateway",
        unique_id="192.0.2.10:502:1",
        data={CONF_HOST: "192.0.2.10", CONF_PORT: 502, CONF_UNIT_ID: 1},
    )
    entry.add_to_hass(hass)
    unit = MockUnit(_active_responses())
    setups = 0

    original_setup = vaillant_modbus.async_setup_entry

    async def counting_setup(hass: HomeAssistant, entry: MockConfigEntry) -> bool:
        nonlocal setups
        setups += 1
        return await original_setup(hass, entry)

    with (
        patch(
            "custom_components.vaillant_modbus.async_get_unit_handle",
            return_value=unit,
        ),
        patch.object(vaillant_modbus, "async_setup_entry", counting_setup),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED
    assert entry.options[CONF_ACCESS_MODE] == ACCESS_MODE_READ_WRITE
    assert entry.runtime_data.read_only is False
    # Writing the missing option must not trigger a reload loop.
    assert setups == 1

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_disabling_a_circuit_cleans_up_its_registry_entries(
    hass: HomeAssistant,
) -> None:
    """Switching a circuit off removes its entities and device, not circuit 3's."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Vaillant Modbus Gateway",
        unique_id="192.0.2.10:502:1",
        data={CONF_HOST: "192.0.2.10", CONF_PORT: 502, CONF_UNIT_ID: 1},
        options={CONF_HEATING_CIRCUIT_2: True, CONF_HEATING_CIRCUIT_3: True},
    )
    entry.add_to_hass(hass)
    entity_registry = er.async_get(hass)
    device_registry = dr.async_get(hass)

    with patch(
        "custom_components.vaillant_modbus.async_get_unit_handle",
        return_value=MockUnit(_vr71_responses()),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

        assert hass.states.get("select.vaillant_heating_circuit_2_mode") is not None
        device_identifier = (DOMAIN, f"{entry.entry_id}/1/heating_circuit_2")
        assert (
            device_registry.async_get_device_by_identifier(
                device_identifier, entry.entry_id
            )
            is not None
        )

        hass.config_entries.async_update_entry(
            entry,
            options={CONF_HEATING_CIRCUIT_2: False, CONF_HEATING_CIRCUIT_3: True},
        )
        assert await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED
    assert hass.states.get("select.vaillant_heating_circuit_2_mode") is None
    assert (
        device_registry.async_get_device_by_identifier(
            device_identifier, entry.entry_id
        )
        is None
    )
    assert (
        entity_registry.async_get_entity_id(
            "select", DOMAIN, f"{entry.entry_id}/1/heating_circuit_2_mode"
        )
        is None
    )
    # The circuit that stays enabled keeps its entity and its history.
    assert hass.states.get("select.vaillant_heating_circuit_3_mode") is not None
    assert (
        entity_registry.async_get_entity_id(
            "select", DOMAIN, f"{entry.entry_id}/1/heating_circuit_3_mode"
        )
        is not None
    )

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_component_devices_link_to_gateway_by_device_id(
    hass: HomeAssistant,
) -> None:
    """Component devices reference the gateway through its registry id."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Vaillant Modbus Gateway",
        unique_id="192.0.2.10:502:1",
        data={CONF_HOST: "192.0.2.10", CONF_PORT: 502, CONF_UNIT_ID: 1},
    )
    entry.add_to_hass(hass)
    device_registry = dr.async_get(hass)

    with patch(
        "custom_components.vaillant_modbus.async_get_unit_handle",
        return_value=MockUnit(_active_responses()),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    gateway = device_registry.async_get_device_by_identifier(
        (DOMAIN, f"{entry.entry_id}/1"), entry.entry_id
    )
    assert gateway is not None
    assert gateway.via_device_id is None
    assert entry.runtime_data.gateway_device_id == gateway.id

    hot_water = device_registry.async_get_device_by_identifier(
        (DOMAIN, f"{entry.entry_id}/1/hot_water"), entry.entry_id
    )
    assert hot_water is not None
    assert hot_water.via_device_id == gateway.id

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_legacy_hub_entry_raises_repair_issue(hass: HomeAssistant) -> None:
    """An entry on a YAML hub warns before Home Assistant removes the hub API."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Vaillant Modbus Gateway",
        unique_id="legacy:heating:1",
        data={CONF_CONNECTION: "legacy:heating", CONF_UNIT_ID: 1},
    )
    entry.add_to_hass(hass)
    issue_registry = ir.async_get(hass)
    issue_id = f"legacy_modbus_hub_{entry.entry_id}"

    with patch(
        "custom_components.vaillant_modbus.async_get_unit_handle",
        return_value=MockUnit(_active_responses()),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    issue = issue_registry.async_get_issue(DOMAIN, issue_id)
    assert issue is not None
    assert issue.breaks_in_ha_version == "2027.10.0"
    assert issue.translation_key == "legacy_modbus_hub"

    assert await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done()
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is None


async def test_tcp_entry_clears_repair_issue(hass: HomeAssistant) -> None:
    """A reconfigured entry drops the legacy hub warning."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Vaillant Modbus Gateway",
        unique_id="192.0.2.10:502:1",
        data={CONF_HOST: "192.0.2.10", CONF_PORT: 502, CONF_UNIT_ID: 1},
    )
    entry.add_to_hass(hass)
    issue_id = f"legacy_modbus_hub_{entry.entry_id}"
    ir.async_create_issue(
        hass,
        DOMAIN,
        issue_id,
        is_fixable=False,
        severity=ir.IssueSeverity.WARNING,
        translation_key="legacy_modbus_hub",
    )

    with patch(
        "custom_components.vaillant_modbus.async_get_unit_handle",
        return_value=MockUnit(_active_responses()),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert ir.async_get(hass).async_get_issue(DOMAIN, issue_id) is None
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_diagnostics_redact_the_endpoint(hass: HomeAssistant) -> None:
    """Diagnostics name the connection kind but never the address."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Vaillant Modbus Gateway",
        unique_id="192.0.2.10:502:1",
        data={CONF_HOST: "192.0.2.10", CONF_PORT: 5020, CONF_UNIT_ID: 1},
    )
    entry.add_to_hass(hass)
    with patch(
        "custom_components.vaillant_modbus.async_get_unit_handle",
        return_value=MockUnit(_active_responses()),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    result = await async_get_config_entry_diagnostics(hass, entry)
    assert result["connection"] == {
        "kind": "home_assistant_modbus_tcp",
        "identifier": "**REDACTED**",
    }
    assert "192.0.2.10" not in repr(result)
    assert "5020" not in repr(result)
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


def _duplicate_issues(hass: HomeAssistant) -> list[ir.IssueEntry]:
    """Return the duplicate-gateway repair issues of this integration."""
    return [
        issue
        for (domain, issue_id), issue in ir.async_get(hass).issues.items()
        if domain == DOMAIN and issue_id.startswith("duplicate_gateway_")
    ]


async def _setup_duplicate_entries(
    hass: HomeAssistant,
) -> tuple[MockConfigEntry, MockConfigEntry]:
    """Load a YAML hub entry and a TCP entry that read the same gateway."""
    hass.data[DATA_MODBUS_HUBS] = {
        "heating": SimpleNamespace(endpoint=("tcp", "192.0.2.10", 502))
    }
    legacy = MockConfigEntry(
        domain=DOMAIN,
        title="Heating (YAML)",
        unique_id="legacy:heating:1",
        data={CONF_CONNECTION: "legacy:heating", CONF_UNIT_ID: 1},
    )
    tcp = MockConfigEntry(
        domain=DOMAIN,
        title="Heating (TCP)",
        unique_id="192.0.2.10:502:1",
        data={CONF_HOST: "192.0.2.10", CONF_PORT: 502, CONF_UNIT_ID: 1},
    )
    for entry in (legacy, tcp):
        entry.add_to_hass(hass)
        with patch(
            "custom_components.vaillant_modbus.async_get_unit_handle",
            return_value=MockUnit(_active_responses()),
        ):
            assert await hass.config_entries.async_setup(entry.entry_id)
            await hass.async_block_till_done()
    return legacy, tcp


async def test_duplicate_gateway_raises_one_repair_issue(
    hass: HomeAssistant,
) -> None:
    """Entries that read the same gateway and unit share one warning."""
    legacy, tcp = await _setup_duplicate_entries(hass)

    issues = _duplicate_issues(hass)
    assert len(issues) == 1
    assert issues[0].translation_key == "duplicate_gateway"
    assert issues[0].severity is ir.IssueSeverity.WARNING
    assert issues[0].translation_placeholders is not None
    entries = issues[0].translation_placeholders["entries"]
    assert '"Heating (YAML)"' in entries
    assert '"Heating (TCP)"' in entries
    # The endpoint itself never appears in user-visible text.
    assert "192.0.2.10" not in entries

    assert await hass.config_entries.async_remove(tcp.entry_id)
    await hass.async_block_till_done()
    assert _duplicate_issues(hass) == []
    assert await hass.config_entries.async_unload(legacy.entry_id)
    await hass.async_block_till_done()


async def test_disabling_a_duplicate_clears_the_repair_issue(
    hass: HomeAssistant,
) -> None:
    """A disabled entry no longer polls and no longer counts as a duplicate."""
    legacy, tcp = await _setup_duplicate_entries(hass)
    assert len(_duplicate_issues(hass)) == 1

    assert await hass.config_entries.async_set_disabled_by(
        legacy.entry_id, ConfigEntryDisabler.USER
    )
    await hass.async_block_till_done()
    assert _duplicate_issues(hass) == []
    assert await hass.config_entries.async_unload(tcp.entry_id)
    await hass.async_block_till_done()


async def test_other_unit_on_same_gateway_is_not_a_duplicate(
    hass: HomeAssistant,
) -> None:
    """Different unit IDs behind one gateway are separate devices."""
    for unit_id in (1, 2):
        entry = MockConfigEntry(
            domain=DOMAIN,
            unique_id=f"192.0.2.10:502:{unit_id}",
            data={CONF_HOST: "192.0.2.10", CONF_PORT: 502, CONF_UNIT_ID: unit_id},
        )
        entry.add_to_hass(hass)
        with patch(
            "custom_components.vaillant_modbus.async_get_unit_handle",
            return_value=MockUnit(_active_responses()),
        ):
            assert await hass.config_entries.async_setup(entry.entry_id)
            await hass.async_block_till_done()

    assert _duplicate_issues(hass) == []
    for entry in hass.config_entries.async_entries(DOMAIN):
        assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
