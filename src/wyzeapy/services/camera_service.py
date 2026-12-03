#  Copyright (c) 2021. Mulliken, LLC - All Rights Reserved
#  You may use, distribute and modify this code under the terms
#  of the attached license. You should have received a copy of
#  the license with this file. If not, please write to:
#  katie@mulliken.net to receive a copy
import asyncio
import logging
import time
from threading import Thread
from typing import Any, List, Optional, Dict, Callable, Tuple

from aiohttp import ClientOSError, ContentTypeError

from ..exceptions import (
    AccessTokenError,
    RateLimitError,
    RefreshTokenError,
    UnknownApiError,
)
from .base_service import BaseService
from ..types import (
    Device,
    DeviceTypes,
    Event,
    PropertyIDs,
    DeviceMgmtToggleProps,
    ResponseCodes,
)
from ..utils import return_event_for_device, create_pid_pair

_LOGGER = logging.getLogger(__name__)

# NOTE: Make sure to also define props in devicemgmt_create_capabilities_payload()
DEVICEMGMT_API_MODELS = [
    "LD_CFP",
    "AN_RSCW",
    "GW_GC1",
    "HL_PAN4",  # Wyze Cam Pan v4
]  # Floodlight pro, battery cam pro, OG, and Pan v4 use a diffrent api (devicemgmt)

# Seconds given to a woken battery camera to reconnect before retrying
# a get_stream_info request that found it reported offline.
_CAMERA_WAKE_RETRY_DELAY = 5


class Camera(Device):
    def __init__(self, dictionary: Dict[Any, Any]):
        super().__init__(dictionary)

        self.last_event: Optional[Event] = None
        self.last_event_ts: int = int(time.time() * 1000)
        self.on: bool = True
        self.siren: bool = False
        self.floodlight: bool = False
        self.garage: bool = False
        self.motion: bool = False
        self.notify: bool = False


