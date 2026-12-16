"""
Twitch OAuth認証基盤の単体テスト。

実際のTwitchサーバーには接続せず、
HTTP応答をモックして正常系・異常系を検証する。

実際のClient ID、Access Token、
Refresh Tokenは使用しない。
"""

import asyncio
import time
import unittest

from unittest.mock import (
    AsyncMock,
    MagicMock,
    patch,
)

import aiohttp

from twitch.oauth import (
    AUTH_BASE_URL,
    DEVICE_GRANT_TYPE,
    HTTP_TIMEOUT_SECONDS,
    TWITCH_SCOPES,
    DeviceAuthorization,
    OAuthTokens,
    TokenValidation,
    TwitchOAuthClient,
    OAuthCommunicationError,
    OAuthResponseError,
    OAuthAuthorizationDenied,
    OAuthDeviceCodeExpired,
    OAuthInvalidToken,
    OAuthMissingScope,
    OAuthClientMismatch,
)


TEST_CLIENT_ID = "TEST_CLIENT_ID"
TEST_USER_ID = "123456789"
TEST_LOGIN = "test_user"

TEST_ACCESS_TOKEN = "TEST_ACCESS_TOKEN"
TEST_REFRESH_TOKEN = "TEST_REFRESH_TOKEN"

TEST_DEVICE_CODE = "TEST_DEVICE_CODE"
TEST_USER_CODE = "TEST_USER_CODE"

TEST_VERIFICATION_URI = (
    "https://www.twitch.tv/activate"
    "?device-code=TEST_USER_CODE"
)


def make_device_response():
    """
    正常なDevice Code応答を生成する。
    """

    return {
        "device_code": TEST_DEVICE_CODE,
        "user_code": TEST_USER_CODE,
        "verification_uri": TEST_VERIFICATION_URI,
        "expires_in": 1800,
        "interval": 5,
    }


def make_token_response():
    """
    正常なトークン応答を生成する。
    """

    return {
        "access_token": TEST_ACCESS_TOKEN,
        "refresh_token": TEST_REFRESH_TOKEN,
        "expires_in": 14400,
        "token_type": "bearer",
        "scope": list(TWITCH_SCOPES),
    }


def make_validation_response():
    """
    正常なトークン検証応答を生成する。
    """

    return {
        "client_id": TEST_CLIENT_ID,
        "user_id": TEST_USER_ID,
        "login": TEST_LOGIN,
        "scopes": list(TWITCH_SCOPES),
        "expires_in": 14400,
    }


def make_authorization(
    expires_in: float = 1800,
    interval: int = 5,
):
    """
    テスト用DeviceAuthorizationを生成する。
    """

    return DeviceAuthorization(
        device_code=TEST_DEVICE_CODE,
        user_code=TEST_USER_CODE,
        verification_uri=TEST_VERIFICATION_URI,
        expires_at=time.monotonic() + expires_in,
        interval=interval,
    )


class TwitchOAuthTestCase(
    unittest.IsolatedAsyncioTestCase
):
    """
    OAuth通信テストの共通処理。
    """

    def setUp(self):
        self.session = MagicMock(
            spec=aiohttp.ClientSession
        )

        self.client = TwitchOAuthClient(
            TEST_CLIENT_ID,
            self.session,
        )

    def make_http_response(
        self,
        status: int,
        payload=None,
        json_error=None,
    ):
        response = MagicMock()
        response.status = status
        response.json = AsyncMock(
            return_value=payload
        )

        if json_error is not None:
            response.json.side_effect = json_error

        context = MagicMock()

        context.__aenter__ = AsyncMock(
            return_value=response
        )

        context.__aexit__ = AsyncMock(
            return_value=False
        )

        return context

    def set_http_response(
        self,
        status: int,
        payload=None,
        json_error=None,
    ):
        self.session.request.return_value = (
            self.make_http_response(
                status,
                payload,
                json_error,
            )
        )


class TestClientInitialization(
    TwitchOAuthTestCase
):
    """
    OAuthクライアントの初期化。
    """

    def test_client_id(self):
        self.assertEqual(
            self.client.client_id,
            TEST_CLIENT_ID,
        )

    def test_invalid_client_id(self):
        for value in ("", " ", None, 123):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    TwitchOAuthClient(
                        value,
                        self.session,
                    )


