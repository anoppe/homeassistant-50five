"""Tests that keep the number of requests to 50Five low."""

import tempfile
import unittest
from datetime import timedelta
from unittest.mock import AsyncMock, MagicMock

from homeassistant.core import HomeAssistant

from custom_components.fifty_five.api import FiftyFiveApiClient, FiftyFiveApiError
from custom_components.fifty_five.coordinator import (
    IDLE_UPDATE_INTERVAL,
    FiftyFiveDataUpdateCoordinator,
)

ACTIVE_INTERVAL = timedelta(seconds=30)
CARDS = [{"id": "1", "externalId": "NL-ABC-123456-7"}]


class RealtimeFetchTest(unittest.IsolatedAsyncioTestCase):
    async def test_realtime_fetch_does_not_request_charge_cards(self) -> None:
        client = FiftyFiveApiClient(MagicMock(), "user@example.com", "password")
        client.get_charge_station_overview = AsyncMock(return_value={})
        client.get_charge_station_channel = AsyncMock(return_value={"globalStatus": "AVAILABLE"})
        client.get_active_transaction = AsyncMock()
        client.get_charge_cards = AsyncMock(return_value=CARDS)

        data = await client.get_realtime_data()

        client.get_charge_cards.assert_not_awaited()
        client.get_active_transaction.assert_not_awaited()
        self.assertNotIn("charge_cards", data)


class CoordinatorRequestLoadTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.hass = HomeAssistant(directory.name)
        self.client = MagicMock()
        self.client.get_realtime_data = AsyncMock(
            side_effect=lambda: {"channel": {"globalStatus": "AVAILABLE"}, "active_transaction": None}
        )
        self.client.get_charging_history = AsyncMock(return_value=[])
        self.client.get_charge_cards = AsyncMock(return_value=CARDS)
        self.coordinator = FiftyFiveDataUpdateCoordinator(self.hass, self.client, ACTIVE_INTERVAL)

    async def test_charge_cards_are_fetched_with_history_only(self) -> None:
        first = await self.coordinator._async_update_data()
        second = await self.coordinator._async_update_data()

        self.client.get_charge_cards.assert_awaited_once()
        self.client.get_charging_history.assert_awaited_once()
        self.assertEqual(first["charge_cards"], CARDS)
        self.assertEqual(second["charge_cards"], CARDS)

    async def test_failed_card_fetch_keeps_cached_cards(self) -> None:
        await self.coordinator._async_update_data()
        self.coordinator._last_history_update = None
        self.client.get_charge_cards.side_effect = FiftyFiveApiError("Offline")

        data = await self.coordinator._async_update_data()

        self.assertEqual(data["charge_cards"], CARDS)

    async def test_idle_charger_is_polled_slowly(self) -> None:
        await self.coordinator._async_update_data()
        self.assertEqual(self.coordinator.update_interval, IDLE_UPDATE_INTERVAL)

    async def test_charging_charger_is_polled_at_configured_rate(self) -> None:
        await self.coordinator._async_update_data()
        self.client.get_realtime_data.side_effect = lambda: {
            "channel": {"globalStatus": "CHARGING"},
            "active_transaction": {"id": "tx"},
        }

        await self.coordinator._async_update_data()

        self.assertEqual(self.coordinator.update_interval, ACTIVE_INTERVAL)

    async def test_pending_start_keeps_configured_rate(self) -> None:
        self.coordinator._pending_action = True
        await self.coordinator._async_update_data()
        self.assertEqual(self.coordinator.update_interval, ACTIVE_INTERVAL)


if __name__ == "__main__":
    unittest.main()
