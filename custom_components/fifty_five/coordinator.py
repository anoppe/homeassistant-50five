"""Data update coordinator for 50Five EV Charger."""
from __future__ import annotations

import asyncio
import logging
from datetime import timedelta, datetime
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .api import FiftyFiveApiClient, FiftyFiveApiError, FiftyFiveAuthError
from .energy_total import LifetimeEnergyTotal
from .const import CONF_CARD_LABELS, DOMAIN, is_charging_global_status, mask_card_number, normalize_global_status

_LOGGER = logging.getLogger(__name__)

# Charging history and charge cards change rarely, so they are fetched every 10 minutes
HISTORY_UPDATE_INTERVAL = timedelta(minutes=10)

# Poll slowly while nothing is happening; the configured interval applies while
# charging and while waiting for a start/stop to take effect.
IDLE_UPDATE_INTERVAL = timedelta(minutes=2)

# Rapid polling settings after start/stop actions
RAPID_POLL_INTERVAL = 10  # seconds
RAPID_POLL_MAX_ATTEMPTS = 3

ENERGY_TOTAL_STORAGE_VERSION = 1
ENERGY_TOTAL_SAVE_DELAY = 10  # seconds


def energy_total_store(hass: HomeAssistant, entry_id: str) -> Store[dict[str, Any]]:
    """Return the storage that keeps the lifetime energy total of a config entry."""
    return Store(hass, ENERGY_TOTAL_STORAGE_VERSION, f"{DOMAIN}.{entry_id}.energy_total")


