"""Tests for the Heatit WiFi climate platform.

These drive the entity object directly instead of going through
``hass.states``. The entity reports through the native temperature
properties that Home Assistant 2026.11 introduced, and the Home Assistant
that ``pytest-homeassistant-custom-component`` pins is older than that, so
asking the core to render the state here would test the core's version, not
our logic. The platform wiring is covered by ``test_integration.py``, which
loads the integration into a real Home Assistant container.
"""
from __future__ import annotations

import copy
from typing import Any
from unittest.mock import AsyncMock

import pytest

from homeassistant.components.climate import (
    ATTR_TEMPERATURE,
    PRESET_ECO,
    PRESET_NONE,
    HVACAction,
    HVACMode,
)
from homeassistant.const import UnitOfTemperature

from custom_components.heatit_wifi.climate import HeatitWiFiThermostat

from .conftest import DEVICE_ID, DEVICE_NAME, WIFI6_STATUS, WIFI7_RELAY_STATUS


class FakeCoordinator:
    """The slice of DataUpdateCoordinator the climate entity touches."""

    def __init__(self, data: dict[str, Any] | None) -> None:
        self.data = data
        self.last_update_success = True

    def async_set_updated_data(self, data: dict[str, Any]) -> None:
        self.data = data


def _thermostat(
    status: dict[str, Any] | None, **params: Any
) -> tuple[HeatitWiFiThermostat, AsyncMock]:
    """Build a thermostat over a status payload, overriding parameters."""
    status = copy.deepcopy(status) if status is not None else None
    if status is not None and params:
        status.setdefault("parameters", {}).update(params)
    api = AsyncMock()
    api.set_parameter.return_value = {"status": "Success"}
    entity = HeatitWiFiThermostat(
        FakeCoordinator(status), api, DEVICE_NAME, DEVICE_ID
    )
    return entity, api


@pytest.mark.parametrize(
    ("sensor_mode", "external", "expected"),
    [
        (1, 100.0, 21.5),  # internal sensor
        (2, 100.0, 21.5),  # internal with floor limiter, still the internal probe
        (0, 100.0, 23.0),  # floor sensor
        (4, 18.5, 18.5),  # external sensor
        (3, 100.0, None),  # a disconnected NTC reads exactly 100.0
    ],
)
async def test_current_temperature_follows_the_sensor_mode(
    sensor_mode: int, external: float, expected: float | None
) -> None:
    entity, _ = _thermostat(
        WIFI6_STATUS, sensorMode=sensor_mode
    )
    entity.coordinator.data["externalTemperature"] = external
    assert entity.native_current_temperature == expected


@pytest.mark.parametrize(
    ("operating_mode", "expected"),
    [
        (1, 22.0),  # heatingSetpoint
        (2, 24.0),  # coolingSetpoint
        (3, 18.0),  # ecoSetpoint
        (0, None),  # off: no setpoint applies
    ],
)
async def test_target_temperature_follows_the_operating_mode(
    operating_mode: int, expected: float | None
) -> None:
    entity, _ = _thermostat(WIFI6_STATUS, operatingMode=operating_mode)
    assert entity.native_target_temperature == expected


@pytest.mark.parametrize(
    ("operating_mode", "hvac_mode", "preset"),
    [
        (0, HVACMode.OFF, PRESET_NONE),
        (1, HVACMode.HEAT, PRESET_NONE),
        (2, HVACMode.COOL, PRESET_NONE),
        (3, HVACMode.HEAT, PRESET_ECO),  # eco is a preset, not a mode
    ],
)
async def test_operating_mode_maps_to_hvac_mode_and_preset(
    operating_mode: int, hvac_mode: HVACMode, preset: str
) -> None:
    entity, _ = _thermostat(WIFI6_STATUS, operatingMode=operating_mode)
    assert entity.hvac_mode is hvac_mode
    assert entity.preset_mode == preset


@pytest.mark.parametrize(
    ("state", "operating_mode", "expected"),
    [
        ("heating", 1, HVACAction.HEATING),
        ("cooling", 2, HVACAction.COOLING),
        ("idle", 1, HVACAction.IDLE),
        ("idle", 0, HVACAction.OFF),  # idle while off reads as off
        ("Heating", 1, HVACAction.HEATING),  # the spec capitalizes, firmware does not
        ("close", 1, None),  # relay wording, no thermostat action
    ],
)
async def test_state_maps_to_hvac_action(
    state: str, operating_mode: int, expected: HVACAction | None
) -> None:
    entity, _ = _thermostat(WIFI6_STATUS, operatingMode=operating_mode)
    entity.coordinator.data["state"] = state
    assert entity.hvac_action is expected


