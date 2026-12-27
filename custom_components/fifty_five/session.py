"""Shared HTTP session for the 50Five integration."""
from __future__ import annotations

from curl_cffi.requests import AsyncSession

from homeassistant.const import EVENT_HOMEASSISTANT_CLOSE
from homeassistant.core import Event, HomeAssistant, callback

from .api import create_session
from .const import DOMAIN

DATA_SESSION = f"{DOMAIN}_session"


@callback
def async_get_session(hass: HomeAssistant) -> AsyncSession:
    """Return the integration's HTTP session, creating it on first use.

    Home Assistant's own aiohttp session cannot be used: the 50Five gateway rejects
    its TLS fingerprint. One session is shared by all config entries and the config
    flow, and is closed when Home Assistant stops.
    """
    if (session := hass.data.get(DATA_SESSION)) is not None:
        return session

    session = create_session()
    hass.data[DATA_SESSION] = session

    async def _async_close(_event: Event) -> None:
        hass.data.pop(DATA_SESSION, None)
        await session.close()

    hass.bus.async_listen_once(EVENT_HOMEASSISTANT_CLOSE, _async_close)
    return session
