"""Behavior tests for ZaptecUpdateCoordinator, driven through the real harness."""

from datetime import timedelta
import logging
from unittest.mock import AsyncMock, MagicMock, call, patch

from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntryState
from homeassistant.const import CONF_PASSWORD
from homeassistant.core import HomeAssistant
from homeassistant.helpers import issue_registry as ir
from homeassistant.util import dt as dt_util
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed
from pyzaptec import AuthenticationError, RequestConnectionError, ZaptecApiError

from custom_components.zaptec.const import (
    DOMAIN,
    ZAPTEC_POLL_INTERVAL_CHARGING,
    ZAPTEC_POLL_INTERVAL_IDLE,
)
from custom_components.zaptec.coordinator import ZaptecUpdateCoordinator, ZaptecUpdateOptions
from tests.conftest import (
    CHARGER_DATA,
    INSTALLATION_DATA,
    make_charger,
    reseed,
    setup_integration,
)

CHARGER_POLL = call({"chg-mock-1"}, state=True, info=False, firmware=False)


async def test_successful_poll_marks_last_update_success(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_zaptec: MagicMock,
    enable_custom_integrations: None,
) -> None:
    """A successful poll leaves every coordinator reporting success."""
    manager = await setup_integration(hass, mock_config_entry, mock_zaptec)
    for coordinator in manager.all_coordinators:
        assert coordinator.last_update_success is True
    mock_zaptec.poll.assert_awaited()


async def test_poll_failure_sets_update_failed(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_zaptec: MagicMock,
    enable_custom_integrations: None,
) -> None:
    """A ZaptecApiError during poll flips last_update_success to False."""
    manager = await setup_integration(hass, mock_config_entry, mock_zaptec)
    head = manager.head_coordinator

    mock_zaptec.poll.side_effect = ZaptecApiError("boom")
    await head.async_refresh()

    assert head.last_update_success is False


async def test_rejected_login_during_a_poll_starts_one_reauth(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, mock_zaptec: MagicMock
) -> None:
    """The user is asked once for a new password, however many coordinators fail."""
    manager = await setup_integration(hass, mock_config_entry, mock_zaptec)

    mock_zaptec.poll.side_effect = AuthenticationError("bad password")
    for coordinator in manager.all_coordinators:
        await coordinator.async_refresh()
    await hass.async_block_till_done()

    assert len(list(mock_config_entry.async_get_active_flows(hass, {SOURCE_REAUTH}))) == 1


async def test_polling_resumes_after_reauth(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, mock_zaptec: MagicMock
) -> None:
    """Polling stops after a rejected login, and continues with the new password."""
    manager = await setup_integration(hass, mock_config_entry, mock_zaptec)
    next_poll = timedelta(seconds=ZAPTEC_POLL_INTERVAL_IDLE + 2)
    mock_zaptec.poll.side_effect = AuthenticationError("bad password")
    await manager.device_coordinators["chg-mock-1"].async_refresh()
    await hass.async_block_till_done()

    mock_zaptec.poll.reset_mock()
    async_fire_time_changed(hass, dt_util.utcnow() + next_poll)
    await hass.async_block_till_done()
    assert CHARGER_POLL not in mock_zaptec.poll.await_args_list

    mock_zaptec.poll.side_effect = None
    (flow,) = mock_config_entry.async_get_active_flows(hass, {SOURCE_REAUTH})
    with (
        patch("custom_components.zaptec.Zaptec", return_value=mock_zaptec),
        patch("custom_components.zaptec.config_flow.Zaptec", return_value=mock_zaptec),
    ):
        await hass.config_entries.flow.async_configure(flow["flow_id"], {CONF_PASSWORD: "new"})
        await hass.async_block_till_done()
    assert mock_config_entry.state is ConfigEntryState.LOADED

    mock_zaptec.poll.reset_mock()
    async_fire_time_changed(hass, dt_util.utcnow() + next_poll)
    await hass.async_block_till_done()
    assert CHARGER_POLL in mock_zaptec.poll.await_args_list


