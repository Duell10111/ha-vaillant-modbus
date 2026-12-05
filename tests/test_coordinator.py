"""Tests for pooled polling and partial failure behavior."""

from __future__ import annotations

from collections.abc import Callable
from datetime import timedelta
from typing import Any

import pytest
from custom_components.vaillant_modbus.const import (
    ACCESS_MODE_READ_ONLY,
    ACCESS_MODE_READ_WRITE,
    CONF_ACCESS_MODE,
    CONF_HEATING_CIRCUIT_2,
    CONF_HEATING_CIRCUIT_3,
    CONF_UNIT_ID,
    DOMAIN,
)
from custom_components.vaillant_modbus.coordinator import VaillantCoordinator
from custom_components.vaillant_modbus.register import REGISTER_BY_KEY
from freezegun.api import FrozenDateTimeFactory
from homeassistant.const import CONF_HOST, CONF_PORT
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from pytest_homeassistant.common import MockConfigEntry


class MockUnit:
    """Small in-memory per-unit Modbus handle."""

    def __init__(
        self,
        responses: dict[int, list[int]] | None = None,
        failing: set[int] | None = None,
    ) -> None:
        self.responses = responses or {}
        self.failing = failing or set()
        self.calls: list[tuple[int, int]] = []
        self.writes: list[tuple[int, int]] = []

    async def read_holding_registers(self, address: int, count: int) -> list[int]:
        self.calls.append((address, count))
        if address in self.failing:
            raise TimeoutError(f"timeout at {address}")
        return self.responses.get(address, [0] * count)

    async def write_register(self, address: int, value: int) -> None:
        self.writes.append((address, value))

    def set_message_spacing(self, seconds: float) -> None:
        return None

    def on_connection_lost(self, callback: Callable[[], None]) -> Callable[[], None]:
        return lambda: None


def _entry(
    hass: HomeAssistant, options: dict[str, Any] | None = None
) -> MockConfigEntry:
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_HOST: "192.0.2.10", CONF_PORT: 502, CONF_UNIT_ID: 1},
        options=options or {},
    )
    entry.add_to_hass(hass)
    return entry


def _active_responses() -> dict[int, list[int]]:
    return {
        3000: [1, 20, 0, 1, 1, 0],
        1: [500, 450, 0, 50, 100, 60, 30, 1],
        100: [350, 340, 120, 150, 700, 1, 210, 180, 1, 0, 200],
        500: [500, 0xFF9C, 0xFFCE, 0, 180, 1, 0xFF2E, 1],
        550: [0xFFCE, 720, 0, 8, 1],
        560: [0, 1, 0, 2, 0, 3, 0, 4],
        1000: [0, 0, 0, 0, 0, 45, 2, 50, 1, 1, 0, 50, 35],
        1050: list(range(1, 17)),
        1200: [0] * 13,
        1250: [0] * 16,
    }


async def test_successful_poll(hass: HomeAssistant) -> None:
    """Poll pooled blocks and decode coherent values."""
    unit = MockUnit(_active_responses())
    coordinator = VaillantCoordinator(hass, _entry(hass), unit, 1)

    await coordinator.async_refresh()

    assert coordinator.last_update_success
    assert coordinator.data.values["gateway_version"] == "1.20.0"
    assert coordinator.data.values["outdoor_temperature"] == -5.0
    assert coordinator.data.values["system_gas_energy_heating"] == 1
    assert coordinator.data.capabilities.has_heat_pump
    assert all(count <= 16 for _, count in unit.calls)


async def test_timeout_on_required_gateway(hass: HomeAssistant) -> None:
    """A gateway timeout fails the coordinator update."""
    coordinator = VaillantCoordinator(hass, _entry(hass), MockUnit(failing={3000}), 1)
    await coordinator.async_refresh()
    assert not coordinator.last_update_success
    assert "Unable to read Vaillant gateway" in str(coordinator.last_exception)


async def test_partial_optional_block_failure(hass: HomeAssistant) -> None:
    """One optional block is recorded without failing the whole update."""
    unit = MockUnit(_active_responses(), failing={500})
    coordinator = VaillantCoordinator(hass, _entry(hass), unit, 1)
    await coordinator.async_refresh()
    assert coordinator.last_update_success
    assert "heat_pump" in coordinator.data.failed_optional_blocks
    assert "gateway_version" in coordinator.data.values


async def test_gateway_offline(hass: HomeAssistant) -> None:
    """An unreachable gateway is distinct from optional component loss."""
    coordinator = VaillantCoordinator(hass, _entry(hass), MockUnit(failing={3000}), 1)
    await coordinator.async_refresh()
    assert not coordinator.last_update_success
    assert coordinator.data is None