class CameraService(BaseService):
    _updater_thread: Optional[Thread] = None
    _subscribers: List[Tuple[Camera, Callable[[Camera], None]]] = []
    _worker_loop_interval = 5  # seconds between full passes

    async def update(self, camera: Camera, latest_events: Optional[List[Event]] = None):
        # Get updated device_params
        async with BaseService._update_lock:
            camera.device_params = await self.get_updated_params(camera.mac)

        # Get camera events, unless update_worker already fetched them
        if latest_events is None:
            response = await self._get_event_list(10)
            raw_events = response["data"]["event_list"]
            latest_events = [Event(raw_event) for raw_event in raw_events]

        if (event := return_event_for_device(camera, latest_events)) is not None:
            camera.last_event = event
            camera.last_event_ts = event.event_ts

        # Update camera state
        if camera.product_model in DEVICEMGMT_API_MODELS:  # New api
            state_response: Dict[str, Any] = await self._get_iot_prop_devicemgmt(camera)
            for propCategory in state_response["data"]["capabilities"]:
                if propCategory["name"] == "camera":
                    camera.motion = propCategory["properties"][
                        "motion-detect-recording"
                    ]
                if (
                    propCategory["name"] == "floodlight"
                    or propCategory["name"] == "spotlight"
                ):
                    camera.floodlight = propCategory["properties"]["on"]
                if propCategory["name"] == "siren":
                    camera.siren = propCategory["properties"]["state"]
                if propCategory["name"] == "iot-device":
                    camera.notify = propCategory["properties"]["push-switch"]
                    camera.on = propCategory["properties"]["iot-power"]
                    camera.available = propCategory["properties"]["iot-state"]

        else:  # All other cam types (old api?)
            state_response: List[
                Tuple[PropertyIDs, Any]
            ] = await self._get_property_list(camera)
            for property, value in state_response:
                if property is PropertyIDs.AVAILABLE:
                    camera.available = value == "1"
                if property is PropertyIDs.ON:
                    camera.on = value == "1"
                if property is PropertyIDs.CAMERA_SIREN:
                    camera.siren = value == "1"
                if property is PropertyIDs.ACCESSORY:
                    # Bulb Cam (HL_BC): '1' = ON, '2' = OFF
                    # Other cameras with accessories: same logic
                    camera.floodlight = value == "1"
                    if camera.device_params.get("dongle_product_model") == "HL_CGDC":
                        camera.garage = (
                            value == "1"
                        )  # 1 = open, 2 = closed by automation or smart platform (Alexa, Google Home, Rules), 0 = closed by app
                if property is PropertyIDs.NOTIFICATION:
                    camera.notify = value == "1"
                if property is PropertyIDs.MOTION_DETECTION:
                    camera.motion = value == "1"

        return camera

    async def register_for_updates(
        self, camera: Camera, callback: Callable[[Camera], None]
    ):
        loop = asyncio.get_event_loop()
        if not self._updater_thread:
            self._updater_thread = Thread(
                target=self.update_worker,
                args=[
                    loop,
                ],
                daemon=True,
            )
            self._updater_thread.start()

        self._subscribers.append((camera, callback))

    async def deregister_for_updates(self, camera: Camera):
        self._subscribers = [
            (cam, callback)
            for cam, callback in self._subscribers
            if cam.mac != camera.mac
        ]

    def update_worker(self, loop):
        # The worker can only schedule work on the loop that started it, so it
        # exits once that loop closes instead of failing on every call.
        while not loop.is_closed():
            if len(self._subscribers) < 1:
                time.sleep(0.1)
            else:
                try:
                    response = asyncio.run_coroutine_threadsafe(
                        self._get_event_list(10), loop
                    ).result()
                    raw_events = response["data"]["event_list"]
                    latest_events = [Event(raw_event) for raw_event in raw_events]
                except (RefreshTokenError, RateLimitError):
                    # Logged once by the auth lib; skip until it clears.
                    _LOGGER.debug("Skipping event list until Wyze accepts requests")
                    latest_events = []
                except (
                    UnknownApiError,
                    AccessTokenError,
                    ClientOSError,
                    ContentTypeError,
                ) as e:
                    _LOGGER.error(f"Failed to fetch shared event list: {e}")
                    latest_events = []
                except Exception:
                    # Anything else, such as a timeout, must not end the worker.
                    _LOGGER.exception("Unexpected error fetching the event list")
                    latest_events = []

                for camera, callback in self._subscribers:
                    try:
                        callback(
                            asyncio.run_coroutine_threadsafe(
                                self.update(camera, latest_events), loop
                            ).result()
                        )
                    except (RefreshTokenError, RateLimitError):
                        _LOGGER.debug("Skipping update until Wyze accepts requests")
                    except UnknownApiError as e:
                        _LOGGER.warning(
                            f"The update method detected an UnknownApiError: {e}"
                        )
                    except AccessTokenError as e:
                        _LOGGER.warning(
                            f"The update method failed to authenticate: {e}"
                        )
                    except ClientOSError as e:
                        _LOGGER.error(f"A network error was detected: {e}")
                    except ContentTypeError as e:
                        _LOGGER.error(f"Server returned unexpected ContentType: {e}")
                    except Exception:
                        # Anything else, such as a timeout, must not end the worker.
                        _LOGGER.exception("Unexpected error updating a camera")

                time.sleep(self._worker_loop_interval)

    async def get_cameras(self) -> List[Camera]:
        cameras = [
            device
            for device in await self._get_cached_devices()
            if device.type is DeviceTypes.CAMERA
        ]

        return [Camera(camera.raw_dict) for camera in cameras]

    async def turn_on(self, camera: Camera):
        if camera.product_model in DEVICEMGMT_API_MODELS:
            await self._run_action_devicemgmt(
                camera, "power", "wakeup"
            )  # Some camera models use a diffrent api
        else:
            await self._run_action(camera, "power_on")

    async def turn_off(self, camera: Camera):
        if camera.product_model in DEVICEMGMT_API_MODELS:
            await self._run_action_devicemgmt(
                camera, "power", "sleep"
            )  # Some camera models use a diffrent api
        else:
            await self._run_action(camera, "power_off")

    async def siren_on(self, camera: Camera):
        if camera.product_model in DEVICEMGMT_API_MODELS:
            await self._run_action_devicemgmt(
                camera, "siren", "siren-on"
            )  # Some camera models use a diffrent api
        else:
            await self._run_action(camera, "siren_on")

    async def siren_off(self, camera: Camera):
        if camera.product_model in DEVICEMGMT_API_MODELS:
            await self._run_action_devicemgmt(
                camera, "siren", "siren-off"
            )  # Some camera models use a diffrent api
        else:
            await self._run_action(camera, "siren_off")

    # Also controls lamp socket, BCP spotlight, and Bulb Cam light
    async def floodlight_on(self, camera: Camera):
        if camera.product_model in ("AN_RSCW", "HL_PAN4"):
            await self._run_action_devicemgmt(
                camera, "spotlight", "1"
            )  # Battery cam pro and Pan v4 have an integrated spotlight
        elif camera.product_model in DEVICEMGMT_API_MODELS:
            await self._run_action_devicemgmt(
                camera, "floodlight", "1"
            )  # Some camera models use a diffrent api
        elif camera.product_model == "HL_BC":
            # Bulb Cam uses run_action with floodlight_on action
            await self._run_action(camera, "floodlight_on")
        else:
            await self._set_property(camera, PropertyIDs.ACCESSORY.value, "1")

    # Also controls lamp socket, BCP spotlight, and Bulb Cam light
    async def floodlight_off(self, camera: Camera):
        if camera.product_model in ("AN_RSCW", "HL_PAN4"):
            await self._run_action_devicemgmt(
                camera, "spotlight", "0"
            )  # Battery cam pro and Pan v4 have an integrated spotlight
        elif camera.product_model in DEVICEMGMT_API_MODELS:
            await self._run_action_devicemgmt(
                camera, "floodlight", "0"
            )  # Some camera models use a diffrent api
        elif camera.product_model == "HL_BC":
            # Bulb Cam uses run_action with floodlight_off action
            await self._run_action(camera, "floodlight_off")
        else:
            await self._set_property(camera, PropertyIDs.ACCESSORY.value, "2")

    # Garage door trigger uses run action on all models
    async def garage_door_open(self, camera: Camera):
        await self._run_action(camera, "garage_door_trigger")

    async def garage_door_close(self, camera: Camera):
        await self._run_action(camera, "garage_door_trigger")

    async def turn_on_notifications(self, camera: Camera):
        if camera.product_model in DEVICEMGMT_API_MODELS:
            await self._set_toggle(
                camera, DeviceMgmtToggleProps.NOTIFICATION_TOGGLE.value, "1"
            )
        else:
            await self._set_property(camera, PropertyIDs.NOTIFICATION.value, "1")

    async def turn_off_notifications(self, camera: Camera):
        if camera.product_model in DEVICEMGMT_API_MODELS:
            await self._set_toggle(
                camera, DeviceMgmtToggleProps.NOTIFICATION_TOGGLE.value, "0"
            )
        else:
            await self._set_property(camera, PropertyIDs.NOTIFICATION.value, "0")

    # Both properties need to be set on newer cams, older cameras seem to only react
    # to the first property but it doesnt hurt to set both
    async def turn_on_motion_detection(self, camera: Camera):
        if camera.product_model in DEVICEMGMT_API_MODELS:
            await self._set_toggle(
                camera, DeviceMgmtToggleProps.EVENT_RECORDING_TOGGLE.value, "1"
            )
        elif camera.product_model in ["WVOD1", "HL_WCO2"]:
            await self._set_property_list(
                camera, [create_pid_pair(PropertyIDs.WCO_MOTION_DETECTION, "1")]
            )
        else:
            await self._set_property(camera, PropertyIDs.MOTION_DETECTION.value, "1")
            await self._set_property(
                camera, PropertyIDs.MOTION_DETECTION_TOGGLE.value, "1"
            )

    async def turn_off_motion_detection(self, camera: Camera):
        if camera.product_model in DEVICEMGMT_API_MODELS:
            await self._set_toggle(
                camera, DeviceMgmtToggleProps.EVENT_RECORDING_TOGGLE.value, "0"
            )
        elif camera.product_model in ["WVOD1", "HL_WCO2"]:
            await self._set_property_list(
                camera, [create_pid_pair(PropertyIDs.WCO_MOTION_DETECTION, "0")]
            )
        else:
            await self._set_property(camera, PropertyIDs.MOTION_DETECTION.value, "0")
            await self._set_property(
                camera, PropertyIDs.MOTION_DETECTION_TOGGLE.value, "0"
            )

    async def get_stream_info(self, camera: Camera, _retried: bool = False):
        data = await self._get_camera_stream(camera)
        if data.get("code") == ResponseCodes.DEVICE_OFFLINE.value:
            return await self._wake_and_retry_stream_info(camera, _retried)
        if "data" not in data or len(data["data"]) != 1:
            raise UnknownApiError("Unexpected response from get_stream_info")

        data = data["data"][0]
        if "property" not in data:
            raise UnknownApiError("Unexpected response from get_stream_info")
        properties = data["property"]
        if properties.get("iot-device::iot-state") != 1:
            return await self._wake_and_retry_stream_info(camera, _retried)
        # Some cameras no longer return iot-power from this endpoint. The
        # camera is streamable when it is online, so treat an omitted power
        # property as on instead of failing with KeyError.
        if properties.get("iot-device::iot-power", 1) != 1:
            raise UnknownApiError("Camera is off according to get_stream_info response")
        return data["params"]

    async def _wake_and_retry_stream_info(self, camera: Camera, already_retried: bool):
        # Battery-powered cameras (confirmed: ME_WCO3 "Cam Outdoor v3") sleep
        # between motion events to save power, and Wyze's cloud reports them
        # as offline while asleep. Wake the camera the same way the "Power"
        # switch does and retry once before giving up, so opening a live view
        # on a sleeping battery camera just takes a few seconds longer instead
        # of failing outright. This does not help a camera that is genuinely
        # unreachable (dead battery, out of range, removed from the account);
        # that still fails, just after the retry delay.
        if already_retried:
            raise UnknownApiError(
                "Camera is offline according to get_stream_info response"
            )
        try:
            await self.turn_on(camera)
        except Exception:
            _LOGGER.debug(
                "wyzeapy: wake attempt for camera %s raised an error; "
                "retrying get_stream_info anyway",
                camera.mac,
                exc_info=True,
            )
        await asyncio.sleep(_CAMERA_WAKE_RETRY_DELAY)
        return await self.get_stream_info(camera, _retried=True)
