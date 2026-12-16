"""
PublicTwitchアダプターの単体テスト。

Twitchへの実通信を行わず、
外部トークン管理との連携および
内部トークン更新の禁止を検証する。
"""

import asyncio
import traceback
import unittest

from unittest.mock import (
    AsyncMock,
    patch,
)

import aiohttp

from twitchAPI.twitch import Twitch
from twitchAPI.type import (
    AuthScope,
    InvalidTokenException,
    MissingScopeException,
)

from twitch.oauth import TWITCH_SCOPES

from twitch.public_twitch import (
    PublicTwitch,
    PublicTwitchError,
    PublicTwitchAuthenticationError,
    PublicTwitchScopeError,
    PublicTwitchCommunicationError,
    PUBLIC_AUTH_SCOPES,
)


TEST_CLIENT_ID = "dummy-client-id"

TEST_ACCESS_TOKEN = "dummy-access-token"

TEST_NEW_ACCESS_TOKEN = "dummy-new-access-token"

TEST_REFRESH_TOKEN = "dummy-refresh-token"

TEST_SENSITIVE_VALUE = "dummy-sensitive-value"


class PublicTwitchTestCase(
    unittest.IsolatedAsyncioTestCase
):
    """
    PublicTwitch単体テストの共通処理。
    """

    async def asyncSetUp(self):
        self.twitch = await PublicTwitch(
            TEST_CLIENT_ID
        )

    async def asyncTearDown(self):
        await self.twitch.close()


class TestInitialization(
    PublicTwitchTestCase
):
    """
    PublicTwitchの初期化を検証する。
    """

    async def test_twitch_subclass(self):
        self.assertIsInstance(
            self.twitch,
            Twitch,
        )

    async def test_auto_refresh_disabled(self):
        self.assertIs(
            self.twitch.auto_refresh_auth,
            False,
        )

    async def test_public_client_initialization(self):
        with patch.object(
            Twitch,
            "__init__",
            return_value=None,
        ) as initialize:
            twitch = PublicTwitch(
                f"  {TEST_CLIENT_ID}  "
            )

            initialize.assert_called_once_with(
                TEST_CLIENT_ID,
                authenticate_app=False,
            )

            self.assertIs(
                twitch.auto_refresh_auth,
                False,
            )

    async def test_invalid_client_id(self):
        for client_id in (
            "",
            " ",
            "\t",
            None,
            123,
        ):
            with self.subTest(
                client_id=client_id
            ):
                with self.assertRaises(ValueError):
                    PublicTwitch(client_id)


class TestPublicAuthScopes(
    unittest.TestCase
):
    """
    OAuthスコープの共通化を検証する。
    """

    def test_public_auth_scopes(self):
        self.assertIsInstance(
            PUBLIC_AUTH_SCOPES,
            tuple,
        )

        self.assertTrue(
            all(
                isinstance(scope, AuthScope)
                for scope in PUBLIC_AUTH_SCOPES
            )
        )

        self.assertEqual(
            tuple(
                scope.value
                for scope in PUBLIC_AUTH_SCOPES
            ),
            TWITCH_SCOPES,
        )


