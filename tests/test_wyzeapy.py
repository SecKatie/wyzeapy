import pytest
from unittest.mock import AsyncMock, MagicMock, patch

from wyzeapy import Wyzeapy, TwoFactorAuthenticationEnabled
from wyzeapy.services.base_service import BaseService
from wyzeapy.wyze_auth_lib import WyzeAuthLib, Token


@pytest.fixture
def mock_auth_lib():
    with patch(
        "wyzeapy.wyze_auth_lib.WyzeAuthLib.create", new_callable=AsyncMock
    ) as mock_create:
        mock_auth_lib_instance = MagicMock(spec=WyzeAuthLib)
        mock_auth_lib_instance.token = Token("access", "refresh", 123)
        mock_auth_lib_instance.should_refresh = False
        mock_create.return_value = mock_auth_lib_instance
        yield mock_auth_lib_instance


@pytest.fixture
def mock_base_service():
    with patch(
        "wyzeapy.services.base_service.BaseService", new_callable=MagicMock
    ) as mock_service:
        yield mock_service


@pytest.mark.asyncio
async def test_create():
    wyze = await Wyzeapy.create()
    assert isinstance(wyze, Wyzeapy)


@pytest.mark.asyncio
async def test_login_success(mock_auth_lib):
    wyze = await Wyzeapy.create()
    mock_auth_lib.get_token_with_username_password.return_value = mock_auth_lib.token
    token = await wyze.login("test@example.com", "key_id", "api_key", "password")
    mock_auth_lib.get_token_with_username_password.assert_awaited_once_with(
        "test@example.com", "password", "key_id", "api_key"
    )
    assert token is mock_auth_lib.token
    assert isinstance(wyze._service, BaseService)


@pytest.mark.asyncio
@pytest.mark.parametrize("password", [None, "ignored"])
async def test_login_with_token_success(password):
    wyze = await Wyzeapy.create()
    token = Token("access", "refresh")

    async def refresh(auth):
        assert auth.token is token
        auth.token.access_token = "updated"

    with patch.object(WyzeAuthLib, "refresh", refresh):
        result = await wyze.login(
            "test@example.com", "key_id", "api_key", password=password, token=token
        )
    assert result is token
    assert result.access_token == "updated"
    assert isinstance(wyze._service, BaseService)


@pytest.mark.asyncio
@pytest.mark.parametrize("password", [None, ""])
async def test_login_requires_credentials(password):
    wyze = await Wyzeapy.create()
    with patch.object(WyzeAuthLib, "create") as create:
        with pytest.raises(ValueError, match="password or token"):
            await wyze.login("test@example.com", "key_id", "api_key", password=password)
        create.assert_not_awaited()
    assert wyze._service is None


@pytest.mark.asyncio
async def test_login_2fa_enabled(mock_auth_lib):
    mock_auth_lib.get_token_with_username_password.side_effect = (
        TwoFactorAuthenticationEnabled("2FA required")
    )
    wyze = await Wyzeapy.create()
    with pytest.raises(TwoFactorAuthenticationEnabled):
        await wyze.login("test@example.com", "key_id", "api_key", "password")
    assert wyze._service is None
    assert await wyze.login_with_2fa("123456") is mock_auth_lib.token
    assert isinstance(wyze._service, BaseService)


@pytest.mark.asyncio
async def test_login_with_2fa(mock_auth_lib):
    wyze = await Wyzeapy.create()
    wyze._auth_lib = mock_auth_lib  # Manually set mock_auth_lib for this test
    mock_auth_lib.get_token_with_2fa = AsyncMock()
    token = await wyze.login_with_2fa("123456")
    mock_auth_lib.get_token_with_2fa.assert_called_once_with("123456")
    assert isinstance(wyze._service, BaseService)
    assert token == mock_auth_lib.token


@pytest.mark.asyncio
async def test_login_with_2fa_does_not_log_the_code(mock_auth_lib, caplog):
    wyze = await Wyzeapy.create()
    wyze._auth_lib = mock_auth_lib
    mock_auth_lib.get_token_with_2fa = AsyncMock()

    with caplog.at_level("DEBUG", logger="wyzeapy"):
        await wyze.login_with_2fa("654321")

    assert "654321" not in caplog.text