async def test_ebus_inactive(hass: HomeAssistant) -> None:
    """eBUS inactivity keeps gateway diagnostics but skips subsystem traffic."""
    unit = MockUnit({3000: [1, 20, 0, 0, 1, 0]})
    coordinator = VaillantCoordinator(hass, _entry(hass), unit, 1)
    await coordinator.async_refresh()
    assert coordinator.last_update_success
    assert coordinator.data.values["ebus_active"] is False
    assert unit.calls == [(3000, 6)]
    assert coordinator.data.available_blocks == frozenset({"gateway"})


async def test_write_rejected_in_read_only_mode(hass: HomeAssistant) -> None:
    """Read-only mode rejects the write before any bus traffic can happen."""
    unit = MockUnit(_active_responses())
    entry = _entry(hass, {CONF_ACCESS_MODE: ACCESS_MODE_READ_ONLY})
    coordinator = VaillantCoordinator(hass, entry, unit, 1)
    await coordinator.async_refresh()

    with pytest.raises(HomeAssistantError) as err:
        await coordinator.async_write_value(
            REGISTER_BY_KEY["hot_water_target_temperature"], 50.0
        )

    assert err.value.translation_key == "read_only_mode"
    assert unit.writes == []


async def test_write_allowed_in_read_write_mode(hass: HomeAssistant) -> None:
    """Read-write mode keeps the existing encode-and-write behavior."""
    unit = MockUnit(_active_responses())
    entry = _entry(hass, {CONF_ACCESS_MODE: ACCESS_MODE_READ_WRITE})
    coordinator = VaillantCoordinator(hass, entry, unit, 1)
    await coordinator.async_refresh()

    await coordinator.async_write_value(
        REGISTER_BY_KEY["hot_water_target_temperature"], 50.0
    )

    assert unit.writes == [(1, 500)]
    await coordinator.async_shutdown()


async def test_missing_access_mode_option_writes(hass: HomeAssistant) -> None:
    """An entry without a stored access mode keeps writing as it did before."""
    unit = MockUnit(_active_responses())
    coordinator = VaillantCoordinator(hass, _entry(hass), unit, 1)
    await coordinator.async_refresh()

    assert coordinator.access_mode == ACCESS_MODE_READ_WRITE
    assert coordinator.read_only is False
    await coordinator.async_write_value(
        REGISTER_BY_KEY["hot_water_target_temperature"], 50.0
    )
    assert unit.writes == [(1, 500)]
    await coordinator.async_shutdown()


def _vr71_responses() -> dict[int, list[int]]:
    """Gateway responses of a system that reports a VR71 extension."""
    responses = _active_responses()
    responses[3000] = [1, 20, 0, 1, 1, 1]
    responses[150] = [350, 340, 120, 150, 700, 1, 210, 180, 1, 0, 200]
    responses[200] = [360, 350, 130, 160, 710, 1, 215, 185, 1, 0, 205]
    return responses


async def test_optional_circuits_are_off_by_default(hass: HomeAssistant) -> None:
    """A reported VR71 alone must not poll or expose circuits 2 and 3."""
    unit = MockUnit(_vr71_responses())
    coordinator = VaillantCoordinator(hass, _entry(hass), unit, 1)

    await coordinator.async_refresh()

    assert coordinator.data.capabilities.has_vr71 is True
    assert coordinator.data.capabilities.heating_circuits == (1,)
    assert 150 not in [address for address, _ in unit.calls]
    assert 200 not in [address for address, _ in unit.calls]
    for key in ("heating_circuit_2_mode", "heating_circuit_3_mode"):
        assert not coordinator.definition_is_supported(REGISTER_BY_KEY[key])


async def test_enabled_circuit_is_polled_without_vr71(hass: HomeAssistant) -> None:
    """An enabled circuit is polled even when the gateway reports no VR71."""
    unit = MockUnit(_active_responses() | {150: [1] * 11})
    entry = _entry(hass, {CONF_HEATING_CIRCUIT_2: True})
    coordinator = VaillantCoordinator(hass, entry, unit, 1)

    await coordinator.async_refresh()

    assert coordinator.data.capabilities.has_vr71 is False
    assert coordinator.data.capabilities.heating_circuits == (1, 2)
    assert (150, 11) in unit.calls
    assert coordinator.definition_is_supported(
        REGISTER_BY_KEY["heating_circuit_2_mode"]
    )


async def test_circuits_are_gated_independently(hass: HomeAssistant) -> None:
    """Switching off circuit 2 must leave circuit 3 polled and exposed."""
    unit = MockUnit(_vr71_responses())
    entry = _entry(hass, {CONF_HEATING_CIRCUIT_2: False, CONF_HEATING_CIRCUIT_3: True})
    coordinator = VaillantCoordinator(hass, entry, unit, 1)

    await coordinator.async_refresh()

    assert coordinator.data.capabilities.heating_circuits == (1, 3)
    assert (150, 11) not in unit.calls
    assert (200, 11) in unit.calls
    assert not coordinator.definition_is_supported(
        REGISTER_BY_KEY["heating_circuit_2_mode"]
    )
    assert coordinator.definition_is_supported(
        REGISTER_BY_KEY["heating_circuit_3_mode"]
    )
    assert coordinator.data.values["heating_circuit_3_flow_temperature"] == 35.0