class TestAccessTokenApplication(
    PublicTwitchTestCase
):
    """
    外部管理されたAccess Tokenの適用を検証する。
    """

    async def test_apply_access_token(self):
        with patch.object(
            Twitch,
            "set_user_authentication",
            new_callable=AsyncMock,
        ) as authenticate:
            await self.twitch.apply_access_token(
                TEST_ACCESS_TOKEN
            )

            authenticate.assert_awaited_once_with(
                TEST_ACCESS_TOKEN,
                list(PUBLIC_AUTH_SCOPES),
                refresh_token=None,
                validate=True,
            )

    async def test_apply_new_access_token(self):
        with patch.object(
            Twitch,
            "set_user_authentication",
            new_callable=AsyncMock,
        ) as authenticate:
            await self.twitch.apply_access_token(
                TEST_ACCESS_TOKEN
            )

            await self.twitch.apply_access_token(
                TEST_NEW_ACCESS_TOKEN
            )

            self.assertEqual(
                authenticate.await_count,
                2,
            )

            authenticate.assert_awaited_with(
                TEST_NEW_ACCESS_TOKEN,
                list(PUBLIC_AUTH_SCOPES),
                refresh_token=None,
                validate=True,
            )

            for call in authenticate.await_args_list:
                self.assertIsNone(
                    call.kwargs["refresh_token"]
                )

                self.assertIs(
                    call.kwargs["validate"],
                    True,
                )

    async def test_invalid_access_token(self):
        with patch.object(
            Twitch,
            "set_user_authentication",
            new_callable=AsyncMock,
        ) as authenticate:
            for access_token in (
                "",
                " ",
                "\t",
                None,
                123,
            ):
                with self.subTest(
                    access_token=access_token
                ):
                    with self.assertRaises(
                        PublicTwitchError
                    ):
                        await self.twitch.apply_access_token(
                            access_token
                        )

            authenticate.assert_not_awaited()

    async def test_authentication_error_sanitized(self):
        with patch.object(
            Twitch,
            "set_user_authentication",
            new_callable=AsyncMock,
        ) as authenticate:
            authenticate.side_effect = RuntimeError(
                TEST_SENSITIVE_VALUE
            )

            with self.assertRaises(
                PublicTwitchError
            ) as raised:
                await self.twitch.apply_access_token(
                    TEST_ACCESS_TOKEN
                )

            self.assertIs(
                type(raised.exception),
                PublicTwitchError,
            )

            self.assertNotIn(
                TEST_SENSITIVE_VALUE,
                str(raised.exception),
            )

            authenticate.assert_awaited_once()

    async def test_auto_refresh_remains_disabled(self):
        with patch.object(
            Twitch,
            "set_user_authentication",
            new_callable=AsyncMock,
        ):
            await self.twitch.apply_access_token(
                TEST_ACCESS_TOKEN
            )

        self.assertIs(
            self.twitch.auto_refresh_auth,
            False,
        )


class TestAccessTokenRetrieval(
    PublicTwitchTestCase
):
    """
    EventSubなどからのAccess Token取得を検証する。
    """

    async def test_get_current_access_token(self):
        with patch.object(
            self.twitch,
            "get_user_auth_token",
            return_value=TEST_ACCESS_TOKEN,
        ) as get_token:
            result = (
                await self.twitch.get_refreshed_user_auth_token()
            )

            self.assertEqual(
                result,
                TEST_ACCESS_TOKEN,
            )

            get_token.assert_called_once_with()

    async def test_missing_access_token(self):
        for access_token in (
            None,
            "",
        ):
            with self.subTest(
                access_token=access_token
            ):
                with patch.object(
                    self.twitch,
                    "get_user_auth_token",
                    return_value=access_token,
                ):
                    with self.assertRaises(
                        PublicTwitchError
                    ):
                        await self.twitch.get_refreshed_user_auth_token()

    async def test_get_latest_access_token(self):
        with patch.object(
            self.twitch,
            "get_user_auth_token",
            side_effect=[
                TEST_ACCESS_TOKEN,
                TEST_NEW_ACCESS_TOKEN,
            ],
        ):
            first_token = (
                await self.twitch.get_refreshed_user_auth_token()
            )

            second_token = (
                await self.twitch.get_refreshed_user_auth_token()
            )

        self.assertEqual(
            first_token,
            TEST_ACCESS_TOKEN,
        )

        self.assertEqual(
            second_token,
            TEST_NEW_ACCESS_TOKEN,
        )


class TestInternalRefreshProtection(
    PublicTwitchTestCase
):
    """
    twitchAPI内部のトークン更新禁止を検証する。
    """

    async def test_internal_refresh_blocked(self):
        with patch.object(
            Twitch,
            "refresh_used_token",
            new_callable=AsyncMock,
        ) as original_refresh:
            with self.assertRaises(
                PublicTwitchError
            ):
                await self.twitch.refresh_used_token()

            original_refresh.assert_not_awaited()

    async def test_token_retrieval_does_not_refresh(self):
        with patch.object(
            self.twitch,
            "get_user_auth_token",
            return_value=TEST_ACCESS_TOKEN,
        ):
            with patch.object(
                self.twitch,
                "refresh_used_token",
                new_callable=AsyncMock,
            ) as refresh:
                with patch.object(
                    Twitch,
                    "get_refreshed_user_auth_token",
                    new_callable=AsyncMock,
                ) as original_get_token:
                    result = (
                        await self.twitch.get_refreshed_user_auth_token()
                    )

                    self.assertEqual(
                        result,
                        TEST_ACCESS_TOKEN,
                    )

                    refresh.assert_not_awaited()

                    original_get_token.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()


