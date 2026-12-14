"""Tests for the TLS-impersonating HTTP session."""

import unittest
from unittest.mock import MagicMock, patch

import aiohttp
from curl_cffi import CurlOpt
from curl_cffi.curl import CurlECode, CurlError

from custom_components.fifty_five.http import IMPERSONATE, ImpersonatedSession


def _fake_curl(
    status: int, body: bytes = b"", perform_error: Exception | None = None
) -> MagicMock:
    """Build a MagicMock standing in for curl_cffi.Curl.

    Captures the WRITEFUNCTION callback registered via setopt and invokes it with `body`
    when perform() runs, mirroring how the real Curl object streams the response.
    """
    curl = MagicMock()
    write_callback = {}

    def setopt(option, value):
        if option == CurlOpt.WRITEFUNCTION:
            write_callback["fn"] = value

    def perform():
        if perform_error is not None:
            raise perform_error
        if "fn" in write_callback:
            write_callback["fn"](body)

    curl.setopt.side_effect = setopt
    curl.perform.side_effect = perform
    curl.getinfo.return_value = status
    return curl


class ImpersonatedSessionTest(unittest.IsolatedAsyncioTestCase):
    async def test_request_impersonates_ios_and_wraps_response(self) -> None:
        curl = _fake_curl(200, b'{"data": {}}')
        with patch("custom_components.fifty_five.http.Curl", return_value=curl):
            async with ImpersonatedSession().post("https://x", json={}, headers={}) as response:
                self.assertEqual(response.status, 200)
                self.assertEqual(await response.text(), '{"data": {}}')
                response.raise_for_status()
        curl.impersonate.assert_called_once_with(IMPERSONATE, default_headers=False)

    async def test_http_errors_raise_aiohttp_response_error(self) -> None:
        curl = _fake_curl(404)
        with patch("custom_components.fifty_five.http.Curl", return_value=curl):
            async with ImpersonatedSession().post("https://x") as response:
                with self.assertRaises(aiohttp.ClientResponseError) as raised:
                    response.raise_for_status()
        self.assertEqual(raised.exception.status, 404)

    async def test_transport_errors_map_to_aiohttp_and_builtin_types(self) -> None:
        cases = (
            (CurlError("down", CurlECode.COULDNT_CONNECT), aiohttp.ClientError),
            (CurlError("slow", CurlECode.OPERATION_TIMEDOUT), TimeoutError),
        )
        for error, expected in cases:
            with self.subTest(error=error.code):
                curl = _fake_curl(0, perform_error=error)
                with patch(
                    "custom_components.fifty_five.http.Curl", return_value=curl
                ), self.assertRaises(expected):
                    async with ImpersonatedSession().post("https://x"):
                        pass
