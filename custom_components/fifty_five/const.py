"""Constants for the 50Five EV Charger integration."""

from __future__ import annotations

from typing import Any

DOMAIN = "fifty_five"

# Channel/global status values documented by 50Five
GLOBAL_STATUS_AVAILABLE = "Available"
GLOBAL_STATUS_RESERVED = "Reserved"
GLOBAL_STATUS_CHARGING = "Charging"
GLOBAL_STATUS_UNAVAILABLE = "Unavailable"
GLOBAL_STATUS_NO_COMMUNICATION = "NoCommunication"
GLOBAL_STATUS_POWERED_OFF = "PoweredOff"
GLOBAL_STATUS_FAULTY = "Faulty"
GLOBAL_STATUS_UNKNOWN = "Unknown"

KNOWN_GLOBAL_STATUSES = (
    GLOBAL_STATUS_AVAILABLE,
    GLOBAL_STATUS_RESERVED,
    GLOBAL_STATUS_CHARGING,
    GLOBAL_STATUS_UNAVAILABLE,
    GLOBAL_STATUS_NO_COMMUNICATION,
    GLOBAL_STATUS_POWERED_OFF,
    GLOBAL_STATUS_FAULTY,
    GLOBAL_STATUS_UNKNOWN,
)

_GLOBAL_STATUS_LOOKUP = {status.lower(): status for status in KNOWN_GLOBAL_STATUSES}


def normalize_global_status(status: Any) -> str | None:
    """Return the documented 50Five status casing when recognized."""
    if status is None:
        return None

    normalized = str(status).strip()
    if not normalized:
        return None

    return _GLOBAL_STATUS_LOOKUP.get(normalized.lower(), normalized)


def is_charging_global_status(status: Any) -> bool:
    """Return True when a documented channel status means active charging."""
    return normalize_global_status(status) == GLOBAL_STATUS_CHARGING


def mask_card_number(card_number: Any) -> str:
    """Mask a charge card number, revealing at most its last four characters."""
    number = str(card_number or "")
    if len(number) < 8:
        return "••••"
    return f"••••{number[-4:]}"


def charge_card_label(
    card: dict[str, Any], index: int, labels: dict[str, str] | None = None
) -> str:
    """Return the display label for a charge card; never contains the full number.

    ``labels`` maps the card's internal ``id`` to a user-chosen name (e.g. the car).
    """
    provider = (card.get("cardProvider") or {}).get("name") or "Unknown"
    masked = mask_card_number(card.get("externalId"))
    name = (labels or {}).get(str(card.get("id") or "")) or f"Card {index}"
    return f"{name} ({provider}, {masked})"


# Configuration
CONF_CHARGE_STATION_ID = "charge_station_id"
CONF_CHANNEL_ID = "channel_id"
CONF_CUSTOMER_ID = "customer_id"
CONF_DEFAULT_CARD_ID = "default_card_id"
# Id under which this installation is registered with 50Five. It is sent with every request
# as plugz-application-id, so installations must never share one.
CONF_DEVICE_UID = "device_uid"
# User-chosen card names, keyed by the card's internal id (never the card number).
CONF_CARD_LABELS = "card_labels"
CARD_LABEL_MAX_LENGTH = 40

# API
# Test environment url:
# API_URL = "https://lms.servicelayer.platform-test.plugz.dev/graphql"
# Production environment url:
API_URL = "https://lms.servicelayer.platform-01.plugz.dev/graphql"
APP_VERSION = "1.56.0"
USER_AGENT = f"50five/{APP_VERSION}"

# How this installation identifies itself when it registers with 50Five. The API requires a
# DeviceType and IOS is the only value known to exist; the other fields say what it really is.
DEVICE_TYPE = "ANDROID"
DEVICE_MODEL_NAME = "exynos2100"
DEVICE_MANUFACTURER = "samsung"

# JA3 of the app's own ClientHello (Android TLS stack through OkHttp), as captured:
# TLSVersion,Ciphers,Extensions,SupportedGroups,PointFormats
TLS_JA3 = (
    "771,"
    "4865-4866-4867-49195-49196-52393-49199-49200-52392-49171-49172-156-157-47-53,"
    "0-23-65281-10-11-35-16-5-13-51-45-43-21,"
    "29-23-24,"
    "0"
)
# OkHttp's HTTP/2 fingerprint: SETTINGS INITIAL_WINDOW_SIZE 16 MiB, connection
# WINDOW_UPDATE 16711681, no PRIORITY frames, pseudo-header order :method :path
# :authority :scheme.
HTTP2_AKAMAI = "4:16777216|16711681|0|m,p,a,s"
REQUEST_TIMEOUT = 30