class TestDeviceCode(
    TwitchOAuthTestCase
):
    """
    Device Codeの取得。
    """

    async def test_opt_in_music_scope_for_device_code_and_token(self):
        from twitch.oauth import MUSIC_WRITE_SCOPE
        client = TwitchOAuthClient(TEST_CLIENT_ID, self.session, music_posting=True)
        self.set_http_response(200, make_device_response())
        authorization = await client.request_device_code()
        expected = " ".join(TWITCH_SCOPES + (MUSIC_WRITE_SCOPE,))
        self.assertEqual(self.session.request.call_args.kwargs["data"]["scopes"], expected)
        self.set_http_response(200, {"access_token": "fixture-a", "refresh_token": "fixture-r",
                                    "expires_in": 7200, "token_type": "bearer"})
        with patch("twitch.oauth.asyncio.sleep", new_callable=AsyncMock):
            await client.wait_for_authorization(authorization)
        self.assertEqual(self.session.request.call_args.kwargs["data"]["scopes"], expected)

    async def test_request_device_code_success(self):
        self.set_http_response(
            200,
            make_device_response(),
        )

        result = (
            await self.client.request_device_code()
        )

        self.assertIsInstance(
            result,
            DeviceAuthorization,
        )

        self.assertEqual(
            result.device_code,
            TEST_DEVICE_CODE,
        )

        self.assertEqual(
            result.user_code,
            TEST_USER_CODE,
        )

        self.assertEqual(
            result.verification_uri,
            TEST_VERIFICATION_URI,
        )

        self.assertEqual(
            result.interval,
            5,
        )

        self.assertGreater(
            result.expires_at,
            time.monotonic(),
        )

        self.session.request.assert_called_once()

        args, kwargs = (
            self.session.request.call_args
        )

        self.assertEqual(
            args,
            (
                "POST",
                f"{AUTH_BASE_URL}/device",
            ),
        )

        self.assertEqual(
            kwargs["data"],
            {
                "client_id": TEST_CLIENT_ID,
                "scopes": " ".join(TWITCH_SCOPES),
            },
        )

        self.assertNotIn(
            "client_secret",
            kwargs["data"],
        )

    async def test_missing_device_code(self):
        payload = make_device_response()
        del payload["device_code"]

        self.set_http_response(
            200,
            payload,
        )

        with self.assertRaises(OAuthResponseError):
            await self.client.request_device_code()

    async def test_invalid_interval(self):
        for value in (0, -1, "5", True, None):
            with self.subTest(value=value):
                payload = make_device_response()
                payload["interval"] = value

                self.set_http_response(
                    200,
                    payload,
                )

                with self.assertRaises(
                    OAuthResponseError
                ):
                    await self.client.request_device_code()

    async def test_invalid_expiration(self):
        payload = make_device_response()
        payload["expires_in"] = 0

        self.set_http_response(
            200,
            payload,
        )

        with self.assertRaises(OAuthResponseError):
            await self.client.request_device_code()

    async def test_device_http_error(self):
        self.set_http_response(
            400,
            {
                "message": "TEST_ERROR",
            },
        )

        with self.assertRaises(OAuthResponseError):
            await self.client.request_device_code()


