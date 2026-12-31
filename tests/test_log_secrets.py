"""Tests that secrets stay out of the log."""

import logging
from unittest.mock import MagicMock, patch

from homeassistant.const import CONF_PASSWORD, CONF_USERNAME
from homeassistant.core import HomeAssistant
import pytest
from pytest_homeassistant.common import MockConfigEntry

from custom_components.zaptec.const import DOMAIN


@pytest.mark.usefixtures("enable_custom_integrations")
async def test_reauth_does_not_log_the_password(
    hass: HomeAssistant, mock_zaptec: MagicMock, caplog: pytest.LogCaptureFixture
) -> None:
    """The new password is not in the debug log, which users share in issues."""
    caplog.set_level(logging.DEBUG)
    entry = MockConfigEntry(domain=DOMAIN, data={CONF_USERNAME: "user", CONF_PASSWORD: "old"})
    entry.add_to_hass(hass)

    with (
        patch("custom_components.zaptec.config_flow.Zaptec", return_value=mock_zaptec),
        patch("custom_components.zaptec.async_setup_entry", return_value=True),
    ):
        result = await entry.start_reauth_flow(hass)
        await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_PASSWORD: "new-secret"}
        )
        await hass.async_block_till_done()

    assert entry.data[CONF_PASSWORD] == "new-secret"
    assert "new-secret" not in caplog.text
