from asyncio import sleep
from dataclasses import dataclass, field
from heapq import heapify, heappush, heappop
from typing import Any
from math import ceil
from ..exceptions import RateLimitError, RefreshTokenError
from ..types import Device
import logging
import threading

"""
Asynchronous device update scheduling and management.

This module provides classes to schedule and execute periodic updates of
Wyze devices, ensuring rate limits and fair distribution of update calls.
"""

_LOGGER = logging.getLogger(__name__)

INTERVAL = 300
MAX_SLOTS = 225


@dataclass(order=True)
class DeviceUpdater(object):
    """Represents a scheduled update task for a single device.

    Attributes:
        service: The service instance responsible for updating the device.
        device: The Device object to be updated.
        update_in: Countdown ticks until the next update is due.
        updates_per_interval: Number of updates allowed per INTERVAL.
    """

    device: Device = field(compare=False)
    service: Any = field(compare=False)
    update_in: int  # Countdown ticks until this device should be updated
    updates_per_interval: int = field(compare=False)
    # Set by UpdateManager.del_updater so a removed updater is never re-queued.
    removed: bool = field(compare=False)

    def __init__(self, service, device: Device, update_interval: int):
        """
        This function initializes a DeviceUpdater object
        :param service: The WyzeApy service connected to a device
        :param device: A WyzeApy device that needs to be in the update que
        :param update_interval: How many seconds should be targeted between updates. **Note this value may shift based on 1 call per sec and load.
        """
        self.service = service
        self.device = device
        self.update_in = 0  # Always initialize at 0 so that we get the first update ASAP. The items will shift based on priority after this.
        self.updates_per_interval = ceil(INTERVAL / update_interval)
        self.removed = False

    async def update(self, mutex: threading.Lock):
        # We only want to update if the update_in counter is zero
        if self.update_in <= 0:
            _LOGGER.debug("Updating device: " + self.device.nickname)
            # Acquire the mutex before making the async call
            mutex.acquire()
            try:
                # Get the updated info for the device from Wyze's API
                self.device = await self.service.update(self.device)
                # Callback to provide the updated info to the subscriber
                self.device.callback_function(self.device)
            except RefreshTokenError:
                # The auth lib logs the rejection once and stops calling Wyze;
                # a traceback here on every pass would only flood the log.
                _LOGGER.debug("Skipping update until the user logs in again")
            except RateLimitError:
                # Logged once by the auth lib when the cooldown starts.
                _LOGGER.debug("Skipping update while Wyze is rate limiting")
            except Exception:
                _LOGGER.exception("Unknown error happened during updating device info")
            finally:
                # Release the mutex after the async call
                mutex.release()
            # Once it reaches zero and we update the device we want to reset the update_in counter
            self.update_in = ceil(INTERVAL / self.updates_per_interval)
        else:
            # Don't update and instead just reduce the counter by 1
            self.tick_tock()

    def tick_tock(self):
        # Every time we update a device we want to reduce the update_in counter so that it will get closer to updating
        if self.update_in > 0:
            self.update_in -= 1

    def delay(self):
        # This should be called to reduce the number of updates per interval so that new devices can be added into the queue fairly
        if self.updates_per_interval > 1:
            self.updates_per_interval -= 1


class UpdateManager:
    """Manager for scheduling and executing periodic device updates.

    Maintains a priority queue of DeviceUpdater instances and enforces rate
    limits and fair distribution of update calls across devices.
    """

    updaters = []
    mutex = threading.Lock()

    # Runs for the life of the event loop, one updater per second. It keeps
    # running while the queue is empty, because start_update_manager only
    # starts it once and devices can be registered again later.
    async def update_next(self):
        idle = False
        while True:
            if not self.updaters:
                if not idle:
                    _LOGGER.debug("No devices to update in queue")
                    idle = True
                await sleep(1)
                continue
            idle = False
            # First we get the next updater off the queue
            updater = heappop(self.updaters)
            # We then reduce the counter for all the other updaters
            self.tick_tock()
            # Then we update the target device
            await updater.update(
                self.mutex
            )  # It will only update if it is time for it to update. Otherwise it just reduces its update_in counter.
            # Then we put it back at the end of the queue, or the front again if
            # it wasn't ready to update. It may have been removed during the update.
            if not updater.removed:
                heappush(self.updaters, updater)
            await sleep(1)

    def filled_slots(self):
        # This just returns the number of available slots
        current_slots = 0
        for a_updater in self.updaters:
            current_slots += a_updater.updates_per_interval

        return current_slots

    def decrease_updates_per_interval(self):
        # This will add a delay for all devices so we can squeeze more in there
        for a_updater in self.updaters:
            a_updater.delay()

    def tick_tock(self):
        # This will reduce the update_in counter for all devices
        for a_updater in self.updaters:
            a_updater.tick_tock()

    def add_updater(self, updater: DeviceUpdater):
        if len(self.updaters) >= MAX_SLOTS:
            _LOGGER.exception("No more devices can be updated within the rate limit")
            raise Exception("No more devices can be updated within the rate limit")

        # When we add a new updater it has to fit within the max slots or we will not add it
        while (self.filled_slots() + updater.updates_per_interval) > MAX_SLOTS:
            _LOGGER.debug(
                "Reducing updates per interval to fit new device as slots are full: %s",
                self.filled_slots(),
            )
            # If we are overflowing the available slots we will reduce the frequency of updates evenly for all devices until we can fit in one more.
            self.decrease_updates_per_interval()
            updater.delay()

        # Once it fits we will add the new updater to the queue
        heappush(self.updaters, updater)

    def del_updater(self, updater: DeviceUpdater):
        # Match by identity: DeviceUpdater equality only compares update_in,
        # so == would match other devices with the same countdown.
        updater.removed = True
        self.updaters[:] = [queued for queued in self.updaters if queued is not updater]
        heapify(self.updaters)
        _LOGGER.debug("Removing device from update queue")