class TestVerificationURI(
    TwitchOAuthTestCase
):
    """
    Twitch認証URLの安全性検証。
    """

    async def test_valid_verification_uri(self):
        for uri in (
            "https://www.twitch.tv/activate",
            TEST_VERIFICATION_URI,
            "https://www.twitch.tv:443/activate",
        ):
            with self.subTest(uri=uri):
                payload = make_device_response()
                payload["verification_uri"] = uri

                self.set_http_response(
                    200,
                    payload,
                )

                result = (
                    await self.client.request_device_code()
                )

                self.assertEqual(
                    result.verification_uri,
                    uri,
                )

    async def test_http_uri_rejected(self):
        payload = make_device_response()

        payload["verification_uri"] = (
            "http://www.twitch.tv/activate"
        )

        self.set_http_response(
            200,
            payload,
        )

        with self.assertRaises(OAuthResponseError):
            await self.client.request_device_code()

    async def test_invalid_hostname_rejected(self):
        for uri in (
            "https://example.invalid/activate",
            "https://www.twitch.tv.example.invalid/activate",
            "https://fake-twitch.tv/activate",
            "https://127.0.0.1/activate",
            "https://www.twitch.tv./activate",
        ):
            with self.subTest(uri=uri):
                payload = make_device_response()
                payload["verification_uri"] = uri

                self.set_http_response(
                    200,
                    payload,
                )

                with self.assertRaises(
                    OAuthResponseError
                ):
                    await self.client.request_device_code()

    async def test_invalid_port_rejected(self):
        for uri in (
            "https://www.twitch.tv:8080/activate",
            "https://www.twitch.tv:444/activate",
            "https://www.twitch.tv:invalid/activate",
            "https://www.twitch.tv:99999/activate",
            "https://www.twitch.tv:/activate",
        ):
            with self.subTest(uri=uri):
                payload = make_device_response()
                payload["verification_uri"] = uri

                self.set_http_response(
                    200,
                    payload,
                )

                with self.assertRaises(
                    OAuthResponseError
                ):
                    await self.client.request_device_code()

    async def test_invalid_path_rejected(self):
        for uri in (
            "https://www.twitch.tv/",
            "https://www.twitch.tv/login",
            "https://www.twitch.tv/activate/other",
            "https://www.twitch.tv/activate/../login",
        ):
            with self.subTest(uri=uri):
                payload = make_device_response()
                payload["verification_uri"] = uri

                self.set_http_response(
                    200,
                    payload,
                )

                with self.assertRaises(
                    OAuthResponseError
                ):
                    await self.client.request_device_code()

    async def test_user_information_rejected(self):
        for uri in (
            "https://user@www.twitch.tv/activate",
            "https://user:password@www.twitch.tv/activate",
            "https://www.twitch.tv@example.invalid/activate",
        ):
            with self.subTest(uri=uri):
                payload = make_device_response()
                payload["verification_uri"] = uri

                self.set_http_response(
                    200,
                    payload,
                )

                with self.assertRaises(
                    OAuthResponseError
                ):
                    await self.client.request_device_code()

    async def test_fragment_rejected(self):
        for uri in (
            "https://www.twitch.tv/activate#test",
            "https://www.twitch.tv/activate#",
        ):
            with self.subTest(uri=uri):
                payload = make_device_response()
                payload["verification_uri"] = uri

                self.set_http_response(
                    200,
                    payload,
                )

                with self.assertRaises(
                    OAuthResponseError
                ):
                    await self.client.request_device_code()

    async def test_invalid_characters_rejected(self):
        for uri in (
            " https://www.twitch.tv/activate",
            "https://www.twitch.tv/activate ",
            "https://www.twitch.tv/\nactivate",
            "https://www.twitch.tv/\tactivate",
            "https://www.twitch.tv/\x00activate",
            "https://www.twitch.tv/\x7factivate",
            "https://www.twitch.tv\\@example.invalid/activate",
        ):
            with self.subTest(uri=uri):
                payload = make_device_response()
                payload["verification_uri"] = uri

                self.set_http_response(
                    200,
                    payload,
                )

                with self.assertRaises(
                    OAuthResponseError
                ):
                    await self.client.request_device_code()

    async def test_malformed_uri_rejected(self):
        for uri in (
            "",
            "not-a-url",
            "//www.twitch.tv/activate",
            "https://[invalid/activate",
            None,
            123,
        ):
            with self.subTest(uri=uri):
                payload = make_device_response()
                payload["verification_uri"] = uri

                self.set_http_response(
                    200,
                    payload,
                )

                with self.assertRaises(
                    OAuthResponseError
                ):
                    await self.client.request_device_code()

    async def test_invalid_uri_no_sensitive_information_leak(self):
        payload = make_device_response()

        payload["verification_uri"] = (
            "https://example.invalid/activate"
            f"?device-code={TEST_USER_CODE}"
        )

        self.set_http_response(
            200,
            payload,
        )

        with self.assertRaises(
            OAuthResponseError
        ) as context:
            await self.client.request_device_code()

        self.assertNotIn(
            TEST_USER_CODE,
            str(context.exception),
        )


