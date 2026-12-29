"""Fixtures: a real Home Assistant and a simulated P25 panel."""
from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.sokani_p25 import light

ADDRESS = "AA:BB:CC:11:22:33"
NAME = "STP25-112233"
ENTITY_ID = "light.stp25_112233"


class FakePanel:
    """Reply like the panel in the BLE capture and record what was received."""

    def __init__(self) -> None:
        self.brightness = 15
        self.kelvin = 4400
        self.sent: list[str] = []
        self.mute: set[int] = set()  # opcodes that get no reply
        self.nack = False
        self.reachable = True
        self.is_connected = False
        self.connections = 0
        self.present = True
        self.advertisement_callback = None
        self.unavailable_callback = None
        self._notify = None

    async def read_gatt_char(self, _uuid):
        return b"\x00\x00"

    async def start_notify(self, _uuid, callback):
        self._notify = callback

    async def stop_notify(self, _uuid):
        pass

    async def disconnect(self):
        self.is_connected = False

    async def write_gatt_char(self, _uuid, data, response):
        assert response is False
        self.sent.append(data.hex())
        if data[1] not in self.mute:
            asyncio.get_running_loop().call_later(0.01, self._reply, bytes(data))

    def _reply(self, data: bytes) -> None:
        opcode = data[1]
        if opcode == 0x02:
            body = bytes([0x02, self.brightness, *self.kelvin.to_bytes(2, "big")])
            reply = b"\xfa" + body + sum(body).to_bytes(2, "big") + b"\x8a"
        elif opcode == 0x06:
            if not self.nack:
                self.brightness = data[5]
                self.kelvin = int.from_bytes(data[6:8], "big")
            reply = bytes.fromhex("fa0600068a" if self.nack else "fa0601078a")
        else:
            reply = bytes.fromhex(
                {
                    0x01: "fa01000000008107010000008a8a",
                    0x20: "fa20020af01f4006000000000000fed5",
                    0x05: "fa0501010f168a",
                }[opcode]
            )
        self._notify(0, bytearray(reply))

    async def connect(self, *_args, **_kwargs):
        if not self.reachable:
            raise TimeoutError("unreachable")
        self.is_connected = True
        self.connections += 1
        return self


@pytest.fixture(autouse=True)
def _custom_integrations(enable_custom_integrations, mock_bluetooth):
    yield


@pytest.fixture
def panel():
    fake = FakePanel()

    def register(_hass, callback, _matcher, _mode):
        fake.advertisement_callback = callback
        return lambda: None

    def track(_hass, callback, _address, connectable=True):
        fake.unavailable_callback = callback
        return lambda: None

    with (
        patch.object(light, "establish_connection", fake.connect),
        patch.object(light, "REPLY_TIMEOUT_SECONDS", 0.2),
        patch.object(
            light.bluetooth,
            "async_ble_device_from_address",
            lambda *_a, **_k: SimpleNamespace() if fake.present else None,
        ),
        patch.object(
            light.bluetooth,
            "async_address_present",
            lambda *_a, **_k: fake.present,
        ),
        patch.object(light.bluetooth, "async_register_callback", register),
        patch.object(light.bluetooth, "async_track_unavailable", track),
    ):
        yield fake


@pytest.fixture
def entry(hass):
    config_entry = MockConfigEntry(
        domain="sokani_p25",
        unique_id=ADDRESS,
        data={"address": ADDRESS, "name": NAME},
    )
    config_entry.add_to_hass(hass)
    return config_entry


@pytest.fixture
def setup(hass, entry, panel):
    """Load the integration and wait for the initial background read."""

    async def _setup():
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)

    return _setup
