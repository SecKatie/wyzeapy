#  Copyright (c) 2021. Mulliken, LLC - All Rights Reserved
#  You may use, distribute and modify this code under the terms
#  of the attached license. You should have received a copy of
#  the license with this file. If not, please write to:
#  katie@mulliken.net to receive a copy
import asyncio
from email.utils import parsedate_to_datetime
from functools import cache
import logging
from pathlib import Path
import ssl
import time
from typing import Dict, Any, Awaitable, Callable, Mapping, Optional

import certifi
from aiohttp import TCPConnector, ClientSession, ContentTypeError

from .const import (
    WYZE_API_URL,
    API_KEY,
    PHONE_ID,
    APP_NAME,
    APP_VERSION,
    SC,
    SV,
    PHONE_SYSTEM_TYPE,
    APP_VER,
    APP_INFO,
)
from .exceptions import (
    UnknownApiError,
    TwoFactorAuthenticationEnabled,
    AccessTokenError,
    LoginError,
    RateLimitError,
    RefreshTokenError,
)
from .types import ResponseCodes
from .utils import create_password, check_for_errors_standard

_LOGGER = logging.getLogger(__name__)
"""
Authentication token data and timing management.

This module handles Wyze API authentication tokens, including expiration
tracking, automatic refresh timing, and secure request methods in WyzeAuthLib.
"""

_EXTRA_CA_BUNDLE = Path(__file__).with_name("wyze_api_ca.pem")

# How long to stop calling the refresh endpoint after an HTTP 429, when Wyze
# sends no usable Retry-After header, and the most a Retry-After can ask for.
_DEFAULT_REFRESH_COOLDOWN = 15 * 60  # seconds
_MAX_REFRESH_COOLDOWN = 24 * 60 * 60  # seconds


def _retry_after_seconds(value: Optional[str]) -> float:
    """Return the cooldown a Retry-After header asks for, in seconds.

    The header is either a number of seconds or an HTTP date. A missing or
    unreadable header gives the default; the result is capped at a day.
    """
    if value is None:
        return _DEFAULT_REFRESH_COOLDOWN
    try:
        seconds = float(value)
    except ValueError:
        try:
            seconds = parsedate_to_datetime(value).timestamp() - time.time()
        except (TypeError, ValueError):
            return _DEFAULT_REFRESH_COOLDOWN
    return min(max(seconds, 0.0), _MAX_REFRESH_COOLDOWN)


