"""Tests that setup reports why a charger could not be added."""

import json
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

from homeassistant.const import CONF_PASSWORD
from homeassistant.data_entry_flow import AbortFlow

from custom_components.fifty_five import config_flow
from custom_components.fifty_five.api import (
    FiftyFiveApiClient,
    FiftyFiveApiError,
    FiftyFiveAuthError,
    FiftyFiveConnectionError,
)
from custom_components.fifty_five.const import CONF_CHANNEL_ID, CONF_CHARGE_STATION_ID

COMPONENT = Path(config_flow.__file__).parent
CREDENTIALS = {config_flow.EMAIL_USERNAME: "user", CONF_PASSWORD: "password"}
IDS = {CONF_CHARGE_STATION_ID: " station ", CONF_CHANNEL_ID: " channel "}


class SetupErrorsTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.client = MagicMock(customer_id="customer")
        self.client.authenticate = AsyncMock(return_value=True)
        self.client.register_application = AsyncMock()
        self.client.discover_charge_stations = AsyncMock(return_value=[])
        self.client.get_charge_station_overview = AsyncMock(return_value={"id": "station"})
        self.client.get_charge_station_channel = AsyncMock(return_value={"id": "channel"})
        self.enterContext(patch.object(config_flow, "FiftyFiveApiClient", return_value=self.client))
        self.enterContext(patch.object(config_flow, "async_get_session"))
        self.flow = config_flow.ConfigFlow()
        self.flow.hass = MagicMock()
        self.flow.context = {"source": "user"}
        self.flow.async_set_unique_id = AsyncMock()
        self.flow._abort_if_unique_id_configured = MagicMock()
        strings = json.loads((COMPONENT / "strings.json").read_text())
        self.error_keys = strings["config"]["error"]

    async def _check(self, step: str, user_input: dict, form: str, error: str) -> dict:
        result = await getattr(self.flow, f"async_step_{step}")(user_input)
        self.assertEqual((result["step_id"], result["errors"]), (form, {"base": error}))
        self.assertIn(error, self.error_keys)
        return result

    async def test_discovery_problems(self) -> None:
        for outcome, form, error in (
            ([], "manual", "no_chargers"),
            ([{"id": "s", "channels": []}], "manual", "no_channels"),
            (FiftyFiveApiError("boom"), "manual", "discovery_failed"),
            (FiftyFiveAuthError("denied"), "manual", "discovery_failed"),
            (FiftyFiveConnectionError("offline"), "user", "cannot_connect"),
        ):
            with self.subTest(error=error, outcome=outcome):
                self.client.discover_charge_stations.side_effect = [outcome]
                await self._check("user", CREDENTIALS, form, error)

    async def test_login_problems(self) -> None:
        for outcome, error in (
            (FiftyFiveAuthError("bad"), "invalid_auth"),
            (FiftyFiveConnectionError("offline"), "cannot_connect"),
        ):
            for step, data in (("user", CREDENTIALS), ("manual", IDS)):
                with self.subTest(step=step, error=error):
                    self.client.authenticate.side_effect = outcome
                    await self._check(step, data, step, error)

    async def test_selected_station_without_channels(self) -> None:
        self.flow._charge_stations = [{"id": "s", "name": "Home", "channels": []}]
        await self._check("select_station", {"charge_station": "Home (s)"}, "manual", "no_channels")

    async def test_lookup_problems(self) -> None:
        for method, missing in (
            ("get_charge_station_overview", "charger_not_found"),
            ("get_charge_station_channel", "channel_not_found"),
        ):
            for outcome, error in (
                (None, missing),
                (FiftyFiveAuthError("denied"), "charger_access_denied"),
                (FiftyFiveApiError("boom"), "charger_lookup_failed"),
                (FiftyFiveConnectionError("offline"), "cannot_connect"),
            ):
                with self.subTest(method=method, error=error):
                    mock = getattr(self.client, method)
                    mock.side_effect = [outcome]
                    result = await self._check("manual", IDS, "manual", error)
                    mock.side_effect = None
                    suggested = {
                        key.schema: key.description["suggested_value"]
                        for key in result["data_schema"].schema
                    }
                    self.assertEqual(suggested, IDS)

    async def test_valid_ids_create_entry(self) -> None:
        self.flow._manual_reason = "no_chargers"
        result = await self.flow.async_step_manual(IDS)
        self.assertEqual(result["type"], "create_entry")
        self.assertEqual(result["data"][CONF_CHARGE_STATION_ID], "station")
        self.assertEqual(result["data"][CONF_CHANNEL_ID], "channel")

    async def test_already_configured_aborts(self) -> None:
        self.flow._abort_if_unique_id_configured.side_effect = AbortFlow("already_configured")
        self.client.discover_charge_stations.return_value = [
            {"id": "s", "channels": [{"id": "c"}]}
        ]
        for step, data in (("user", CREDENTIALS), ("manual", IDS)):
            with self.subTest(step=step), self.assertRaises(AbortFlow):
                await getattr(self.flow, f"async_step_{step}")(data)

    def test_config_translations_match(self) -> None:
        english = json.loads((COMPONENT / "translations" / "en.json").read_text())
        strings = json.loads((COMPONENT / "strings.json").read_text())
        self.assertEqual(english["config"], strings["config"])


class ApiErrorTypeTest(unittest.IsolatedAsyncioTestCase):
    def _client(self, status: int, body: str) -> FiftyFiveApiClient:
        response = MagicMock(status_code=status, text=body)
        session = MagicMock()
        session.post = AsyncMock(return_value=response)
        client = FiftyFiveApiClient(session, "user", "password")
        client._access_token = "valid"
        return client

    async def test_error_types(self) -> None:
        for status, body, expected in (
            (200, '{"errors": [{"message": "boom"}]}', FiftyFiveApiError),
            (400, '{"errors": [{"message": "bad id"}]}', FiftyFiveApiError),
            (503, "down", FiftyFiveConnectionError),
            (500, '{"errors": [{"message": "boom"}]}', FiftyFiveConnectionError),
            (500, '{"errors": [{"message": "Unauthorized"}]}', FiftyFiveAuthError),
            (500, '{"data": null}', FiftyFiveConnectionError),
            (200, "<html>", FiftyFiveConnectionError),
        ):
            with self.subTest(status=status, body=body):
                with self.assertRaises(FiftyFiveApiError) as raised:
                    await self._client(status, body)._execute_query("query")
                self.assertIs(type(raised.exception), expected)

    async def test_null_discovery_result_means_no_chargers(self) -> None:
        client = self._client(200, '{"data": {"getCustomerChargeStations": null}}')
        self.assertEqual(await client.discover_charge_stations(), [])
