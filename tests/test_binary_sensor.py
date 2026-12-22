"""Test binary sensors."""

from collections.abc import Awaitable, Callable

from homeassistant.const import STATE_OFF, STATE_ON, STATE_UNAVAILABLE, Platform
from homeassistant.core import HomeAssistant
import pytest
from pytest_homeassistant.common import MockConfigEntry

from custom_components.smartcar import binary_sensor as binary_sensor_module
from custom_components.smartcar.const import CONF_LOW_BATTERY, EntityDescriptionKey

from . import setup_added_integration


def test_hvac_bool_cast() -> None:
    """Test extraction of HVAC booleans from webhook signal bodies."""
    assert binary_sensor_module._hvac_bool({"value": True}) is True
    assert binary_sensor_module._hvac_bool({"value": False}) is False
    assert binary_sensor_module._hvac_bool({}) is None
    assert binary_sensor_module._hvac_bool(False) is False  # noqa: FBT003
    assert binary_sensor_module._hvac_bool(None) is None


@pytest.mark.usefixtures("enable_all_entities")
@pytest.mark.parametrize("platform", [Platform.BINARY_SENSOR])
@pytest.mark.parametrize(
    "vehicle_fixture", ["vw_id_4", "jaguar_ipace", "byd_seal", "polestar_2"]
)
@pytest.mark.parametrize(
    ("webhook_body", "webhook_headers", "expected"),
    [("all", {"sc-signature": "1234"}, {})],  # JSON fixture
    indirect=["webhook_body"],
    ids=["vehicle_state_all"],
)
async def test_webhook_update(webhook_scenario: Callable[[], Awaitable[None]]) -> None:
    await webhook_scenario()


@pytest.mark.usefixtures("enable_specified_entities")
@pytest.mark.parametrize("vehicle_fixture", ["vw_id_4"])
@pytest.mark.parametrize("enabled_entities", [{EntityDescriptionKey.BATTERY_LOW}])
@pytest.mark.parametrize(
    ("options", "charge", "expected"),
    [
        ({}, 0.25, STATE_ON),
        ({}, 0.30, STATE_OFF),
        ({}, 0.45, STATE_OFF),
        ({CONF_LOW_BATTERY: 50}, 0.45, STATE_ON),
        ({}, None, STATE_UNAVAILABLE),
    ],
    ids=["below_default", "at_default", "above_default", "raised", "no_reading"],
)
async def test_battery_low(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    options: dict,
    charge: float | None,
    expected: str,
) -> None:
    """Battery low follows the stored charge against the configured threshold.

    It reads what the coordinator already holds, so it never costs a call.
    """
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        mock_config_entry, options=options, pref_disable_polling=True
    )
    await setup_added_integration(hass, mock_config_entry)

    coordinator = next(iter(mock_config_entry.runtime_data.coordinators.values()))
    coordinator.async_set_updated_data(
        (coordinator.data or {}) | {"tractionbattery-stateofcharge": {"value": charge}}
    )
    await hass.async_block_till_done()

    state = hass.states.get("binary_sensor.vw_id_4_battery_low")
    assert state is not None
    assert state.state == expected
