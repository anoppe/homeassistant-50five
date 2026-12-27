"""Tests that a new installation registers itself with 50Five."""

import json
import unittest
import uuid
from unittest.mock import AsyncMock, MagicMock, patch

from homeassistant.const import CONF_PASSWORD
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady

from custom_components.fifty_five import _async_register_installation, config_flow
from custom_components.fifty_five.api import (
    FiftyFiveApiClient,
    FiftyFiveApiError,
    FiftyFiveAuthError,
    FiftyFiveConnectionError,
)
from custom_components.fifty_five.const import (
    CONF_CHANNEL_ID,
    CONF_CHARGE_STATION_ID,
    CONF_DEVICE_UID,
    DEVICE_MODEL_NAME,
)

CREDENTIALS = {config_flow.EMAIL_USERNAME: "user", CONF_PASSWORD: "password"}
IDS = {CONF_CHARGE_STATION_ID: "station", CONF_CHANNEL_ID: "channel"}
STATION = {"id": "s", "name": "Home", "channels": [{"id": "c"}]}


class SetupRegistrationTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.client = MagicMock(customer_id="customer")
        self.client.authenticate = AsyncMock(return_value=True)
        self.client.register_application = AsyncMock()
        self.client.discover_charge_stations = AsyncMock(return_value=[STATION])
        self.client.get_charge_station_overview = AsyncMock(return_value={"id": "station"})
        self.client.get_charge_station_channel = AsyncMock(return_value={"id": "channel"})
        self.client_class = self.enterContext(
            patch.object(config_flow, "FiftyFiveApiClient", return_value=self.client)
        )
        self.enterContext(patch.object(config_flow, "async_get_session"))
        self.flow = self._flow()

    def _flow(self) -> config_flow.ConfigFlow:
        flow = config_flow.ConfigFlow()
        flow.hass = MagicMock()
        flow.context = {"source": "user"}
        flow.async_set_unique_id = AsyncMock()
        flow._abort_if_unique_id_configured = MagicMock()
        return flow

    async def test_registers_after_login_and_before_other_requests(self) -> None:
        result = await self.flow.async_step_user(CREDENTIALS)
        self.assertEqual(
            [call[0] for call in self.client.method_calls],
            ["authenticate", "register_application", "discover_charge_stations"],
        )
        uid = result["data"][CONF_DEVICE_UID]
        self.assertEqual(str(uuid.UUID(uid)), uid)
        self.assertEqual(self.client_class.call_args.kwargs["device_uid"], uid)

    async def test_manual_entry_keeps_the_registered_id(self) -> None:
        self.client.discover_charge_stations.return_value = []
        await self.flow.async_step_user(CREDENTIALS)
        result = await self.flow.async_step_manual(IDS)
        uids = {call.kwargs["device_uid"] for call in self.client_class.call_args_list}
        self.assertEqual(uids, {result["data"][CONF_DEVICE_UID]})
        self.client.register_application.assert_awaited_once()

    async def test_installations_do_not_share_an_id(self) -> None:
        first = await self.flow.async_step_user(CREDENTIALS)
        second = await self._flow().async_step_user(CREDENTIALS)
        self.assertNotEqual(first["data"][CONF_DEVICE_UID], second["data"][CONF_DEVICE_UID])

    async def test_failed_registration_can_be_retried(self) -> None:
        self.client.register_application.side_effect = FiftyFiveApiError("boom")
        result = await self.flow.async_step_user(CREDENTIALS)
        self.assertEqual(result["errors"], {"base": "cannot_connect"})
        self.client.discover_charge_stations.assert_not_awaited()


class ExistingInstallationTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.hass = MagicMock()
        self.entry = MagicMock(data={"email": "user"})
        self.client = MagicMock(device_uid="uid", register_application=AsyncMock())

    async def test_registers_and_saves_id(self) -> None:
        await _async_register_installation(self.hass, self.entry, self.client)
        self.hass.config_entries.async_update_entry.assert_called_once_with(
            self.entry, data={"email": "user", CONF_DEVICE_UID: "uid"}
        )

    async def test_failures_do_not_save_id(self) -> None:
        for error, expected in (
            (FiftyFiveAuthError, ConfigEntryAuthFailed),
            (FiftyFiveApiError, ConfigEntryNotReady),
            (FiftyFiveConnectionError, ConfigEntryNotReady),
        ):
            with self.subTest(error=error):
                self.client.register_application.side_effect = error("boom")
                with self.assertRaises(expected):
                    await _async_register_installation(self.hass, self.entry, self.client)
        self.hass.config_entries.async_update_entry.assert_not_called()


class RegisterApplicationTest(unittest.IsolatedAsyncioTestCase):
    async def test_registers_the_id_that_requests_use(self) -> None:
        response = MagicMock(
            status_code=200, text='{"data": {"registerApplication": true}}'
        )
        session = MagicMock()
        session.post = AsyncMock(return_value=response)
        client = FiftyFiveApiClient(
            session, "user", "password", customer_id="customer", device_uid="my-device-uid"
        )
        client._access_token = "valid"

        with self.assertLogs("custom_components.fifty_five.api", "DEBUG") as logs:
            await client.register_application()

        request = session.post.call_args.kwargs
        variables = json.loads(request["data"])["variables"]
        self.assertEqual(variables["uid"], "my-device-uid")
        self.assertEqual(request["headers"]["plugz-application-id"], "my-device-uid")
        self.assertEqual(variables["deviceModelName"], DEVICE_MODEL_NAME)
        self.assertEqual(variables["externalCustomerId"], "customer")
        self.assertNotIn("my-device-uid", "\n".join(logs.output))


if __name__ == "__main__":
    unittest.main()