@pytest.mark.asyncio
async def test_register_for_token_callback():
    wyze = await Wyzeapy.create()
    mock_callback = MagicMock()
    wyze.register_for_token_callback(mock_callback)
    assert mock_callback in wyze._token_callbacks


@pytest.mark.asyncio
async def test_unregister_for_token_callback():
    wyze = await Wyzeapy.create()
    mock_callback = MagicMock()
    wyze.register_for_token_callback(mock_callback)
    wyze.unregister_for_token_callback(mock_callback)
    assert mock_callback not in wyze._token_callbacks


@pytest.mark.asyncio
async def test_execute_token_callbacks_sync():
    wyze = await Wyzeapy.create()
    mock_callback = MagicMock()
    wyze.register_for_token_callback(mock_callback)
    token = Token("access", "refresh", 123)
    await wyze.execute_token_callbacks(token)
    mock_callback.assert_called_once_with(token)


@pytest.mark.asyncio
async def test_execute_token_callbacks_async():
    wyze = await Wyzeapy.create()
    mock_callback = AsyncMock()
    wyze.register_for_token_callback(mock_callback)
    token = Token("access", "refresh", 123)
    await wyze.execute_token_callbacks(token)
    mock_callback.assert_called_once_with(token)


@pytest.mark.asyncio
async def test_unregister_for_auth_failure_callback():
    wyze = await Wyzeapy.create()
    mock_callback = MagicMock()
    wyze.register_for_auth_failure_callback(mock_callback)
    wyze.unregister_for_auth_failure_callback(mock_callback)
    assert mock_callback not in wyze._auth_failure_callbacks


@pytest.mark.asyncio
async def test_execute_auth_failure_callbacks_sync_and_async():
    wyze = await Wyzeapy.create()
    sync_callback = MagicMock()
    async_callback = AsyncMock()
    wyze.register_for_auth_failure_callback(sync_callback)
    wyze.register_for_auth_failure_callback(async_callback)
    await wyze.execute_auth_failure_callbacks()
    sync_callback.assert_called_once_with()
    async_callback.assert_awaited_once_with()


@pytest.mark.asyncio
async def test_execute_auth_failure_callbacks_continues_after_error():
    wyze = await Wyzeapy.create()
    failing_callback = MagicMock(side_effect=RuntimeError("boom"))
    next_callback = AsyncMock()
    wyze.register_for_auth_failure_callback(failing_callback)
    wyze.register_for_auth_failure_callback(next_callback)
    await wyze.execute_auth_failure_callbacks()
    next_callback.assert_awaited_once_with()


@pytest.mark.asyncio
async def test_login_passes_auth_failure_callback_to_auth_lib():
    wyze = await Wyzeapy.create()
    with patch("wyzeapy.WyzeAuthLib.create", new_callable=AsyncMock) as mock_create:
        mock_create.return_value = AsyncMock()
        await wyze.login("email", "key_id", "api_key", "password")
    assert (
        mock_create.call_args.kwargs["auth_failure_callback"]
        == wyze.execute_auth_failure_callbacks
    )


@pytest.mark.asyncio
async def test_unique_device_ids(mock_auth_lib):
    wyze = await Wyzeapy.create()
    await wyze.login("test@example.com", "key_id", "api_key", "password")
    wyze._service.get_object_list = AsyncMock(
        return_value=[MagicMock(mac="mac1"), MagicMock(mac="mac2")]
    )
    device_ids = await wyze.unique_device_ids
    assert device_ids == {"mac1", "mac2"}


@pytest.mark.asyncio
@pytest.mark.parametrize("enabled", [True, False])
async def test_notifications_are_on(mock_auth_lib: MagicMock, enabled: bool):
    wyze = await Wyzeapy.create()
    await wyze.login("test@example.com", "key_id", "api_key", "password")
    wyze._service.get_account_notification_status = AsyncMock(return_value=enabled)

    assert await wyze.notifications_are_on is enabled
    wyze._service.get_account_notification_status.assert_awaited_once_with()


