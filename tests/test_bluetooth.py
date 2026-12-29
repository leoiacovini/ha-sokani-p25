"""Use HA's real Bluetooth manager; only the connection is simulated."""
from __future__ import annotations

from unittest.mock import patch

from bleak.backends.device import BLEDevice
from bleak.backends.scanner import AdvertisementData
from bluetooth_data_tools import monotonic_time_coarse

from homeassistant.components.bluetooth import (
    BluetoothServiceInfoBleak,
    async_get_advertisement_callback,
)

from custom_components.sokani_p25 import light

from .conftest import ADDRESS, ENTITY_ID, NAME, FakePanel


def advertisement() -> BluetoothServiceInfoBleak:
    return BluetoothServiceInfoBleak(
        name=NAME,
        address=ADDRESS,
        rssi=-60,
        manufacturer_data={},
        service_data={},
        service_uuids=[],
        source="local",
        device=BLEDevice(ADDRESS, NAME, {}),
        advertisement=AdvertisementData(NAME, {}, {}, [], None, -60, ()),
        connectable=True,
        time=monotonic_time_coarse(),
        tx_power=None,
        raw=None,
    )


async def test_entity_appears_when_panel_advertises(hass, entry):
    panel = FakePanel()
    with patch.object(light, "establish_connection", panel.connect):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)
        assert hass.states.get(ENTITY_ID).state == "unavailable"

        async_get_advertisement_callback(hass)(advertisement())
        await hass.async_block_till_done(wait_background_tasks=True)

        assert hass.states.get(ENTITY_ID).state == "on"
        assert not panel.is_connected
