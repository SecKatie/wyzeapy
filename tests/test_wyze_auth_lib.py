from copy import deepcopy
from hashlib import sha256
import ssl
import threading
import unittest
from unittest.mock import patch, MagicMock, AsyncMock
from wyzeapy.wyze_auth_lib import (
    WyzeAuthLib,
    Token,
    TwoFactorAuthenticationEnabled,
    AccessTokenError,
    LoginError,
    RateLimitError,
    RefreshTokenError,
    UnknownApiError,
    get_ssl_context,
    async_get_ssl_context,
)
import time
import aiohttp  # Import aiohttp


class TestWyzeAuthLib(unittest.IsolatedAsyncioTestCase):
    def test_ssl_context_includes_system_certifi_and_wyze_ca(self):
        certificates = get_ssl_context().get_ca_certs(binary_form=True)
        fingerprints = {sha256(certificate).hexdigest() for certificate in certificates}
        system_certificates = ssl.create_default_context().get_ca_certs(
            binary_form=True
        )
        system_fingerprints = {
            sha256(certificate).hexdigest() for certificate in system_certificates
        }

        self.assertGreater(len(certificates), 1)
        self.assertLessEqual(system_fingerprints, fingerprints)
        self.assertIn(
            "4348a0e9444c78cb265e058d5e8944b4d84f9662bd26db257f8934a443c70161",
            fingerprints,
        )

    async def test_async_ssl_context_returns_the_cached_context(self):
        self.assertIs(await async_get_ssl_context(), get_ssl_context())

    async def test_async_ssl_context_builds_off_the_event_loop(self):
        """The blocking cert load must happen in a worker thread, not the loop."""
        get_ssl_context.cache_clear()
        self.addCleanup(get_ssl_context.cache_clear)

        loop_thread = threading.get_ident()
        build_threads = []
        real_create_default_context = ssl.create_default_context

        def recording_create_default_context(*args, **kwargs):
            build_threads.append(threading.get_ident())
            return real_create_default_context(*args, **kwargs)

        with patch(
            "wyzeapy.wyze_auth_lib.ssl.create_default_context",
            side_effect=recording_create_default_context,
        ):
            await async_get_ssl_context()

        self.assertEqual(len(build_threads), 1)
        self.assertNotEqual(build_threads[0], loop_thread)

    async def test_create_warms_the_ssl_context_cache(self):
        get_ssl_context.cache_clear()
        self.addCleanup(get_ssl_context.cache_clear)

        await WyzeAuthLib.create(username="test_user", password="test_password")

        self.assertEqual(get_ssl_context.cache_info().currsize, 1)

    def test_initialization(self):
        auth_lib = WyzeAuthLib(username="test_user", password="test_password")
        self.assertEqual(auth_lib._username, "test_user")
        self.assertEqual(auth_lib._password, "test_password")

    @patch("wyzeapy.wyze_auth_lib.ClientSession")
    async def test_login_success(self, mock_session):
        mock_response = AsyncMock()
        mock_response.json.return_value = {
            "access_token": "test_access_token",
            "refresh_token": "test_refresh_token",
        }
        # The session context manager returns an object that has an async post method
        mock_session.return_value.__aenter__.return_value.post.return_value = (
            mock_response
        )

        # Mock the token_callback
        mock_token_callback = AsyncMock()

        auth_lib = WyzeAuthLib(
            username="test_user",
            password="test_password",
            token_callback=mock_token_callback,
        )
        token = await auth_lib.get_token_with_username_password(
            "test_user", "test_password", "test_key_id", "test_api_key"
        )

        self.assertIsInstance(token, Token)
        mock_token_callback.assert_called_once_with(token)

    @patch("wyzeapy.wyze_auth_lib.ClientSession")
    async def test_2fa_sms(self, mock_session):
        # First response indicates 2FA is needed
        mock_2fa_response = AsyncMock()
        mock_2fa_response.json.return_value = {
            "mfa_options": ["PrimaryPhone"],
            "sms_session_id": "some_session_id",
            "user_id": "some_user_id",
        }
        # Second response for sending the code
        mock_sms_sent_response = AsyncMock()
        mock_sms_sent_response.json.return_value = {"session_id": "some_new_session_id"}

        # Set up the mock session to return the responses in order
        mock_session.return_value.__aenter__.return_value.post.side_effect = [
            mock_2fa_response,
            mock_sms_sent_response,
        ]

        auth_lib = WyzeAuthLib(username="test_user", password="test_password")

        with self.assertRaises(TwoFactorAuthenticationEnabled):
            await auth_lib.get_token_with_username_password(
                "test_user", "test_password", "test_key_id", "test_api_key"
            )

        self.assertEqual(auth_lib.two_factor_type, "SMS")
        self.assertEqual(auth_lib.session_id, "some_new_session_id")

    @patch("wyzeapy.wyze_auth_lib.ClientSession")
    async def test_2fa_totp(self, mock_session):
        # First response indicates 2FA is needed
        mock_2fa_response = AsyncMock()
        mock_2fa_response.json.return_value = {
            "mfa_options": ["TotpVerificationCode"],
            "mfa_details": {"totp_apps": [{"app_id": "some_app_id"}]},
        }

        # Set up the mock session to return the responses in order
        mock_session.return_value.__aenter__.return_value.post.side_effect = [
            mock_2fa_response
        ]

        auth_lib = WyzeAuthLib(username="test_user", password="test_password")

        with self.assertRaises(TwoFactorAuthenticationEnabled):
            await auth_lib.get_token_with_username_password(
                "test_user", "test_password", "test_key_id", "test_api_key"
            )

        self.assertEqual(auth_lib.two_factor_type, "TOTP")
        self.assertEqual(auth_lib.verification_id, "some_app_id")

    def test_token_properties(self):
        initial_access = "initial_access"
        initial_refresh = "initial_refresh"
        token = Token(initial_access, initial_refresh)

        self.assertEqual(token.access_token, initial_access)
        self.assertEqual(token.refresh_token, initial_refresh)
        self.assertGreater(token.refresh_time, time.time())

        new_access = "new_access"
        token.access_token = new_access
        self.assertEqual(token.access_token, new_access)
        self.assertGreater(token.refresh_time, time.time())  # Should reset refresh_time

        new_refresh = "new_refresh"
        token.refresh_token = new_refresh
        self.assertEqual(token.refresh_token, new_refresh)

        token.expired = True
        self.assertTrue(token.expired)

    async def test_create_no_credentials_or_token(self):
        with self.assertRaises(AttributeError):
            await WyzeAuthLib.create()

    async def test_create_with_credentials(self):
        auth_lib = await WyzeAuthLib.create(
            username="test_user", password="test_password"
        )
        self.assertEqual(auth_lib._username, "test_user")
        self.assertEqual(auth_lib._password, "test_password")

    async def test_create_with_token(self):
        mock_token = Token("access", "refresh")
        auth_lib = await WyzeAuthLib.create(token=mock_token)
        self.assertEqual(auth_lib.token, mock_token)

    @patch("wyzeapy.wyze_auth_lib.ClientSession")
    async def test_login_access_token_error(self, mock_session):
        mock_response = AsyncMock()
        mock_response.json.return_value = {
            "errorCode": 1000,
            "msg": "Access Token Error",
        }
        mock_session.return_value.__aenter__.return_value.post.return_value = (
            mock_response
        )

        auth_lib = WyzeAuthLib(username="test_user", password="test_password")
        with self.assertRaises(AccessTokenError):
            await auth_lib.get_token_with_username_password(
                "test_user", "test_password", "test_key_id", "test_api_key"
            )

    @patch("wyzeapy.wyze_auth_lib.ClientSession")
    async def test_login_unknown_api_error(self, mock_session):
        mock_response = AsyncMock()
        mock_response.json.return_value = {"errorCode": 9999, "msg": "Unknown Error"}
        mock_session.return_value.__aenter__.return_value.post.return_value = (
            mock_response
        )

        auth_lib = WyzeAuthLib(username="test_user", password="test_password")
        with self.assertRaises(UnknownApiError):
            await auth_lib.get_token_with_username_password(
                "test_user", "test_password", "test_key_id", "test_api_key"
            )

    @patch("wyzeapy.wyze_auth_lib.ClientSession")
    @patch("wyzeapy.wyze_auth_lib.check_for_errors_standard")
    async def test_refresh_success(self, mock_check_for_errors_standard, mock_session):
        mock_response = AsyncMock()
        mock_response.json.return_value = {
            "code": 1,  # ResponseCodes.SUCCESS.value
            "data": {"access_token": "new_access", "refresh_token": "new_refresh"},
        }
        mock_session.return_value.__aenter__.return_value.post.return_value = (
            mock_response
        )

        mock_token = Token(
            "old_access", "old_refresh", refresh_time=time.time() - 100
        )  # Expired
        mock_token_callback = AsyncMock()
        auth_lib = WyzeAuthLib(token=mock_token, token_callback=mock_token_callback)

        await auth_lib.refresh()

        assert auth_lib.token is not None
        self.assertEqual(auth_lib.token.access_token, "new_access")
        self.assertEqual(auth_lib.token.refresh_token, "new_refresh")
        self.assertFalse(auth_lib.token.expired)
        mock_token_callback.assert_called_once_with(auth_lib.token)
        mock_check_for_errors_standard.assert_called_once()

    def _mock_refresh_response(
        self, mock_session, response_json, status=200, headers=None
    ):
        mock_response = AsyncMock()
        mock_response.status = status
        mock_response.headers = headers or {}
        mock_response.json.return_value = response_json
        post = mock_session.return_value.__aenter__.return_value.post
        post.return_value = mock_response
        return post

    @patch("wyzeapy.wyze_auth_lib.ClientSession")
    async def test_refresh_rejected_refresh_token(self, mock_session):
        # Wyze's actual answer when it invalidates a refresh token (#999).
        post = self._mock_refresh_response(
            mock_session, {"code": "2002", "msg": "refresh token is error"}
        )
        mock_token = Token("old_access", "old_refresh", refresh_time=time.time() - 100)
        auth_failure_callback = AsyncMock()
        auth_lib = WyzeAuthLib(
            token=mock_token, auth_failure_callback=auth_failure_callback
        )

        with self.assertRaises(RefreshTokenError) as ctx:
            await auth_lib.refresh()

        # Callers that only know about AccessTokenError still catch it.
        self.assertIsInstance(ctx.exception, AccessTokenError)
        self.assertTrue(mock_token.rejected)
        auth_failure_callback.assert_awaited_once_with()
        post.assert_called_once()

    @patch("wyzeapy.wyze_auth_lib.ClientSession")
    async def test_refresh_access_token_error(self, mock_session):
        # 2001 from the refresh endpoint used to raise AttributeError from
        # check_for_errors_standard, which expects a service, not the auth lib.
        self._mock_refresh_response(
            mock_session, {"code": "2001", "msg": "Refresh Token Error"}
        )
        mock_token = Token("old_access", "old_refresh", refresh_time=time.time() - 100)
        auth_lib = WyzeAuthLib(token=mock_token)

        with self.assertRaises(RefreshTokenError):
            await auth_lib.refresh()
        self.assertTrue(mock_token.rejected)

    @patch("wyzeapy.wyze_auth_lib.ClientSession")
    async def test_refresh_does_not_retry_a_rejected_token(self, mock_session):
        post = self._mock_refresh_response(
            mock_session, {"code": "2002", "msg": "refresh token is error"}
        )
        mock_token = Token("old_access", "old_refresh", refresh_time=time.time() - 100)
        auth_failure_callback = AsyncMock()
        auth_lib = WyzeAuthLib(
            token=mock_token, auth_failure_callback=auth_failure_callback
        )

        for _ in range(3):
            with self.assertRaises(RefreshTokenError):
                await auth_lib.refresh()
            with self.assertRaises(RefreshTokenError):
                await auth_lib.refresh_if_should()

        post.assert_called_once()
        auth_failure_callback.assert_awaited_once_with()

    @patch("wyzeapy.wyze_auth_lib.ClientSession")
    async def test_late_rejection_preserves_newer_token(self, mock_session):
        token = Token("old_access", "old_refresh")
        callback = AsyncMock()
        auth = WyzeAuthLib(token=token, auth_failure_callback=callback)
        post = self._mock_refresh_response(mock_session, {})

        async def late_rejection():
            # Another refresh completed after the old request was sent.
            token.access_token = "new_access"
            token.refresh_token = "new_refresh"
            return {"code": "2002", "msg": "refresh token is error"}

        post.return_value.json.side_effect = late_rejection
        with self.assertRaises(RefreshTokenError):
            await auth.refresh()

        callback.assert_not_awaited()
        self.assertFalse(token.rejected)
        post = self._mock_refresh_response(
            mock_session,
            {
                "code": "1",
                "data": {"access_token": "next", "refresh_token": "next_refresh"},
            },
        )
        token.expired = True
        await auth.refresh_if_should()
        self.assertEqual(post.call_args.kwargs["json"]["refresh_token"], "new_refresh")
        self.assertEqual(token.access_token, "next")

    @patch("wyzeapy.wyze_auth_lib.ClientSession")
    async def test_concurrent_rejection_notifies_once(self, mock_session):
        mock_token = Token("old_access", "old_refresh", refresh_time=time.time() - 100)
        mock_response = AsyncMock()
        mock_response.status = 200
        mock_response.json.return_value = {
            "code": "2002",
            "msg": "refresh token is error",
        }

        async def post_while_other_refresh_finishes(*args, **kwargs):
            # Another refresh records the rejection while this one is in flight.
            mock_token.rejected = True
            return mock_response

        mock_session.return_value.__aenter__.return_value.post.side_effect = (
            post_while_other_refresh_finishes
        )
        auth_failure_callback = AsyncMock()
        auth_lib = WyzeAuthLib(
            token=mock_token, auth_failure_callback=auth_failure_callback
        )

        with self.assertRaises(RefreshTokenError):
            await auth_lib.refresh()

        auth_failure_callback.assert_not_awaited()

    @patch("wyzeapy.wyze_auth_lib.ClientSession")
    async def test_refresh_still_raises_when_callback_fails(self, mock_session):
        self._mock_refresh_response(
            mock_session, {"code": "2002", "msg": "refresh token is error"}
        )
        mock_token = Token("old_access", "old_refresh", refresh_time=time.time() - 100)
        auth_lib = WyzeAuthLib(
            token=mock_token,
            auth_failure_callback=AsyncMock(side_effect=RuntimeError("boom")),
        )

        with self.assertLogs("wyzeapy.wyze_auth_lib", level="ERROR"):
            with self.assertRaises(RefreshTokenError):
                await auth_lib.refresh()

    @patch("wyzeapy.wyze_auth_lib.ClientSession")
    async def test_refresh_rate_limited(self, mock_session):
        self._mock_refresh_response(mock_session, {}, status=429)
        mock_token = Token("old_access", "old_refresh", refresh_time=time.time() - 100)
        auth_failure_callback = AsyncMock()
        auth_lib = WyzeAuthLib(
            token=mock_token, auth_failure_callback=auth_failure_callback
        )

        with self.assertRaises(RateLimitError):
            await auth_lib.refresh()
        # A 429 says nothing about the token, so it stays usable.
        self.assertFalse(mock_token.rejected)
        auth_failure_callback.assert_not_awaited()

    def _rate_limited_auth_lib(self, mock_session, headers=None):
        post = self._mock_refresh_response(
            mock_session, {}, status=429, headers=headers
        )
        token = Token("old_access", "old_refresh", refresh_time=time.time() - 100)
        return WyzeAuthLib(token=token), post

    @patch("wyzeapy.wyze_auth_lib.time.time", return_value=1_000_000.0)
    @patch("wyzeapy.wyze_auth_lib.ClientSession")
    async def test_refresh_rate_limit_cooldown(self, mock_session, mock_time):
        cases = [
            ({}, 900),  # No header: wait 15 minutes.
            ({"Retry-After": "120"}, 120),
            ({"Retry-After": "Mon, 12 Jan 1970 14:46:40 GMT"}, 3600),
            ({"Retry-After": "604800"}, 86400),  # Capped at a day.
            ({"Retry-After": "soon"}, 900),
        ]
        for headers, expected in cases:
            with self.subTest(headers=headers):
                auth_lib, _ = self._rate_limited_auth_lib(mock_session, headers)
                with self.assertRaises(RateLimitError):
                    await auth_lib.refresh()
                self.assertEqual(auth_lib._refresh_retry_at, 1_000_000.0 + expected)

    @patch("wyzeapy.wyze_auth_lib.ClientSession")
    async def test_refresh_waits_out_rate_limit_cooldown(self, mock_session):
        auth_lib, post = self._rate_limited_auth_lib(
            mock_session, {"Retry-After": "60"}
        )
        with self.assertRaises(RateLimitError):
            await auth_lib.refresh()
        self.assertEqual(post.call_count, 1)

        # During the cooldown refresh() fails without calling Wyze.
        with self.assertRaises(RateLimitError):
            await auth_lib.refresh()
        self.assertEqual(post.call_count, 1)

        # Once it passes, refresh() calls Wyze again.
        with patch("wyzeapy.wyze_auth_lib.time.time", return_value=time.time() + 61):
            with self.assertRaises(RateLimitError):
                await auth_lib.refresh()
        self.assertEqual(post.call_count, 2)

    @patch("wyzeapy.wyze_auth_lib.ClientSession")
    async def test_refresh_reads_body_before_session_closes(self, mock_session):
        closed = False

        async def close_session(*args):
            nonlocal closed
            closed = True

        async def read_json():
            if closed:
                raise aiohttp.ClientConnectionError("Connection closed")
            return {
                "code": "1",
                "data": {"access_token": "new_access", "refresh_token": "new_refresh"},
            }

        mock_response = AsyncMock()
        mock_response.status = 200
        mock_response.json.side_effect = read_json
        mock_session.return_value.__aenter__.return_value.post.return_value = (
            mock_response
        )
        mock_session.return_value.__aexit__.side_effect = close_session

        mock_token = Token("old_access", "old_refresh", refresh_time=time.time() - 100)
        auth_lib = WyzeAuthLib(token=mock_token)

        await auth_lib.refresh()

        self.assertEqual(mock_token.access_token, "new_access")

    @patch("wyzeapy.wyze_auth_lib.ClientSession")
    @patch(
        "wyzeapy.wyze_auth_lib.check_for_errors_standard", side_effect=UnknownApiError
    )
    async def test_refresh_unknown_api_error(
        self, mock_check_for_errors_standard, mock_session
    ):
        mock_response = AsyncMock()
        mock_response.json.return_value = {"code": 9999, "msg": "Unknown Refresh Error"}
        mock_session.return_value.__aenter__.return_value.post.return_value = (
            mock_response
        )

        mock_token = Token("old_access", "old_refresh", refresh_time=time.time() - 100)
        auth_lib = WyzeAuthLib(token=mock_token)

        with self.assertRaises(UnknownApiError):
            await auth_lib.refresh()
        mock_check_for_errors_standard.assert_called_once()

    async def test_refresh_if_should_true(self):
        mock_token = Token(
            "access", "refresh", refresh_time=time.time() - 100
        )  # Expired
        auth_lib = WyzeAuthLib(token=mock_token)
        auth_lib.refresh = AsyncMock()  # Mock the refresh method

        await auth_lib.refresh_if_should()
        auth_lib.refresh.assert_awaited_once()

    async def test_refresh_if_should_expired_true(self):
        mock_token = Token("access", "refresh")
        mock_token.expired = True
        auth_lib = WyzeAuthLib(token=mock_token)
        auth_lib.refresh = AsyncMock()

        await auth_lib.refresh_if_should()
        auth_lib.refresh.assert_awaited_once()

    async def test_login_rate_limited(self):
        auth_lib = WyzeAuthLib()
        rate_limited = aiohttp.ContentTypeError(
            MagicMock(), (), status=429, message="Attempt to decode JSON"
        )
        auth_lib.post = AsyncMock(side_effect=rate_limited)

        with self.assertRaises(RateLimitError):
            await auth_lib.get_token_with_username_password(
                "test_user", "test_password", "test_key_id", "test_api_key"
            )

    async def test_2fa_rate_limited(self):
        auth_lib = WyzeAuthLib(username="test_user", password="test_password")
        auth_lib.two_factor_type = "TOTP"
        rate_limited = aiohttp.ContentTypeError(
            MagicMock(), (), status=429, message="Attempt to decode JSON"
        )
        auth_lib.post = AsyncMock(side_effect=rate_limited)

        with self.assertRaises(RateLimitError):
            await auth_lib.get_token_with_2fa("123456")

    async def test_login_other_content_type_error_is_unchanged(self):
        auth_lib = WyzeAuthLib()
        bad_gateway = aiohttp.ContentTypeError(
            MagicMock(), (), status=502, message="Attempt to decode JSON"
        )
        auth_lib.post = AsyncMock(side_effect=bad_gateway)

        with self.assertRaises(aiohttp.ContentTypeError):
            await auth_lib.get_token_with_username_password(
                "test_user", "test_password", "test_key_id", "test_api_key"
            )

    async def test_refresh_if_should_false(self):
        mock_token = Token(
            "access", "refresh", refresh_time=time.time() + 1000
        )  # Not expired
        auth_lib = WyzeAuthLib(token=mock_token)
        auth_lib.refresh = AsyncMock()

        await auth_lib.refresh_if_should()
        auth_lib.refresh.assert_not_awaited()

    def test_sanitize(self):
        auth_lib = WyzeAuthLib()
        data = {
            "email": "test@example.com",
            "password": "mysecretpassword",
            "access_token": "some_access_token",
            "nested": {"refresh_token": "some_refresh_token", "non_sensitive": "value"},
            "non_sensitive_top": "another_value",
        }
        sanitized_data = auth_lib.sanitize(data)

        self.assertEqual(sanitized_data["email"], auth_lib.SANITIZE_STRING)
        self.assertEqual(sanitized_data["password"], auth_lib.SANITIZE_STRING)
        self.assertEqual(sanitized_data["access_token"], auth_lib.SANITIZE_STRING)
        self.assertEqual(
            sanitized_data["nested"]["refresh_token"], auth_lib.SANITIZE_STRING
        )
        self.assertEqual(sanitized_data["nested"]["non_sensitive"], "value")
        self.assertEqual(sanitized_data["non_sensitive_top"], "another_value")

    def test_sanitize_redacts_headers_and_lists_without_modifying_input(self):
        auth_lib = WyzeAuthLib()
        hidden = auth_lib.SANITIZE_STRING
        data = {
            "authorization": "hms-token",
            "keyid": "key-id",
            "apikey": "api-key",
            "data": {
                "device_list": [
                    {"mac": "AA", "device_params": {"enr": "bulb-key", "ip": "1.2"}},
                    {"mac": "BB", "token": {"token": "lock-ble-token"}},
                ]
            },
        }
        original = deepcopy(data)

        sanitized = auth_lib.sanitize(data)

        self.assertEqual(data, original)
        self.assertEqual(sanitized["authorization"], hidden)
        self.assertEqual(sanitized["keyid"], hidden)
        self.assertEqual(sanitized["apikey"], hidden)
        bulb, lock = sanitized["data"]["device_list"]
        self.assertEqual(bulb["device_params"], {"enr": hidden, "ip": "1.2"})
        self.assertEqual(lock, {"mac": "BB", "token": hidden})

    @patch("wyzeapy.wyze_auth_lib.ClientSession")
    async def test_request_debug_logs_leave_out_secrets(self, mock_session):
        mock_response = AsyncMock()
        mock_response.json.return_value = {
            "data": {"device_list": [{"device_params": {"enr": "bulb-key"}}]}
        }
        session = mock_session.return_value.__aenter__.return_value
        session.get.return_value = mock_response
        session.post.return_value = mock_response
        auth_lib = WyzeAuthLib()
        headers = {"Authorization": "hms-token"}

        with self.assertLogs("wyzeapy.wyze_auth_lib", level="DEBUG") as logs:
            await auth_lib.get("https://example.com", headers=headers)
            await auth_lib.post(
                "https://example.com",
                json={"access_token": "access-secret", "nonce": 1},
                headers={"keyid": "key-id", "apikey": "api-key"},
            )

        output = "\n".join(logs.output)
        for secret in ("hms-token", "bulb-key", "access-secret", "key-id", "api-key"):
            self.assertNotIn(secret, output)
        self.assertIn("nonce", output)
        # The caller's headers are left alone.
        self.assertEqual(headers, {"Authorization": "hms-token"})

    @patch("wyzeapy.wyze_auth_lib.ClientSession")
    async def test_post_success(self, mock_session):
        mock_response = AsyncMock()
        mock_response.json.return_value = {"status": "success"}
        mock_session.return_value.__aenter__.return_value.post.return_value = (
            mock_response
        )

        auth_lib = WyzeAuthLib()
        result = await auth_lib.post("http://test.com", json={"key": "value"})
        self.assertEqual(result, {"status": "success"})

    @patch("wyzeapy.wyze_auth_lib.ClientSession")
    async def test_put_success(self, mock_session):
        mock_response = AsyncMock()
        mock_response.json.return_value = {"status": "success"}
        mock_session.return_value.__aenter__.return_value.put.return_value = (
            mock_response
        )

        auth_lib = WyzeAuthLib()
        result = await auth_lib.put("http://test.com", json={"key": "value"})
        self.assertEqual(result, {"status": "success"})

    @patch("wyzeapy.wyze_auth_lib.ClientSession")
    async def test_get_success(self, mock_session):
        mock_response = AsyncMock()
        mock_response.json.return_value = {"status": "success"}
        mock_session.return_value.__aenter__.return_value.get.return_value = (
            mock_response
        )

        auth_lib = WyzeAuthLib()
        result = await auth_lib.get("http://test.com", params={"key": "value"})
        self.assertEqual(result, {"status": "success"})

    @patch("wyzeapy.wyze_auth_lib.ClientSession")
    async def test_patch_success(self, mock_session):
        mock_response = AsyncMock()
        mock_response.json.return_value = {"status": "success"}
        mock_session.return_value.__aenter__.return_value.patch.return_value = (
            mock_response
        )

        auth_lib = WyzeAuthLib()
        result = await auth_lib.patch("http://test.com", json={"key": "value"})
        self.assertEqual(result, {"status": "success"})

    @patch("wyzeapy.wyze_auth_lib.ClientSession")
    async def test_delete_success(self, mock_session):
        mock_response = AsyncMock()
        mock_response.json.return_value = {"status": "success"}
        mock_session.return_value.__aenter__.return_value.delete.return_value = (
            mock_response
        )

        auth_lib = WyzeAuthLib()
        result = await auth_lib.delete("http://test.com", json={"key": "value"})
        self.assertEqual(result, {"status": "success"})

    @patch("wyzeapy.wyze_auth_lib.ClientSession")
    async def test_post_content_type_error(self, mock_session):
        mock_response = AsyncMock()
        mock_response.json.side_effect = aiohttp.ContentTypeError(
            request_info=MagicMock(),
            history=(),
            message="Not JSON",
            headers=MagicMock(),
        )
        mock_session.return_value.__aenter__.return_value.post.return_value = (
            mock_response
        )

        auth_lib = WyzeAuthLib()
        with self.assertRaises(aiohttp.ContentTypeError):
            await auth_lib.post("http://test.com", json={"key": "value"})

    @patch("wyzeapy.wyze_auth_lib.ClientSession")
    async def test_put_content_type_error(self, mock_session):
        mock_response = AsyncMock()
        mock_response.json.side_effect = aiohttp.ContentTypeError(
            request_info=MagicMock(),
            history=(),
            message="Not JSON",
            headers=MagicMock(),
        )
        mock_session.return_value.__aenter__.return_value.put.return_value = (
            mock_response
        )

        auth_lib = WyzeAuthLib()
        with self.assertRaises(aiohttp.ContentTypeError):
            await auth_lib.put("http://test.com", json={"key": "value"})

    @patch("wyzeapy.wyze_auth_lib.ClientSession")
    async def test_get_content_type_error(self, mock_session):
        mock_response = AsyncMock()
        mock_response.json.side_effect = aiohttp.ContentTypeError(
            request_info=MagicMock(),
            history=(),
            message="Not JSON",
            headers=MagicMock(),
        )
        mock_session.return_value.__aenter__.return_value.get.return_value = (
            mock_response
        )

        auth_lib = WyzeAuthLib()
        with self.assertRaises(aiohttp.ContentTypeError):
            await auth_lib.get("http://test.com", params={"key": "value"})

    @patch("wyzeapy.wyze_auth_lib.ClientSession")
    async def test_patch_content_type_error(self, mock_session):
        mock_response = AsyncMock()
        mock_response.json.side_effect = aiohttp.ContentTypeError(
            request_info=MagicMock(),
            history=(),
            message="Not JSON",
            headers=MagicMock(),
        )
        mock_session.return_value.__aenter__.return_value.patch.return_value = (
            mock_response
        )

        auth_lib = WyzeAuthLib()
        with self.assertRaises(aiohttp.ContentTypeError):
            await auth_lib.patch("http://test.com", json={"key": "value"})

    @patch("wyzeapy.wyze_auth_lib.ClientSession")
    async def test_delete_content_type_error(self, mock_session):
        mock_response = AsyncMock()
        mock_response.json.side_effect = aiohttp.ContentTypeError(
            request_info=MagicMock(),
            history=(),
            message="Not JSON",
            headers=MagicMock(),
        )
        mock_session.return_value.__aenter__.return_value.delete.return_value = (
            mock_response
        )

        auth_lib = WyzeAuthLib()
        with self.assertRaises(aiohttp.ContentTypeError):
            await auth_lib.delete("http://test.com", json={"key": "value"})

    @patch("wyzeapy.wyze_auth_lib.ClientSession")
    async def test_get_token_with_2fa_wrong_code(self, mock_session):
        mock_response = AsyncMock()
        mock_response.json.return_value = {"errorCode": 1004, "msg": "invalid code"}
        mock_session.return_value.__aenter__.return_value.post.return_value = (
            mock_response
        )
        token_callback = AsyncMock()
        auth_lib = WyzeAuthLib(token_callback=token_callback)
        auth_lib.two_factor_type = "TOTP"

        with self.assertRaises(LoginError):
            await auth_lib.get_token_with_2fa("000000")

        self.assertIsNone(auth_lib.token)
        token_callback.assert_not_awaited()

    @patch("wyzeapy.wyze_auth_lib.ClientSession")
    async def test_get_token_with_2fa_sms_success(self, mock_session):
        # Mock the initial login response to indicate SMS 2FA is required
        mock_login_response = AsyncMock()
        mock_login_response.json.return_value = {
            "mfa_options": ["PrimaryPhone"],
            "sms_session_id": "initial_session_id",
            "user_id": "test_user_id",
        }
        # Mock the 2FA verification response
        mock_2fa_verify_response = AsyncMock()
        mock_2fa_verify_response.json.return_value = {
            "access_token": "verified_access_token",
            "refresh_token": "verified_refresh_token",
        }

        # Second response for sending the code
        mock_sms_sent_response = AsyncMock()
        mock_sms_sent_response.json.return_value = {"session_id": "some_new_session_id"}

        # Set up the mock session to return responses for all calls
        mock_session.return_value.__aenter__.return_value.post.side_effect = [
            mock_login_response,  # First post call in get_token_with_username_password
            mock_sms_sent_response,  # Second post call in get_token_with_username_password
            mock_2fa_verify_response,  # Post call in get_token_with_2fa
        ]

        mock_token_callback = AsyncMock()
        auth_lib = WyzeAuthLib(
            username="test_user",
            password="test_password",
            token_callback=mock_token_callback,
        )

        # Simulate the initial login call that triggers 2FA
        with self.assertRaises(TwoFactorAuthenticationEnabled):
            await auth_lib.get_token_with_username_password(
                "test_user", "test_password", "test_key_id", "test_api_key"
            )

        # Now call get_token_with_2fa
        token = await auth_lib.get_token_with_2fa("123456")

        self.assertIsInstance(token, Token)
        # Logging the response must not redact the token that gets saved.
        self.assertEqual(token.access_token, "verified_access_token")
        self.assertEqual(token.refresh_token, "verified_refresh_token")
        mock_token_callback.assert_called_once_with(token)
