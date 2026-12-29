"""Tests of the light entity through Home Assistant services."""
from __future__ import annotations

import asyncio
from unittest.mock import patch

import pytest
from pytest_homeassistant_custom_component.common import (
    async_fire_time_changed,
    mock_restore_cache_with_extra_data,
)

from homeassistant.core import State
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr
from homeassistant.util import dt as dt_util

from custom_components.sokani_p25 import light

from .conftest import ADDRESS, ENTITY_ID


async def call(hass, service, **data):
    await hass.services.async_call(
        "light", service, {"entity_id": ENTITY_ID, **data}, blocking=True
    )


def view(hass):
    state = hass.states.get(ENTITY_ID)
    attrs = state.attributes
    return state.state, attrs.get("brightness"), attrs.get("color_temp_kelvin")


def record_states(hass):
    """Every published change, including intermediate ones."""
    seen = []

    def listener(event):
        if event.data["entity_id"] == ENTITY_ID:
            new = event.data["new_state"]
            attrs = new.attributes
            seen.append(
                (new.state, attrs.get("brightness"), attrs.get("color_temp_kelvin"))
            )

    hass.bus.async_listen("state_changed", listener)
    return seen


async def test_setup_reads_state_releases_panel_and_registers_device(
    hass, setup, entry, panel
):
    await setup()

    assert view(hass) == ("on", 38, 4400)
    assert not panel.is_connected
    [device] = dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)
    assert device.identifiers == {("sokani_p25", ADDRESS)}
    assert (device.manufacturer, device.model) == ("Sokani", "P25")


async def test_command_publishes_only_the_requested_values(hass, setup, panel):
    panel.brightness, panel.kelvin = 0, 3000
    await setup()
    seen = record_states(hass)

    await call(hass, "turn_on", brightness=255, color_temp_kelvin=6000)
    await hass.async_block_till_done()

    assert (panel.brightness, panel.kelvin) == (100, 6000)
    assert seen == [("on", 255, 6000)]


async def test_command_bytes_match_the_app_capture(hass, setup, panel):
    await setup()
    panel.sent.clear()

    await call(hass, "turn_on")

    assert panel.sent[:6] == [
        "fa01018a",
        "fa01018a",
        "fa20208a",
        "fa05058a",
        "fa02028a",
        "fa060000000f113000568a",
    ]


async def test_off_then_on_restores_brightness(hass, setup, panel):
    await setup()
    await call(hass, "turn_on", brightness=128)
    await call(hass, "turn_off")
    assert panel.brightness == 0
    await call(hass, "turn_on")
    assert panel.brightness == 50


async def test_unspecified_value_comes_from_the_panel(hass, setup, panel):
    await setup()
    panel.kelvin = 5200  # changed outside Home Assistant

    await call(hass, "turn_on", brightness=255)

    assert (panel.brightness, panel.kelvin) == (100, 5200)


@pytest.mark.parametrize(
    ("fault", "key"),
    [
        ({"mute": {0x06}}, "no_ack"),
        ({"nack": True}, "rejected"),
        ({"reachable": False}, "connection_failed"),
        ({"present": False}, "not_found"),
    ],
)
async def test_failures_raise_and_keep_state(hass, setup, panel, fault, key):
    await setup()
    before = view(hass)
    for attribute, value in fault.items():
        setattr(panel, attribute, value)

    with pytest.raises(HomeAssistantError) as error:
        await call(hass, "turn_on", brightness=255, color_temp_kelvin=6000)

    assert error.value.translation_key == key
    assert view(hass) == before


async def test_session_survives_command_and_closes_when_idle(hass, setup, panel):
    await setup()
    with patch.object(light, "IDLE_DISCONNECT_SECONDS", 0.2):
        await call(hass, "turn_on", brightness=255)
        # HA's re-read after the service call must not drop the session
        assert panel.is_connected
        connections = panel.connections
        await call(hass, "turn_on", brightness=128)
        assert panel.connections == connections
        await asyncio.sleep(0.4)
    assert not panel.is_connected


async def test_poll_reads_and_releases_panel(hass, setup, panel):
    await setup()
    panel.brightness, panel.kelvin = 70, 5000

    async_fire_time_changed(hass, dt_util.utcnow() + light.SCAN_INTERVAL)
    await hass.async_block_till_done(wait_background_tasks=True)
    await asyncio.sleep(1.5)  # the handshake uses real delays
    await hass.async_block_till_done()

    assert view(hass) == ("on", 178, 5000)
    assert not panel.is_connected


async def test_availability_follows_advertisements(hass, setup, panel):
    await setup()

    panel.present = False
    panel.unavailable_callback(None)
    assert hass.states.get(ENTITY_ID).state == "unavailable"

    panel.present = True
    panel.brightness = 60
    panel.advertisement_callback(None, None)
    await asyncio.sleep(1.5)
    await hass.async_block_till_done()

    assert view(hass) == ("on", 153, 4400)


async def test_state_is_unknown_until_read(hass, setup, panel):
    panel.reachable = False
    await setup()

    assert hass.states.get(ENTITY_ID).state == "unknown"


async def test_last_state_survives_restart(hass, setup, panel):
    mock_restore_cache_with_extra_data(
        hass,
        [
            (
                State(ENTITY_ID, "off"),
                {
                    "is_on": False,
                    "brightness_pct": 0,
                    "last_brightness_pct": 80,
                    "color_temp_kelvin": 5600,
                },
            )
        ],
    )
    panel.reachable = False
    await setup()
    assert hass.states.get(ENTITY_ID).state == "off"

    panel.reachable = True
    panel.mute = {0x02}  # panel reports no state: the restored one applies
    await call(hass, "turn_on")

    assert (panel.brightness, panel.kelvin) == (80, 5600)


async def test_unload_closes_session(hass, setup, entry, panel):
    await setup()
    await call(hass, "turn_on", brightness=255)
    assert panel.is_connected

    assert await hass.config_entries.async_unload(entry.entry_id)

    assert not panel.is_connected
