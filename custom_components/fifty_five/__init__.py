"""The 50Five EV Charger integration."""
from __future__ import annotations

import logging
from datetime import timedelta

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_EMAIL, CONF_PASSWORD, Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady

from .const import (
    DOMAIN,
    CONF_CHARGE_STATION_ID,
    CONF_CHANNEL_ID,
    CONF_CUSTOMER_ID,
    CONF_DEFAULT_CARD_ID,
    CONF_DEVICE_UID,
)
from .coordinator import FiftyFiveDataUpdateCoordinator, energy_total_store
from .api import FiftyFiveApiClient, FiftyFiveApiError, FiftyFiveAuthError
from .session import async_get_session

_LOGGER = logging.getLogger(__name__)

PLATFORMS: list[Platform] = [Platform.SENSOR, Platform.SWITCH, Platform.SELECT]

SCAN_INTERVAL = timedelta(seconds=30)


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up 50Five EV Charger from a config entry."""
    hass.data.setdefault(DOMAIN, {})

    session = async_get_session(hass)

    client = FiftyFiveApiClient(
        session=session,
        email=entry.data[CONF_EMAIL],
        password=entry.data[CONF_PASSWORD],
        charge_station_id=entry.data[CONF_CHARGE_STATION_ID],
        channel_id=entry.data[CONF_CHANNEL_ID],
        customer_id=entry.data.get(CONF_CUSTOMER_ID),
        device_uid=entry.data.get(CONF_DEVICE_UID),
    )

    if not entry.data.get(CONF_DEVICE_UID):
        # Installed before every installation had its own id.
        await _async_register_installation(hass, entry, client)

    coordinator = FiftyFiveDataUpdateCoordinator(
        hass=hass,
        client=client,
        update_interval=SCAN_INTERVAL,
        config_entry=entry,
    )
    coordinator.set_selected_card(entry.options.get(CONF_DEFAULT_CARD_ID))
    await coordinator.async_load_energy_total()

    await coordinator.async_config_entry_first_refresh()

    hass.data[DOMAIN][entry.entry_id] = coordinator

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    entry.async_on_unload(entry.add_update_listener(_async_options_updated))

    return True


async def _async_register_installation(
    hass: HomeAssistant, entry: ConfigEntry, client: FiftyFiveApiClient
) -> None:
    """Register an existing installation with 50Five and remember its id."""
    try:
        await client.register_application()
    except FiftyFiveAuthError as err:
        raise ConfigEntryAuthFailed(
            "Authentication failed; please reauthenticate with 50Five"
        ) from err
    except FiftyFiveApiError as err:
        raise ConfigEntryNotReady(f"Registering with 50Five failed: {err}") from err
    hass.config_entries.async_update_entry(
        entry, data={**entry.data, CONF_DEVICE_UID: client.device_uid}
    )


async def _async_options_updated(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Apply changed options (such as card names) without reloading the entry."""
    coordinator: FiftyFiveDataUpdateCoordinator | None = hass.data.get(DOMAIN, {}).get(
        entry.entry_id
    )
    if coordinator is not None:
        coordinator.async_card_labels_updated()


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload a config entry."""
    if unload_ok := await hass.config_entries.async_unload_platforms(entry, PLATFORMS):
        hass.data[DOMAIN].pop(entry.entry_id)

    return unload_ok


async def async_remove_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Delete the stored lifetime energy total when the integration is removed."""
    await energy_total_store(hass, entry.entry_id).async_remove()
