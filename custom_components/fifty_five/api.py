"""API Client for 50Five EV Charger."""
from __future__ import annotations

import base64
import json
import logging
import re
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

import aiohttp
from curl_cffi.requests import AsyncSession, RequestsError
from homeassistant.const import __version__ as HA_VERSION

from .const import (
    API_URL,
    DEVICE_MANUFACTURER,
    DEVICE_MODEL_NAME,
    DEVICE_TYPE,
    USER_AGENT,
    GLOBAL_STATUS_CHARGING,
    LOGIN_MUTATION,
    REGISTER_APPLICATION_MUTATION,
    GET_CHARGE_STATION_OVERVIEW,
    GET_CHARGE_STATION_CHANNEL,
    LMS_ACTIVE_TRANSACTION,
    START_TRANSACTION_MUTATION,
    STOP_TRANSACTION_MUTATION,
    GET_CHARGING_HISTORY,
    GET_CUSTOMER_WITH_CHARGE_STATIONS,
    GET_CUSTOMER_CHARGE_CARDS,
    is_charging_global_status,
    mask_card_number,
    normalize_global_status, TLS_JA3, HTTP2_AKAMAI, REQUEST_TIMEOUT,
)

_LOGGER = logging.getLogger(__name__)

HISTORY_ITEMS_PER_PAGE = 30
# Safety cap on history paging (HISTORY_ITEMS_PER_PAGE * HISTORY_MAX_PAGES sessions).
HISTORY_MAX_PAGES = 20

def create_session() -> AsyncSession:
    """Create an HTTP session whose TLS and HTTP/2 fingerprint match the Android app.

    The 50Five gateway rejects Python's own ClientHello (aiohttp/OpenSSL) with
    HTTP 403, whatever the headers. curl_cffi (BoringSSL) can send the app's exact
    ClientHello. Certificate and hostname verification stay enabled (certifi CA bundle).
    """
    return AsyncSession(
        ja3=TLS_JA3,
        akamai=HTTP2_AKAMAI,
        extra_fp={"tls_grease": False, "tls_permute_extensions": False},
        default_headers=False,
        timeout=REQUEST_TIMEOUT,
    )

def _sanitize_payload_for_logging(payload: dict[str, Any]) -> dict[str, Any]:
    """Sanitize payload for logging by masking sensitive data."""
    sanitized = payload.copy()
    if "variables" in sanitized:
        variables = sanitized["variables"].copy()
        if "password" in variables:
            variables["password"] = "***REDACTED***"
        if "uid" in variables:
            variables["uid"] = REDACTED
        if variables.get("card"):
            variables["card"] = mask_card_number(variables["card"])
        if "email" in variables:
            # Partially mask email
            email = variables["email"]
            if "@" in email:
                local, domain = email.rsplit("@", 1)
                variables["email"] = f"{local[:2]}***@{domain}"
        sanitized["variables"] = variables
    return sanitized


_TOKEN_KEYS = frozenset({"access_token", "accessToken", "refresh_token", "refreshToken", "token"})
# A JSON Web Token: three base64url parts, the first starting with '{"' encoded.
_JWT_PATTERN = re.compile(r"eyJ[\w-]*\.[\w-]*\.[\w-]*")
REDACTED = "***REDACTED***"


