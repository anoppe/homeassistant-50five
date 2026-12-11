"""Tests for the app headers, token masking and requests blocked by 50Five's web server."""

import json
import logging
import unittest
from unittest.mock import AsyncMock, MagicMock

from custom_components.fifty_five.api import (
    FiftyFiveApiClient,
    FiftyFiveAuthError,
    FiftyFiveConnectionError,
)
from custom_components.fifty_five.const import APPLICATION_ID, USER_AGENT

JWT = "eyJhbGciOiJSUzUxMiJ9.eyJzdWIiOiIxMjMifQ.c2lnbmF0dXJl"
NGINX_403 = "<html><head><title>403 Forbidden</title></head></html>"


def _client(status=200, body="{}", content_type="application/json"):
    response = MagicMock(status=status, text=AsyncMock(return_value=body))
    response.headers = {"Content-Type": content_type}
    session = MagicMock()
    session.post.return_value.__aenter__ = AsyncMock(return_value=response)
    client = FiftyFiveApiClient(session, "user", "secret-password")
    return client, session


class AppHeadersTest(unittest.IsolatedAsyncioTestCase):
    async def test_requests_carry_the_app_headers(self) -> None:
        client, session = _client(body='{"data": {}}')
        client._access_token = JWT
        await client._execute_query("query")
        headers = session.post.call_args.kwargs["headers"]
        self.assertEqual(headers["User-Agent"], USER_AGENT)
        self.assertTrue(USER_AGENT.startswith("PlugzApp/"))
        self.assertEqual(headers["plugz-application-id"], APPLICATION_ID)
        self.assertEqual(headers["Authorization"], f"Bearer {JWT}")


class BlockedRequestTest(unittest.IsolatedAsyncioTestCase):
    async def test_html_403_is_a_temporary_failure(self) -> None:
        for status in (401, 403):
            with self.subTest(status=status):
                client, _ = _client(status, NGINX_403, "text/html")
                client._access_token = JWT
                with self.assertRaises(FiftyFiveConnectionError):
                    await client._execute_query("query")
                # The next poll logs in again instead of reusing a possibly stale token.
                self.assertIsNone(client._access_token)

    async def test_blocked_login_is_not_an_authentication_failure(self) -> None:
        client, _ = _client(403, NGINX_403, "text/html")
        with self.assertRaises(FiftyFiveConnectionError) as raised:
            await client.authenticate()
        self.assertNotIsInstance(raised.exception, FiftyFiveAuthError)

    async def test_api_403_is_still_an_authentication_failure(self) -> None:
        client, _ = _client(403, '{"errors": [{"message": "Forbidden"}]}')
        client._access_token = JWT
        with self.assertRaises(FiftyFiveAuthError):
            await client._execute_query("query")


class TokenMaskingTest(unittest.IsolatedAsyncioTestCase):
    async def test_login_response_token_is_not_logged(self) -> None:
        body = json.dumps(
            {"data": {"loginFiftyFive": {"access_token": JWT, "expires_in": 3600}}}
        )
        client, _ = _client(body=body)
        with self.assertLogs("custom_components.fifty_five.api", logging.DEBUG) as logs:
            self.assertTrue(await client.authenticate())
        self.assertEqual(client._access_token, JWT)
        output = "\n".join(logs.output)
        self.assertIn("REDACTED", output)
        for secret in (JWT, JWT.split(".")[0][:12], "secret-password"):
            self.assertNotIn(secret, output)

    async def test_tokens_in_any_response_are_not_logged(self) -> None:
        for body, content_type in (
            (json.dumps({"data": {"x": {"accessToken": "opaque-token", "note": JWT}}}), "application/json"),
            (f"not json {JWT}", "text/plain"),
        ):
            with self.subTest(content_type=content_type):
                client, _ = _client(body=body, content_type=content_type)
                client._access_token = JWT
                with self.assertLogs("custom_components.fifty_five.api", logging.DEBUG) as logs:
                    try:
                        await client._execute_query("query")
                    except FiftyFiveConnectionError:
                        pass
                output = "\n".join(logs.output)
                for secret in (JWT, "opaque-token"):
                    self.assertNotIn(secret, output)