class TestAuthorization(
    TwitchOAuthTestCase
):
    """
    Device Code認証の待機処理。
    """

    async def test_authorization_success(self):
        self.set_http_response(
            200,
            make_token_response(),
        )

        authorization = make_authorization()

        with patch(
            "twitch.oauth.asyncio.sleep",
            new_callable=AsyncMock,
        ) as sleep:
            result = (
                await self.client.wait_for_authorization(
                    authorization
                )
            )

        self.assertIsInstance(
            result,
            OAuthTokens,
        )

        self.assertEqual(
            result.access_token,
            TEST_ACCESS_TOKEN,
        )

        self.assertEqual(
            result.refresh_token,
            TEST_REFRESH_TOKEN,
        )

        sleep.assert_awaited_once_with(5)

        args, kwargs = (
            self.session.request.call_args
        )

        self.assertEqual(
            args,
            (
                "POST",
                f"{AUTH_BASE_URL}/token",
            ),
        )

        self.assertEqual(
            kwargs["data"],
            {
                "client_id": TEST_CLIENT_ID,
                "scopes": " ".join(TWITCH_SCOPES),
                "device_code": TEST_DEVICE_CODE,
                "grant_type": DEVICE_GRANT_TYPE,
            },
        )

    async def test_authorization_pending(self):
        self.session.request.side_effect = [
            self.make_http_response(
                400,
                {
                    "message": "authorization_pending",
                },
            ),
            self.make_http_response(
                200,
                make_token_response(),
            ),
        ]

        with patch(
            "twitch.oauth.asyncio.sleep",
            new_callable=AsyncMock,
        ) as sleep:
            result = (
                await self.client.wait_for_authorization(
                    make_authorization()
                )
            )

        self.assertIsInstance(
            result,
            OAuthTokens,
        )

        self.assertEqual(
            self.session.request.call_count,
            2,
        )

        intervals = [
            call.args[0]
            for call in sleep.await_args_list
        ]

        self.assertEqual(
            intervals,
            [5, 5],
        )

    async def test_slow_down(self):
        self.session.request.side_effect = [
            self.make_http_response(
                400,
                {
                    "message": "slow_down",
                },
            ),
            self.make_http_response(
                200,
                make_token_response(),
            ),
        ]

        with patch(
            "twitch.oauth.asyncio.sleep",
            new_callable=AsyncMock,
        ) as sleep:
            await self.client.wait_for_authorization(
                make_authorization()
            )

        intervals = [
            call.args[0]
            for call in sleep.await_args_list
        ]

        self.assertEqual(
            intervals,
            [5, 10],
        )

    async def test_authorization_denied(self):
        self.set_http_response(
            400,
            {
                "message": "access_denied",
            },
        )

        with patch(
            "twitch.oauth.asyncio.sleep",
            new_callable=AsyncMock,
        ):
            with self.assertRaises(
                OAuthAuthorizationDenied
            ):
                await self.client.wait_for_authorization(
                    make_authorization()
                )

    async def test_device_code_expired_locally(self):
        authorization = make_authorization(
            expires_in=-1,
        )

        with self.assertRaises(
            OAuthDeviceCodeExpired
        ):
            await self.client.wait_for_authorization(
                authorization
            )

        self.session.request.assert_not_called()

    async def test_device_code_expired_remotely(self):
        for error in (
            "expired_token",
            "invalid_device_code",
        ):
            with self.subTest(error=error):
                self.set_http_response(
                    400,
                    {
                        "message": error,
                    },
                )

                with patch(
                    "twitch.oauth.asyncio.sleep",
                    new_callable=AsyncMock,
                ):
                    with self.assertRaises(
                        OAuthDeviceCodeExpired
                    ):
                        await (
                            self.client.wait_for_authorization(
                                make_authorization()
                            )
                        )

    async def test_authorization_cancelled(self):
        with patch(
            "twitch.oauth.asyncio.sleep",
            new_callable=AsyncMock,
        ) as sleep:
            sleep.side_effect = (
                asyncio.CancelledError()
            )

            with self.assertRaises(
                asyncio.CancelledError
            ):
                await self.client.wait_for_authorization(
                    make_authorization()
                )

        self.session.request.assert_not_called()

    async def test_unknown_authorization_error(self):
        self.set_http_response(
            400,
            {
                "message": "unknown_error",
            },
        )

        with patch(
            "twitch.oauth.asyncio.sleep",
            new_callable=AsyncMock,
        ):
            with self.assertRaises(
                OAuthResponseError
            ):
                await self.client.wait_for_authorization(
                    make_authorization()
                )


