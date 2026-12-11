"""HTTP session that presents the TLS fingerprint of the 50Five iOS app.

The API's gateway only accepts clients whose TLS ClientHello (JA3/JA4 fingerprint) matches a
known app. aiohttp on OpenSSL never does, so requests go through curl_cffi, which replays
Safari on iOS's ClientHello. The class mimics the small part of aiohttp.ClientSession the API
client uses, so the rest of the integration is unaffected.
"""
from __future__ import annotations

from contextlib import asynccontextmanager
from typing import Any, AsyncIterator

import aiohttp
from curl_cffi import requests as curl_requests
from curl_cffi.requests.exceptions import RequestException, Timeout

IMPERSONATE = "safari18_0_ios"
REQUEST_TIMEOUT = 30


class ImpersonatedResponse:
    """The parts of aiohttp.ClientResponse the API client uses."""

    def __init__(self, response: Any, url: str) -> None:
        self._response = response
        self._url = url
        self.status: int = response.status_code
        self.headers = response.headers

    async def text(self) -> str:
        """Return the response body as text."""
        return self._response.text

    def raise_for_status(self) -> None:
        """Raise aiohttp.ClientResponseError for HTTP error statuses."""
        if self.status >= 400:
            raise aiohttp.ClientResponseError(
                request_info=None,  # type: ignore[arg-type]
                history=(),
                status=self.status,
                message=str(getattr(self._response, "reason", "") or ""),
            )


class ImpersonatedSession:
    """Session whose requests carry the iOS app's TLS fingerprint."""

    @asynccontextmanager
    async def post(
        self, url: str, *, json: Any = None, headers: dict[str, str] | None = None
    ) -> AsyncIterator[ImpersonatedResponse]:
        """POST JSON, mapping transport errors to aiohttp's exception types."""
        try:
            async with curl_requests.AsyncSession(impersonate=IMPERSONATE) as session:
                response = await session.post(
                    url, json=json, headers=headers, timeout=REQUEST_TIMEOUT
                )
        except Timeout as err:
            raise TimeoutError(str(err)) from err
        except RequestException as err:
            raise aiohttp.ClientConnectionError(str(err)) from err
        yield ImpersonatedResponse(response, url)