class TestAutoRefreshProtection(
    PublicTwitchTestCase
):
    """
    自動更新設定の変更に対する保護を検証する。
    """

    async def test_enable_auto_refresh_rejected(self):
        with self.assertRaises(
            PublicTwitchError
        ):
            self.twitch.auto_refresh_auth = True

        self.assertIs(
            self.twitch.auto_refresh_auth,
            False,
        )

    async def test_disable_auto_refresh_allowed(self):
        self.twitch.auto_refresh_auth = False

        self.assertIs(
            self.twitch.auto_refresh_auth,
            False,
        )

    async def test_invalid_auto_refresh_values(self):
        for value in (
            None,
            0,
            1,
            "",
            "False",
            "True",
        ):
            with self.subTest(value=value):
                with self.assertRaises(
                    PublicTwitchError
                ):
                    self.twitch.auto_refresh_auth = value

                self.assertIs(
                    self.twitch.auto_refresh_auth,
                    False,
                )


class TestAuthenticationGuards(
    PublicTwitchTestCase
):
    """
    継承元の認証機能に対する保護を検証する。
    """

    async def test_direct_authentication_allowed(self):
        with patch.object(
            Twitch,
            "set_user_authentication",
            new_callable=AsyncMock,
        ) as authenticate:
            await self.twitch.set_user_authentication(
                TEST_ACCESS_TOKEN,
                list(PUBLIC_AUTH_SCOPES),
            )

            authenticate.assert_awaited_once_with(
                TEST_ACCESS_TOKEN,
                list(PUBLIC_AUTH_SCOPES),
                refresh_token=None,
                validate=True,
            )

    async def test_refresh_token_rejected(self):
        with patch.object(
            Twitch,
            "set_user_authentication",
            new_callable=AsyncMock,
        ) as authenticate:
            for refresh_token in (
                TEST_REFRESH_TOKEN,
                "",
                " ",
            ):
                with self.subTest(
                    refresh_token=refresh_token
                ):
                    with self.assertRaises(
                        PublicTwitchError
                    ):
                        await self.twitch.set_user_authentication(
                            TEST_ACCESS_TOKEN,
                            list(PUBLIC_AUTH_SCOPES),
                            refresh_token=refresh_token,
                        )

            authenticate.assert_not_awaited()

    async def test_validation_bypass_rejected(self):
        with patch.object(
            Twitch,
            "set_user_authentication",
            new_callable=AsyncMock,
        ) as authenticate:
            for validate in (
                False,
                None,
                0,
                1,
                "True",
            ):
                with self.subTest(validate=validate):
                    with self.assertRaises(
                        PublicTwitchError
                    ):
                        await self.twitch.set_user_authentication(
                            TEST_ACCESS_TOKEN,
                            list(PUBLIC_AUTH_SCOPES),
                            validate=validate,
                        )

            authenticate.assert_not_awaited()

    async def test_invalid_scopes_rejected(self):
        with patch.object(
            Twitch,
            "set_user_authentication",
            new_callable=AsyncMock,
        ) as authenticate:
            for scopes in (
                None,
                [],
                PUBLIC_AUTH_SCOPES,
                [AuthScope.USER_WRITE_CHAT],
                [
                    PUBLIC_AUTH_SCOPES[0],
                    PUBLIC_AUTH_SCOPES[0],
                ],
                list(TWITCH_SCOPES),
                [
                    *PUBLIC_AUTH_SCOPES,
                    PUBLIC_AUTH_SCOPES[0],
                ],
                [
                    PUBLIC_AUTH_SCOPES[0],
                    object(),
                ],
            ):
                with self.subTest(scopes=scopes):
                    with self.assertRaises(
                        PublicTwitchScopeError
                    ):
                        await self.twitch.set_user_authentication(
                            TEST_ACCESS_TOKEN,
                            scopes,
                        )

            authenticate.assert_not_awaited()

    async def test_reversed_scopes_normalized(self):
        with patch.object(
            Twitch,
            "set_user_authentication",
            new_callable=AsyncMock,
        ) as authenticate:
            await self.twitch.set_user_authentication(
                TEST_ACCESS_TOKEN,
                list(reversed(PUBLIC_AUTH_SCOPES)),
            )

            authenticate.assert_awaited_once_with(
                TEST_ACCESS_TOKEN,
                list(PUBLIC_AUTH_SCOPES),
                refresh_token=None,
                validate=True,
            )

    async def test_direct_invalid_token_rejected(self):
        with patch.object(
            Twitch,
            "set_user_authentication",
            new_callable=AsyncMock,
        ) as authenticate:
            with self.assertRaises(
                PublicTwitchError
            ):
                await self.twitch.set_user_authentication(
                    "",
                    list(PUBLIC_AUTH_SCOPES),
                )

            authenticate.assert_not_awaited()