async def test_relay_mode_makes_the_thermostat_unavailable() -> None:
    """A WiFi7 in Relay mode (sensorMode 7) is not a thermostat."""
    relay, _ = _thermostat(WIFI7_RELAY_STATUS)
    assert relay.available is False
    thermostat, _ = _thermostat(WIFI6_STATUS)
    assert thermostat.available is True


async def test_unreachable_device_reports_nothing() -> None:
    """Before the first successful poll the coordinator holds no data."""
    entity, _ = _thermostat(None)
    assert entity.native_current_temperature is None
    assert entity.native_target_temperature is None
    assert entity.hvac_mode is HVACMode.OFF
    assert entity.hvac_action is HVACAction.OFF


async def test_set_temperature_writes_the_setpoint_of_the_active_mode() -> None:
    """In eco the setpoint written is ecoSetpoint, not heatingSetpoint."""
    entity, api = _thermostat(WIFI6_STATUS, operatingMode=3)
    await entity.async_set_temperature(**{ATTR_TEMPERATURE: 19.5})
    api.set_parameter.assert_awaited_once_with("ecoSetpoint", 19.5)
    # Applied locally, so the UI does not snap back before the next poll.
    assert entity.native_target_temperature == 19.5


async def test_set_temperature_does_nothing_while_off() -> None:
    """The device rejects a setpoint in Off, so the entity never sends one."""
    entity, api = _thermostat(WIFI6_STATUS, operatingMode=0)
    await entity.async_set_temperature(**{ATTR_TEMPERATURE: 21.0})
    api.set_parameter.assert_not_awaited()


async def test_set_temperature_without_a_temperature_writes_nothing() -> None:
    entity, api = _thermostat(WIFI6_STATUS)
    await entity.async_set_temperature(hvac_mode=HVACMode.HEAT)
    api.set_parameter.assert_not_awaited()


@pytest.mark.parametrize(
    ("hvac_mode", "expected"),
    [(HVACMode.OFF, 0), (HVACMode.HEAT, 1), (HVACMode.COOL, 2)],
)
async def test_set_hvac_mode(hvac_mode: HVACMode, expected: int) -> None:
    entity, api = _thermostat(WIFI6_STATUS)
    await entity.async_set_hvac_mode(hvac_mode)
    api.set_parameter.assert_awaited_once_with("operatingMode", expected)
    assert entity.hvac_mode is hvac_mode


async def test_unsupported_hvac_mode_writes_nothing() -> None:
    entity, api = _thermostat(WIFI6_STATUS)
    await entity.async_set_hvac_mode(HVACMode.AUTO)
    api.set_parameter.assert_not_awaited()


@pytest.mark.parametrize(
    ("preset", "expected"), [(PRESET_ECO, 3), (PRESET_NONE, 1)]
)
async def test_set_preset_mode(preset: str, expected: int) -> None:
    entity, api = _thermostat(WIFI6_STATUS, operatingMode=1)
    await entity.async_set_preset_mode(preset)
    api.set_parameter.assert_awaited_once_with("operatingMode", expected)
    assert entity.preset_mode == preset


async def test_unsupported_preset_writes_nothing() -> None:
    entity, api = _thermostat(WIFI6_STATUS)
    await entity.async_set_preset_mode("boost")
    api.set_parameter.assert_not_awaited()


async def test_setpoint_resolution_matches_the_device() -> None:
    """heatingSetpoint is multipleOf 0.5 between 5 and 40 in the API spec."""
    entity, _ = _thermostat(WIFI6_STATUS)
    assert entity.target_temperature_step == 0.5
    assert entity.min_temp == 5
    assert entity.max_temp == 40


async def test_reports_through_the_native_temperature_properties() -> None:
    """Home Assistant 2027.11 stops reading the pre-2026.11 names.

    Guards against a revert of #6: the deprecated names must stay
    unimplemented so the core reads the native ones.
    """
    assert HeatitWiFiThermostat._attr_native_temperature_unit is (
        UnitOfTemperature.CELSIUS
    )
    for native, deprecated in (
        ("native_current_temperature", "current_temperature"),
        ("native_target_temperature", "target_temperature"),
    ):
        assert native in HeatitWiFiThermostat.__dict__
        assert deprecated not in HeatitWiFiThermostat.__dict__
