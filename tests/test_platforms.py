"""Tests for the entity platforms, driven through states and actions."""

from collections.abc import Iterator
from typing import Any
from unittest.mock import MagicMock, patch

from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
import pytest
from pytest_homeassistant.common import MockConfigEntry
from pyzaptec import RequestConnectionError

from custom_components.zaptec.const import DOMAIN
from custom_components.zaptec.coordinator import ZaptecUpdateCoordinator
from custom_components.zaptec.manager import ZaptecManager
from tests.conftest import reseed, setup_integration

INSTALLATION_ID = "inst-mock-1"
CHARGER_ID = "chg-mock-1"

INSTALLATION_DATA = {
    "Id": INSTALLATION_ID,
    "Active": True,
    "IsRequiredAuthentication": False,
    "AuthenticationType": "Native",
    "AvailableCurrent": 16,
    "MaxCurrent": 25,
    "ThreeToOnePhaseSwitchCurrent": 10,
}
CHARGER_DATA = {
    "Id": CHARGER_ID,
    "Active": True,
    "IsOnline": False,
    "ChargerOperationMode": "Connected_Requesting",
    "ChargerMinCurrent": 6.0,
    "ChargerMaxCurrent": 16.0,
    "ChargeCurrentInstallationMaxLimit": 20.0,
    # pyzaptec keeps this one as a string
    "HmiBrightness": "0.5",
    "PermanentCableLock": False,
    "AuthenticationRequired": True,
    "CompletedSession": {"Energy": 12.5, "AuthenticationCode": "nfc-1234"},
    "FirmwareCurrentVersion": "1.0.0",
    "FirmwareAvailableVersion": "2.0.0",
}


@pytest.fixture
def installation(mock_zaptec: MagicMock) -> MagicMock:
    """The mocked installation, with data for its entities."""
    installation = mock_zaptec.installations[0]
    reseed(installation, INSTALLATION_DATA)
    return installation


@pytest.fixture
def charger(mock_zaptec: MagicMock) -> MagicMock:
    """The mocked charger, with data for its entities."""
    charger = mock_zaptec.chargers[0]
    reseed(charger, CHARGER_DATA)
    return charger


@pytest.fixture
def trigger_poll() -> Iterator[MagicMock]:
    """Replace the delayed polls that follow a write."""
    with patch.object(ZaptecUpdateCoordinator, "trigger_poll", autospec=True) as mock:
        yield mock


def _entity_id(hass: HomeAssistant, platform: str, unique_id: str) -> str:
    """Return the entity id of the entity with this unique id."""
    entity_id = er.async_get(hass).async_get_entity_id(platform, DOMAIN, unique_id)
    assert entity_id is not None
    return entity_id


async def _refresh_charger(
    hass: HomeAssistant, manager: ZaptecManager, charger: MagicMock, **changes: Any
) -> None:
    """Change the charger's data and let the entities read it."""
    reseed(charger, CHARGER_DATA | changes)
    await manager.device_coordinators[charger.id].async_refresh()
    await hass.async_block_till_done()


@pytest.mark.usefixtures("installation", "charger")
@pytest.mark.parametrize(
    ("platform", "unique_id", "expected"),
    [
        # The "active" entities have the bare device id as unique id
        ("binary_sensor", INSTALLATION_ID, "on"),
        ("binary_sensor", CHARGER_ID, "on"),
        ("binary_sensor", f"{INSTALLATION_ID}_is_required_authentication", "off"),
        ("binary_sensor", f"{CHARGER_ID}_is_online", "off"),
        ("binary_sensor", f"{CHARGER_ID}_authentication_required", "on"),
        ("number", f"{INSTALLATION_ID}_available_current", "16"),
        ("number", f"{INSTALLATION_ID}_three_to_one_phase_switch_current", "10"),
        ("number", f"{CHARGER_ID}_charger_min_current", "6.0"),
        ("number", f"{CHARGER_ID}_charger_max_current", "16.0"),
        ("number", f"{CHARGER_ID}_hmi_brightness", "50.0"),
        ("sensor", f"{INSTALLATION_ID}_max_current", "25"),
        ("sensor", f"{INSTALLATION_ID}_authentication_type", "native"),
        ("sensor", f"{CHARGER_ID}_completed_session.Energy", "12.5"),
        ("sensor", f"{CHARGER_ID}_completed_session.AuthenticationCode", "nfc-1234"),
        ("switch", f"{CHARGER_ID}_permanent_cable_lock", "off"),
        ("update", f"{CHARGER_ID}_firmware_update", "on"),
    ],
)
async def test_state(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_zaptec: MagicMock,
    platform: str,
    unique_id: str,
    expected: str,
) -> None:
    """The data from Zaptec ends up in the entity state."""
    await setup_integration(hass, mock_config_entry, mock_zaptec)

    assert hass.states.get(_entity_id(hass, platform, unique_id)).state == expected