# GraphQL Queries
REGISTER_APPLICATION_MUTATION = """
mutation RegisterApplication($uid: String!, $deviceType: DeviceType!, $deviceModelName: String!, $pushNotificationToken: String, $appVersion: String, $deviceManufacturer: String, $deviceVersion: String, $externalCustomerId: String, $externalUsergroupId: String, $externalAppProviderId: String) {
    registerApplication(uid: $uid deviceType: $deviceType deviceModelName: $deviceModelName pushNotificationToken: $pushNotificationToken appVersion: $appVersion deviceManufacturer: $deviceManufacturer deviceVersion: $deviceVersion externalCustomerId: $externalCustomerId externalUsergroupId: $externalUsergroupId externalAppProviderId: $externalAppProviderId)
}
"""

LOGIN_MUTATION = """
mutation LoginFiftyFive($email: String!, $password: String!) {
    loginFiftyFive(email: $email, password: $password) {
        access_token
        expires_in
        token_type
        __typename
    }
}
"""

GET_CUSTOMER_WITH_CHARGE_STATIONS = """
query GetCustomerChargeStations {
    getCustomerChargeStations {
        ...ChargeStation
        ...ChargeStationOverview
        __typename
    }
}

fragment ChargeStation on ChargeStation {
    id
    commId
    name
    channels {
        id
        evseId
        channelNo
        globalStatus
        __typename
    }
    location {
        countryDetails {
            code
            currency {
                code
                __typename
            }
            __typename
        }
        __typename
    }
    manufacturerType {
        model
        vendor
        __typename
    }
    subscriptions {
        id
        startDate
        endDate
        product {
            id
            name
            __typename
        }
        __typename
    }
    accessOptions {
        accessType
        publishedOnMap
        __typename
    }
    chargeGroup {
        tariffVat {
            energy
            __typename
        }
        anonymousTariffVat {
            energy
            flat
            time
            __typename
        }
        __typename
    }
    __typename
}

fragment ChargeStationOverview on ChargeStation {
    id
    accessOptions {
        authorizationMode
        accessType
        publishedOnMap
        __typename
    }
    homeChargingCompensation {
        hccEnabled
        hccTariff
        __typename
    }
    __typename
}
"""

GET_CUSTOMER_CHARGE_CARDS = """
query GetCustomerChargecards($getCustomerByIdId: ID!) {
    getCustomerById(id: $getCustomerByIdId) {
        cards {
            ...Card
            __typename
        }
        __typename
    }
}

fragment Card on Card {
    id
    externalId
    roaming
    state
    type
    roamingHomeChargingEnabled
    roamingHubStatus
    cardProvider {
        name
        __typename
    }
    __typename
}
"""

GET_CHARGE_STATION_OVERVIEW = """
query GetChargeStationOverview($getChargeStationByIdId: ID!) {
    getChargeStationById(id: $getChargeStationByIdId) {
        ...ChargeStationOverview
        __typename
    }
}

fragment ChargeStationOverview on ChargeStation {
    id
    accessOptions {
        authorizationMode
        accessType
        publishedOnMap
        __typename
    }
    homeChargingCompensation {
        hccEnabled
        hccTariff
        __typename
    }
    __typename
}
"""

GET_CHARGE_STATION_CHANNEL = """
query GetChargeStationChannel($chargeStationId: ID!, $channelId: ID!) {
    getChargeStationChannel(chargeStationId: $chargeStationId, channelId: $channelId) {
        id
        globalStatus
        __typename
    }
}
"""

LMS_ACTIVE_TRANSACTION = """
query LmsActiveTransaction {
    lmsActiveTransaction {
        ...ActiveTransaction
        __typename
    }
}

fragment ActiveTransaction on Transaction {
    updateDate
    address
    zipCode
    city
    energyDelivered
    startDate
    countryCode
    currency
    totalAmount
    vat
    durationCharging
    priceElements {
        type
        price
        __typename
    }
    tariffId
    channelVisibleId
    __typename
}
"""


START_TRANSACTION_MUTATION = """
mutation StartTransaction($chargeStationId: ID!, $channelId: ID!, $card: String) {
    startTransaction(chargeStationId: $chargeStationId, channelId: $channelId, card: $card)
}
"""

STOP_TRANSACTION_MUTATION = """
mutation StopTransaction($chargeStationId: ID!, $channelId: ID!) {
    stopTransaction(chargeStationId: $chargeStationId, channelId: $channelId)
}
"""

GET_CHARGING_HISTORY = """
query GetChargingHistory($getTransactionsFilters: TransactionFilter, $sort: TransactionSort) {
    getTransactions(filters: $getTransactionsFilters, sort: $sort) {
        hasNext
        items {
            id
            startDate
            totalDuration
            totalEnergy
            cardSnapshot {
                externalId
                __typename
            }
            locationSnapshot {
                chargeStationName
                evse {
                    id
                    __typename
                }
                __typename
            }
            transactionPrices {
                totalCost
                type
                vatPercentage
                currency {
                    code
                    __typename
                }
                vatCountry {
                    code
                    __typename
                }
                __typename
            }
            __typename
        }
        __typename
    }
}
"""
