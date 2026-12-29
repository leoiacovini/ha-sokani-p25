"""BLE light entity for the Sokani P25 LED panel."""
from __future__ import annotations

import asyncio
from contextlib import suppress
from datetime import timedelta
import logging
from typing import Any

from bleak import BleakClient
from bleak_retry_connector import establish_connection

from homeassistant.components import bluetooth
from homeassistant.components.light import (
    ATTR_BRIGHTNESS,
    ATTR_COLOR_TEMP_KELVIN,
    ColorMode,
    LightEntity,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_ADDRESS, CONF_NAME
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.device_registry import CONNECTION_BLUETOOTH, DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.restore_state import RestoredExtraData, RestoreEntity

from . import DOMAIN

_LOGGER = logging.getLogger(__name__)

# Infrequent polling, so it does not compete with dashboard use
SCAN_INTERVAL = timedelta(seconds=120)

CHAR_UUID = "0000ffe1-0000-1000-8000-00805f9b34fb"

CMD_HANDSHAKE = b"\xfa\x01\x01\x8a"
CMD_PARAMS = b"\xfa\x20\x20\x8a"
CMD_STATUS = b"\xfa\x05\x05\x8a"
CMD_GET_CCT = b"\xfa\x02\x02\x8a"

MIN_KELVIN = 2800
MAX_KELVIN = 8000
IDLE_DISCONNECT_SECONDS = 30.0
REPLY_TIMEOUT_SECONDS = 2.0


def build_cct_command(brightness_pct: int, kelvin: int) -> bytes:
    """Build the 11-byte BLE frame for the Sokani P25."""
    brightness_pct = max(0, min(100, int(brightness_pct)))
    # Enforce exact multiples of 100K within the P25 range
    kelvin = int(round(kelvin / 100) * 100)
    kelvin = max(MIN_KELVIN, min(MAX_KELVIN, kelvin))
    k_hi, k_lo = kelvin.to_bytes(2, "big")
    payload = bytes([0x06, 0x00, 0x00, 0x00, brightness_pct, k_hi, k_lo])
    checksum = bytes([0x00, sum(payload) & 0xFF])
    return b"\xfa" + payload + checksum + b"\x8a"


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the entity from the config entry."""
    address = entry.data[CONF_ADDRESS]
    name = entry.data.get(CONF_NAME, "Sokani P25")
    async_add_entities(
        [SokaniP25Light(entry, name=name, address=address)],
        update_before_add=False,
    )


class SokaniP25Light(LightEntity, RestoreEntity):
    """Representation of a Sokani P25 LED panel."""

    _attr_has_entity_name = True
    _attr_name = None  # main entity: takes the device name
    _attr_supported_color_modes = {ColorMode.COLOR_TEMP}
    _attr_color_mode = ColorMode.COLOR_TEMP
    _attr_min_color_temp_kelvin = MIN_KELVIN
    _attr_max_color_temp_kelvin = MAX_KELVIN

    def __init__(self, entry: ConfigEntry, name: str, address: str) -> None:
        self._entry = entry
        self._address = address
        self._device_name = name
        self._attr_unique_id = f"sokani_p25_{address.replace(':', '').lower()}"
        self._attr_device_info = DeviceInfo(
            connections={(CONNECTION_BLUETOOTH, address)},
            identifiers={(DOMAIN, address)},
            name=name,
            manufacturer="Sokani",
            model="P25",
        )

        self._lock = asyncio.Lock()
        self._client: BleakClient | None = None
        self._startup_task: asyncio.Task | None = None
        self._disconnect_task: asyncio.Task | None = None

        self._reply_event = asyncio.Event()
        self._expected_opcode: int | None = None
        self._ack_ok = False

        # None = not known yet (nothing restored or read from the panel)
        self._is_on: bool | None = None
        self._brightness_pct = 15
        self._last_brightness_pct = 15
        self._color_temp_kelvin = 4400

    async def async_added_to_hass(self) -> None:
        """Restore the last state and start tracking the panel."""
        await super().async_added_to_hass()

        if (data := await self.async_get_last_extra_data()) is not None:
            saved = data.as_dict()
            self._is_on = saved.get("is_on")
            self._brightness_pct = saved.get("brightness_pct", 15)
            self._last_brightness_pct = saved.get("last_brightness_pct", 15)
            self._color_temp_kelvin = saved.get("color_temp_kelvin", 4400)

        self._attr_available = bluetooth.async_address_present(
            self.hass, self._address, connectable=True
        )
        self.async_on_remove(
            bluetooth.async_track_unavailable(
                self.hass,
                self._async_on_unavailable,
                self._address,
                connectable=True,
            )
        )
        self.async_on_remove(
            bluetooth.async_register_callback(
                self.hass,
                self._async_on_advertisement,
                bluetooth.BluetoothCallbackMatcher(
                    address=self._address, connectable=True
                ),
                bluetooth.BluetoothScanningMode.PASSIVE,
            )
        )

        # Background task: Home Assistant does not wait for it to finish booting
        self._startup_task = self._entry.async_create_background_task(
            self.hass, self._async_startup(), f"{DOMAIN} startup {self._address}"
        )

    async def _async_startup(self) -> None:
        """Read the initial state from the panel."""
        await self._refresh()
        self.async_write_ha_state()

    @callback
    def _async_on_advertisement(
        self,
        service_info: bluetooth.BluetoothServiceInfoBleak,
        change: bluetooth.BluetoothChange,
    ) -> None:
        if self._attr_available:
            return
        _LOGGER.info("%s is visible over Bluetooth again", self._address)
        self._attr_available = True
        self.async_write_ha_state()
        self.async_schedule_update_ha_state(True)

    @callback
    def _async_on_unavailable(
        self, service_info: bluetooth.BluetoothServiceInfoBleak
    ) -> None:
        _LOGGER.info("%s is no longer visible over Bluetooth", self._address)
        self._attr_available = False
        self.async_write_ha_state()

    @property
    def extra_restore_state_data(self) -> RestoredExtraData:
        return RestoredExtraData(
            {
                "is_on": self._is_on,
                "brightness_pct": self._brightness_pct,
                "last_brightness_pct": self._last_brightness_pct,
                "color_temp_kelvin": self._color_temp_kelvin,
            }
        )

    @property
    def is_on(self) -> bool | None:
        return self._is_on

    @property
    def brightness(self) -> int:
        return int(self._brightness_pct * 255 / 100)

    @property
    def color_temp_kelvin(self) -> int:
        return self._color_temp_kelvin

    def _handle_notify(self, _sender: int, data: bytearray) -> None:
        """Handle every notification received on FFE1."""
        _LOGGER.debug("Notification from %s: %s", self._address, data.hex())
        if len(data) < 3 or data[0] != 0xFA:
            return

        opcode = data[1]
        if opcode == 0x06:
            self._ack_ok = data[2] == 0x01
        elif opcode == 0x02:
            if len(data) != 8:
                return
            bri = data[2]
            kelvin = int.from_bytes(data[3:5], "big")
            self._brightness_pct = bri
            self._is_on = bri > 0
            if bri > 0:
                self._last_brightness_pct = bri
            if MIN_KELVIN <= kelvin <= MAX_KELVIN:
                self._color_temp_kelvin = kelvin

        if opcode == self._expected_opcode:
            self._reply_event.set()

    async def _request(self, client: BleakClient, frame: bytes) -> bool:
        """Send a frame and wait for the notification with the same opcode.

        Return False if the panel does not reply in time.
        """
        self._expected_opcode = frame[1]
        self._reply_event.clear()
        await client.write_gatt_char(CHAR_UUID, frame, response=False)
        try:
            await asyncio.wait_for(
                self._reply_event.wait(), timeout=REPLY_TIMEOUT_SECONDS
            )
        except asyncio.TimeoutError:
            return False
        return True

    def _error(self, key: str) -> HomeAssistantError:
        """Translated error, shown to whoever called the service."""
        return HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key=key,
            translation_placeholders={"name": self._device_name},
        )

    def _schedule_disconnect(self) -> None:
        """Schedule an automatic disconnect after 30s of inactivity."""
        if self._disconnect_task and not self._disconnect_task.done():
            self._disconnect_task.cancel()
        self._disconnect_task = asyncio.create_task(self._idle_disconnect())

    async def _idle_disconnect(self) -> None:
        try:
            await asyncio.sleep(IDLE_DISCONNECT_SECONDS)
            async with self._lock:
                await self._disconnect_locked()
        except asyncio.CancelledError:
            pass

    async def _disconnect_locked(self) -> None:
        client = self._client
        self._client = None
        if client and client.is_connected:
            with suppress(Exception):
                await client.stop_notify(CHAR_UUID)
            with suppress(Exception):
                await client.disconnect()
            _LOGGER.debug("Disconnected from %s", self._address)

    async def _ensure_connected_locked(self) -> BleakClient:
        """Reuse the open session, or open and handshake a new one."""
        if self._client and self._client.is_connected:
            return self._client

        await self._disconnect_locked()

        ble_device = bluetooth.async_ble_device_from_address(
            self.hass, self._address, connectable=True
        )
        if not ble_device:
            raise self._error("not_found")

        try:
            client = await establish_connection(
                BleakClient, ble_device, self._device_name
            )
            try:
                await self._handshake(client)
            except BaseException:
                # Includes cancellation: do not leave the connection open behind
                with suppress(Exception):
                    await client.disconnect()
                raise
        except Exception as err:
            raise self._error("connection_failed") from err

        self._client = client
        return client

    async def _handshake(self, client: BleakClient) -> None:
        """The official app's opening sequence, run once per session."""
        with suppress(Exception):
            await client.read_gatt_char(CHAR_UUID)

        await client.start_notify(CHAR_UUID, self._handle_notify)
        await asyncio.sleep(0.3)

        # Like the app, send each command only after the previous one is answered;
        # a missing reply does not abort the session.
        await self._request(client, CMD_HANDSHAKE)
        await asyncio.sleep(0.8)
        for cmd in (CMD_HANDSHAKE, CMD_PARAMS, CMD_STATUS, CMD_GET_CCT):
            if not await self._request(client, cmd):
                _LOGGER.debug("No reply to %s during handshake", cmd.hex())

    async def _send_command(
        self, brightness_pct: int | None, kelvin: int | None
    ) -> None:
        """Send a CCT command; the entity state only changes after the ACK.

        ``None`` keeps the current value, resolved after the handshake so that
        the state just read from the panel is used.
        """
        async with self._lock:
            client = await self._ensure_connected_locked()

            if brightness_pct is None:
                brightness_pct = (
                    self._brightness_pct or self._last_brightness_pct or 100
                )
            if kelvin is None:
                kelvin = self._color_temp_kelvin

            payload = build_cct_command(brightness_pct, kelvin)
            self._ack_ok = False
            _LOGGER.debug(
                "Sending CCT (bri=%d%%, kelvin=%dK): %s",
                brightness_pct,
                kelvin,
                payload.hex(),
            )
            try:
                replied = await self._request(client, payload)
            except Exception as err:
                await self._disconnect_locked()
                raise self._error("command_failed") from err
            if not replied:
                await self._disconnect_locked()
                raise self._error("no_ack")

            self._schedule_disconnect()
            if not self._ack_ok:
                raise self._error("rejected")

            self._brightness_pct = brightness_pct
            self._color_temp_kelvin = kelvin
            self._is_on = brightness_pct > 0
            if brightness_pct > 0:
                self._last_brightness_pct = brightness_pct
            self.async_write_ha_state()

    async def _refresh(self) -> None:
        """Read the panel state without holding a connection just for that."""
        async with self._lock:
            try:
                client = await self._ensure_connected_locked()
                if not await self._request(client, CMD_GET_CCT):
                    _LOGGER.debug("Timed out reading state from %s", self._address)
            except Exception as err:
                _LOGGER.debug(
                    "Error reading state from %s: %s",
                    self._address,
                    err.__cause__ or err,
                )
                await self._disconnect_locked()
                return

            # A pending timer means the session belongs to a recent command;
            # without one, free the panel for the official app right away.
            if self._disconnect_task is None or self._disconnect_task.done():
                await self._disconnect_locked()

    async def async_update(self) -> None:
        """Read the panel's actual state with FA 02 02 8A."""
        if self._lock.locked() or not self.available:
            return
        await self._refresh()

    async def async_turn_on(self, **kwargs: Any) -> None:
        _LOGGER.debug("async_turn_on kwargs: %s", kwargs)
        brightness_pct: int | None = None
        kelvin: int | None = None

        if ATTR_BRIGHTNESS in kwargs:
            brightness_pct = max(1, round(kwargs[ATTR_BRIGHTNESS] * 100 / 255))

        if ATTR_COLOR_TEMP_KELVIN in kwargs:
            raw_k = kwargs[ATTR_COLOR_TEMP_KELVIN]
            kelvin = max(MIN_KELVIN, min(MAX_KELVIN, int(round(raw_k / 100) * 100)))

        await self._send_command(brightness_pct, kelvin)

    async def async_turn_off(self, **kwargs: Any) -> None:
        _LOGGER.debug("async_turn_off called")
        await self._send_command(0, None)

    async def async_will_remove_from_hass(self) -> None:
        """Clean up the BLE connection when the entity is removed."""
        if self._startup_task and not self._startup_task.done():
            self._startup_task.cancel()
        if self._disconnect_task and not self._disconnect_task.done():
            self._disconnect_task.cancel()
        async with self._lock:
            await self._disconnect_locked()