class TestAuthorizationDeadline(
    TwitchOAuthTestCase
):
    """
    Device Code認証の有効期限と
    キャンセル処理の境界条件を検証する。
    """

    async def test_expiration_during_polling_sleep(self):
        authorization = make_authorization(
            expires_in=3,
            interval=5,
        )

        deadline = authorization.expires_at

        with patch(
            "twitch.oauth.time"
        ) as clock:
            clock.monotonic.side_effect = [
                deadline - 3,
                deadline,
            ]

            with patch(
                "twitch.oauth.asyncio.sleep",
                new_callable=AsyncMock,
            ) as sleep:
                with self.assertRaises(
                    OAuthDeviceCodeExpired
                ):
                    await self.client.wait_for_authorization(
                        authorization
                    )

            self.assertEqual(
                clock.monotonic.call_count,
                2,
            )

        sleep.assert_awaited_once_with(3)

        self.session.request.assert_not_called()

    async def test_expiration_during_http_request(self):
        authorization = make_authorization(
            expires_in=30,
            interval=5,
        )

        original_timeout = asyncio.timeout
        timeout_contexts = []

        cancelled = asyncio.Event()

        def capture_timeout(delay):
            context = original_timeout(delay)

            timeout_contexts.append(context)

            return context

        async def delayed_response(*args, **kwargs):
            self.assertEqual(
                len(timeout_contexts),
                1,
            )

            loop = asyncio.get_running_loop()

            timeout_contexts[0].reschedule(
                loop.time()
            )

            try:
                await asyncio.Event().wait()

            finally:
                cancelled.set()

        with patch(
            "twitch.oauth.asyncio.sleep",
            new_callable=AsyncMock,
        ):
            with patch(
                "twitch.oauth.asyncio.timeout",
                side_effect=capture_timeout,
            ) as timeout:
                with patch.object(
                    self.client,
                    "_request",
                    side_effect=delayed_response,
                ) as request:
                    with self.assertRaises(
                        OAuthDeviceCodeExpired
                    ):
                        await self.client.wait_for_authorization(
                            authorization
                        )

        request.assert_awaited_once()

        timeout.assert_called_once()

        self.assertTrue(
            cancelled.is_set()
        )

        self.assertTrue(
            timeout_contexts[0].expired()
        )

    async def test_communication_error_is_not_expiration(self):
        self.session.request.side_effect = (
            asyncio.TimeoutError()
        )

        with patch(
            "twitch.oauth.asyncio.sleep",
            new_callable=AsyncMock,
        ):
            with self.assertRaises(
                OAuthCommunicationError
            ):
                await self.client.wait_for_authorization(
                    make_authorization()
                )

        self.session.request.assert_called_once()

    async def test_cancellation_during_http_request(self):
        with patch(
            "twitch.oauth.asyncio.sleep",
            new_callable=AsyncMock,
        ):
            with patch.object(
                self.client,
                "_request",
                side_effect=asyncio.CancelledError(),
            ) as request:
                with self.assertRaises(
                    asyncio.CancelledError
                ):
                    await self.client.wait_for_authorization(
                        make_authorization()
                    )

        request.assert_awaited_once()

    async def test_repeated_slow_down(self):
        self.session.request.side_effect = [
            self.make_http_response(
                400,
                {
                    "message": "slow_down",
                },
            ),
            self.make_http_response(
                400,
                {
                    "message": "slow_down",
                },
            ),
            self.make_http_response(
                200,
                make_token_response(),
            ),
        ]

        with patch(
            "twitch.oauth.asyncio.sleep",
            new_callable=AsyncMock,
        ) as sleep:
            result = (
                await self.client.wait_for_authorization(
                    make_authorization()
                )
            )

        self.assertIsInstance(
            result,
            OAuthTokens,
        )

        intervals = [
            call.args[0]
            for call in sleep.await_args_list
        ]

        self.assertEqual(
            intervals,
            [5, 10, 15],
        )

        self.assertEqual(
            self.session.request.call_count,
            3,
        )


