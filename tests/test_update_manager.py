import unittest
from unittest.mock import AsyncMock, MagicMock, patch
from wyzeapy.exceptions import RateLimitError, RefreshTokenError
from wyzeapy.services.update_manager import DeviceUpdater, UpdateManager, MAX_SLOTS
from wyzeapy.types import Device


class TestDeviceUpdater(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.mock_service = MagicMock()
        self.mock_device = MagicMock(spec=Device)
        self.mock_device.nickname = "TestDevice"
        self.mock_device.callback_function = MagicMock()

    def test_init(self):
        updater = DeviceUpdater(self.mock_service, self.mock_device, 60)
        self.assertEqual(updater.service, self.mock_service)
        self.assertEqual(updater.device, self.mock_device)
        self.assertEqual(updater.update_in, 0)
        self.assertEqual(updater.updates_per_interval, 5)  # ceil(300/60)

    async def test_update_when_ready(self):
        updater = DeviceUpdater(self.mock_service, self.mock_device, 60)
        updater.update_in = 0
        self.mock_service.update = AsyncMock(return_value=self.mock_device)
        mock_mutex = MagicMock()
        mock_mutex.acquire = MagicMock()
        mock_mutex.release = MagicMock()

        await updater.update(mock_mutex)

        self.mock_service.update.assert_awaited_once_with(self.mock_device)
        self.mock_device.callback_function.assert_called_once_with(self.mock_device)
        mock_mutex.acquire.assert_called_once()
        mock_mutex.release.assert_called_once()
        self.assertEqual(
            updater.update_in, 60
        )  # Reset to ceil(INTERVAL / updates_per_interval)

    async def test_update_rejected_refresh_token_logs_no_traceback(self):
        updater = DeviceUpdater(self.mock_service, self.mock_device, 60)
        self.mock_service.update = AsyncMock(side_effect=RefreshTokenError("2002"))
        mock_mutex = MagicMock()

        with self.assertNoLogs("wyzeapy.services.update_manager", level="ERROR"):
            await updater.update(mock_mutex)

        self.mock_device.callback_function.assert_not_called()
        mock_mutex.release.assert_called_once()
        self.assertEqual(updater.update_in, 60)

    async def test_update_rate_limited_logs_no_traceback(self):
        updater = DeviceUpdater(self.mock_service, self.mock_device, 60)
        self.mock_service.update = AsyncMock(side_effect=RateLimitError("429"))
        mock_mutex = MagicMock()

        with self.assertNoLogs("wyzeapy.services.update_manager", level="ERROR"):
            await updater.update(mock_mutex)

        self.mock_device.callback_function.assert_not_called()
        mock_mutex.release.assert_called_once()
        self.assertEqual(updater.update_in, 60)

    async def test_update_when_not_ready(self):
        updater = DeviceUpdater(self.mock_service, self.mock_device, 60)
        updater.update_in = 3
        self.mock_service.update = AsyncMock()
        mock_mutex = MagicMock()
        mock_mutex.acquire = MagicMock()
        mock_mutex.release = MagicMock()

        await updater.update(mock_mutex)

        self.mock_service.update.assert_not_awaited()
        self.mock_device.callback_function.assert_not_called()
        mock_mutex.acquire.assert_not_called()
        mock_mutex.release.assert_not_called()
        self.assertEqual(updater.update_in, 2)  # update_in reduced by 1

    async def test_update_exception_handling(self):
        updater = DeviceUpdater(self.mock_service, self.mock_device, 60)
        updater.update_in = 0
        self.mock_service.update = AsyncMock(side_effect=Exception("Test Exception"))
        mock_mutex = MagicMock()
        mock_mutex.acquire = MagicMock()
        mock_mutex.release = MagicMock()

        await updater.update(mock_mutex)

        self.mock_service.update.assert_awaited_once_with(self.mock_device)
        self.mock_device.callback_function.assert_not_called()
        mock_mutex.acquire.assert_called_once()
        mock_mutex.release.assert_called_once()
        self.assertEqual(updater.update_in, 60)  # Still resets update_in

    def test_tick_tock(self):
        updater = DeviceUpdater(self.mock_service, self.mock_device, 60)
        updater.update_in = 5
        updater.tick_tock()
        self.assertEqual(updater.update_in, 4)

        updater.update_in = 0
        updater.tick_tock()
        self.assertEqual(updater.update_in, 0)  # Should not go below 0

    def test_delay(self):
        updater = DeviceUpdater(self.mock_service, self.mock_device, 60)
        updater.updates_per_interval = 5
        updater.delay()
        self.assertEqual(updater.updates_per_interval, 4)

        updater.updates_per_interval = 1
        updater.delay()
        self.assertEqual(updater.updates_per_interval, 1)  # Should not go below 1


class TestUpdateManager(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        # Reset the class-level attributes before each test
        UpdateManager.updaters = []
        self.update_manager = UpdateManager()
        # For logging assertions
        import logging

        self.caplog = logging.getLogger("wyzeapy.services.update_manager")
        self.caplog.setLevel(logging.DEBUG)

    def make_updater(self):
        service = MagicMock()
        device = MagicMock()
        service.update = AsyncMock(return_value=device)
        return DeviceUpdater(service, device, 60)

    async def run_passes(self, passes, between=None):
        """Run update_next for a number of one-second passes, then stop it."""
        calls = 0

        async def fake_sleep(_):
            nonlocal calls
            calls += 1
            if between is not None:
                between(calls)
            if calls >= passes:
                raise StopAsyncIteration

        with patch("wyzeapy.services.update_manager.sleep", side_effect=fake_sleep):
            with self.assertRaises(StopAsyncIteration):
                await self.update_manager.update_next()

    async def test_update_next_no_updaters(self):
        with self.assertLogs("wyzeapy.services.update_manager", level="DEBUG") as cm:
            await self.run_passes(3)
        # Logged once when the queue empties, not on every idle pass.
        self.assertEqual(
            [line for line in cm.output if "No devices to update" in line],
            ["DEBUG:wyzeapy.services.update_manager:No devices to update in queue"],
        )

    async def test_update_next_survives_removing_every_device(self):
        first, second = self.make_updater(), self.make_updater()
        self.update_manager.add_updater(first)
        self.update_manager.add_updater(second)
        self.update_manager.del_updater(first)
        self.update_manager.del_updater(second)
        later = self.make_updater()

        def register_again(calls):
            # A reload registers new devices after the old ones are removed.
            if calls == 2:
                self.update_manager.add_updater(later)

        await self.run_passes(4, register_again)

        later.service.update.assert_awaited_once()
        first.service.update.assert_not_awaited()
        second.service.update.assert_not_awaited()

    def test_del_updater_removes_only_that_updater(self):
        kept, removed = self.make_updater(), self.make_updater()
        # Both have update_in == 0, so they compare equal.
        self.assertEqual(kept, removed)
        self.update_manager.add_updater(kept)
        self.update_manager.add_updater(removed)

        self.update_manager.del_updater(removed)

        self.assertEqual(len(self.update_manager.updaters), 1)
        self.assertIs(self.update_manager.updaters[0], kept)

    async def test_updater_removed_during_its_update_is_not_requeued(self):
        updater = self.make_updater()
        self.update_manager.add_updater(updater)

        async def update_then_unregister(device):
            self.update_manager.del_updater(updater)
            return device

        updater.service.update = AsyncMock(side_effect=update_then_unregister)

        await self.run_passes(1)

        self.assertEqual(self.update_manager.updaters, [])

    def test_filled_slots(self):
        updater1 = DeviceUpdater(
            MagicMock(), MagicMock(), 60
        )  # updates_per_interval = 5
        updater2 = DeviceUpdater(
            MagicMock(), MagicMock(), 150
        )  # updates_per_interval = 2
        self.update_manager.updaters.extend([updater1, updater2])
        self.assertEqual(self.update_manager.filled_slots(), 7)

    def test_decrease_updates_per_interval(self):
        updater1 = DeviceUpdater(
            MagicMock(), MagicMock(), 60
        )  # updates_per_interval = 5
        updater2 = DeviceUpdater(
            MagicMock(), MagicMock(), 150
        )  # updates_per_interval = 2
        self.update_manager.updaters.extend([updater1, updater2])

        self.update_manager.decrease_updates_per_interval()
        self.assertEqual(updater1.updates_per_interval, 4)
        self.assertEqual(updater2.updates_per_interval, 1)

    def test_tick_tock_manager(self):
        updater1 = DeviceUpdater(MagicMock(), MagicMock(), 60)
        updater1.update_in = 5
        updater2 = DeviceUpdater(MagicMock(), MagicMock(), 150)
        updater2.update_in = 2
        self.update_manager.updaters.extend([updater1, updater2])

        self.update_manager.tick_tock()
        self.assertEqual(updater1.update_in, 4)
        self.assertEqual(updater2.update_in, 1)

    def test_add_updater_success(self):
        updater = DeviceUpdater(
            MagicMock(), MagicMock(), 60
        )  # updates_per_interval = 5
        self.update_manager.add_updater(updater)
        self.assertIn(updater, self.update_manager.updaters)
        self.assertEqual(self.update_manager.filled_slots(), 5)

    def test_add_updater_exceeds_max_slots(self):
        # Directly set updaters to exceed MAX_SLOTS
        UpdateManager.updaters = [MagicMock()] * (MAX_SLOTS + 1)

        new_updater = DeviceUpdater(
            MagicMock(), MagicMock(), 1
        )  # updates_per_interval = 300

        with self.assertRaises(Exception) as cm:
            self.update_manager.add_updater(new_updater)
        self.assertIn(
            "No more devices can be updated within the rate limit", str(cm.exception)
        )

    def test_add_updater_reduces_frequency(self):
        # Add updaters that will cause overflow, forcing frequency reduction
        updater1 = DeviceUpdater(MagicMock(), MagicMock(), 1)  # 300 updates/interval
        updater2 = DeviceUpdater(MagicMock(), MagicMock(), 1)  # 300 updates/interval
        updater3 = DeviceUpdater(MagicMock(), MagicMock(), 1)  # 300 updates/interval

        # Set MAX_SLOTS to a small number for easier testing of overflow
        with patch("wyzeapy.services.update_manager.MAX_SLOTS", 500):
            self.update_manager.add_updater(updater1)
            self.update_manager.add_updater(updater2)
            self.update_manager.add_updater(updater3)

            # Check that updates_per_interval has been reduced for existing updaters
            self.assertLess(updater1.updates_per_interval, 300)
            self.assertLess(updater2.updates_per_interval, 300)
            self.assertLess(updater3.updates_per_interval, 300)

    def test_del_updater(self):
        updater = DeviceUpdater(MagicMock(), MagicMock(), 60)
        self.update_manager.updaters.append(updater)
        self.assertIn(updater, self.update_manager.updaters)

        with self.assertLogs("wyzeapy.services.update_manager", level="DEBUG") as cm:
            self.update_manager.del_updater(updater)
            self.assertIn("Removing device from update queue", cm.output[0])
        self.assertNotIn(updater, self.update_manager.updaters)
        self.assertTrue(updater.removed)