async def test_new_password_reloads_the_entry_once(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_zaptec: MagicMock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The reload comes from the config flow only."""
    await setup_integration(hass, mock_config_entry, mock_zaptec)
    mock_zaptec.build.reset_mock()

    flow = await mock_config_entry.start_reauth_flow(hass)
    with (
        patch("custom_components.zaptec.Zaptec", return_value=mock_zaptec),
        patch("custom_components.zaptec.config_flow.Zaptec", return_value=mock_zaptec),
    ):
        await hass.config_entries.flow.async_configure(flow["flow_id"], {CONF_PASSWORD: "new"})
        await hass.async_block_till_done()

    assert mock_config_entry.data[CONF_PASSWORD] == "new"
    mock_zaptec.build.assert_awaited_once()
    assert "has an update listener" not in caplog.text


@pytest.mark.parametrize(
    "password",
    [
        pytest.param("new", id="new password"),
        # A rejected login stops the polling, so it must restart without changes too
        pytest.param("pass", id="same password"),
    ],
)
async def test_reconfigure_reloads_the_entry_once(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_zaptec: MagicMock,
    password: str,
) -> None:
    """Reconfiguring restarts the polling, also when nothing changed."""
    await setup_integration(hass, mock_config_entry, mock_zaptec)
    hass.config_entries.async_update_entry(mock_config_entry, unique_id="user")
    mock_zaptec.build.reset_mock()

    flow = await mock_config_entry.start_reconfigure_flow(hass)
    with (
        patch("custom_components.zaptec.Zaptec", return_value=mock_zaptec),
        patch("custom_components.zaptec.config_flow.Zaptec", return_value=mock_zaptec),
    ):
        result = await hass.config_entries.flow.async_configure(
            flow["flow_id"], {**mock_config_entry.data, CONF_PASSWORD: password}
        )
        await hass.async_block_till_done()

    assert result["reason"] == "reconfigure_successful"
    assert mock_config_entry.data[CONF_PASSWORD] == password
    mock_zaptec.build.assert_awaited_once()


async def test_rejected_login_during_the_first_poll_starts_reauth(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, mock_zaptec: MagicMock
) -> None:
    """Setup asks for a new password instead of retrying with the rejected one."""
    mock_zaptec.poll.side_effect = AuthenticationError("bad password")
    mock_config_entry.add_to_hass(hass)

    with patch("custom_components.zaptec.Zaptec", return_value=mock_zaptec):
        assert not await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.SETUP_ERROR
    assert len(list(mock_config_entry.async_get_active_flows(hass, {SOURCE_REAUTH}))) == 1


@pytest.mark.usefixtures("recorder_mock")
async def test_rejected_login_during_a_statistics_import_starts_reauth(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, mock_zaptec: MagicMock
) -> None:
    """The statistics import also asks for a new password."""
    charger = mock_zaptec.chargers[0]
    charger.get_archived_sessions.side_effect = AuthenticationError("bad password")

    await setup_integration(hass, mock_config_entry, mock_zaptec)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert len(list(mock_config_entry.async_get_active_flows(hass, {SOURCE_REAUTH}))) == 1


async def test_lost_connection_is_logged_once(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_zaptec: MagicMock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """An outage gives one error when it starts and one message when it ends."""
    manager = await setup_integration(hass, mock_config_entry, mock_zaptec)
    coordinator = manager.device_coordinators["chg-mock-1"]
    caplog.clear()

    mock_zaptec.poll.side_effect = RequestConnectionError("down")
    await coordinator.async_refresh()
    await coordinator.async_refresh()
    mock_zaptec.poll.side_effect = None
    await coordinator.async_refresh()

    logged = [
        (r.levelno, r.getMessage())
        for r in caplog.records
        if r.name == "custom_components.zaptec.coordinator" and r.levelno >= logging.INFO
    ]
    assert logged == [
        (logging.ERROR, f"Error fetching {coordinator.name} data: down"),
        (logging.INFO, f"Fetching {coordinator.name} data recovered"),
    ]


async def test_device_coordinator_switches_interval_when_charging(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_zaptec: MagicMock,
    enable_custom_integrations: None,
) -> None:
    """A charger's coordinator uses the shorter interval once it reports charging."""
    manager = await setup_integration(hass, mock_config_entry, mock_zaptec)
    charger_coord = manager.device_coordinators["chg-mock-1"]
    idle_interval = charger_coord.update_interval
    assert idle_interval == timedelta(seconds=ZAPTEC_POLL_INTERVAL_IDLE)

    mock_zaptec.chargers[0].is_charging.return_value = True
    await charger_coord.async_refresh()

    assert charger_coord.update_interval == timedelta(seconds=ZAPTEC_POLL_INTERVAL_CHARGING)
    assert charger_coord.update_interval < idle_interval

    # The next poll follows the charging interval, not the already scheduled idle one
    mock_zaptec.poll.reset_mock()
    async_fire_time_changed(
        hass, dt_util.utcnow() + timedelta(seconds=ZAPTEC_POLL_INTERVAL_CHARGING + 2)
    )
    await hass.async_block_till_done()
    assert CHARGER_POLL in mock_zaptec.poll.await_args_list

    mock_zaptec.chargers[0].is_charging.return_value = False
    await charger_coord.async_refresh()
    assert charger_coord.update_interval == idle_interval


async def test_charging_update_interval_requires_charger_object(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Constructing a coordinator with a charging interval on a non-Charger object errors."""
    mock_config_entry.add_to_hass(hass)

    with pytest.raises(ValueError, match="Charging update interval requires a Charger object"):
        ZaptecUpdateCoordinator(
            hass,
            entry=mock_config_entry,
            manager=MagicMock(),
            options=ZaptecUpdateOptions(
                name="bad",
                update_interval=60,
                charging_update_interval=30,
                tracked_devices=set(),
                poll_args={},
                zaptec_object=object(),  # not a Charger instance
            ),
        )


async def test_trigger_poll_is_noop_without_zaptec_object(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_zaptec: MagicMock,
    enable_custom_integrations: None,
) -> None:
    """trigger_poll() does nothing on the head coordinator, which has no zaptec object."""
    manager = await setup_integration(hass, mock_config_entry, mock_zaptec)

    await manager.head_coordinator.trigger_poll()

    assert manager.head_coordinator._trigger_task is None  # noqa: SLF001


async def test_trigger_poll_polls_the_charger_after_each_delay(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_zaptec: MagicMock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """trigger_poll() polls the charger state 2, 7 and 15 seconds after the trigger."""
    manager = await setup_integration(hass, mock_config_entry, mock_zaptec)
    charger_coord = manager.device_coordinators["chg-mock-1"]
    sleep = AsyncMock(return_value=None)
    monkeypatch.setattr("custom_components.zaptec.coordinator.asyncio.sleep", sleep)
    mock_zaptec.poll.reset_mock()

    await charger_coord.trigger_poll()
    task = charger_coord._trigger_task  # noqa: SLF001
    assert task is not None
    await task

    assert sleep.await_args_list == [call(2), call(5), call(8)]
    assert mock_zaptec.poll.await_args_list == [CHARGER_POLL] * 3


async def test_trigger_poll_cancels_in_flight_task_and_reschedules(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_zaptec: MagicMock,
    enable_custom_integrations: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A second trigger_poll() call cancels the running poll sequence and starts a new one."""
    manager = await setup_integration(hass, mock_config_entry, mock_zaptec)
    charger_coord = manager.device_coordinators["chg-mock-1"]

    # Keep the real asyncio.sleep(), so the task suspends and can be cancelled
    monkeypatch.setattr(
        "custom_components.zaptec.coordinator.ZAPTEC_POLL_CHARGER_TRIGGER_DELAYS", [0, 0, 0]
    )

    await charger_coord.trigger_poll()
    first_task = charger_coord._trigger_task  # noqa: SLF001
    assert first_task is not None

    await charger_coord.trigger_poll()
    assert first_task.cancelled()

    second_task = charger_coord._trigger_task  # noqa: SLF001
    assert second_task is not None
    assert second_task is not first_task
    await second_task
    await hass.async_block_till_done()

    assert charger_coord._trigger_task is None  # noqa: SLF001
    assert charger_coord.last_update_success is True


async def test_trigger_poll_triggers_child_charger_coordinators(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_zaptec: MagicMock,
    enable_custom_integrations: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Polling an installation also triggers the poll sequence of its tracked chargers."""
    manager = await setup_integration(hass, mock_config_entry, mock_zaptec)
    install_coord = manager.device_coordinators["inst-mock-1"]
    charger_coord = manager.device_coordinators["chg-mock-1"]

    monkeypatch.setattr(
        "custom_components.zaptec.coordinator.asyncio.sleep", AsyncMock(return_value=None)
    )
    charger_coord.trigger_poll = AsyncMock()
    # An untracked charger has no coordinator and must be skipped
    mock_zaptec.installations[0].chargers.append(make_charger({"id": "chg-untracked"}))

    await install_coord.trigger_poll()
    task = install_coord._trigger_task  # noqa: SLF001
    assert task is not None
    await task
    await hass.async_block_till_done()

    charger_coord.trigger_poll.assert_awaited_once()


ISSUE_ID = f"insufficient_role_mock_entry_1_{INSTALLATION_DATA['Id']}"


async def test_insufficient_role_creates_repair_issue(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_zaptec: MagicMock,
    enable_custom_integrations: None,
) -> None:
    """A User-only installation gets a Repair issue after the first poll."""
    reseed(mock_zaptec.installations[0], INSTALLATION_DATA | {"CurrentUserRoles": "User"})

    await setup_integration(hass, mock_config_entry, mock_zaptec)

    issue = ir.async_get(hass).async_get_issue(DOMAIN, ISSUE_ID)
    assert issue is not None
    assert issue.severity is ir.IssueSeverity.WARNING
    assert issue.translation_key == "insufficient_role"
    assert issue.translation_placeholders == {"installation_name": "Mock Home", "role": "User"}
    # A repair flow this integration never registers would break the Repairs dialog.
    assert issue.is_fixable is False
    assert issue.learn_more_url == "https://portal.zaptec.com/"


async def test_repeated_polls_preserve_an_ignored_repair_issue(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_zaptec: MagicMock,
    enable_custom_integrations: None,
) -> None:
    """Polling again while the role is still insufficient keeps the user's "Ignore"."""
    installation = mock_zaptec.installations[0]
    reseed(installation, INSTALLATION_DATA | {"CurrentUserRoles": "User"})
    manager = await setup_integration(hass, mock_config_entry, mock_zaptec)
    coordinator = manager.device_coordinators[INSTALLATION_DATA["Id"]]

    ir.async_ignore_issue(hass, DOMAIN, ISSUE_ID, ignore=True)
    dismissed_version = ir.async_get(hass).async_get_issue(DOMAIN, ISSUE_ID).dismissed_version
    assert dismissed_version is not None

    await coordinator.async_refresh()
    # Vary the role within "still insufficient": the updated placeholder proves the
    # check ran again, so the preserved dismissal can't pass by the issue being untouched.
    reseed(installation, INSTALLATION_DATA | {"CurrentUserRoles": "User, Guest"})
    await coordinator.async_refresh()

    issue = ir.async_get(hass).async_get_issue(DOMAIN, ISSUE_ID)
    assert issue is not None
    assert issue.translation_placeholders["role"] == "User, Guest"
    assert issue.dismissed_version == dismissed_version


async def test_sufficient_role_clears_the_repair_issue(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_zaptec: MagicMock,
    enable_custom_integrations: None,
) -> None:
    """Regaining the Owner role removes an existing Repair issue on the next poll."""
    installation = mock_zaptec.installations[0]
    reseed(installation, INSTALLATION_DATA | {"CurrentUserRoles": "User"})
    manager = await setup_integration(hass, mock_config_entry, mock_zaptec)
    assert ir.async_get(hass).async_get_issue(DOMAIN, ISSUE_ID) is not None

    reseed(installation, INSTALLATION_DATA | {"CurrentUserRoles": "Owner"})
    await manager.device_coordinators[INSTALLATION_DATA["Id"]].async_refresh()

    assert ir.async_get(hass).async_get_issue(DOMAIN, ISSUE_ID) is None


async def test_unknown_role_creates_no_repair_issue(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_zaptec: MagicMock,
    enable_custom_integrations: None,
) -> None:
    """No CurrentUserRoles observed yet -> no issue either way."""
    reseed(mock_zaptec.installations[0], INSTALLATION_DATA)

    await setup_integration(hass, mock_config_entry, mock_zaptec)

    assert ir.async_get(hass).async_get_issue(DOMAIN, ISSUE_ID) is None


async def test_unknown_role_leaves_an_existing_repair_issue(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_zaptec: MagicMock,
    enable_custom_integrations: None,
) -> None:
    """A poll that no longer observes CurrentUserRoles must not clear the issue."""
    installation = mock_zaptec.installations[0]
    reseed(installation, INSTALLATION_DATA | {"CurrentUserRoles": "User"})
    manager = await setup_integration(hass, mock_config_entry, mock_zaptec)
    assert ir.async_get(hass).async_get_issue(DOMAIN, ISSUE_ID) is not None

    reseed(installation, INSTALLATION_DATA)
    await manager.device_coordinators[INSTALLATION_DATA["Id"]].async_refresh()

    assert ir.async_get(hass).async_get_issue(DOMAIN, ISSUE_ID) is not None


async def test_charger_coordinator_skips_the_role_check(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_zaptec: MagicMock,
    enable_custom_integrations: None,
) -> None:
    """The role check is Installation-scoped: a charger poll never raises an issue."""
    reseed(mock_zaptec.chargers[0], CHARGER_DATA | {"CurrentUserRoles": "User"})
    manager = await setup_integration(hass, mock_config_entry, mock_zaptec)

    await manager.device_coordinators[CHARGER_DATA["Id"]].async_refresh()

    assert not ir.async_get(hass).issues


CHARGER_ISSUE_ID = f"insufficient_charger_role_mock_entry_1_{INSTALLATION_DATA['Id']}"


async def test_restricted_charger_creates_a_charger_repair_issue(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_zaptec: MagicMock,
    enable_custom_integrations: None,
) -> None:
    """An Owner installation holding a User-only charger warns about that charger."""
    reseed(mock_zaptec.installations[0], INSTALLATION_DATA | {"CurrentUserRoles": "Owner"})
    reseed(mock_zaptec.chargers[0], CHARGER_DATA | {"CurrentUserRoles": "User"})

    await setup_integration(hass, mock_config_entry, mock_zaptec)

    issue = ir.async_get(hass).async_get_issue(DOMAIN, CHARGER_ISSUE_ID)
    assert issue is not None
    assert issue.translation_key == "insufficient_charger_role"
    assert issue.translation_placeholders == {
        "installation_name": "Mock Home",
        "chargers": "Mock Charger",
    }
    assert ir.async_get(hass).async_get_issue(DOMAIN, ISSUE_ID) is None


async def test_insufficient_installation_role_supersedes_the_charger_issue(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_zaptec: MagicMock,
    enable_custom_integrations: None,
) -> None:
    """The two issues are mutually exclusive; the installation one wins."""
    installation = mock_zaptec.installations[0]
    reseed(installation, INSTALLATION_DATA | {"CurrentUserRoles": "Owner"})
    reseed(mock_zaptec.chargers[0], CHARGER_DATA | {"CurrentUserRoles": "User"})
    manager = await setup_integration(hass, mock_config_entry, mock_zaptec)
    assert ir.async_get(hass).async_get_issue(DOMAIN, CHARGER_ISSUE_ID) is not None

    reseed(installation, INSTALLATION_DATA | {"CurrentUserRoles": "User"})
    await manager.device_coordinators[INSTALLATION_DATA["Id"]].async_refresh()

    assert ir.async_get(hass).async_get_issue(DOMAIN, ISSUE_ID) is not None
    assert ir.async_get(hass).async_get_issue(DOMAIN, CHARGER_ISSUE_ID) is None


async def test_charger_issue_clears_when_the_charger_role_is_granted(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_zaptec: MagicMock,
    enable_custom_integrations: None,
) -> None:
    """Granting Service on the charger removes the charger issue on the next poll."""
    charger = mock_zaptec.chargers[0]
    reseed(mock_zaptec.installations[0], INSTALLATION_DATA | {"CurrentUserRoles": "Owner"})
    reseed(charger, CHARGER_DATA | {"CurrentUserRoles": "User"})
    manager = await setup_integration(hass, mock_config_entry, mock_zaptec)
    assert ir.async_get(hass).async_get_issue(DOMAIN, CHARGER_ISSUE_ID) is not None

    reseed(charger, CHARGER_DATA | {"CurrentUserRoles": "Maintainer"})
    await manager.device_coordinators[INSTALLATION_DATA["Id"]].async_refresh()

    assert ir.async_get(hass).async_get_issue(DOMAIN, CHARGER_ISSUE_ID) is None


async def test_charger_with_unobserved_role_is_not_reported(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_zaptec: MagicMock,
    enable_custom_integrations: None,
) -> None:
    """A charger that hasn't been polled yet is left out, not assumed restricted."""
    reseed(mock_zaptec.installations[0], INSTALLATION_DATA | {"CurrentUserRoles": "Owner"})
    reseed(mock_zaptec.chargers[0], CHARGER_DATA)

    await setup_integration(hass, mock_config_entry, mock_zaptec)

    assert ir.async_get(hass).async_get_issue(DOMAIN, CHARGER_ISSUE_ID) is None


async def test_unknown_charger_role_leaves_an_existing_charger_issue(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_zaptec: MagicMock,
    enable_custom_integrations: None,
) -> None:
    """A tracked charger with an unknown role keeps the issue, an untracked one doesn't."""
    installation, charger = mock_zaptec.installations[0], mock_zaptec.chargers[0]
    installation.chargers.append(make_charger({"Id": "chg-untracked"}))
    reseed(installation, INSTALLATION_DATA | {"CurrentUserRoles": "Owner"})
    reseed(charger, CHARGER_DATA | {"CurrentUserRoles": "User"})
    manager = await setup_integration(hass, mock_config_entry, mock_zaptec)
    coordinator = manager.device_coordinators[INSTALLATION_DATA["Id"]]

    reseed(charger, CHARGER_DATA)
    await coordinator.async_refresh()
    assert ir.async_get(hass).async_get_issue(DOMAIN, CHARGER_ISSUE_ID) is not None

    reseed(charger, CHARGER_DATA | {"CurrentUserRoles": "Owner"})
    await coordinator.async_refresh()
    assert ir.async_get(hass).async_get_issue(DOMAIN, CHARGER_ISSUE_ID) is None