class TestTokenValidation(
    TwitchOAuthTestCase
):
    """
    Access Tokenの検証。
    """

    async def test_validate_token_success(self):
        self.set_http_response(
            200,
            make_validation_response(),
        )

        result = await self.client.validate_token(
            TEST_ACCESS_TOKEN
        )

        self.assertIsInstance(
            result,
            TokenValidation,
        )

        self.assertEqual(
            result.client_id,
            TEST_CLIENT_ID,
        )

        self.assertEqual(
            result.user_id,
            TEST_USER_ID,
        )

        self.assertEqual(
            result.login,
            TEST_LOGIN,
        )

        self.assertEqual(
            result.scopes,
            TWITCH_SCOPES,
        )

        args, kwargs = (
            self.session.request.call_args
        )

        self.assertEqual(
            args,
            (
                "GET",
                f"{AUTH_BASE_URL}/validate",
            ),
        )

        self.assertEqual(
            kwargs["headers"],
            {
                "Authorization": (
                    f"OAuth {TEST_ACCESS_TOKEN}"
                ),
            },
        )

    async def test_invalid_access_token(self):
        self.set_http_response(
            401,
            {
                "message": "invalid access token",
            },
        )

        with self.assertRaises(OAuthInvalidToken):
            await self.client.validate_token(
                TEST_ACCESS_TOKEN
            )

    async def test_client_id_mismatch(self):
        payload = make_validation_response()

        payload["client_id"] = (
            "DIFFERENT_CLIENT_ID"
        )

        self.set_http_response(
            200,
            payload,
        )

        with self.assertRaises(OAuthClientMismatch):
            await self.client.validate_token(
                TEST_ACCESS_TOKEN
            )

    async def test_read_scope_only_requested(self):
        self.assertEqual(TWITCH_SCOPES, ("user:read:chat",))

    async def test_missing_scope(self):
        payload = make_validation_response()

        payload["scopes"] = [
            "user:write:chat",
        ]

        self.set_http_response(
            200,
            payload,
        )

        with self.assertRaises(OAuthMissingScope):
            await self.client.validate_token(
                TEST_ACCESS_TOKEN
            )

    async def test_invalid_scope_type(self):
        payload = make_validation_response()
        payload["scopes"] = "user:read:chat"

        self.set_http_response(
            200,
            payload,
        )

        with self.assertRaises(OAuthResponseError):
            await self.client.validate_token(
                TEST_ACCESS_TOKEN
            )

    async def test_missing_user_id(self):
        payload = make_validation_response()
        del payload["user_id"]

        self.set_http_response(
            200,
            payload,
        )

        with self.assertRaises(OAuthResponseError):
            await self.client.validate_token(
                TEST_ACCESS_TOKEN
            )


class TestTokenRefresh(
    TwitchOAuthTestCase
):
    """
    Refresh Tokenによるトークン更新。
    """

    async def test_refresh_token_success(self):
        payload = make_token_response()

        payload["access_token"] = (
            "NEW_ACCESS_TOKEN"
        )

        payload["refresh_token"] = (
            "NEW_REFRESH_TOKEN"
        )

        self.set_http_response(
            200,
            payload,
        )

        result = await self.client.refresh_token(
            TEST_REFRESH_TOKEN
        )

        self.assertEqual(
            result.access_token,
            "NEW_ACCESS_TOKEN",
        )

        self.assertEqual(
            result.refresh_token,
            "NEW_REFRESH_TOKEN",
        )

        args, kwargs = (
            self.session.request.call_args
        )

        self.assertEqual(
            args,
            (
                "POST",
                f"{AUTH_BASE_URL}/token",
            ),
        )

        self.assertEqual(
            kwargs["data"],
            {
                "client_id": TEST_CLIENT_ID,
                "grant_type": "refresh_token",
                "refresh_token": TEST_REFRESH_TOKEN,
            },
        )

        self.assertNotIn(
            "client_secret",
            kwargs["data"],
        )

    async def test_invalid_refresh_token(self):
        self.set_http_response(
            400,
            {
                "message": "Invalid refresh token",
            },
        )

        with self.assertRaises(OAuthInvalidToken):
            await self.client.refresh_token(
                TEST_REFRESH_TOKEN
            )

    async def test_missing_new_refresh_token(self):
        payload = make_token_response()
        del payload["refresh_token"]

        self.set_http_response(
            200,
            payload,
        )

        with self.assertRaises(OAuthResponseError):
            await self.client.refresh_token(
                TEST_REFRESH_TOKEN
            )

    async def test_invalid_token_type(self):
        payload = make_token_response()
        payload["token_type"] = "unsupported"

        self.set_http_response(
            200,
            payload,
        )

        with self.assertRaises(OAuthResponseError):
            await self.client.refresh_token(
                TEST_REFRESH_TOKEN
            )

    async def test_refresh_communication_error_no_retry(self):
        self.session.request.side_effect = (
            aiohttp.ClientConnectionError(
                "TEST_CONNECTION_ERROR"
            )
        )

        with self.assertRaises(
            OAuthCommunicationError
        ):
            await self.client.refresh_token(
                TEST_REFRESH_TOKEN
            )

        self.session.request.assert_called_once()