@pytest.mark.asyncio
async def test_enable_notifications(mock_auth_lib):
    wyze = await Wyzeapy.create()
    await wyze.login("test@example.com", "key_id", "api_key", "password")
    wyze._service.set_push_info = AsyncMock()
    await wyze.enable_notifications()
    wyze._service.set_push_info.assert_called_once_with(True)


@pytest.mark.asyncio
async def test_disable_notifications(mock_auth_lib):
    wyze = await Wyzeapy.create()
    await wyze.login("test@example.com", "key_id", "api_key", "password")
    wyze._service.set_push_info = AsyncMock()
    await wyze.disable_notifications()
    wyze._service.set_push_info.assert_called_once_with(False)


@pytest.mark.asyncio
async def test_valid_login_success(mock_auth_lib):
    mock_auth_lib.should_refresh = False
    is_valid = await Wyzeapy.valid_login(
        "test@example.com", "password", "key_id", "api_key"
    )
    mock_auth_lib.get_token_with_username_password.assert_awaited_once_with(
        "test@example.com", "password", "key_id", "api_key"
    )
    assert is_valid is True


@pytest.mark.asyncio
async def test_valid_login_failure(mock_auth_lib):
    mock_auth_lib.should_refresh = True
    is_valid = await Wyzeapy.valid_login(
        "test@example.com", "password", "key_id", "api_key"
    )
    assert is_valid is False


@pytest.mark.asyncio
async def test_bulb_service(mock_auth_lib):
    wyze = await Wyzeapy.create()
    await wyze.login("test@example.com", "key_id", "api_key", "password")
    service = await wyze.bulb_service
    assert service is not None
    assert wyze._bulb_service is service  # Check lazy initialization


@pytest.mark.asyncio
async def test_switch_service(mock_auth_lib):
    wyze = await Wyzeapy.create()
    await wyze.login("test@example.com", "key_id", "api_key", "password")
    service = await wyze.switch_service
    assert service is not None
    assert wyze._switch_service is service


@pytest.mark.asyncio
async def test_camera_service(mock_auth_lib):
    wyze = await Wyzeapy.create()
    await wyze.login("test@example.com", "key_id", "api_key", "password")
    service = await wyze.camera_service
    assert service is not None
    assert wyze._camera_service is service


@pytest.mark.asyncio
async def test_thermostat_service(mock_auth_lib):
    wyze = await Wyzeapy.create()
    await wyze.login("test@example.com", "key_id", "api_key", "password")
    service = await wyze.thermostat_service
    assert service is not None
    assert wyze._thermostat_service is service


@pytest.mark.asyncio
async def test_air_purifier_service(mock_auth_lib):
    wyze = await Wyzeapy.create()
    await wyze.login("test@example.com", "key_id", "api_key", "password")
    service = await wyze.air_purifier_service
    assert service is not None
    assert wyze._air_purifier_service is service


@pytest.mark.asyncio
async def test_hms_service(mock_auth_lib):
    wyze = await Wyzeapy.create()
    await wyze.login("test@example.com", "key_id", "api_key", "password")
    service = await wyze.hms_service
    assert service is not None
    assert wyze._hms_service is service


@pytest.mark.asyncio
async def test_lock_service(mock_auth_lib):
    wyze = await Wyzeapy.create()
    await wyze.login("test@example.com", "key_id", "api_key", "password")
    service = await wyze.lock_service
    assert service is not None
    assert wyze._lock_service is service


@pytest.mark.asyncio
async def test_sensor_service(mock_auth_lib):
    wyze = await Wyzeapy.create()
    await wyze.login("test@example.com", "key_id", "api_key", "password")
    service = await wyze.sensor_service
    assert service is not None
    assert wyze._sensor_service is service


@pytest.mark.asyncio
async def test_wall_switch_service(mock_auth_lib):
    wyze = await Wyzeapy.create()
    await wyze.login("test@example.com", "key_id", "api_key", "password")
    service = await wyze.wall_switch_service
    assert service is not None
    assert wyze._wall_switch_service is service


@pytest.mark.asyncio
async def test_switch_usage_service(mock_auth_lib):
    wyze = await Wyzeapy.create()
    await wyze.login("test@example.com", "key_id", "api_key", "password")
    service = await wyze.switch_usage_service
    assert service is not None
    assert wyze._switch_usage_service is service