@pytest.mark.usefixtures("installation", "charger")
@pytest.mark.parametrize(
    ("unique_id", "expected"),
    [
        (f"{INSTALLATION_ID}_available_current", 25),
        (f"{CHARGER_ID}_charger_min_current", 20),
        (f"{CHARGER_ID}_charger_max_current", 20),
    ],
)
async def test_number_maximum_comes_from_zaptec(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_zaptec: MagicMock,
    unique_id: str,
    expected: float,
) -> None:
    """The reported limits set the maximum of the number entities."""
    await setup_integration(hass, mock_config_entry, mock_zaptec)

    state = hass.states.get(_entity_id(hass, "number", unique_id))
    assert state.attributes["max"] == expected


@pytest.mark.usefixtures("installation", "charger")
@pytest.mark.parametrize(
    ("device", "platform", "key", "service", "data", "method", "args", "kwargs"),
    [
        pytest.param(
            "installation",
            "number",
            "available_current",
            "set_value",
            {"value": 20},
            "set_limit_current",
            (),
            {"availableCurrent": 20},
            id="available_current",
        ),
        pytest.param(
            "installation",
            "number",
            "three_to_one_phase_switch_current",
            "set_value",
            {"value": 12},
            "set_three_to_one_phase_switch_current",
            (12,),
            {},
            id="phase_switch_current",
        ),
        pytest.param(
            "charger",
            "number",
            "charger_min_current",
            "set_value",
            {"value": 8},
            "set_settings",
            ({"minChargeCurrent": 8},),
            {},
            id="charger_min_current",
        ),
        pytest.param(
            "charger",
            "number",
            "charger_max_current",
            "set_value",
            {"value": 10},
            "set_settings",
            ({"maxChargeCurrent": 10},),
            {},
            id="charger_max_current",
        ),
        pytest.param(
            "charger",
            "number",
            "hmi_brightness",
            "set_value",
            {"value": 25},
            "set_hmi_brightness",
            (0.25,),
            {},
            id="hmi_brightness",
        ),
        pytest.param(
            "charger",
            "switch",
            "charger_operation_mode",
            "turn_on",
            {},
            "command",
            ("ResumeCharging",),
            {},
            id="resume",
        ),
        pytest.param(
            "charger",
            "switch",
            "charger_operation_mode",
            "turn_off",
            {},
            "command",
            ("StopChargingFinal",),
            {},
            id="stop",
        ),
        pytest.param(
            "charger",
            "switch",
            "permanent_cable_lock",
            "turn_on",
            {},
            "set_permanent_cable_lock",
            (True,),
            {},
            id="lock_cable",
        ),
        pytest.param(
            "charger",
            "switch",
            "permanent_cable_lock",
            "turn_off",
            {},
            "set_permanent_cable_lock",
            (False,),
            {},
            id="unlock_cable",
        ),
        pytest.param(
            "charger",
            "button",
            "resume_charging",
            "press",
            {},
            "command",
            ("ResumeCharging",),
            {},
            id="resume_charging_button",
        ),
        pytest.param(
            "charger",
            "button",
            "stop_charging_final",
            "press",
            {},
            "command",
            ("StopChargingFinal",),
            {},
            id="stop_charging_final_button",
        ),
        pytest.param(
            "charger",
            "button",
            "authorize_charge",
            "press",
            {},
            "command",
            ("AuthorizeCharge",),
            {},
            id="authorize_charge_button",
        ),
        pytest.param(
            "charger",
            "button",
            "deauthorize_and_stop",
            "press",
            {},
            "command",
            ("DeauthorizeAndStop",),
            {},
            id="deauthorize_and_stop_button",
        ),
        pytest.param(
            "charger",
            "button",
            "restart_charger",
            "press",
            {},
            "command",
            ("RestartCharger",),
            {},
            id="restart_charger_button",
        ),
        pytest.param(
            "charger",
            "button",
            "upgrade_firmware",
            "press",
            {},
            "command",
            ("UpgradeFirmware",),
            {},
            id="upgrade_firmware_button",
        ),
    ],
)
async def test_write_calls_zaptec_and_polls(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_zaptec: MagicMock,
    trigger_poll: MagicMock,
    request: pytest.FixtureRequest,
    device: str,
    platform: str,
    key: str,
    service: str,
    data: dict[str, Any],
    method: str,
    args: tuple[Any, ...],
    kwargs: dict[str, Any],
) -> None:
    """A write reaches Zaptec once, and then polls the device it changed."""
    obj = request.getfixturevalue(device)
    manager = await setup_integration(hass, mock_config_entry, mock_zaptec)
    entity_id = _entity_id(hass, platform, f"{obj.id}_{key}")

    await hass.services.async_call(
        platform, service, {"entity_id": entity_id, **data}, blocking=True
    )

    getattr(obj, method).assert_awaited_once_with(*args, **kwargs)
    trigger_poll.assert_awaited_once_with(manager.device_coordinators[obj.id])


