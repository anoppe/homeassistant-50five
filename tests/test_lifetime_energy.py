"""Tests for the lifetime Total Energy sensor."""

import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock

from homeassistant.components.sensor import SensorStateClass
from homeassistant.core import HomeAssistant

from custom_components.fifty_five.api import FiftyFiveApiError
from custom_components.fifty_five.coordinator import FiftyFiveDataUpdateCoordinator
from custom_components.fifty_five.energy_total import LifetimeEnergyTotal
from custom_components.fifty_five.sensor import SENSOR_DESCRIPTIONS

NOW = datetime(2026, 12, 10, 12, tzinfo=timezone.utc)
HISTORY = [
    {"id": "s2", "totalEnergy": 12.5},
    {"id": "s1", "totalEnergy": "7,25"},
]


class LifetimeEnergyTotalTest(unittest.TestCase):
    def test_starts_unknown_then_counts_current_history(self) -> None:
        total = LifetimeEnergyTotal()
        self.assertIsNone(total.total)
        self.assertTrue(total.add_sessions(HISTORY, NOW))
        self.assertEqual(total.total, 19.75)

    def test_empty_first_history_starts_at_zero(self) -> None:
        total = LifetimeEnergyTotal()
        self.assertTrue(total.add_sessions([], NOW))
        self.assertEqual(total.total, 0.0)

    def test_sessions_are_counted_once(self) -> None:
        total = LifetimeEnergyTotal()
        total.add_sessions(HISTORY, NOW)
        self.assertFalse(total.add_sessions(HISTORY, NOW))
        self.assertTrue(total.add_sessions([{"id": "s3", "totalEnergy": 5}, *HISTORY], NOW))
        self.assertEqual(total.total, 24.75)

    def test_never_decreases(self) -> None:
        total = LifetimeEnergyTotal()
        total.add_sessions(HISTORY, NOW)
        for history in ([], [{"id": "s2", "totalEnergy": 1.0}], [HISTORY[1]]):
            total.add_sessions(history, NOW)
            self.assertEqual(total.total, 19.75)

    def test_upward_correction_adds_the_difference(self) -> None:
        total = LifetimeEnergyTotal()
        total.add_sessions(HISTORY, NOW)
        total.add_sessions([{"id": "s2", "totalEnergy": 13.0}], NOW)
        self.assertEqual(total.total, 20.25)

    def test_unusable_sessions_are_ignored(self) -> None:
        total = LifetimeEnergyTotal()
        total.add_sessions(
            [
                {"totalEnergy": 3},
                {"id": "a", "totalEnergy": None},
                {"id": "b", "totalEnergy": "n/a"},
                {"id": "c", "totalEnergy": -2},
                {"id": "d", "totalEnergy": True},
            ],
            NOW,
        )
        self.assertEqual(total.total, 0.0)

    def test_restores_from_storage(self) -> None:
        first = LifetimeEnergyTotal()
        first.add_sessions(HISTORY, NOW)
        restored = LifetimeEnergyTotal(first.as_dict())
        self.assertEqual(restored.total, 19.75)
        self.assertFalse(restored.add_sessions(HISTORY, NOW))

    def test_corrupt_storage_recounts_history(self) -> None:
        restored = LifetimeEnergyTotal({"total": "bad", "sessions": {"s1": {"energy": 7.25}}})
        self.assertIsNone(restored.total)
        restored.add_sessions(HISTORY, NOW)
        self.assertEqual(restored.total, 19.75)

    def test_old_sessions_are_forgotten_but_total_is_kept(self) -> None:
        total = LifetimeEnergyTotal()
        total.add_sessions(HISTORY, NOW)
        later = NOW + timedelta(days=46)
        self.assertTrue(total.add_sessions([], later))
        self.assertEqual(total.as_dict()["sessions"], {})
        self.assertEqual(total.total, 19.75)


class LifetimeEnergySensorTest(unittest.TestCase):
    def test_sensor_description(self) -> None:
        description = next(d for d in SENSOR_DESCRIPTIONS if d.key == "lifetime_energy")
        self.assertEqual(description.name, "Total Energy")
        self.assertEqual(description.state_class, SensorStateClass.TOTAL_INCREASING)
        self.assertEqual(description.value_fn({"lifetime_energy": 1.5}), 1.5)
        self.assertIsNone(description.value_fn({}))


class CoordinatorLifetimeEnergyTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.hass = HomeAssistant(directory.name)
        self.client = MagicMock()
        self.client.get_realtime_data = AsyncMock(side_effect=lambda: {})
        self.client.get_charging_history = AsyncMock(return_value=HISTORY)
        self.client.get_charge_cards = AsyncMock(return_value=[])
        entry = MagicMock(entry_id="entry", options={})
        self.coordinator = FiftyFiveDataUpdateCoordinator(
            self.hass, self.client, timedelta(seconds=30), config_entry=entry
        )
        self.store = MagicMock()
        self.store.async_load = AsyncMock(return_value=None)
        self.coordinator._energy_store = self.store

    async def test_history_fetch_updates_and_saves_total(self) -> None:
        await self.coordinator.async_load_energy_total()
        data = await self.coordinator._async_update_data()
        self.assertEqual(data["lifetime_energy"], 19.75)
        self.store.async_delay_save.assert_called_once()
        saved = self.store.async_delay_save.call_args.args[0]()
        self.assertEqual(saved["total"], 19.75)

    async def test_failed_history_keeps_total(self) -> None:
        self.store.async_load.return_value = {"total": 100.0, "sessions": {}}
        await self.coordinator.async_load_energy_total()
        self.client.get_charging_history.side_effect = FiftyFiveApiError("down")
        data = await self.coordinator._async_update_data()
        self.assertEqual(data["lifetime_energy"], 100.0)
        self.store.async_delay_save.assert_not_called()

    async def test_cached_history_is_not_recounted(self) -> None:
        await self.coordinator.async_load_energy_total()
        await self.coordinator._async_update_data()
        await self.coordinator._async_update_data()
        self.client.get_charging_history.assert_awaited_once()
        self.store.async_delay_save.assert_called_once()
