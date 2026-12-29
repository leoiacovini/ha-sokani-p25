# Sokani P25 LED — Home Assistant Integration

A custom integration (**HACS** compatible) that controls **Sokani P25** LED panels (advertised over Bluetooth as `STP25-*`) directly from **Home Assistant** using local Bluetooth Low Energy (BLE) — no cloud and no extra hardware such as an ESP32 (Home Assistant Bluetooth proxies are also supported).

## Features

- **Automatic Bluetooth discovery:** Home Assistant recognizes panels with the `STP25-*` prefix automatically.
- **UI configuration (`config_flow`):** pick the device from a dropdown list under **Settings → Devices & services**, with no need to edit `configuration.yaml`.
- **Full CCT control:** brightness (0–100%) and color temperature (**2800K – 8000K**, rounded to multiples of **100K**).
- **Persistent session with idle timeout (`30s`):** runs the full handshake only once when the session opens and keeps the connection alive for 30 seconds after the last command, so follow-up adjustments are fast without permanently blocking the official app (`SS LED`).
- **Background connection at boot:** syncs the initial state in a background task, without delaying Home Assistant.
- **Real state readback (`async_update`):** queries the panel over BLE (`FA 02 02 8A`) every 120s to keep brightness and Kelvin in sync. A connection opened only for this read is closed right afterwards.
- **Availability and errors:** the entity becomes unavailable when the panel is no longer seen over Bluetooth, and failed commands raise an error in Home Assistant.
- **Restored state:** on/off, brightness and Kelvin survive restarts.
- **Concurrency protection (`asyncio.Lock`):** prevents simultaneous connection collisions in BlueZ (`Operation already in progress`).

---

## Repository Structure

```text
ha-sokani-p25/
├── hacs.json
├── LICENSE
├── README.md
├── docs/
│   └── ARCHITECTURE.md      # architecture and protocol
├── tests/                   # pytest (see docs/ARCHITECTURE.md)
├── requirements_test.txt
├── pytest.ini
└── custom_components/
    └── sokani_p25/
        ├── __init__.py
        ├── config_flow.py
        ├── light.py
        ├── manifest.json
        ├── strings.json
        └── translations/
            ├── en.json
            └── pt-BR.json
```

---

## Installation

### Option 1: Via HACS (Recommended)

1. In Home Assistant, open **HACS**.
2. Click the **3 dots** (top right corner) → **Custom repositories**.
3. Add `https://github.com/leoiacovini/ha-sokani-p25` and select the **Integration** category.
4. Search for **Sokani P25 LED**, click **Download** and restart **Home Assistant Core**.

### Option 2: Manual Installation

1. Copy the `custom_components/sokani_p25/` folder into the `/config/custom_components/` folder of your Home Assistant.
2. Restart **Home Assistant Core** (required on first install so that HA discovers the domain and installs `bleak-retry-connector`).

---

## Setup and Usage

1. **Close the official `SS LED` app** on your phone (the panel accepts only one active BLE connection at a time).
2. In Home Assistant, go to **Settings → Devices & services**.
3. If the `STP25-XXXXXX` discovery card already appears at the top, click **Configure**.
4. Otherwise, click **+ Add integration**, search for **Sokani P25 LED** and select your panel from the dropdown list.
5. The light entity (e.g. `light.stp25_112233`) is created and can be added to a dashboard or used in automations.

> **Note on On/Off:** the Sokani P25 has no separate power command over BLE — turning it off means sending **`0%` brightness**. The integration keeps the last non-zero brightness (`_last_brightness_pct`), including across restarts, so that turning the light back on from Home Assistant returns it to the previous level.

---

## BLE Protocol Technical Documentation

The Sokani P25 protocol was reverse engineered from captures of the ATT/HCI packets (send/receive) of the official **SS LED** iOS app (PacketLogger).

### GATT Identifiers

| Parameter | Value |
| :--- | :--- |
| **Advertised Name Prefix** | `STP25-` (e.g. `STP25-112233`) |
| **Primary Service** | `0000ffe0-0000-1000-8000-00805f9b34fb` (`FFE0`) |
| **Characteristic (Write / Notify)** | `0000ffe1-0000-1000-8000-00805f9b34fb` (`FFE1`, Handle `0x0010`) |
| **CCCD Descriptor (Notifications)** | Handle `0x0011` |
| **Write Type** | `Write Command` (`response=False`) |

### General Frame Structure

All packets sent and received follow this structure:

```text
[FA] [OPCODE] [PAYLOAD...] [CHECKSUM] [8A]
```

- **`FA`**: start byte.
- **`8A`**: end byte.
- **Checksum**: plain sum of all bytes between `FA` and the checksum, truncated to **8 bits** (`sum(bytes) & 0xFF`). In 11-byte frames (such as `FA 06`), 2 bytes are reserved for the checksum in big-endian format, but the most significant byte is always `0x00`.

### Required Initialization Sequence (Handshake)

Real-world tests in Home Assistant showed that the `STP25` firmware behaves as a **state machine**:
- It accepts read commands (`FA 02 02 8A`) right after connecting.
- However, to **accept write commands (`FA 06`)** and return an ACK (`FA 06 01 07 8A`), it requires the exact opening sequence of the official `SS LED` iOS app:

1. `Read Request` on the `FFE1` characteristic (`read_gatt_char`).
2. Enable **Notifications** (`start_notify`, Handle `0x0011`).
3. Send **`FA 01 01 8A`** (1st handshake) and wait ~0.8–1.0s.
4. Send **`FA 01 01 8A`** (2nd handshake).
5. Send **`FA 20 20 8A`** (read parameters/limits).
6. Send **`FA 05 05 8A`** (general status/mode).
7. Send **`FA 02 02 8A`** (read CCT state).
8. Only then does the panel accept **`FA 06 ...`**, replying with the ACK `FA 06 01 07 8A`.

*(Note: contrary to what one might expect, the panel returns the `FA 06 01 07 8A` ACK even when it receives a command with the **same** brightness and temperature already set.)*

### Mapped Commands

| Command (Send) | Response (Receive / Notify) | Description |
| :--- | :--- | :--- |
| `FA 01 01 8A` | `FA 01 00 00 00 00 81 07 01 00 00 00 8A 8A` | **Handshake / Device info** (sent twice when a session opens). |
| `FA 20 20 8A` | `FA 20 02 0A F0 1F 40 06 00 00 00 00 00 00 FE D5 00 00 00 00` | **Parameters / Limits** (`0A F0` = **2800K** min., `1F 40` = **8000K** max.). |
| `FA 05 05 8A` | `FA 05 01 01 0F 16 8A` | **General status / Mode** (current mode and brightness). |
| `FA 02 02 8A` | `FA 02 [BRI] [K_HI] [K_LO] 00 [CS] 8A` | **Read CCT state** (returns current brightness and Kelvin). |
| `FA 06 00 00 00 [BRI] [K_HI] [K_LO] 00 [CS] 8A` | `FA 06 01 07 8A` | **Set Brightness and Temperature** (`01` = ACK/OK). |

### Worked Example — `FA 06` Command (Set Brightness and Color)

For **15%** brightness (`0x0F`) and **4400K** (`0x1130`):

| Byte | Header | Opcode | Padding | Brightness | Color Temp. (K) | Checksum (8 bits) | Footer |
| :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| **Hex** | `FA` | `06` | `00 00 00` | `0F` | `11 30` | `00 56` | `8A` |

Checksum calculation:
```text
(0x06 + 0x00 + 0x00 + 0x00 + 0x0F + 0x11 + 0x30) & 0xFF = 0x56
```

### Worked Example — `FA 02` Response (Read State)

Response received: `FA 02 0F 11 30 00 52 8A`
- Brightness: `0x0F` = **15%**
- Temperature: `0x1130` = **4400K**
- Checksum: `(0x02 + 0x0F + 0x11 + 0x30) & 0xFF = 0x52`

---

## Architecture Decisions

1. **Persistent session with idle disconnect (`IDLE_DISCONNECT_SECONDS = 30.0`):**
   - Redoing the double handshake on every slider adjustment made the response very slow (~3–5s per command).
   - Keeping the connection open for 30s after the last use makes follow-up adjustments nearly instant (~50ms) and still releases Bluetooth automatically afterwards, so the `SS LED` app remains usable.

2. **Initial connection in the background (`async_added_to_hass` + `update_before_add=False`):**
   - Avoids the `Setup of light platform sokani_p25 is taking over 10 seconds` warning during Home Assistant boot, by running the handshake and the initial state read asynchronously.

3. **Serialization with `asyncio.Lock()` and `SCAN_INTERVAL = 120s`:**
   - Avoids `[org.bluez.Error.Failed] Operation already in progress` errors caused by concurrency between `async_update`, `async_turn_on` and `async_turn_off` in BlueZ.

4. **Exclusive use of `Write Command` (`response=False`):**
   - Mirrors exactly the behavior of the `SS LED` iOS app.

5. **Explicit rounding to multiples of `100K`:**
   - Both in `async_turn_on` and inside `build_cct_command`, the color temperature is clamped between `2800K` and `8000K` and rounded to `100K` steps.

6. **Discovery by `STP25-` prefix and `config_flow: true`:**
   - Avoids false positives from other generic BLE devices that also advertise the `FFE0` service.
   - Each panel is saved as an independent `ConfigEntry`, using the MAC address as its `unique_id`.

7. **Internationalization (`strings.json` + `translations/`):**
   - Includes native support for `pt-BR` and `en`, ready for publication on HACS.

---

## Troubleshooting / Debug

To see the packets sent, the parameters received in `kwargs` and the `Notify` responses in the Home Assistant log, add this to your `configuration.yaml`:

```yaml
logger:
  logs:
    custom_components.sokani_p25: debug
```

- **`[org.bluez.Error.Failed] br-connection-canceled` (interference/range):** move the adapter closer to the panel and, if you use a USB dongle, use a USB 2.0 extension cable to keep it away from USB 3.0 ports.
- **No ACK / Timeout:** make sure the `SS LED` app is fully closed on your phone (the panel accepts only one active connection at a time).
- **No panel found in the list:** check that the P25 is powered on and shows up in the advertisement monitor under **Settings → Devices & services → Bluetooth → Configure**.

---

## License

[MIT](LICENSE)