def _mask_external_ids(value: Any) -> Any:
    """Return a copy of value with card numbers and access tokens masked."""
    if isinstance(value, dict):
        return {
            key: (
                mask_card_number(item)
                if key == "externalId"
                else REDACTED
                if key in _TOKEN_KEYS and item
                else _mask_external_ids(item)
            )
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [_mask_external_ids(item) for item in value]
    return value


def _sanitize_response_for_logging(data: dict[str, Any]) -> dict[str, Any]:
    """Sanitize response for logging by masking sensitive data."""
    return _mask_external_ids(data)


def _redact_secrets(text: str, variables: dict[str, Any]) -> str:
    """Remove card numbers, passwords and access tokens from text before logging it."""
    text = _JWT_PATTERN.sub(REDACTED, text)
    if card := variables.get("card"):
        text = text.replace(str(card), mask_card_number(card))
    if password := variables.get("password"):
        text = text.replace(str(password), "***REDACTED***")
    return text


def _decode_jwt_payload(token: str) -> dict[str, Any]:
    """Decode JWT token and extract payload."""
    try:
        # JWT format: header.payload.signature
        parts = token.split(".")
        if len(parts) != 3:
            return {}
        
        # Decode the payload (second part)
        payload = parts[1]
        # Add padding if needed
        padding = 4 - len(payload) % 4
        if padding != 4:
            payload += "=" * padding
        decoded = base64.urlsafe_b64decode(payload)
        return json.loads(decoded)
    except Exception as err:
        _LOGGER.debug("Failed to decode JWT payload: %s", err)
        return {}


def _is_charging_channel(channel: dict[str, Any] | None) -> bool:
    """Return True when the charger channel looks like it is actively charging."""
    if not channel:
        return False

    return is_charging_global_status(channel.get("globalStatus"))


class FiftyFiveApiError(Exception):
    """Exception for API errors."""


class FiftyFiveAuthError(FiftyFiveApiError):
    """Exception for authentication errors."""


class FiftyFiveConnectionError(FiftyFiveApiError):
    """Exception for an unreachable API or an unusable HTTP response."""


class FiftyFiveApiClient:
    """API client for 50Five EV Charger."""

    def __init__(
        self,
        session: AsyncSession,
        email: str,
        password: str,
        charge_station_id: str | None = None,
        channel_id: str | None = None,
        customer_id: str | None = None,
        device_uid: str | None = None,
    ) -> None:
        """Initialize the API client."""
        # Identifies this installation; see register_application.
        self._device_uid = device_uid or str(uuid.uuid4())
        self._session = session
        self._email = email
        self._password = password
        self._charge_station_id = charge_station_id
        self._channel_id = channel_id
        self._customer_id = customer_id
        self._access_token: str | None = None

    @property
    def customer_id(self) -> str | None:
        """Return the customer ID."""
        return self._customer_id

    @property
    def charge_station_id(self) -> str | None:
        """Return the charge station ID."""
        return self._charge_station_id

    @property
    def channel_id(self) -> str | None:
        """Return the channel ID."""
        return self._channel_id

    def set_charge_station(self, charge_station_id: str, channel_id: str) -> None:
        """Set the charge station and channel IDs."""
        self._charge_station_id = charge_station_id
        self._channel_id = channel_id

    async def _execute_query(
        self,
        query: str,
        variables: dict[str, Any] | None = None,
        operation_name: str | None = None,
        authenticated: bool = True,
    ) -> dict[str, Any]:
        """Execute a GraphQL query."""
        if authenticated and not self._access_token:
            await self.authenticate()

        # Same headers, in the same order, as the Android app (taken from a capture of
        # app 50five/1.56.0): accept, authorization, plugz-application-id, user-agent,
        # content-type, content-length, accept-encoding. The body is compact JSON with
        # the keys operationName, variables, query, like the app's.
        payload: dict[str, Any] = {}
        if operation_name:
            payload["operationName"] = operation_name
        payload["variables"] = variables or {}
        payload["query"] = query
        body = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode()

        headers = {"Accept": "*/*"}
        if authenticated:
            headers["Authorization"] = f"Bearer {self._access_token}"
        headers["plugz-application-id"] = self._device_uid
        headers["User-Agent"] = USER_AGENT
        headers["Content-Type"] = "application/json"
        headers["Content-Length"] = str(len(body))
        headers["Accept-Encoding"] = "gzip"

        # Debug log the request (with sanitized auth header)
        sanitized_payload = _sanitize_payload_for_logging(payload)
        sanitized_headers = {
            k: (
                "Bearer " + REDACTED
                if k == "Authorization"
                else REDACTED
                if k == "plugz-application-id"
                else v
            )
            for k, v in headers.items()
        }
        _LOGGER.debug(
            ">>> REQUEST [%s] to %s",
            operation_name or "unnamed",
            API_URL,
            )
        _LOGGER.debug(">>> Headers: %s", sanitized_headers)
        _LOGGER.debug(">>> Payload: %s", json.dumps(sanitized_payload, indent=2))


        try:
            response = await self._session.post(
                API_URL, data=body, headers=headers
            )
        except RequestsError as err:
            _LOGGER.debug("<<< REQUEST FAILED [%s]: %s", operation_name or "unnamed", err)
            raise FiftyFiveConnectionError(f"Request failed: {err}") from err

        status_code = response.status_code
        response_text = response.text
        _LOGGER.debug(
            "<<< RESPONSE [%s] Status: %s",
            operation_name or "unnamed",
            status_code,
            )

        if status_code in (401, 403):
            self._access_token = None
            content_type = response.headers.get("Content-Type") or ""
            if "html" in content_type.lower() or (
                status_code == 403 and "Forbidden" in response_text[:200]
            ):
                # The gateway's own refusal (not a GraphQL login error): the
                # credentials were never checked, so don't ask for new ones.
                raise FiftyFiveConnectionError(
                    f"Request blocked by the 50Five gateway (HTTP {status_code})"
                )
            raise FiftyFiveAuthError(f"Authentication rejected (HTTP {status_code})")

        try:
            data = json.loads(response_text)
        except json.JSONDecodeError as err:
            safe_text = _redact_secrets(response_text, payload["variables"])
            _LOGGER.debug("<<< Body (raw): %s", safe_text[:500])
            message = f"Invalid JSON response (HTTP {status_code}): {safe_text[:100]}"
            if 400 <= status_code < 500:
                # The API was reached but rejected the request, e.g. because of an invalid ID.
                raise FiftyFiveApiError(message) from err
            raise FiftyFiveConnectionError(message) from err

        _LOGGER.debug(
            "<<< Body: %s",
            _redact_secrets(
                json.dumps(_sanitize_response_for_logging(data), indent=2),
                payload["variables"],
            ),
        )

        if data.get("errors"):
            error = data["errors"][0]
            error_message = _redact_secrets(
                str(error.get("message", "Unknown error")), payload["variables"]
            )
            _LOGGER.debug("<<< GraphQL Error: %s", error_message)
            if (error.get("extensions") or {}).get("code") in (
                    "UNAUTHENTICATED",
                    "invalidToken",
            ) or any(
                message in error_message.lower()
                for message in (
                        "unauthorized",
                        "unauthenticated",
                        "invalid credentials",
                        "invalid token",
                )
            ):
                # Token might be expired, try to re-authenticate
                self._access_token = None
                raise FiftyFiveAuthError(error_message)
            if status_code >= 500:
                raise FiftyFiveConnectionError(error_message)
            raise FiftyFiveApiError(error_message)

        if status_code >= 500:
            raise FiftyFiveConnectionError(f"Request failed (HTTP {status_code})")
        if status_code >= 400:
            raise FiftyFiveApiError(f"Request failed (HTTP {status_code})")

        return data.get("data") or {}

    async def authenticate(self) -> bool:
        """Authenticate with the API and extract customer ID from JWT."""
        _LOGGER.debug("Attempting authentication for user %s***", self._email[:3] if self._email else "unknown")
        try:
            data = await self._execute_query(
                query=LOGIN_MUTATION,
                variables={"email": self._email, "password": self._password},
                operation_name="LoginFiftyFive",
                authenticated=False,
            )

            login_data = data.get("loginFiftyFive")
            if login_data and login_data.get("access_token"):
                self._access_token = login_data["access_token"]
                expires_in = login_data.get("expires_in", "unknown")
                
                # Extract customer ID from JWT payload
                jwt_payload = _decode_jwt_payload(self._access_token)
                external_api = jwt_payload.get("external_api", {})
                if external_api.get("customerId"):
                    self._customer_id = str(external_api["customerId"])
                    _LOGGER.debug("Extracted customer ID from JWT: %s", self._customer_id)
                
                _LOGGER.debug(
                    "Successfully authenticated with 50Five API (token expires in: %s)",
                    expires_in,
                )
                return True

            _LOGGER.debug("Authentication failed: No access token in response")
            raise FiftyFiveAuthError("No access token in response")
        except aiohttp.ClientError as err:
            _LOGGER.debug("Authentication request failed: %s", err)
            raise FiftyFiveAuthError(f"Authentication failed: {err}") from err

    @property
    def device_uid(self) -> str:
        """Return the id this installation registers and sends requests with."""
        return self._device_uid

    async def register_application(self) -> None:
        """Register this installation's id with 50Five, as the app does after login."""
        if not self._customer_id:
            await self.authenticate()

        await self._execute_query(
            query=REGISTER_APPLICATION_MUTATION,
            variables={
                "uid": self._device_uid,
                "deviceType": DEVICE_TYPE,
                "deviceModelName": DEVICE_MODEL_NAME,
                "deviceManufacturer": DEVICE_MANUFACTURER,
                "deviceVersion": HA_VERSION,
                "externalCustomerId": self._customer_id,
            },
            operation_name="RegisterApplication",
        )

    async def discover_charge_stations(self) -> list[dict[str, Any]]:
        """Discover charge stations for the authenticated user."""
        _LOGGER.debug("Discovering charge stations for authenticated user")
        data = await self._execute_query(
            query=GET_CUSTOMER_WITH_CHARGE_STATIONS,
            variables={},
            operation_name="GetCustomerChargeStations",
        )
        
        charge_stations = data.get("getCustomerChargeStations") or []
        _LOGGER.debug("Discovered %d charge stations", len(charge_stations))
        return charge_stations

    async def get_charge_cards(self) -> list[dict[str, Any]]:
        """Get charge cards for the authenticated user."""
        if not self._customer_id:
            await self.authenticate()
        
        if not self._customer_id:
            raise FiftyFiveApiError("No customer ID available for fetching charge cards")
        
        _LOGGER.debug("Fetching charge cards for customer: %s", self._customer_id)
        data = await self._execute_query(
            query=GET_CUSTOMER_CHARGE_CARDS,
            variables={"getCustomerByIdId": self._customer_id},
            operation_name="GetCustomerChargecards",
        )
        
        customer = data.get("getCustomerById", {})
        cards = customer.get("cards", [])
        _LOGGER.debug("Found %d charge cards", len(cards))
        return cards

    async def get_charge_station_overview(self) -> dict[str, Any]:
        """Get the charge station overview."""
        _LOGGER.debug("Fetching charge station overview for station: %s", self._charge_station_id)
        data = await self._execute_query(
            query=GET_CHARGE_STATION_OVERVIEW,
            variables={"getChargeStationByIdId": self._charge_station_id},
            operation_name="GetChargeStationOverview",
        )
        result = data.get("getChargeStationById", {})
        _LOGGER.debug("Charge station overview result: %s", result)
        return result

    async def get_charge_station_channel(self) -> dict[str, Any]:
        """Get the charge station channel status."""
        _LOGGER.debug(
            "Fetching channel status for station: %s, channel: %s",
            self._charge_station_id,
            self._channel_id,
        )
        data = await self._execute_query(
            query=GET_CHARGE_STATION_CHANNEL,
            variables={
                "chargeStationId": self._charge_station_id,
                "channelId": self._channel_id,
            },
            operation_name="GetChargeStationChannel",
        )
        result = data.get("getChargeStationChannel", {})
        _LOGGER.debug("Channel status result: %s", result)
        return result

    async def get_active_transaction(self) -> dict[str, Any] | None:
        """Get the active transaction."""
        _LOGGER.debug("Fetching active transaction")
        data = await self._execute_query(
            query=LMS_ACTIVE_TRANSACTION,
            operation_name="LmsActiveTransaction",
        )
        result = data.get("lmsActiveTransaction")
        _LOGGER.debug("Active transaction result: %s", result)
        return result

    async def get_charging_history(
        self, days: int = 30, items_per_page: int = HISTORY_ITEMS_PER_PAGE
    ) -> list[dict[str, Any]]:
        """Get the charging history for the charge station, following all pages."""
        now = datetime.now(timezone.utc)
        date_from = now - timedelta(days=days)

        _LOGGER.debug(
            "Fetching charging history for station: %s, from: %s to: %s",
            self._charge_station_id,
            date_from.isoformat(),
            now.isoformat(),
        )

        items: list[dict[str, Any]] = []
        seen_ids: set[Any] = set()
        for page in range(1, HISTORY_MAX_PAGES + 1):
            data = await self._execute_query(
                query=GET_CHARGING_HISTORY,
                variables={
                    "getTransactionsFilters": {
                        "dateFrom": date_from.isoformat(),
                        "dateTo": now.isoformat(),
                        "itemsPerPage": items_per_page,
                        "page": page,
                        "chargeStation": {
                            "id": self._charge_station_id,
                        },
                    },
                    "sort": {
                        "startDate": "desc",
                    },
                },
                operation_name="GetChargingHistory",
            )

            transactions = data.get("getTransactions") or {}
            page_items = transactions.get("items") or []
            # Guard against a backend that ignores the page argument.
            new_items = [
                item
                for item in page_items
                if item.get("id") is None or item.get("id") not in seen_ids
            ]
            seen_ids.update(item.get("id") for item in new_items if item.get("id") is not None)
            items.extend(new_items)

            if not transactions.get("hasNext") or not new_items:
                break
        else:
            _LOGGER.warning(
                "Charging history has more than %d pages; only the newest %d transactions are used",
                HISTORY_MAX_PAGES,
                len(items),
            )

        _LOGGER.debug(
            "Charging history result: %d transactions found over %d page(s)", len(items), page
        )
        return items

    async def start_transaction(self, card: str = "") -> bool:
        """Start a charging transaction."""
        _LOGGER.debug(
            "Starting transaction on station: %s, channel: %s, card: %s",
            self._charge_station_id,
            self._channel_id,
            mask_card_number(card) if card else "(none)",
        )
        try:
            data = await self._execute_query(
                query=START_TRANSACTION_MUTATION,
                variables={
                    "chargeStationId": self._charge_station_id,
                    "channelId": self._channel_id,
                    "card": card,
                },
                operation_name="StartTransaction",
            )
            result = data.get("startTransaction", False)
            _LOGGER.debug("Start transaction result: %s", result)
            return result
        except FiftyFiveApiError as err:
            _LOGGER.error("Failed to start transaction: %s", err)
            return False

    async def stop_transaction(self) -> bool:
        """Stop an active charging transaction."""
        _LOGGER.debug(
            "Stopping transaction on station: %s, channel: %s",
            self._charge_station_id,
            self._channel_id,
        )
        try:
            data = await self._execute_query(
                query=STOP_TRANSACTION_MUTATION,
                variables={
                    "chargeStationId": self._charge_station_id,
                    "channelId": self._channel_id,
                },
                operation_name="StopTransaction",
            )
            result = data.get("stopTransaction", False)
            _LOGGER.debug("Stop transaction result: %s", result)
            return result
        except FiftyFiveApiError as err:
            _LOGGER.error("Failed to stop transaction: %s", err)
            return False

    async def get_realtime_data(self) -> dict[str, Any]:
        """Get realtime charger data (without charging history)."""
        _LOGGER.debug("Fetching realtime charger data...")
        overview = await self.get_charge_station_overview()
        channel = await self.get_charge_station_channel()

        if _is_charging_channel(channel):
            _LOGGER.debug(
                "Channel status is %s; fetching active transaction",
                GLOBAL_STATUS_CHARGING,
            )
            active_transaction = await self.get_active_transaction()
        else:
            _LOGGER.debug(
                "Channel status is %s; skipping active transaction fetch",
                normalize_global_status(channel.get("globalStatus")) if channel else None,
            )
            active_transaction = None

        charge_cards = await self.get_charge_cards()

        result = {
            "overview": overview,
            "channel": channel,
            "active_transaction": active_transaction,
            "charge_station_id": self._charge_station_id,
            "channel_id": self._channel_id,
            "customer_id": self._customer_id,
            "charge_cards": charge_cards,
        }
        _LOGGER.debug("Realtime data fetch complete. Summary: overview=%s, channel_status=%s, has_transaction=%s, cards=%d",
            bool(overview),
            normalize_global_status(channel.get("globalStatus")) if channel else None,
            active_transaction is not None,
            len(charge_cards),
        )
        return result

    async def get_all_data(self) -> dict[str, Any]:
        """Get all charger data including charging history."""
        _LOGGER.debug("Fetching all charger data...")
        data = await self.get_realtime_data()
        charging_history = await self.get_charging_history()
        data["charging_history"] = charging_history
        _LOGGER.debug("All data fetch complete. History count: %d", len(charging_history))
        return data
