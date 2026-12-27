"""Config flow for 50Five EV Charger integration."""
from __future__ import annotations

import logging
import uuid
from typing import Any

import voluptuous as vol
from homeassistant import config_entries
from homeassistant.const import CONF_EMAIL, CONF_PASSWORD
from homeassistant.data_entry_flow import AbortFlow, FlowResult
from homeassistant.helpers.selector import TextSelector, TextSelectorConfig, TextSelectorType

from . import async_get_session
from .api import (
    FiftyFiveApiClient,
    FiftyFiveApiError,
    FiftyFiveAuthError,
    FiftyFiveConnectionError,
)
from homeassistant.core import callback

from .const import (
    CARD_LABEL_MAX_LENGTH,
    CONF_CARD_LABELS,
    CONF_CHANNEL_ID,
    CONF_CHARGE_STATION_ID,
    CONF_CUSTOMER_ID,
    CONF_DEVICE_UID,
    DOMAIN,
    charge_card_label,
)

EMAIL_USERNAME = "Email / Username"

_LOGGER = logging.getLogger(__name__)

# Step 1: Only ask for credentials
STEP_USER_DATA_SCHEMA = vol.Schema(
    {
        vol.Required(EMAIL_USERNAME): str,
        vol.Required(CONF_PASSWORD): TextSelector(TextSelectorConfig(type=TextSelectorType.PASSWORD)),
    }
)


class ConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Handle a config flow for 50Five EV Charger."""

    VERSION = 1

    @staticmethod
    @callback
    def async_get_options_flow(
        config_entry: config_entries.ConfigEntry,
    ) -> FiftyFiveOptionsFlow:
        """Return the options flow handler."""
        return FiftyFiveOptionsFlow()

    def __init__(self) -> None:
        """Initialize the config flow."""
        self._email: str | None = None
        self._password: str | None = None
        self._customer_id: str | None = None
        # One id per installation, reused when the user retries a step.
        self._device_uid = str(uuid.uuid4())
        self._charge_stations: list[dict[str, Any]] = []
        # Why automatic discovery fell back to manual entry (a translation error key).
        self._manual_reason: str | None = None

    async def async_step_reauth(self, entry_data: dict[str, Any]) -> FlowResult:
        """Request replacement credentials for the existing charger."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Validate and save replacement credentials without recreating entities."""
        entry = self._get_reauth_entry()
        errors: dict[str, str] = {}

        if user_input is not None:
            client = FiftyFiveApiClient(
                session=async_get_session(self.hass),
                email=user_input[CONF_EMAIL],
                password=user_input[CONF_PASSWORD],
                charge_station_id=entry.data[CONF_CHARGE_STATION_ID],
                channel_id=entry.data[CONF_CHANNEL_ID],
                device_uid=entry.data.get(CONF_DEVICE_UID),
            )
            try:
                await client.authenticate()
                if not client.customer_id:
                    errors["base"] = "no_customer_id"
                elif not await client.get_charge_station_overview():
                    errors["base"] = "cannot_connect"
                else:
                    return self.async_update_reload_and_abort(
                        entry,
                        data_updates={
                            CONF_EMAIL: user_input[CONF_EMAIL],
                            CONF_PASSWORD: user_input[CONF_PASSWORD],
                            CONF_CUSTOMER_ID: client.customer_id,
                        },
                    )
            except FiftyFiveAuthError:
                errors["base"] = "invalid_auth"
            except FiftyFiveApiError:
                errors["base"] = "cannot_connect"

        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_EMAIL, default=entry.data[CONF_EMAIL]): str,
                    vol.Required(CONF_PASSWORD): TextSelector(
                        TextSelectorConfig(type=TextSelectorType.PASSWORD)
                    ),
                }
            ),
            errors=errors,
        )

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Handle the initial step - ask for credentials."""
        errors: dict[str, str] = {}

        if user_input is not None:
            self._email = user_input[EMAIL_USERNAME]
            self._password = user_input[CONF_PASSWORD]

            try:
                session = async_get_session(self.hass)
                client = FiftyFiveApiClient(
                    session=session,
                    email=self._email,
                    password=self._password,
                    device_uid=self._device_uid,
                )

                # Authenticate and get customer ID
                await client.authenticate()
                self._customer_id = client.customer_id

                if not self._customer_id:
                    errors["base"] = "no_customer_id"
                else:
                    await client.register_application()
                    # Try to discover charge stations
                    try:
                        self._charge_stations = await client.discover_charge_stations()
                    except FiftyFiveConnectionError:
                        # Manual entry needs the same API, so let the user retry instead
                        raise
                    except FiftyFiveApiError as err:
                        _LOGGER.warning("Charger discovery failed: %s", err)
                        return await self._async_fall_back_to_manual("discovery_failed")

                    if len(self._charge_stations) == 0:
                        # No charge stations found - need to enter manually
                        return await self._async_fall_back_to_manual("no_chargers")
                    elif len(self._charge_stations) == 1:
                        # Only one charge station - auto-select it
                        station = self._charge_stations[0]
                        channels = station.get("channels", [])
                        if len(channels) >= 1:
                            return await self._create_entry(
                                station["id"],
                                channels[0]["id"],
                                station.get("name", station["id"]),
                            )
                        else:
                            # No channels, enter manually
                            return await self._async_fall_back_to_manual("no_channels")
                    else:
                        # Multiple charge stations - let user choose
                        return await self.async_step_select_station()

            except FiftyFiveAuthError:
                errors["base"] = "invalid_auth"
            except FiftyFiveApiError:
                errors["base"] = "cannot_connect"
            except AbortFlow:
                raise
            except Exception:  # pylint: disable=broad-except
                _LOGGER.exception("Unexpected exception")
                errors["base"] = "unknown"

        return self.async_show_form(
            step_id="user",
            data_schema=STEP_USER_DATA_SCHEMA,
            errors=errors,
        )

    async def async_step_select_station(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Handle selecting a charge station when multiple are available."""
        if user_input is not None:
            selected = user_input["charge_station"]
            # Find the selected station
            for station in self._charge_stations:
                station_label = f"{station.get('name', 'Station')} ({station['id']})"
                if station_label == selected:
                    channels = station.get("channels", [])
                    if len(channels) >= 1:
                        return await self._create_entry(
                            station["id"],
                            channels[0]["id"],
                            station.get("name", station["id"]),
                        )
                    break
            # If no match or no channels, go to manual entry
            return await self._async_fall_back_to_manual("no_channels")

        # Build options for selection
        station_options = [
            f"{station.get('name', 'Station')} ({station['id']})"
            for station in self._charge_stations
        ]

        return self.async_show_form(
            step_id="select_station",
            data_schema=vol.Schema(
                {
                    vol.Required("charge_station"): vol.In(station_options),
                }
            ),
        )

    async def _async_fall_back_to_manual(self, reason: str) -> FlowResult:
        """Ask for the IDs, explaining why they could not be discovered."""
        self._manual_reason = reason
        return await self.async_step_manual()

    async def _async_validate_charger(self, client: FiftyFiveApiClient) -> str | None:
        """Return the error key when the charger or channel is not accessible."""
        # Login failures must stay distinct from being refused access to this charger.
        await client.authenticate()
        try:
            if not await client.get_charge_station_overview():
                return "charger_not_found"
            if not await client.get_charge_station_channel():
                return "channel_not_found"
        except FiftyFiveAuthError as err:
            _LOGGER.warning("Access to the charger was refused: %s", err)
            return "charger_access_denied"
        except FiftyFiveConnectionError:
            raise
        except FiftyFiveApiError as err:
            _LOGGER.warning("Charger lookup failed: %s", err)
            return "charger_lookup_failed"
        return None

    async def async_step_manual(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Handle manual entry of charge station details."""
        errors: dict[str, str] = {}
        if user_input is None and self._manual_reason:
            errors["base"] = self._manual_reason

        if user_input is not None:
            charge_station_id = user_input[CONF_CHARGE_STATION_ID].strip()
            channel_id = user_input[CONF_CHANNEL_ID].strip()

            try:
                session = async_get_session(self.hass)
                client = FiftyFiveApiClient(
                    session=session,
                    email=self._email,
                    password=self._password,
                    charge_station_id=charge_station_id,
                    channel_id=channel_id,
                    customer_id=self._customer_id,
                    device_uid=self._device_uid,
                )

                if error := await self._async_validate_charger(client):
                    errors["base"] = error
                else:
                    return await self._create_entry(
                        charge_station_id,
                        channel_id,
                        f"Charger {charge_station_id}",
                    )
            except FiftyFiveAuthError:
                errors["base"] = "invalid_auth"
            except FiftyFiveApiError:
                errors["base"] = "cannot_connect"
            except AbortFlow:
                raise
            except Exception:  # pylint: disable=broad-except
                _LOGGER.exception("Unexpected exception")
                errors["base"] = "unknown"

        return self.async_show_form(
            step_id="manual",
            data_schema=self.add_suggested_values_to_schema(
                vol.Schema(
                    {
                        vol.Required(CONF_CHARGE_STATION_ID): str,
                        vol.Required(CONF_CHANNEL_ID): str,
                    }
                ),
                user_input,
            ),
            errors=errors,
        )

    async def _create_entry(
        self, charge_station_id: str, channel_id: str, name: str
    ) -> FlowResult:
        """Create the config entry."""
        await self.async_set_unique_id(f"{charge_station_id}_{channel_id}")
        self._abort_if_unique_id_configured()

        return self.async_create_entry(
            title=f"50Five {name}",
            data={
                CONF_EMAIL: self._email,
                CONF_PASSWORD: self._password,
                CONF_CHARGE_STATION_ID: charge_station_id,
                CONF_CHANNEL_ID: channel_id,
                CONF_CUSTOMER_ID: self._customer_id,
                CONF_DEVICE_UID: self._device_uid,
            },
        )


class FiftyFiveOptionsFlow(config_entries.OptionsFlow):
    """Let the user give each charge card a recognisable name (e.g. the car)."""

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> FlowResult:
        """Show one name field per charge card."""
        coordinator = self.hass.data.get(DOMAIN, {}).get(self.config_entry.entry_id)
        cards = [
            card
            for card in ((coordinator.data or {}).get("charge_cards") if coordinator else None) or []
            if card.get("id")
        ]
        if not cards:
            return self.async_abort(reason="no_charge_cards")

        current = dict(self.config_entry.options.get(CONF_CARD_LABELS) or {})
        # Field keys are the default (unnamed) labels so the user can tell cards apart;
        # they show provider + last four characters only, never the full card number.
        fields = {charge_card_label(card, index): str(card["id"]) for index, card in enumerate(cards, start=1)}

        errors: dict[str, str] = {}
        if user_input is not None:
            labels = {
                card_id: label
                for field, card_id in fields.items()
                if (label := str(user_input.get(field) or "").strip())
            }
            if any(len(label) > CARD_LABEL_MAX_LENGTH for label in labels.values()):
                errors["base"] = "label_too_long"
            else:
                # Keep names of cards that are not currently on the account.
                kept = {k: v for k, v in current.items() if k not in fields.values()}
                return self.async_create_entry(
                    data={**self.config_entry.options, CONF_CARD_LABELS: {**kept, **labels}}
                )

        schema = vol.Schema(
            {
                vol.Optional(
                    field, description={"suggested_value": current.get(card_id, "")}
                ): str
                for field, card_id in fields.items()
            }
        )
        return self.async_show_form(
            step_id="init",
            data_schema=schema,
            errors=errors,
            description_placeholders={"max_length": str(CARD_LABEL_MAX_LENGTH)},
        )
