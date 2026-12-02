import unittest
from unittest.mock import AsyncMock, MagicMock, patch
from wyzeapy.services.hms_service import HMSService, HMSMode
from wyzeapy.wyze_auth_lib import WyzeAuthLib


class TestHMSService(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.mock_auth_lib = MagicMock(spec=WyzeAuthLib)
        self.hms_service = await HMSService.create(self.mock_auth_lib)
        self.hms_service._get_plan_binding_list_by_user = AsyncMock()
        self.hms_service._monitoring_profile_state_status = AsyncMock()
        self.hms_service._monitoring_profile_active = AsyncMock()
        self.hms_service._disable_reme_alarm = AsyncMock()

    async def test_update_changing_mode(self):
        self.hms_service._monitoring_profile_state_status.return_value = {
            "message": "changing"
        }

        mode = await self.hms_service.update("test_hms_id")
        self.assertEqual(mode, HMSMode.CHANGING)

    async def test_update_disarmed_mode(self):
        self.hms_service._monitoring_profile_state_status.return_value = {
            "message": "disarm"
        }

        mode = await self.hms_service.update("test_hms_id")
        self.assertEqual(mode, HMSMode.DISARMED)

    async def test_update_away_mode(self):
        self.hms_service._monitoring_profile_state_status.return_value = {
            "message": "away"
        }

        mode = await self.hms_service.update("test_hms_id")
        self.assertEqual(mode, HMSMode.AWAY)

    async def test_update_home_mode(self):
        self.hms_service._monitoring_profile_state_status.return_value = {
            "message": "home"
        }

        mode = await self.hms_service.update("test_hms_id")
        self.assertEqual(mode, HMSMode.HOME)

    async def test_set_mode_disarmed(self):
        self.hms_service._hms_id = "test_hms_id"

        await self.hms_service.set_mode(HMSMode.DISARMED)

        self.hms_service._disable_reme_alarm.assert_awaited_with("test_hms_id")
        self.hms_service._monitoring_profile_active.assert_awaited_with(
            "test_hms_id", 0, 0
        )

    async def test_set_mode_away(self):
        self.hms_service._hms_id = "test_hms_id"

        await self.hms_service.set_mode(HMSMode.AWAY)

        self.hms_service._monitoring_profile_active.assert_awaited_with(
            "test_hms_id", 0, 1
        )

    async def test_set_mode_home(self):
        self.hms_service._hms_id = "test_hms_id"

        await self.hms_service.set_mode(HMSMode.HOME)

        self.hms_service._monitoring_profile_active.assert_awaited_with(
            "test_hms_id", 1, 0
        )

    async def test_get_hms_id_with_existing_id(self):
        self.hms_service._hms_id = "existing_hms_id"
        hms_id = await self.hms_service._get_hms_id()
        self.assertEqual(hms_id, "existing_hms_id")

    async def test_get_hms_id_with_no_hms(self):
        self.hms_service._hms_id = None
        self.hms_service._get_plan_binding_list_by_user.return_value = {"data": []}

        hms_id = await self.hms_service._get_hms_id()
        self.assertIsNone(hms_id)

    async def test_get_hms_id_finds_id(self):
        self.hms_service._hms_id = None
        self.hms_service._get_plan_binding_list_by_user.return_value = {
            "data": [{"deviceList": [{"device_id": "found_hms_id"}]}]
        }

        hms_id = await self.hms_service._get_hms_id()
        self.assertEqual(hms_id, "found_hms_id")
        self.assertEqual(self.hms_service._hms_id, "found_hms_id")


class TestHMSServiceHasHms(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.hms_service = HMSService(MagicMock(spec=WyzeAuthLib))
        self.mock_get_plan_binding_list_by_user = AsyncMock()
        self.hms_service._get_plan_binding_list_by_user = (
            self.mock_get_plan_binding_list_by_user
        )

    async def test_has_hms_looks_up_id_when_not_fetched(self):
        self.mock_get_plan_binding_list_by_user.return_value = {
            "data": [{"deviceList": [{"device_id": "found_hms_id"}]}]
        }

        self.assertTrue(await self.hms_service.has_hms)
        self.assertEqual(self.hms_service.hms_id, "found_hms_id")
        self.mock_get_plan_binding_list_by_user.assert_awaited_once()

    async def test_has_hms_false_without_hms_and_does_not_refetch(self):
        self.mock_get_plan_binding_list_by_user.return_value = {"data": []}

        self.assertFalse(await self.hms_service.has_hms)
        self.assertFalse(await self.hms_service.has_hms)
        self.mock_get_plan_binding_list_by_user.assert_awaited_once()

    async def test_has_hms_with_known_id_skips_lookup(self):
        self.hms_service._hms_id = "known_hms_id"

        self.assertTrue(await self.hms_service.has_hms)
        self.mock_get_plan_binding_list_by_user.assert_not_awaited()

    async def test_has_hms_after_create_without_hms_skips_lookup(self):
        mock_lookup = AsyncMock(return_value={"data": []})
        with patch.object(HMSService, "_get_plan_binding_list_by_user", mock_lookup):
            hms_service = await HMSService.create(MagicMock(spec=WyzeAuthLib))

            self.assertFalse(await hms_service.has_hms)

        mock_lookup.assert_awaited_once()


if __name__ == "__main__":
    unittest.main()