class TestTokenRevocation(
    TwitchOAuthTestCase
):
    """
    Access Tokenの失効。
    """

    async def test_revoke_token_success(self):
        context = self.make_http_response(
            200,
        )

        self.session.request.return_value = context

        await self.client.revoke_token(
            TEST_ACCESS_TOKEN
        )

        args, kwargs = (
            self.session.request.call_args
        )

        self.assertEqual(
            args,
            (
                "POST",
                f"{AUTH_BASE_URL}/revoke",
            ),
        )

        self.assertEqual(
            kwargs["data"],
            {
                "client_id": TEST_CLIENT_ID,
                "token": TEST_ACCESS_TOKEN,
            },
        )

        response = (
            context.__aenter__.return_value
        )

        response.json.assert_not_awaited()

    async def test_revoke_token_failure(self):
        self.set_http_response(
            400,
        )

        with self.assertRaises(OAuthResponseError):
            await self.client.revoke_token(
                TEST_ACCESS_TOKEN
            )


class TestHTTPCommunication(
    TwitchOAuthTestCase
):
    """
    HTTP通信と応答処理。
    """

    async def test_timeout(self):
        self.session.request.side_effect = (
            asyncio.TimeoutError()
        )

        with self.assertRaises(
            OAuthCommunicationError
        ):
            await self.client.request_device_code()

    async def test_invalid_json(self):
        self.set_http_response(
            200,
            json_error=ValueError(
                "INVALID_JSON"
            ),
        )

        with self.assertRaises(OAuthResponseError):
            await self.client.request_device_code()

    async def test_invalid_json_type(self):
        self.set_http_response(
            200,
            ["INVALID_RESPONSE"],
        )

        with self.assertRaises(OAuthResponseError):
            await self.client.request_device_code()

    async def test_redirect_disabled(self):
        self.set_http_response(
            302,
            {},
        )

        with self.assertRaises(OAuthResponseError):
            await self.client.request_device_code()

        _, kwargs = (
            self.session.request.call_args
        )

        self.assertFalse(
            kwargs["allow_redirects"]
        )

    async def test_http_timeout_configuration(self):
        self.set_http_response(
            200,
            make_device_response(),
        )

        await self.client.request_device_code()

        _, kwargs = (
            self.session.request.call_args
        )

        self.assertEqual(
            kwargs["timeout"].total,
            HTTP_TIMEOUT_SECONDS,
        )


class TestSensitiveInformation(
    TwitchOAuthTestCase
):
    """
    認証情報の誤表示防止。
    """

    def test_token_repr(self):
        tokens = OAuthTokens(
            access_token=TEST_ACCESS_TOKEN,
            refresh_token=TEST_REFRESH_TOKEN,
            expires_in=14400,
        )

        result = repr(tokens)

        self.assertNotIn(
            TEST_ACCESS_TOKEN,
            result,
        )

        self.assertNotIn(
            TEST_REFRESH_TOKEN,
            result,
        )

    def test_authorization_repr(self):
        authorization = make_authorization()

        result = repr(authorization)

        self.assertNotIn(
            TEST_DEVICE_CODE,
            result,
        )

        self.assertNotIn(
            TEST_USER_CODE,
            result,
        )

        self.assertNotIn(
            TEST_VERIFICATION_URI,
            result,
        )

    async def test_communication_error_no_token_leak(self):
        self.session.request.side_effect = (
            aiohttp.ClientConnectionError(
                TEST_REFRESH_TOKEN
            )
        )

        with self.assertRaises(
            OAuthCommunicationError
        ) as context:
            await self.client.refresh_token(
                TEST_REFRESH_TOKEN
            )

        self.assertNotIn(
            TEST_REFRESH_TOKEN,
            str(context.exception),
        )

    async def test_response_error_no_token_leak(self):
        self.set_http_response(
            500,
            {
                "message": TEST_ACCESS_TOKEN,
            },
        )

        with self.assertRaises(
            OAuthResponseError
        ) as context:
            await self.client.validate_token(
                TEST_ACCESS_TOKEN
            )

        self.assertNotIn(
            TEST_ACCESS_TOKEN,
            str(context.exception),
        )


if __name__ == "__main__":
    unittest.main()
