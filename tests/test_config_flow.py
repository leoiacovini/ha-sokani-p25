"""Tests of the config flow and the discovery matcher."""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from homeassistant.components.bluetooth.match import ble_device_matches
from homeassistant.config_entries import SOURCE_BLUETOOTH, SOURCE_USER
from homeassistant.data_entry_flow import FlowResultType

from custom_components.sokani_p25 import config_flow

from .conftest import ADDRESS, NAME

MANIFEST = Path(__file__).parents[1] / "custom_components/sokani_p25/manifest.json"


def service_info(name=NAME):
    return SimpleNamespace(
        name=name,
        address=ADDRESS,
        connectable=True,
        service_uuids=["0000ffe0-0000-1000-8000-00805f9b34fb"],
        service_data={},
        manufacturer_data={},
    )


@pytest.fixture(autouse=True)
def _no_setup():
    with patch("custom_components.sokani_p25.async_setup_entry", return_value=True):
        yield


@pytest.mark.parametrize(("name", "expected"), [(NAME, True), ("HMSoft", False)])
def test_discovery_matches_by_name_only(name, expected):
    matchers = json.loads(MANIFEST.read_text())["bluetooth"]
    assert any(ble_device_matches(m, service_info(name)) for m in matchers) is expected


async def test_bluetooth_discovery(hass):
    result = await hass.config_entries.flow.async_init(
        "sokani_p25", context={"source": SOURCE_BLUETOOTH}, data=service_info()
    )
    assert result["step_id"] == "bluetooth_confirm"

    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {"address": ADDRESS, "name": NAME}


async def test_manual_setup(hass):
    with patch.object(
        config_flow,
        "async_discovered_service_info",
        return_value=[service_info(), service_info("HMSoft")],
    ):
        result = await hass.config_entries.flow.async_init(
            "sokani_p25", context={"source": SOURCE_USER}
        )
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"address": ADDRESS}
        )

    assert result["title"] == NAME


async def test_manual_setup_without_panels(hass):
    with patch.object(config_flow, "async_discovered_service_info", return_value=[]):
        result = await hass.config_entries.flow.async_init(
            "sokani_p25", context={"source": SOURCE_USER}
        )

    assert result["reason"] == "no_devices_found"


async def test_already_configured(hass, entry):
    result = await hass.config_entries.flow.async_init(
        "sokani_p25", context={"source": SOURCE_BLUETOOTH}, data=service_info()
    )

    assert result["reason"] == "already_configured"