@pytest.mark.parametrize(
    ("mode", "valid_command", "expected"),
    [
        ("Connected_Charging", "StopChargingFinal", "on"),
        ("Connected_Charging", "ResumeCharging", "unavailable"),
        ("Connected_Finished", "ResumeCharging", "off"),
        ("Connected_Requesting", "StopChargingFinal", "unavailable"),
    ],
)
async def test_charge_switch_needs_a_valid_command(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_zaptec: MagicMock,
    charger: MagicMock,
    mode: str,
    valid_command: str,
    expected: str,
) -> None:
    """The charge switch is only available when it can be switched the other way."""
    charger.is_command_valid.side_effect = lambda command: command == valid_command
    reseed(charger, CHARGER_DATA | {"ChargerOperationMode": mode})
    await setup_integration(hass, mock_config_entry, mock_zaptec)

    entity_id = _entity_id(hass, "switch", f"{CHARGER_ID}_charger_operation_mode")
    assert hass.states.get(entity_id).state == expected


@pytest.mark.parametrize(
    ("valid_command", "available_key", "unavailable_key"),
    [
        pytest.param("ResumeCharging", "resume_charging", "stop_charging_final", id="paused"),
        pytest.param(
            "StopChargingFinal", "stop_charging_final", "resume_charging", id="charging"
        ),
    ],
)
async def test_button_needs_a_valid_command(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_zaptec: MagicMock,
    charger: MagicMock,
    valid_command: str,
    available_key: str,
    unavailable_key: str,
) -> None:
    """A button is only available when Zaptec accepts its command."""
    charger.is_command_valid.side_effect = lambda command: command == valid_command
    await setup_integration(hass, mock_config_entry, mock_zaptec)

    entity_id = _entity_id(hass, "button", f"{CHARGER_ID}_{available_key}")
    assert hass.states.get(entity_id).state == "unknown"
    entity_id = _entity_id(hass, "button", f"{CHARGER_ID}_{unavailable_key}")
    assert hass.states.get(entity_id).state == "unavailable"


@pytest.mark.parametrize(
    ("platform", "key"),
    [("button", "resume_charging"), ("switch", "charger_operation_mode")],
)
async def test_valid_command_is_unavailable_after_a_failed_poll(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_zaptec: MagicMock,
    charger: MagicMock,
    platform: str,
    key: str,
) -> None:
    """A valid command doesn't keep the entity available when Zaptec can't be reached."""
    charger.is_command_valid.return_value = True
    manager = await setup_integration(hass, mock_config_entry, mock_zaptec)
    entity_id = _entity_id(hass, platform, f"{CHARGER_ID}_{key}")
    assert hass.states.get(entity_id).state != "unavailable"

    mock_zaptec.poll.side_effect = RequestConnectionError("down")
    await _refresh_charger(hass, manager, charger)

    assert hass.states.get(entity_id).state == "unavailable"


