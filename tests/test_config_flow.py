"""Tests for the Zaptec configuration flow."""

from unittest.mock import AsyncMock, MagicMock

import pytest
from pyzaptec import AuthenticationError, RequestRetryError

from custom_components.zaptec.config_flow import ZaptecFlowHandler


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        pytest.param(RequestRetryError("500 retries exhausted"), "cannot_connect", id="retries"),
        pytest.param(AuthenticationError("bad credentials"), "invalid_auth", id="authentication"),
    ],
)
async def test_get_chargers_reports_api_errors(error: Exception, expected: str) -> None:
    """Report exhausted retries separately from authentication failures."""
    flow = ZaptecFlowHandler()
    flow.zaptec = MagicMock(is_built=False, build=AsyncMock(side_effect=error))

    result = await flow.async_step_chargers()

    assert result["errors"] == {"base": expected}