async def test_disabled_circuit_stays_off_while_ebus_is_down(
    hass: HomeAssistant,
) -> None:
    """Circuit gating is configuration-driven and survives an eBUS outage."""
    responses = _vr71_responses()
    responses[3000] = [1, 20, 0, 0, 1, 1]
    entry = _entry(hass, {CONF_HEATING_CIRCUIT_3: True})
    coordinator = VaillantCoordinator(hass, entry, MockUnit(responses), 1)

    await coordinator.async_refresh()

    assert coordinator.data.values["ebus_active"] is False
    assert coordinator.data.capabilities.heating_circuits == (1, 3)


def _uint64(value: int) -> list[int]:
    return [(value >> shift) & 0xFFFF for shift in (48, 32, 16, 0)]


def _heater_energy(heating_wh: int, hot_water_wh: int) -> list[int]:
    """Block 1050: gas heating, gas hot water, electrical heating/hot water."""
    return [0] * 8 + _uint64(heating_wh) + _uint64(hot_water_wh)


async def _poll(
    coordinator: VaillantCoordinator,
    unit: MockUnit,
    freezer: FrozenDateTimeFactory,
    heating_wh: int,
    hot_water_wh: int,
    minutes: float = 15,
) -> Any:
    freezer.tick(timedelta(minutes=minutes))
    unit.responses[1050] = _heater_energy(heating_wh, hot_water_wh)
    await coordinator.async_refresh()
    return coordinator.data.values["heater_1_electrical_energy_hot_water"]


async def test_energy_counter_ignores_crossed_value(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """A single poll carrying another counter's value is not passed on.

    Reproduces the gateway reporting the heating counter as hot-water energy
    for one poll, followed by the correct value again.
    """
    unit = MockUnit(_active_responses())
    coordinator = VaillantCoordinator(hass, _entry(hass), unit, 1)

    assert await _poll(coordinator, unit, freezer, 4_574_532, 598_816) == 598_816
    assert await _poll(coordinator, unit, freezer, 4_575_282, 4_575_282) == 598_816
    assert await _poll(coordinator, unit, freezer, 4_576_013, 598_816) == 598_816
    assert await _poll(coordinator, unit, freezer, 4_576_700, 599_234) == 599_234
    assert coordinator.data.values["heater_1_electrical_energy_heating"] == 4_576_700


async def test_energy_counter_ignores_single_drop(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """A counter that drops for one poll keeps its previous value."""
    unit = MockUnit(_active_responses())
    coordinator = VaillantCoordinator(hass, _entry(hass), unit, 1)

    assert await _poll(coordinator, unit, freezer, 1_000, 598_816) == 598_816
    assert await _poll(coordinator, unit, freezer, 1_000, 0) == 598_816
    assert await _poll(coordinator, unit, freezer, 1_000, 599_000) == 599_000


async def test_energy_counter_accepts_confirmed_reset(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """A genuine reset passes once it has been consistent for several polls."""
    unit = MockUnit(_active_responses())
    coordinator = VaillantCoordinator(hass, _entry(hass), unit, 1)

    assert await _poll(coordinator, unit, freezer, 1_000, 598_816) == 598_816
    assert await _poll(coordinator, unit, freezer, 1_000, 10) == 598_816
    assert await _poll(coordinator, unit, freezer, 1_000, 200) == 598_816
    assert await _poll(coordinator, unit, freezer, 1_000, 900) == 900
    assert await _poll(coordinator, unit, freezer, 1_000, 1_500) == 1_500


async def test_energy_counter_allows_growth_after_outage(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """The allowed step grows with the time since the last accepted reading."""
    unit = MockUnit(_active_responses())
    coordinator = VaillantCoordinator(hass, _entry(hass), unit, 1)

    assert await _poll(coordinator, unit, freezer, 1_000, 598_816) == 598_816
    assert (
        await _poll(coordinator, unit, freezer, 1_000, 698_816, minutes=24 * 60)
        == 698_816
    )


async def test_energy_counter_in_kwh_uses_same_limits(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """System counters in kWh are bounded by the same energy allowance."""
    unit = MockUnit(_active_responses())
    coordinator = VaillantCoordinator(hass, _entry(hass), unit, 1)
    key = "system_electrical_energy_hot_water"

    unit.responses[560] = [0, 0, 0, 4575, 0, 0, 0, 598]
    await coordinator.async_refresh()
    freezer.tick(timedelta(minutes=15))
    unit.responses[560] = [0, 0, 0, 4576, 0, 0, 0, 4576]
    await coordinator.async_refresh()
    assert coordinator.data.values[key] == 598
    freezer.tick(timedelta(minutes=15))
    unit.responses[560] = [0, 0, 0, 4577, 0, 0, 0, 599]
    await coordinator.async_refresh()
    assert coordinator.data.values[key] == 599