class FiftyFiveDataUpdateCoordinator(DataUpdateCoordinator[dict[str, Any]]):
    """Class to manage fetching 50Five data."""

    def __init__(
        self,
        hass: HomeAssistant,
        client: FiftyFiveApiClient,
        update_interval: timedelta,
        *,
        config_entry: ConfigEntry | None = None,
    ) -> None:
        """Initialize the coordinator."""
        super().__init__(
            hass,
            _LOGGER,
            config_entry=config_entry,
            name=DOMAIN,
            update_interval=update_interval,
        )
        self.client = client
        self._active_update_interval = update_interval
        self._last_history_update: datetime | None = None
        self._cached_history: list[dict[str, Any]] = []
        self._cached_cards: list[dict[str, Any]] = []
        self._pending_action: bool = False
        self._rapid_poll_task: asyncio.Task | None = None
        self._selected_card_id: str | None = None
        self._energy_total = LifetimeEnergyTotal()
        self._energy_store = (
            energy_total_store(hass, config_entry.entry_id) if config_entry else None
        )
        _LOGGER.debug(
            "Coordinator initialized with update interval: %s seconds, history interval: %s seconds",
            update_interval.total_seconds(),
            HISTORY_UPDATE_INTERVAL.total_seconds(),
        )

    @property
    def is_pending_action(self) -> bool:
        """Return True if waiting for a state change after action."""
        return self._pending_action

    @property
    def selected_card_id(self) -> str | None:
        """Return the currently selected charge card ID."""
        return self._selected_card_id

    @property
    def card_labels(self) -> dict[str, str]:
        """Return user-chosen card names keyed by internal card id."""
        if self.config_entry is None:
            return {}
        return dict(self.config_entry.options.get(CONF_CARD_LABELS) or {})

    def async_card_labels_updated(self) -> None:
        """Push changed card names to entities without waiting for the next poll."""
        if self.data is not None:
            self.data["card_labels"] = self.card_labels
            self.async_update_listeners()

    async def async_load_energy_total(self) -> None:
        """Restore the lifetime energy total saved before a restart."""
        if self._energy_store is not None:
            self._energy_total = LifetimeEnergyTotal(await self._energy_store.async_load())

    def _count_history_energy(self, history: list[dict[str, Any]]) -> None:
        """Add newly finished sessions to the lifetime energy total and save it."""
        if self._energy_total.add_sessions(history, dt_util.utcnow()) and self._energy_store:
            self._energy_store.async_delay_save(
                self._energy_total.as_dict, ENERGY_TOTAL_SAVE_DELAY
            )

    def set_selected_card(self, card_id: str | None) -> None:
        """Set the default charge card ID."""
        self._selected_card_id = card_id
        _LOGGER.info(
            "Default charge card set to: %s",
            mask_card_number(card_id) if card_id else "(none)",
        )

    async def _async_update_data(self) -> dict[str, Any]:
        """Fetch data from API."""
        _LOGGER.debug("Coordinator: Starting data update...")
        try:
            # Fetch real-time data (status, active transaction, etc.)
            data = await self.client.get_realtime_data()

            # Check if we need to update charging history
            now = dt_util.utcnow()
            should_update_history = (
                self._last_history_update is None
                or (now - self._last_history_update) >= HISTORY_UPDATE_INTERVAL
            )

            if should_update_history:
                _LOGGER.debug("Coordinator: Fetching charging history and cards (interval reached)")
                await self._async_update_slow_data(now)
            else:
                time_until_next = HISTORY_UPDATE_INTERVAL - (now - self._last_history_update)
                _LOGGER.debug(
                    "Coordinator: Using cached charging history (%d transactions) and cards, next update in %s",
                    len(self._cached_history),
                    time_until_next,
                )

            self._add_cached_data(data)
            _LOGGER.debug("Coordinator: Data update successful")
            return data
        except FiftyFiveAuthError as err:
            _LOGGER.debug("Coordinator: Auth error, attempting re-authentication: %s", err)
            # Try to re-authenticate once
            try:
                await self.client.authenticate()
                data = await self.client.get_realtime_data()
                self._add_cached_data(data)
                _LOGGER.debug("Coordinator: Data update successful after re-auth")
                return data
            except FiftyFiveAuthError as auth_err:
                raise ConfigEntryAuthFailed(
                    "Authentication failed; please reauthenticate with 50Five"
                ) from auth_err
            except FiftyFiveApiError as auth_err:
                _LOGGER.debug("Coordinator: Re-authentication failed: %s", auth_err)
                raise UpdateFailed(f"Error reconnecting to 50Five: {auth_err}") from auth_err
        except FiftyFiveApiError as err:
            _LOGGER.debug("Coordinator: Data update failed: %s", err)
            raise UpdateFailed(f"Error fetching data: {err}") from err

    async def _async_update_slow_data(self, now: datetime) -> None:
        """Refresh charging history and charge cards, keeping the cache on errors."""
        try:
            self._cached_history = await self.client.get_charging_history()
            self._last_history_update = now
            self._count_history_energy(self._cached_history)
            _LOGGER.debug("Coordinator: Charging history updated, %d transactions", len(self._cached_history))
        except FiftyFiveAuthError:
            raise
        except FiftyFiveApiError as err:
            _LOGGER.warning("Coordinator: Failed to fetch charging history: %s", err)

        try:
            self._cached_cards = await self.client.get_charge_cards()
        except FiftyFiveAuthError:
            raise
        except FiftyFiveApiError as err:
            _LOGGER.warning("Coordinator: Failed to fetch charge cards: %s", err)

    def _add_cached_data(self, data: dict[str, Any]) -> None:
        """Add cached and local data, and pick the poll interval for the new state."""
        data["charging_history"] = self._cached_history
        data["charge_cards"] = self._cached_cards
        data["card_labels"] = self.card_labels
        data["lifetime_energy"] = self._energy_total.total
        self._set_update_interval(data)

    def _set_update_interval(self, data: dict[str, Any]) -> None:
        """Poll at the configured rate while charging or busy, slower when idle."""
        channel_status = normalize_global_status((data.get("channel") or {}).get("globalStatus"))
        active = (
            self._pending_action
            or data.get("active_transaction") is not None
            or is_charging_global_status(channel_status)
        )
        interval = (
            self._active_update_interval
            if active
            else max(IDLE_UPDATE_INTERVAL, self._active_update_interval)
        )
        if interval != self.update_interval:
            _LOGGER.debug("Coordinator: Poll interval set to %s", interval)
            self.update_interval = interval

    async def _rapid_poll_until_state_change(self, expected_charging: bool) -> None:
        """Poll for state changes after start/stop using event-driven waits."""
        _LOGGER.debug(
            "Coordinator: Starting rapid polling, expecting charging=%s",
            expected_charging,
        )

        state_changed_event = asyncio.Event()

        def _is_expected_state() -> bool:
            """Check if coordinator data already reflects the expected charging state."""
            if not self.data:
                return False
            has_active = self.data.get("active_transaction") is not None
            channel_status = normalize_global_status(
                self.data.get("channel", {}).get("globalStatus")
            )
            is_charging = has_active or is_charging_global_status(channel_status)
            _LOGGER.debug(
                "Coordinator: Rapid poll check - channel_status=%s, is_charging=%s, expected=%s",
                channel_status,
                is_charging,
                expected_charging,
            )
            return is_charging == expected_charging

        def _on_coordinator_update() -> None:
            """Signal polling loop when data update reaches expected state."""
            if _is_expected_state():
                state_changed_event.set()

        remove_listener = self.async_add_listener(_on_coordinator_update)

        try:
            if _is_expected_state():
                _LOGGER.debug("Coordinator: Expected state already reached, skipping rapid poll")
                return

            for attempt in range(1, RAPID_POLL_MAX_ATTEMPTS + 1):
                _LOGGER.debug(
                    "Coordinator: Rapid poll attempt %s/%s in %ss",
                    attempt,
                    RAPID_POLL_MAX_ATTEMPTS,
                    RAPID_POLL_INTERVAL,
                )

                try:
                    await asyncio.wait_for(state_changed_event.wait(), timeout=RAPID_POLL_INTERVAL)
                    _LOGGER.debug("Coordinator: Expected state received via coordinator update")
                    break
                except TimeoutError:
                    pass

                await self.async_request_refresh()
                if _is_expected_state():
                    _LOGGER.debug("Coordinator: State changed to expected after refresh")
                    break
        except Exception as err:
            _LOGGER.debug("Coordinator: Rapid poll error: %s", err)
        finally:
            remove_listener()
            self._pending_action = False
            # Notify listeners that pending state has changed
            self.async_update_listeners()
            _LOGGER.debug("Coordinator: Rapid polling complete")

    async def async_start_transaction(self, card: str = "") -> bool:
        """Start a charging transaction."""
        # Use provided card, or fall back to selected default card
        card_to_use = card if card else (self._selected_card_id or "")
        _LOGGER.debug(
            "Coordinator: Start transaction requested (card: %s)",
            mask_card_number(card_to_use) if card_to_use else "(none)",
        )
        
        # Cancel any existing rapid poll task
        if self._rapid_poll_task and not self._rapid_poll_task.done():
            self._rapid_poll_task.cancel()
        
        self._pending_action = True
        self.async_update_listeners()
        
        result = await self.client.start_transaction(card_to_use)
        _LOGGER.debug("Coordinator: Start transaction result: %s", result)
        
        if result:
            _LOGGER.debug("Coordinator: Starting rapid polling after transaction start")
            self._last_history_update = None
            # Start rapid polling in background
            self._rapid_poll_task = asyncio.create_task(
                self._rapid_poll_until_state_change(expected_charging=True)
            )
        else:
            self._pending_action = False
            self.async_update_listeners()
        
        return result

    async def async_stop_transaction(self) -> bool:
        """Stop an active charging transaction."""
        _LOGGER.debug("Coordinator: Stop transaction requested")
        
        # Cancel any existing rapid poll task
        if self._rapid_poll_task and not self._rapid_poll_task.done():
            self._rapid_poll_task.cancel()
        
        self._pending_action = True
        self.async_update_listeners()
        
        result = await self.client.stop_transaction()
        _LOGGER.debug("Coordinator: Stop transaction result: %s", result)
        
        if result:
            _LOGGER.debug("Coordinator: Starting rapid polling after transaction stop")
            self._last_history_update = None
            # Start rapid polling in background
            self._rapid_poll_task = asyncio.create_task(
                self._rapid_poll_until_state_change(expected_charging=False)
            )
        else:
            self._pending_action = False
            self.async_update_listeners()
        
        return result
