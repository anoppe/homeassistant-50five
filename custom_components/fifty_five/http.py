"""HTTP session that presents the TLS fingerprint of the 50Five iOS app.

The API's gateway only accepts clients whose TLS ClientHello (JA3/JA4 fingerprint) matches a
known app. aiohttp on OpenSSL never does, so requests go through curl_cffi.

curl_cffi's stock "Safari on iOS" impersonation profiles replay the Safari/WebKit browser's
TLS stack, not a native app's. A native iOS app using NSURLSession under the default App
Transport Security policy differs from the stock "safari18_0_ios" profile in three ways:
it offers a narrower, forward-secrecy-only cipher suite list (no legacy CBC/3DES ciphers);
it advertises the hybrid post-quantum X25519MLKEM768 key-share group that newer OS versions
support; and (as a side effect of the resulting larger ClientHello) it no longer needs the
TLS padding extension that smaller ClientHellos get. All three were reverse engineered from
a packet capture of the genuine 50Five iOS app's TLS handshake to the gateway, and overriding
them on top of "safari18_0_ios" reproduces its JA3/JA4 exactly.

Note: curl_cffi's newer "safari270_ios" profile bakes in the same cipher/curve/extension set
out of the box, but requires curl_cffi>=0.17, which in turn requires cffi>=2.1.1. Home
Assistant's core pins cffi==2.0.0 (to match a pre-baked _cffi_backend in its container image,
see home-assistant/core#175832), so that combination cannot be installed. Overriding
"safari18_0_ios" manually keeps the integration installable on stock Home Assistant.

The class mimics the small part of aiohttp.ClientSession the API client uses, so the rest of
the integration is unaffected.
"""
from __future__ import annotations

import asyncio
import json as _json
from contextlib import asynccontextmanager
from typing import Any, AsyncIterator

import aiohttp
from curl_cffi import Curl, CurlInfo, CurlOpt
from curl_cffi.curl import CurlECode, CurlError

IMPERSONATE = "safari18_0_ios"
REQUEST_TIMEOUT = 30

# Cipher suites in the exact order the real app's NSURLSession sends them. TLS 1.3 suites
# must be listed here too (not just via CURLOPT_TLS13_CIPHERS, which this libcurl build
# doesn't support) so that their relative order in the ClientHello matches the capture.
_CIPHERS = ":".join(
    [
        "TLS_AES_256_GCM_SHA384",
        "TLS_CHACHA20_POLY1305_SHA256",
        "TLS_AES_128_GCM_SHA256",
        "ECDHE-ECDSA-AES256-GCM-SHA384",
        "ECDHE-RSA-AES256-GCM-SHA384",
        "ECDHE-ECDSA-AES128-GCM-SHA256",
        "ECDHE-ECDSA-CHACHA20-POLY1305",
        "ECDHE-RSA-AES128-GCM-SHA256",
        "ECDHE-RSA-CHACHA20-POLY1305",
        "ECDHE-ECDSA-AES256-SHA",
        "ECDHE-ECDSA-AES128-SHA",
        "ECDHE-RSA-AES256-SHA",
        "ECDHE-RSA-AES128-SHA",
    ]
)

# Key-share groups in the real app's order. Adding the post-quantum hybrid group also
# removes the spurious padding extension the stock profile sends (see module docstring).
_CURVES = "X25519MLKEM768:X25519:P-256:P-384:P-521"


class ImpersonatedResponse:
    """The parts of aiohttp.ClientResponse the API client uses."""

    def __init__(self, status: int, headers: dict[str, str], body: bytes) -> None:
        self.status = status
        self.headers = headers
        self._body = body

    async def text(self) -> str:
        """Return the response body as text."""
        return self._body.decode("utf-8", errors="replace")

    def raise_for_status(self) -> None:
        """Raise aiohttp.ClientResponseError for HTTP error statuses."""
        if self.status >= 400:
            raise aiohttp.ClientResponseError(
                request_info=None,  # type: ignore[arg-type]
                history=(),
                status=self.status,
            )


def _perform_post(
    url: str, json_body: Any, headers: dict[str, str] | None
) -> ImpersonatedResponse:
    """Blocking POST with the real iOS app's exact TLS fingerprint.

    Uses the low-level Curl API (instead of curl_cffi's requests.Session) because that's
    the only way to override the impersonation profile's cipher list; the high-level API
    and ExtraFingerprints have no hook for it. Runs in a worker thread via asyncio.to_thread.
    """
    curl = Curl()
    try:
        # default_headers=False: the real app's NSURLSession doesn't send Safari's
        # browser-only headers (Sec-Fetch-*, etc.), only the ones the caller provides.
        curl.impersonate(IMPERSONATE, default_headers=False)
        curl.setopt(CurlOpt.SSL_CIPHER_LIST, _CIPHERS.encode())
        curl.setopt(CurlOpt.SSL_EC_CURVES, _CURVES.encode())
        curl.setopt(CurlOpt.URL, url.encode())
        curl.setopt(CurlOpt.TIMEOUT, REQUEST_TIMEOUT)

        body = _json.dumps(json_body).encode() if json_body is not None else b""
        curl.setopt(CurlOpt.POSTFIELDS, body)

        header_lines = [
            f"{key}: {value}".encode() for key, value in (headers or {}).items()
        ]
        curl.setopt(CurlOpt.HTTPHEADER, header_lines)

        response_body = bytearray()
        response_headers: dict[str, str] = {}

        def _on_header(chunk: bytes) -> None:
            line = chunk.decode("latin-1").strip()
            if ":" in line:
                key, _, value = line.partition(":")
                response_headers[key.strip()] = value.strip()

        curl.setopt(CurlOpt.WRITEFUNCTION, response_body.extend)
        curl.setopt(CurlOpt.HEADERFUNCTION, _on_header)
        curl.perform()

        status = curl.getinfo(CurlInfo.RESPONSE_CODE)
        return ImpersonatedResponse(status, response_headers, bytes(response_body))
    finally:
        curl.close()


class ImpersonatedSession:
    """Session whose requests carry the iOS app's TLS fingerprint."""

    @asynccontextmanager
    async def post(
        self, url: str, *, json: Any = None, headers: dict[str, str] | None = None
    ) -> AsyncIterator[ImpersonatedResponse]:
        """POST JSON, mapping transport errors to aiohttp's exception types."""
        try:
            response = await asyncio.to_thread(_perform_post, url, json, headers)
        except CurlError as err:
            if err.code == CurlECode.OPERATION_TIMEDOUT:
                raise TimeoutError(str(err)) from err
            raise aiohttp.ClientConnectionError(str(err)) from err
        yield response