def _redact(value: Any, fields: set[str], replacement: str) -> Any:
    """Copy value, replacing anything under a key in fields at any depth."""
    if isinstance(value, Mapping):
        return {
            key: replacement
            if isinstance(key, str) and key.lower() in fields
            else _redact(item, fields, replacement)
            for key, item in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [_redact(item, fields, replacement) for item in value]
    return value


# Response codes from the refresh endpoint that mean the refresh token is no
# longer usable. Retrying with the same token cannot succeed.
_REFRESH_REJECTED_CODES = {
    ResponseCodes.ACCESS_TOKEN_ERROR.value,
    ResponseCodes.REFRESH_TOKEN_ERROR.value,
}


@cache
def get_ssl_context() -> ssl.SSLContext:
    """Return an SSL context containing system, certifi, and Wyze CA roots.

    This reads certificate bundles from disk, so it blocks. Callers running
    inside an event loop should use :func:`async_get_ssl_context` instead.
    """
    context = ssl.create_default_context()
    context.load_verify_locations(cafile=certifi.where())
    context.load_verify_locations(cafile=_EXTRA_CA_BUNDLE)
    return context


async def async_get_ssl_context() -> ssl.SSLContext:
    """Return the shared SSL context, building it off the event loop.

    Building the context reads three certificate bundles from disk
    (``create_default_context`` loads the system store, then certifi's bundle
    and the Wyze CA bundle are loaded on top). That is blocking I/O, and doing
    it inline stalls the caller's event loop. Home Assistant detects this and
    logs a "Detected blocking call to load_default_certs ... inside the event
    loop" warning naming this library.

    Because :func:`get_ssl_context` is ``@cache``-decorated, awaiting this once
    populates the cache from a worker thread; every later call, including the
    synchronous ones in :func:`_create_client_session`, then returns the
    memoized context without touching the filesystem.
    """
    return await asyncio.to_thread(get_ssl_context)


def _create_client_session() -> ClientSession:
    """Create a client session configured for Wyze API requests."""
    return ClientSession(
        connector=TCPConnector(ttl_dns_cache=(30 * 60), ssl=get_ssl_context())
    )


class Token:
    """Represents Wyze API access/refresh token and expiration tracking.

    Attributes:
        _access_token: Current access token string.
        _refresh_token: Current refresh token string.
        expired: Flag indicating if the token is marked expired.
        rejected: Flag set once Wyze rejects the refresh token. A rejected
            token is never sent to Wyze again; the user has to log in.
        _refresh_time: Unix timestamp when token should be refreshed.

    Class Attributes:
        REFRESH_INTERVAL: Time in seconds before token auto-refresh (23h).
    """

    # Token is good for 24 hours; schedule refresh after 23 hours
    REFRESH_INTERVAL = 82800

    def __init__(
        self, access_token, refresh_token, refresh_time: Optional[float] = None
    ):
        self._access_token: str = access_token
        self._refresh_token: str = refresh_token
        self.expired = False
        self.rejected = False
        if refresh_time:
            self._refresh_time: float = refresh_time
        else:
            self._refresh_time: float = time.time() + Token.REFRESH_INTERVAL

    @property
    def access_token(self):
        return self._access_token

    @access_token.setter
    def access_token(self, access_token):
        self._access_token = access_token
        self._refresh_time = time.time() + Token.REFRESH_INTERVAL

    @property
    def refresh_token(self):
        return self._refresh_token

    @refresh_token.setter
    def refresh_token(self, refresh_token):
        self._refresh_token = refresh_token

    @property
    def refresh_time(self):
        return self._refresh_time


class WyzeAuthLib:
    token: Optional[Token] = None
    # Matched case-insensitively against keys at any depth.
    SANITIZE_FIELDS = [
        "email",
        "password",
        "access_token",
        "accessToken",
        "refresh_token",
        "Authorization",
        "apikey",
        "keyid",
        "verification_code",
        "verification_id",
        "sessionId",
        "sms_session_id",
        "mfa_details",
        "token",  # Lock BLE token
        "enr",  # Bulb local control key
        "lat",
        "lon",
        "address",
    ]
    SANITIZE_STRING = "**Sanitized**"

    def __init__(
        self,
        username=None,
        password=None,
        key_id=None,
        api_key=None,
        token: Optional[Token] = None,
        token_callback: Optional[Callable[[Token], Awaitable[None]]] = None,
        auth_failure_callback: Optional[Callable[[], Awaitable[None]]] = None,
    ):
        """Initialize WyzeAuthLib for authentication and token management.

        Args:
            username: Wyze account email address.
            password: Plaintext or hashed account password.
            key_id: Third-party API key ID for Wyze credentials.
            api_key: Third-party API key for Wyze credentials.
            token: Existing Token instance for reuse (optional).
            token_callback: Callback to invoke on token updates.
            auth_failure_callback: Callback to invoke once when Wyze rejects
                the refresh token and the user has to log in again.
        """
        self._username = username
        self._password = password
        self._key_id = key_id
        self._api_key = api_key
        self.token = token
        self.session_id = ""
        self.verification_id = ""
        self.two_factor_type = None
        self.refresh_lock = asyncio.Lock()
        # Unix time before which refresh() won't call Wyze, after an HTTP 429.
        self._refresh_retry_at = 0.0
        self.token_callback: Optional[Callable[[Token], Awaitable[None]]] = (
            token_callback
        )
        self.auth_failure_callback: Optional[Callable[[], Awaitable[None]]] = (
            auth_failure_callback
        )

    def require_token(self) -> Token:
        """Return the current token, raising if none is available.

        Raises:
            AccessTokenError: If no token has been obtained yet.
        """
        if self.token is None:
            raise AccessTokenError("No access token available; authenticate first")
        return self.token

    @classmethod
    async def create(
        cls,
        username=None,
        password=None,
        key_id=None,
        api_key=None,
        token: Optional[Token] = None,
        token_callback: Optional[Callable[[Token], Awaitable[None]]] = None,
        auth_failure_callback: Optional[Callable[[], Awaitable[None]]] = None,
    ):
        """Factory to instantiate WyzeAuthLib with credentials or existing token.

        Args:
            username: Wyze account email (optional if token provided).
            password: Wyze account password (optional if token provided).
            key_id: Third-party API key ID (required for login).
            api_key: Third-party API key (required for login).
            token: Existing Token instance (skip login flow).
            token_callback: Callback for token refresh events.
            auth_failure_callback: Callback for a rejected refresh token.

        Returns:
            A configured WyzeAuthLib instance.

        Raises:
            AttributeError: When neither credentials nor token are provided.
        """
        self = cls(
            username=username,
            password=password,
            key_id=key_id,
            api_key=api_key,
            token=token,
            token_callback=token_callback,
            auth_failure_callback=auth_failure_callback,
        )

        if self._username is None and self._password is None and self.token is None:
            raise AttributeError("Must provide a username, password or token")
        elif (
            self.token is None
            and self._username is not None
            and self._password is not None
        ):
            assert self._username != ""
            assert self._password != ""

        # Build the SSL context here, in a worker thread, while we are in async
        # context. Every request path below reaches get_ssl_context() from
        # synchronous code, so without this the one-time disk read happens on
        # the caller's event loop.
        await async_get_ssl_context()

        return self

    async def get_token_with_username_password(
        self, username, password, key_id, api_key
    ) -> Token:
        """Authenticate using email/password and retrieve new Token.

        Args:
            username: Wyze account email.
            password: Plaintext Wyze account password.
            key_id: Third-party API key ID.
            api_key: Third-party API key.

        Returns:
            A new Token instance with access and refresh tokens.

        Raises:
            TwoFactorAuthenticationEnabled: When 2FA is required.
            AccessTokenError: On invalid credentials.
            RateLimitError: When Wyze is rate limiting logins (HTTP 429).
            UnknownApiError: For other authentication errors.
        """
        self._username = username
        self._password = create_password(password)
        self._key_id = key_id
        self._api_key = api_key
        login_payload = {"email": self._username, "password": self._password}

        headers = {
            "keyid": key_id,
            "apikey": api_key,
            "User-Agent": "wyzeapy",
        }

        response_json = await self._post_login(
            "https://auth-prod.api.wyze.com/api/user/login",
            headers=headers,
            json=login_payload,
        )

        if response_json.get("errorCode") is not None:
            _LOGGER.error(
                f"Unable to login with response from Wyze: {self.sanitize(response_json)}"
            )
            if response_json["errorCode"] == 1000:
                raise AccessTokenError
            raise UnknownApiError(response_json)

        mfa_options = response_json.get("mfa_options")
        if mfa_options is not None:
            # Store the TOTP verification setting in the token and raise exception
            if "TotpVerificationCode" in mfa_options:
                self.two_factor_type = "TOTP"
                # Store the verification_id from the response, it's needed for the 2fa payload.
                self.verification_id = response_json["mfa_details"]["totp_apps"][0][
                    "app_id"
                ]
                raise TwoFactorAuthenticationEnabled
                # 2fa using SMS, store sms as 2fa method in token, send the code then raise exception
            if "PrimaryPhone" in mfa_options:
                self.two_factor_type = "SMS"
                params = {
                    "mfaPhoneType": "Primary",
                    "sessionId": response_json.get("sms_session_id"),
                    "userId": response_json["user_id"],
                }
                response_json = await self._post_login(
                    "https://auth-prod.api.wyze.com/user/login/sendSmsCode",
                    headers=headers,
                    data=params,
                )
                # Store the session_id from this response, it's needed for the 2fa payload.
                self.session_id = response_json["session_id"]
                raise TwoFactorAuthenticationEnabled

        token = Token(response_json["access_token"], response_json["refresh_token"])
        self.token = token
        if self.token_callback is not None:
            await self.token_callback(token)
        return token

    async def _post_login(self, url, json=None, headers=None, data=None):
        """POST to a login endpoint, raising RateLimitError for HTTP 429.

        Raises:
            RateLimitError: When Wyze is rate limiting logins (HTTP 429).
        """
        try:
            return await self.post(url, json=json, headers=headers, data=data)
        except ContentTypeError as err:
            # Wyze answers a rate-limited login with an empty, non-JSON 429.
            if err.status == 429:
                raise RateLimitError(
                    "Wyze is rate limiting logins from this address; try again later"
                ) from err
            raise

    async def get_token_with_2fa(self, verification_code) -> Token:
        """Complete login flow using two-factor authentication code.

        Args:
            verification_code: 6-digit TOTP or SMS code for 2FA.

        Returns:
            A new Token instance after successful 2FA verification.
        """
        headers = {
            "Phone-Id": PHONE_ID,
            "User-Agent": APP_INFO,
            "X-API-Key": API_KEY,
        }
        # TOTP Payload
        if self.two_factor_type == "TOTP":
            payload = {
                "email": self._username,
                "password": self._password,
                "mfa_type": "TotpVerificationCode",
                "verification_id": self.verification_id,
                "verification_code": verification_code,
            }
        # SMS Payload
        else:
            payload = {
                "email": self._username,
                "password": self._password,
                "mfa_type": "PrimaryPhone",
                "verification_id": self.session_id,
                "verification_code": verification_code,
            }

        response_json = await self._post_login(
            "https://auth-prod.api.wyze.com/user/login", headers=headers, json=payload
        )

        if not response_json.get("access_token") or not response_json.get(
            "refresh_token"
        ):
            # Wyze answers a wrong or expired code without tokens.
            _LOGGER.error(
                f"Wyze rejected the 2FA code with response: {self.sanitize(response_json)}"
            )
            raise LoginError("Wyze rejected the verification code")

        token = Token(response_json["access_token"], response_json["refresh_token"])
        self.token = token
        if self.token_callback is not None:
            await self.token_callback(token)
        return token

    @property
    def should_refresh(self) -> bool:
        """Check whether the current token has reached its refresh time."""
        return time.time() >= self.require_token().refresh_time

    async def refresh_if_should(self):
        """Refresh the token proactively if expired or past refresh_time."""
        if self.should_refresh or self.require_token().expired:
            async with self.refresh_lock:
                if self.should_refresh or self.require_token().expired:
                    _LOGGER.debug("Should refresh. Refreshing...")
                    await self.refresh()

    async def refresh(self) -> None:
        """Exchange the refresh token for a new access token and update internal Token.

        When Wyze rejects the refresh token, the token is marked rejected, the
        auth failure callback runs once, and later calls raise right away
        without contacting Wyze. Retrying a rejected token cannot succeed and
        gets the caller's IP rate limited.

        After an HTTP 429, refresh() raises RateLimitError without contacting
        Wyze until the Retry-After delay passes, or 15 minutes without one.

        Raises:
            RefreshTokenError: If Wyze rejected the refresh token, now or before.
            RateLimitError: When Wyze answers with HTTP 429, or during the
                cooldown that follows.
            UnknownApiError: For other errors during refresh.
        """
        token = self.require_token()
        if token.rejected:
            raise RefreshTokenError("Wyze rejected the refresh token; log in again")
        remaining = self._refresh_retry_at - time.time()
        if remaining > 0:
            raise RateLimitError(
                f"Wyze is rate limiting token refreshes; retrying in {remaining:.0f}s"
            )

        payload = {
            "phone_id": PHONE_ID,
            "app_name": APP_NAME,
            "app_version": APP_VERSION,
            "sc": SC,
            "sv": SV,
            "phone_system_type": PHONE_SYSTEM_TYPE,
            "app_ver": APP_VER,
            "ts": int(time.time()),
            "refresh_token": token.refresh_token,
        }

        headers = {"X-API-Key": API_KEY}

        # Read the body before the session closes; the connection goes with it.
        async with _create_client_session() as _session:
            response = await _session.post(
                f"{WYZE_API_URL}/app/user/refresh_token",
                headers=headers,
                json=payload,
            )
            if response.status == 429:
                delay = _retry_after_seconds(response.headers.get("Retry-After"))
                self._refresh_retry_at = time.time() + delay
                _LOGGER.warning(
                    "Wyze is rate limiting token refreshes; retrying in %.0fs", delay
                )
                raise RateLimitError("Wyze is rate limiting token refreshes")
            response_json = await response.json()

        response_code = str(response_json.get("code"))
        if response_code in _REFRESH_REJECTED_CODES:
            # A concurrent refresh can rotate credentials on the same Token.
            # Only reject the credentials this request actually sent.
            if (
                self.token is not token
                or token.refresh_token != payload["refresh_token"]
            ):
                raise RefreshTokenError(response_code, response_json.get("msg"))

            # A concurrent refresh may have recorded the rejection while this
            # request was in flight; report it only once.
            already_rejected = token.rejected
            token.rejected = True
            if not already_rejected:
                _LOGGER.error(
                    "Wyze rejected the refresh token (code %s); log in again",
                    response_code,
                )
                await self._notify_auth_failure()
            raise RefreshTokenError(response_code, response_json.get("msg"))
        check_for_errors_standard(self, response_json)

        token.access_token = response_json["data"]["access_token"]
        token.refresh_token = response_json["data"]["refresh_token"]
        if self.token_callback is not None:
            await self.token_callback(token)
        token.expired = False

    async def _notify_auth_failure(self) -> None:
        """Run the auth failure callback, logging rather than raising its errors."""
        if self.auth_failure_callback is None:
            return
        try:
            await self.auth_failure_callback()
        except Exception:
            _LOGGER.exception("Auth failure callback raised")

    def sanitize(self, data):
        """Return a copy of data with sensitive fields redacted, for logging.

        Keys in SANITIZE_FIELDS are matched case-insensitively inside nested
        dicts and lists. The input is not modified.

        Args:
            data: The value to sanitize, usually a dict.
        """
        fields = {field.lower() for field in self.SANITIZE_FIELDS}
        return _redact(data, fields, self.SANITIZE_STRING)

    async def post(self, url, json=None, headers=None, data=None) -> Dict[Any, Any]:
        """Send an HTTP POST request with sanitized logging.

        Args:
            url: Request URL.
            json: Optional JSON payload.
            headers: Optional headers.
            data: Optional form data.

        Returns:
            Parsed JSON response.
        """
        async with _create_client_session() as _session:
            response = await _session.post(url, json=json, headers=headers, data=data)
            _LOGGER.debug("Request:")
            _LOGGER.debug(f"url: {url}")
            _LOGGER.debug(f"json: {self.sanitize(json)}")
            _LOGGER.debug(f"headers: {self.sanitize(headers)}")
            _LOGGER.debug(f"data: {self.sanitize(data)}")
            # Log the response.json() if it exists, if not log the response.
            try:
                response_json = await response.json()
                _LOGGER.debug(f"Response Json: {self.sanitize(response_json)}")
            except ContentTypeError:
                _LOGGER.debug(f"Response: {response}")
            return await response.json()

    async def put(self, url, json=None, headers=None, data=None) -> Dict[Any, Any]:
        """Send an HTTP PUT request with sanitized logging.

        See `post` for parameter details.
        """
        async with _create_client_session() as _session:
            response = await _session.put(url, json=json, headers=headers, data=data)
            _LOGGER.debug("Request:")
            _LOGGER.debug(f"url: {url}")
            _LOGGER.debug(f"json: {self.sanitize(json)}")
            _LOGGER.debug(f"headers: {self.sanitize(headers)}")
            _LOGGER.debug(f"data: {self.sanitize(data)}")
            # Log the response.json() if it exists, if not log the response.
            try:
                response_json = await response.json()
                _LOGGER.debug(f"Response Json: {self.sanitize(response_json)}")
            except ContentTypeError:
                _LOGGER.debug(f"Response: {response}")
            return await response.json()

    async def get(self, url, headers=None, params=None) -> Dict[Any, Any]:
        """Send an HTTP GET request with sanitized logging.

        Args:
            url: Request URL.
            headers: Optional headers.
            params: Optional query parameters.

        Returns:
            Parsed JSON response.
        """
        async with _create_client_session() as _session:
            response = await _session.get(url, params=params, headers=headers)
            _LOGGER.debug("Request:")
            _LOGGER.debug(f"url: {url}")
            _LOGGER.debug(f"headers: {self.sanitize(headers)}")
            _LOGGER.debug(f"params: {self.sanitize(params)}")
            # Log the response.json() if it exists, if not log the response.
            try:
                response_json = await response.json()
                _LOGGER.debug(f"Response Json: {self.sanitize(response_json)}")
            except ContentTypeError:
                _LOGGER.debug(f"Response: {response}")
            return await response.json()

    async def patch(self, url, headers=None, params=None, json=None) -> Dict[Any, Any]:
        """Send an HTTP PATCH request with sanitized logging.

        See `get`/`post` for parameter details.
        """
        async with _create_client_session() as _session:
            response = await _session.patch(
                url, headers=headers, params=params, json=json
            )
            _LOGGER.debug("Request:")
            _LOGGER.debug(f"url: {url}")
            _LOGGER.debug(f"json: {self.sanitize(json)}")
            _LOGGER.debug(f"headers: {self.sanitize(headers)}")
            _LOGGER.debug(f"params: {self.sanitize(params)}")
            # Log the response.json() if it exists, if not log the response.
            try:
                response_json = await response.json()
                _LOGGER.debug(f"Response Json: {self.sanitize(response_json)}")
            except ContentTypeError:
                _LOGGER.debug(f"Response: {response}")
            return await response.json()

    async def delete(self, url, headers=None, json=None) -> Dict[Any, Any]:
        """Send an HTTP DELETE request with sanitized logging.

        Args:
            url: Request URL.
            headers: Optional headers.
            json: Optional JSON payload.

        Returns:
            Parsed JSON response.
        """
        async with _create_client_session() as _session:
            response = await _session.delete(url, headers=headers, json=json)
            _LOGGER.debug("Request:")
            _LOGGER.debug(f"url: {url}")
            _LOGGER.debug(f"json: {self.sanitize(json)}")
            _LOGGER.debug(f"headers: {self.sanitize(headers)}")
            # Log the response.json() if it exists, if not log the response.
            try:
                response_json = await response.json()
                _LOGGER.debug(f"Response Json: {self.sanitize(response_json)}")
            except ContentTypeError:
                _LOGGER.debug(f"Response: {response}")
            return await response.json()