class TestAuthenticationExceptions(
    PublicTwitchTestCase
):
    """
    認証例外の分類と機密情報保護を検証する。
    """

    async def assert_sanitized_exception(
        self,
        original_error,
        expected_type,
    ):
        with patch.object(
            Twitch,
            "set_user_authentication",
            new_callable=AsyncMock,
        ) as authenticate:
            authenticate.side_effect = original_error

            with self.assertRaises(
                expected_type
            ) as raised:
                await self.twitch.apply_access_token(
                    TEST_ACCESS_TOKEN
                )

            error = raised.exception

            self.assertIs(
                type(error),
                expected_type,
            )

            formatted = "".join(
                traceback.format_exception(error)
            )

            for value in (
                TEST_ACCESS_TOKEN,
                TEST_REFRESH_TOKEN,
                TEST_SENSITIVE_VALUE,
            ):
                self.assertNotIn(
                    value,
                    str(error),
                )

                self.assertNotIn(
                    value,
                    repr(error),
                )

                self.assertNotIn(
                    value,
                    formatted,
                )

            self.assertTrue(
                error.__suppress_context__
            )

            authenticate.assert_awaited_once()

    async def test_invalid_token_exception(self):
        await self.assert_sanitized_exception(
            InvalidTokenException(
                TEST_SENSITIVE_VALUE
            ),
            PublicTwitchAuthenticationError,
        )

    async def test_missing_scope_exception(self):
        await self.assert_sanitized_exception(
            MissingScopeException(
                TEST_SENSITIVE_VALUE
            ),
            PublicTwitchScopeError,
        )

    async def test_communication_exception(self):
        await self.assert_sanitized_exception(
            aiohttp.ClientConnectionError(
                TEST_SENSITIVE_VALUE
            ),
            PublicTwitchCommunicationError,
        )

    async def test_timeout_exception(self):
        await self.assert_sanitized_exception(
            TimeoutError(
                TEST_SENSITIVE_VALUE
            ),
            PublicTwitchCommunicationError,
        )

    async def test_unexpected_exception(self):
        await self.assert_sanitized_exception(
            RuntimeError(
                TEST_SENSITIVE_VALUE
            ),
            PublicTwitchError,
        )

    async def test_cancellation_preserved(self):
        with patch.object(
            Twitch,
            "set_user_authentication",
            new_callable=AsyncMock,
        ) as authenticate:
            authenticate.side_effect = (
                asyncio.CancelledError()
            )

            with self.assertRaises(
                asyncio.CancelledError
            ):
                await self.twitch.apply_access_token(
                    TEST_ACCESS_TOKEN
                )

            authenticate.assert_awaited_once()

    async def test_exception_hierarchy(self):
        for exception_type in (
            PublicTwitchAuthenticationError,
            PublicTwitchScopeError,
            PublicTwitchCommunicationError,
        ):
            with self.subTest(
                exception_type=exception_type
            ):
                self.assertTrue(
                    issubclass(
                        exception_type,
                        PublicTwitchError,
                    )
                )
