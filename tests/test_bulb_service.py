import asyncio
import unittest
from typing import Any, cast
from unittest.mock import AsyncMock, MagicMock, patch

import aiohttp
from wyzeapy.services.bulb_service import (
    LOCAL_CONTROL_RETRY_DELAY,
    BulbService,
    Bulb,
)
from wyzeapy.types import DeviceTypes, PropertyIDs


class TestBulbService(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        mock_auth_lib = MagicMock()
        self.bulb_service = BulbService(auth_lib=mock_auth_lib)
        self.mock_get_property_list = AsyncMock()
        self.bulb_service._get_property_list = self.mock_get_property_list
        self.mock_get_updated_params = AsyncMock(return_value={})
        self.bulb_service.get_updated_params = self.mock_get_updated_params

    async def test_update_bulb_basic_properties(self):
        mock_bulb = Bulb(
            {
                "device_type": "Light",
                "product_model": "WLPA19",
                "mac": "TEST123",
                "raw_dict": {},
                "device_params": {"ip": "192.168.1.100"},
                "prop_map": {},
                "product_type": DeviceTypes.MESH_LIGHT.value,
            }
        )

        # Mock the property list response
        self.mock_get_property_list.return_value = [
            (PropertyIDs.BRIGHTNESS, "75"),
            (PropertyIDs.COLOR_TEMP, "4000"),
            (PropertyIDs.ON, "1"),
            (PropertyIDs.AVAILABLE, "1"),
        ]

        updated_bulb = await self.bulb_service.update(mock_bulb)

        self.assertEqual(updated_bulb.brightness, 75)
        self.assertEqual(updated_bulb.color_temp, 4000)
        self.assertTrue(updated_bulb.on)
        self.assertTrue(updated_bulb.available)

    async def test_update_bulb_lightstrip_properties(self):
        mock_bulb = Bulb(
            {
                "device_type": "Light",
                "product_model": "WLST19",
                "mac": "TEST456",
                "raw_dict": {},
                "device_params": {"ip": "192.168.1.101"},
                "prop_map": {},
                "product_type": DeviceTypes.LIGHTSTRIP.value,
            }
        )
        cast(Any, mock_bulb).product_type = DeviceTypes.LIGHTSTRIP

        # Mock the property list response with the corrected color format (no # symbol)
        self.mock_get_property_list.return_value = [
            (PropertyIDs.COLOR, "FF0000"),  # Removed the # symbol
            (PropertyIDs.COLOR_MODE, "1"),
            (PropertyIDs.LIGHTSTRIP_EFFECTS, "rainbow"),
            (PropertyIDs.LIGHTSTRIP_MUSIC_MODE, "1"),
            (PropertyIDs.ON, "1"),
            (PropertyIDs.AVAILABLE, "1"),
        ]

        updated_bulb = await self.bulb_service.update(mock_bulb)

        self.assertEqual(updated_bulb.color, "FF0000")
        self.assertEqual(updated_bulb.color_mode, "1")
        self.assertEqual(updated_bulb.effects, "rainbow")
        self.assertTrue(updated_bulb.music_mode)
        self.assertTrue(updated_bulb.on)
        self.assertTrue(updated_bulb.available)

    async def test_update_bulb_sun_match(self):
        mock_bulb = Bulb(
            {
                "device_type": "Light",
                "product_model": "WLPA19",
                "mac": "TEST789",
                "raw_dict": {},
                "device_params": {"ip": "192.168.1.102"},
                "prop_map": {},
                "product_type": DeviceTypes.MESH_LIGHT.value,
            }
        )

        # Mock the property list response
        self.mock_get_property_list.return_value = [
            (PropertyIDs.SUN_MATCH, "1"),
            (PropertyIDs.ON, "1"),
            (PropertyIDs.AVAILABLE, "1"),
        ]

        updated_bulb = await self.bulb_service.update(mock_bulb)

        self.assertTrue(updated_bulb.sun_match)
        self.assertTrue(updated_bulb.on)
        self.assertTrue(updated_bulb.available)

    async def test_update_bulb_invalid_color_temp(self):
        mock_bulb = Bulb(
            {
                "device_type": "Light",
                "product_model": "WLPA19",
                "mac": "TEST101",
                "raw_dict": {},
                "device_params": {"ip": "192.168.1.103"},
                "prop_map": {},
                "product_type": DeviceTypes.MESH_LIGHT.value,
            }
        )

        # Mock the property list response with invalid color temp
        self.mock_get_property_list.return_value = [
            (PropertyIDs.COLOR_TEMP, "invalid"),
            (PropertyIDs.ON, "1"),
        ]

        updated_bulb = await self.bulb_service.update(mock_bulb)

        # Should default to 2700K when invalid
        self.assertEqual(updated_bulb.color_temp, 2700)
        self.assertTrue(updated_bulb.on)

    async def test_get_bulbs(self):
        mock_device = MagicMock()
        mock_device.type = DeviceTypes.LIGHT
        mock_device.raw_dict = {
            "device_type": "Light",
            "product_model": "WLPA19",
            "device_params": {"ip": "192.168.1.104"},
            "prop_map": {},
            "product_type": DeviceTypes.MESH_LIGHT.value,
        }

        mock_get_object_list = AsyncMock(return_value=[mock_device])
        self.bulb_service.get_object_list = mock_get_object_list

        bulbs = await self.bulb_service.get_bulbs()

        self.assertEqual(len(bulbs), 1)
        self.assertIsInstance(bulbs[0], Bulb)
        mock_get_object_list.assert_awaited_once()

    def _mesh_bulb(self, product_type=DeviceTypes.MESH_LIGHT.value):
        return Bulb(
            {
                "product_model": "WLPA19C",
                "mac": "MESH1",
                "nickname": "Mesh",
                "enr": "0123456789abcdef",
                "device_params": {"ip": "192.168.1.10"},
                "product_type": product_type,
            }
        )

    def test_plain_bulb_has_no_color(self):
        self.assertIsNone(self._mesh_bulb(DeviceTypes.LIGHT.value).color)
        self.assertEqual(self._mesh_bulb().color, "000000")

    def test_cloud_fallback_expires(self):
        bulb = self._mesh_bulb()
        with patch("wyzeapy.services.bulb_service.time.time", return_value=1000.0):
            bulb.cloud_fallback = True
            self.assertTrue(bulb.cloud_fallback)
        with patch(
            "wyzeapy.services.bulb_service.time.time",
            return_value=1000.0 + LOCAL_CONTROL_RETRY_DELAY,
        ):
            self.assertFalse(bulb.cloud_fallback)

    async def test_update_picks_up_a_new_ip_and_retries_local_control(self):
        bulb = self._mesh_bulb()
        bulb.cloud_fallback = True
        self.mock_get_property_list.return_value = []

        self.mock_get_updated_params.return_value = {"ip": "192.168.1.10"}
        await self.bulb_service.update(bulb)
        self.assertTrue(bulb.cloud_fallback)  # Same address: keep using the cloud.

        self.mock_get_updated_params.return_value = {"ip": "192.168.1.20"}
        await self.bulb_service.update(bulb)
        self.assertEqual(bulb.ip, "192.168.1.20")
        self.assertFalse(bulb.cloud_fallback)

    async def test_update_keeps_the_ip_when_the_device_list_has_none(self):
        bulb = self._mesh_bulb()
        self.mock_get_property_list.return_value = []
        await self.bulb_service.update(bulb)
        self.assertEqual(bulb.ip, "192.168.1.10")

    async def test_local_command_timeout_falls_back_to_cloud(self):
        bulb = self._mesh_bulb()
        self.bulb_service._run_action_list = AsyncMock()
        session = MagicMock()
        # The bulb at the old address never answers.
        session.__aenter__.return_value = MagicMock(
            post=MagicMock(side_effect=asyncio.TimeoutError())
        )

        with patch(
            "wyzeapy.services.base_service.aiohttp.ClientSession",
            return_value=session,
        ) as mock_session:
            await self.bulb_service.turn_on(bulb, local_control=True)

        timeout = mock_session.call_args.kwargs["timeout"]
        self.assertIsInstance(timeout, aiohttp.ClientTimeout)
        self.assertLessEqual(timeout.total, 10)
        self.bulb_service._run_action_list.assert_awaited_once()
        self.assertTrue(bulb.cloud_fallback)