@pytest.mark.parametrize(
    ("mode", "state", "icon"),
    [
        ("Disconnected", "disconnected", "mdi:power-plug-off"),
        ("Connected_Charging", "connected_charging", "mdi:lightning-bolt"),
        ("Connected_Finished", "connected_finished", "mdi:battery-charging-100"),
        ("New_Mode", "new_mode", "mdi:help-rhombus-outline"),
    ],
)
async def test_charge_mode_sensor_follows_the_mode(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_zaptec: MagicMock,
    charger: MagicMock,
    mode: str,
    state: str,
    icon: str,
) -> None:
    """The charge mode sensor changes its state and icon with the mode."""
    manager = await setup_integration(hass, mock_config_entry, mock_zaptec)
    entity_id = _entity_id(hass, "sensor", f"{CHARGER_ID}_charger_operation_mode")
    assert hass.states.get(entity_id).state == "connected_requesting"
    assert hass.states.get(entity_id).attributes["icon"] == "mdi:timer-sand"

    await _refresh_charger(hass, manager, charger, ChargerOperationMode=mode)

    assert hass.states.get(entity_id).state == state
    assert hass.states.get(entity_id).attributes["icon"] == icon


@pytest.mark.parametrize(
    ("session", "expected"),
    [
        pytest.param({}, 100.0, id="no_session"),
        pytest.param({"SignedSession": {"RD": [{"RV": 90}, {"RV": 105}]}}, 105.0, id="session"),
        pytest.param({"SignedSession": {"RD": [{"RV": 95}]}}, 100.0, id="older_session"),
        pytest.param("invalid", 100.0, id="invalid_session"),
    ],
)
async def test_energy_sensor_uses_the_highest_reading(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_zaptec: MagicMock,
    charger: MagicMock,
    session: Any,
    expected: float,
) -> None:
    """The energy meter takes the highest of the meter value and the last session."""
    reseed(
        charger,
        CHARGER_DATA | {"SignedMeterValue": {"RD": [{"RV": 100}]}, "CompletedSession": session},
    )
    await setup_integration(hass, mock_config_entry, mock_zaptec)

    entity_id = _entity_id(hass, "sensor", f"{CHARGER_ID}_signed_meter_value_kwh")
    assert float(hass.states.get(entity_id).state) == expected


@pytest.mark.parametrize(
    ("data", "authorized", "authorized_by"),
    [
        pytest.param({}, "off", "unknown", id="never_had_a_session"),
        pytest.param({"ChargerCurrentUserUuid": "nfc-1234"}, "on", "nfc-1234", id="rfid_card"),
        pytest.param({"ChargerCurrentUserUuid": "ble-1234"}, "on", "HA/Zaptec App", id="remote"),
        pytest.param(
            {"ChargerCurrentUserUuid": "", "AuthenticationRequired": True},
            "off",
            "unknown",
            id="not_authorized",
        ),
        pytest.param(
            {"ChargerCurrentUserUuid": "", "AuthenticationRequired": False},
            "unknown",
            "unknown",
            id="authorization_not_required",
        ),
    ],
)
async def test_authorization_entities(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_zaptec: MagicMock,
    charger: MagicMock,
    data: dict[str, Any],
    authorized: str,
    authorized_by: str,
) -> None:
    """The authorization entities interpret the raw token."""
    reseed(charger, CHARGER_DATA | data)
    await setup_integration(hass, mock_config_entry, mock_zaptec)

    unique_id = f"{CHARGER_ID}_charger_current_user_uuid"
    assert hass.states.get(_entity_id(hass, "binary_sensor", unique_id)).state == authorized
    assert hass.states.get(_entity_id(hass, "sensor", unique_id)).state == authorized_by


async def test_update_entity_follows_the_firmware(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_zaptec: MagicMock,
    charger: MagicMock,
) -> None:
    """The update entity shows both versions, and turns off once updated."""
    manager = await setup_integration(hass, mock_config_entry, mock_zaptec)
    entity_id = _entity_id(hass, "update", f"{CHARGER_ID}_firmware_update")
    state = hass.states.get(entity_id)
    assert state.attributes["installed_version"] == "1.0.0"
    assert state.attributes["latest_version"] == "2.0.0"

    await _refresh_charger(hass, manager, charger, FirmwareCurrentVersion="2.0.0")

    assert hass.states.get(entity_id).state == "off"
