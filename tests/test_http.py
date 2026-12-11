"""Tests for the TLS-impersonating HTTP session."""

import unittest
from unittest.mock import AsyncMock, MagicMock, patch

import aiohttp
from curl_cffi.requests.exceptions import ConnectionError as CurlConnectionError, Timeout

from custom_components.fifty_five.http import IMPERSONATE, ImpersonatedSession


def _patched_session(post):
    curl = MagicMock()
    curl.return_value.__aenter__ = AsyncMock(return_value=MagicMock(post=post))
    curl.return_value.__aexit__ = AsyncMock(return_value=False)
    return patch("custom_components.fifty_five.http.curl_requests.AsyncSession", curl), curl


class ImpersonatedSessionTest(unittest.IsolatedAsyncioTestCase):
    async def test_request_impersonates_ios_and_wraps_response(self) -> None:
        raw = MagicMock(status_code=200, text='{"data": {}}', headers={"Content-Type": "x"})
        patcher, curl = _patched_session(AsyncMock(return_value=raw))
        with patcher:
            async with ImpersonatedSession().post("https://x", json={}, headers={}) as response:
                self.assertEqual(response.status, 200)
                self.assertEqual(await response.text(), '{"data": {}}')
                response.raise_for_status()
        curl.assert_called_once_with(impersonate=IMPERSONATE)

    async def test_http_errors_raise_aiohttp_response_error(self) -> None:
        raw = MagicMock(status_code=404, text="", headers={})
        patcher, _ = _patched_session(AsyncMock(return_value=raw))
        with patcher:
            async with ImpersonatedSession().post("https://x") as response:
                with self.assertRaises(aiohttp.ClientResponseError) as raised:
                    response.raise_for_status()
        self.assertEqual(raised.exception.status, 404)

    async def test_transport_errors_map_to_aiohttp_and_builtin_types(self) -> None:
        for error, expected in ((CurlConnectionError("down"), aiohttp.ClientError), (Timeout("slow"), TimeoutError)):
            with self.subTest(error=type(error).__name__):
                patcher, _ = _patched_session(AsyncMock(side_effect=error))
                with patcher, self.assertRaises(expected):
                    async with ImpersonatedSession().post("https://x"):
                        pass
