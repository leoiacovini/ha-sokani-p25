# Architecture and BLE protocol

Home Assistant integration for the Sokani P25 LED panel (`STP25-*`), controlled
locally over Bluetooth Low Energy. It exposes one color-temperature light per
panel (brightness 0–100%, 2800–8000K in 100K steps).

Protocol facts are labeled by how we know them:

- **Capture**: seen in a PacketLogger trace of the official `SS LED` iOS app
  (2026-12-29, one panel: connect, then six brightness changes).
- **Reported**: observed by the project owner or recorded in the README.
- **Inferred**: our reading of the bytes; not proven.

## Components

| File | Responsibility |
|---|---|
| `__init__.py` | Forwards a config entry to the `light` platform and unloads it |
| `config_flow.py` | Bluetooth discovery and manual selection by the `STP25-` name prefix; the BLE address is the unique ID |
| `light.py` | Frame building, BLE session, notification parsing, entity state |
| `manifest.json` | Discovery matcher (`local_name: STP25-*`), `local_polling` |
| `strings.json`, `translations/` | Config flow and error text (`en`, `pt-BR`) |
| `tests/` | Tests against a real Home Assistant with a simulated panel |

## Runtime behavior

**Session.** One connection per panel, guarded by an `asyncio.Lock`. It is
opened on demand, handshaken once, and closed 30s after the last operation so
the official app can connect again (the panel accepts one connection at a time;
reported).

**Request/reply.** `_request` writes a frame and waits up to 2s for a
notification with the same opcode. During the handshake a missing reply is
logged and skipped. For `FA 06`, a missing ACK drops the session.

**State.** The entity changes its state only from:

1. an `FA 02` notification (what the panel reports), or
2. an acknowledged `FA 06` (what was just applied).

A command keeps its requested values local until the ACK. Values the caller did
not specify are resolved after the session is open, so a new session uses what
the panel just reported.

**Power.** No separate power command is known. Off is brightness 0; turning on
without a brightness restores the last non-zero one (kept in memory only).

**Sync.** State is read at startup (a background task, so boot does not wait)
and then every 120s. A poll is skipped if a command holds the lock. A connection
opened only to read is closed right away, so the panel is busy for a few seconds
per poll. Home Assistant also polls right after each light command; that read
reuses the command's session.

**Availability.** Follows Bluetooth presence: unavailable once Home Assistant
stops seeing advertisements (this can take several minutes), available again on
the next one, followed by a read. Home Assistant does not send commands to an
unavailable entity.

**Errors.** A failed command raises a translated `HomeAssistantError` (panel not
found, connection failed, write failed, no ACK, rejected) and leaves the state
unchanged. Failed polls are only logged at debug level.

**Restore.** On/off, brightness, last non-zero brightness and Kelvin are saved
across restarts and replaced by the panel's values on the first successful read.
With nothing saved and nothing read, the state is `unknown`.

## GATT

| Item | Value | Source |
|---|---|---|
| Service | `FFE0` | Reported |
| Characteristic (write, notify) | `FFE1`, handle `0x0010` | Capture |
| CCCD | handle `0x0011` | Capture |
| Write type | Write Command (no response) | Capture |
| Negotiated MTU | 519 (app requested 527) | Capture |

## Frames

```text
FA  opcode  [payload]  checksum  8A
```

The checksum is the sum of the bytes between `FA` and the checksum.

- Queries, the `FA 05` reply and the `FA 06` ACK carry one checksum byte.
- The `FA 01` and `FA 02` replies and the `FA 06` write have a two-byte,
  big-endian checksum field (inferred: the README describes the `00` as padding
  or a fixed high byte).

**Unverified:** `build_cct_command` always sends `00` as the high byte, even
when the sum exceeds 255 (for example 100% at 4600K, sum 371). That setting is
reported to work. Every `FA 06` in the capture has a sum below 256, so it does
not show what the app sends above that.

| Send | Reply | Meaning |
|---|---|---|
| `FA 01 01 8A` | `FA 01 00 00 00 00 81 07 01 00 00 00 8A 8A` | Hello; reply content not decoded |
| `FA 20 20 8A` | `FA 20 02 0A F0 1F 40 06 00 00 00 00 00 00 FE D5 …` | Limits: `0AF0` = 2800K, `1F40` = 8000K (inferred). Log line is truncated |
| `FA 05 05 8A` | `FA 05 01 01 0F 16 8A` | Status: `0F` matched the brightness; `01 01` unknown |
| `FA 02 02 8A` | `FA 02 BRI K_HI K_LO 00 CS 8A` | Read brightness and Kelvin |
| `FA 06 00 00 00 BRI K_HI K_LO 00 CS 8A` | `FA 06 01 07 8A` | Set brightness and Kelvin; `01` = OK |

`build_cct_command` reproduces all six `FA 06` frames in the capture byte for
byte (15–20% at 4400K).

## Session opening

As the app does it (capture):

1. Discover services.
2. Read `FFE1` (returned `00 00`).
3. Enable notifications, then wait about 500ms.
4. `FA 01`, and about 1s later `FA 01` again.
5. `FA 20`, `FA 05`, `FA 02`, each sent right after the previous reply.
6. `FA 06` writes are now used.

Replies took 80–128ms (30ms connection interval). The integration follows the
same order, with a 0.3s pause after enabling notifications and 0.8s after the
first reply. The README reports that writes are not accepted without this
sequence; which steps are strictly required has not been tested.

## Testing

```sh
python3.14 -m venv .venv && . .venv/bin/activate
pip install -r requirements_test.txt
pytest
```

The tests run Home Assistant 2026.10.4 with a simulated panel that answers with
the frames from the capture. They do not exercise a real radio, a Bluetooth
proxy, or the minimum supported version (2024.4.0). CI also runs `hassfest`.

## Known limitations

- While the official app holds the panel, commands fail and the state is not
  updated.

## Open questions

- Does the panel have modes other than CCT? Capture the app while switching
  modes, if it offers any.
- Does the panel send notifications on its own when changed locally? None appear
  in the capture, but nothing is known to have been changed on the panel.
- What is in the rest of the `FA 20` reply?
- Does the firmware check the checksum high byte?
