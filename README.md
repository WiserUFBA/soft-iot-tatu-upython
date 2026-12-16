# soft-iot-tatu-upython

MicroPython implementation of the TATU protocol for ESP8266 and Raspberry Pi Pico W devices.

TATU is a lightweight IoT protocol built on top of MQTT that lets a gateway or broker send commands to embedded devices to read sensors (GET, FLOW, EVENT) and write actuators (POST), and stop ongoing operations (STOP).

| Board | Code | Guide |
|---|---|---|
| ESP8266 | `src/esp8266/`, `examples/esp8266/` | this README |
| Raspberry Pi Pico W | `src/common/`, `src/pico-w/`, `examples/pico-w/` | [src/pico-w/README.md](src/pico-w/README.md) |

This implementation uses a **polling/tasks loop** — no threads, no uasyncio. `boot.py` drives a single tight loop calling `client.check_msg()` and `tatu.tick()` every 200 ms; `tatu.py` manages all active tasks using timestamps and a dict, with no blocking calls.

> **Why not `_thread` or `uasyncio`?**
> `_thread` on MicroPython/ESP8266 is not stable under concurrent MQTT + sensor workloads — it causes hard crashes.
> `uasyncio` with `mqtt_as` exceeds the available heap (~25 KB) when WiFi and MQTT stacks are active, causing `MemoryError` on startup.
> The polling loop avoids both issues and has been validated on hardware at IC/UFBA.

---

## Requirements

### Hardware
- **ESP8266** (WeMos D1 Mini / NodeMCU)
- Grove Shield for ESP8266 — used with Grove sensors (DHT22, Light v1.2)

### Software
- [MicroPython](https://micropython.org/download/ESP8266_GENERIC/) ≥ 1.24.1 for ESP8266
- `umqtt.simple` — ships with MicroPython, no extra install needed
- [`mpy-cross`](https://pypi.org/project/mpy-cross/) of the same version as the firmware, to precompile `tatu.py` (`pip install mpy-cross==1.29.0.post2` for MicroPython 1.29)
- An MQTT broker reachable from the device (e.g. Mosquitto)
- One of these tools to upload files to the device:
  - [`mpremote`](https://docs.micropython.org/en/latest/reference/mpremote.html) (recommended)
  - [`ampy`](https://github.com/scientifichackers/ampy)
  - [Thonny IDE](https://thonny.org/) (GUI)

---

## Quick start

### 1. Flash MicroPython

Download `ESP8266_GENERIC-*.bin` from https://micropython.org/download/ESP8266_GENERIC/ and flash:

```bash
esptool --chip esp8266 erase_flash
esptool --chip esp8266 --flash-mode dout --flash-size 4MB write_flash 0 ESP8266_GENERIC-*.bin
```

> **Note:** `--flash-mode dout` is required on most ESP8266 modules. Using the default `dio` causes a crash loop on boot.

### 2. Configure the device

Edit `src/esp8266/config.json` with your network and broker settings (see [Configuration](#configuration)).

### 3. Implement your sensors

Copy the appropriate example from `examples/` to `sensors.py` (see [Sensor examples](#sensor-examples)), or edit `src/esp8266/sensors.py` directly.

### 4. Upload the files

```bash
python -m mpy_cross src/esp8266/tatu.py   # writes src/esp8266/tatu.mpy
mpremote connect /dev/ttyUSB0 cp examples/esp8266/sensors_grove.py :sensors.py
mpremote connect /dev/ttyUSB0 cp src/esp8266/config.json :config.json
mpremote connect /dev/ttyUSB0 cp src/esp8266/tatu.mpy :tatu.mpy
mpremote connect /dev/ttyUSB0 cp src/esp8266/boot.py :boot.py
```

On Windows, replace `/dev/ttyUSB0` with the COM port (e.g. `COM3`).

`tatu.py` goes precompiled as `tatu.mpy`: the ESP8266 does not have enough RAM to compile it on import (see [ESP8266 RAM budget](#esp8266-ram-budget)). Generate `tatu.mpy` again after every change to `tatu.py`. On a device that still has `tatu.py` from an earlier upload, remove it (`mpremote connect /dev/ttyUSB0 rm :tatu.py`): MicroPython imports `tatu.py` before `tatu.mpy`.

### 5. Reset the device

```bash
mpremote connect /dev/ttyUSB0 reset
```

The device connects to WiFi, subscribes to its MQTT request topic, and waits for commands. The shell output shows the IP address, heap free, and broker reachability before the main loop starts.

---

## Configuration

```json
{
    "deviceName": "esp8266-01",
    "ssid": "your-wifi-ssid",
    "ssidPassword": "your-wifi-password",
    "mqttBroker": "192.168.1.100",
    "mqttPort": 1883,
    "mqttUsername": "",
    "mqttPassword": "",
    "topicPrefix": "dev/",
    "topicReq": "/REQ",
    "topicRes": "/RES",
    "topicErr": "/ERR",
    "sensors": [
        {"type": "float", "name": "temperatureSensor"},
        {"type": "float", "name": "humiditySensor"}
    ]
}
```

| Field | Description |
|-------|-------------|
| `deviceName` | Unique identifier for the device. Used in MQTT topics. Convention: `esp8266-<id>`. |
| `ssid` / `ssidPassword` | WiFi credentials. Hidden SSIDs are supported. |
| `mqttBroker` | IP address or hostname of the MQTT broker. |
| `mqttPort` | MQTT broker port. Default: `1883`. |
| `mqttUsername` / `mqttPassword` | MQTT credentials. Leave empty if the broker has no auth. |
| `topicPrefix` | Prefix for all topics. Default: `"dev/"`. |
| `topicReq` | Suffix for the request topic. The device subscribes to `{topicPrefix}{deviceName}{topicReq}/#`. |
| `topicRes` | Suffix for the response topic. The device publishes sensor data here. |
| `topicErr` | Suffix for the error topic. The device publishes error messages here. |
| `topicHeartbeat` | Optional. Suffix for the presence topic (default `/HEARTBEAT`, see [Presence and health](#presence-and-health)). |
| `topicHealth` | Optional. Suffix for the health topic (default `/HEALTH`). |
| `sensors` | List of sensor/actuator functions available on this device. Each `name` must match a function in `sensors.py`. |
| `defaultFlows` | Optional. FLOW or EVENT requests the device starts by itself at boot (see [Default flows](#default-flows)). |

With the default config, the topics are:
- Subscribe: `dev/esp8266-01/REQ/#`
- Publish responses: `dev/esp8266-01/RES`
- Publish errors: `dev/esp8266-01/ERR`
- Publish presence, retained: `dev/esp8266-01/HEARTBEAT`
- Publish health, retained: `dev/esp8266-01/HEALTH`

### Default flows

`defaultFlows` lists FLOW or EVENT requests that the device starts by itself after the first successful MQTT connection, without any external request. Each item is exactly a TATU request payload; an item without `sensor` covers the whole device (one task with all sensors, same as `"sensor": "<deviceName>"`).

```json
"defaultFlows": [
    {"method": "FLOW", "time": {"collect": 10, "publish": 60}}
]
```

- Started once per boot. Reconnections do not restart or duplicate them: tasks stay in memory across reconnections.
- Messages on `RES` are identical to those of a requested FLOW or EVENT. Invalid items publish the usual errors on `ERR`; items with another method are ignored.
- A FLOW or EVENT request for the same sensor replaces the default task, and STOP ends it, until the next boot.
- Keep the ESP8266 task limit in mind: one FLOW of the whole device is usually enough.

A simulated test runs `boot.py` and `tatu.py` on CPython against a minimal local broker: see `tests/test_default_flows.py`. It does not replace the test on a NodeMCU.

---

## Adding sensors

Edit `sensors.py`. Each function name must match an entry in the `sensors` list in `config.json`.

**Sensor (read-only):** return a value.

```python
from machine import Pin, ADC

_adc = ADC(0)

def lightSensor():
    return _adc.read()
```

**Actuator (write):** accept an optional value, apply it, return the result.

```python
from machine import Pin

_led = Pin(2, Pin.OUT)

def ledActuator(value=None):
    if value is not None:
        _led.value(1 if value else 0)
    return bool(_led.value())
```

### Sensor examples

| File | Hardware | TATU variables | Notes |
|------|----------|----------------|-------|
| [`src/esp8266/sensors.py`](src/esp8266/sensors.py) | Any ESP8266 | DHT22 on GPIO12 (D6) → `temperatureSensor`, `humiditySensor` | Default — float values; cache expires after 30 s without a valid read |
| [`examples/esp8266/sensors_dht22.py`](examples/esp8266/sensors_dht22.py) | Any ESP8266 | DHT22 on GPIO15 → `temperatureSensor`, `humiditySensor` | Float values, higher precision |
| [`examples/esp8266/sensors_grove.py`](examples/esp8266/sensors_grove.py) | ESP8266 + Grove Shield (WeMos D1 Mini) | DHT22 on D4/GPIO2 → `temperatureSensor`, `humiditySensor`; Light on A0 → `lightSensor` | Ready for Grove Shield |
| [`examples/esp8266/sensors_ultrassonico.py`](examples/esp8266/sensors_ultrassonico.py) | NodeMCU + Grove Base Shield for NodeMCU | Ultrasonic Ranger on D5/GPIO14 → `ultrasonicSensor` | cm, -1.0 without echo |
| [`examples/esp8266/sensors_mlx90614.py`](examples/esp8266/sensors_mlx90614.py) | NodeMCU + Grove Base Shield for NodeMCU | MLX90614 on I2C (D1/D2, 0x5A) → `objectTemperatureSensor`, `ambientTemperatureSensor` | °C, PEC checked, one retry |
| [`examples/esp8266/sensors_temperatura.py`](examples/esp8266/sensors_temperatura.py) | NodeMCU + Grove Base Shield for NodeMCU | Temperature Sensor v1.2 on A0 → `temperatureSensor` | °C, `temperatureOffset` from `config.json` |

To use an example, copy it to the device as `sensors.py`:

```bash
# ESP8266 + Grove Shield (WeMos D1 Mini)
mpremote connect /dev/ttyUSB0 cp examples/esp8266/sensors_grove.py :sensors.py

# Generic DHT22 (GPIO15)
mpremote connect /dev/ttyUSB0 cp examples/esp8266/sensors_dht22.py :sensors.py
```

**DHT11 vs DHT22:**

| | DHT11 | DHT22 |
|--|-------|-------|
| Temperature range | 0–50 °C ±2 °C | -40–80 °C ±0.5 °C |
| Humidity range | 20–90 % ±5 % | 0–100 % ±2–5 % |
| Return type | `int` | `float` |
| MicroPython class | `dht.DHT11` | `dht.DHT22` |
| Minimum read interval | 2 s | 2 s |

Both use the same wiring: VCC (3.3 V), GND, DATA + 10 kΩ pull-up resistor on DATA (the Grove Shield already includes the pull-up).

---

## TATU protocol reference

All requests are JSON published to `{topicPrefix}{deviceName}{topicReq}/...`.
All responses are JSON published to `{topicPrefix}{deviceName}{topicRes}`.
Errors are published to `{topicPrefix}{deviceName}{topicErr}`.

### GET — one-shot read

Request:
```json
{"method": "GET", "sensor": "temperatureSensor"}
```

Response:
```json
{
  "header": {"method": "GET", "device": "esp8266-01", "sensor": "temperatureSensor"},
  "payload": {"sensors": [{"temperatureSensor": [24.2]}]}
}
```

Use `"sensor": "esp8266-01"` (the device name) to read **all** sensors at once.

---

### FLOW — periodic collection

Collects values every `collect` seconds and publishes a batch every `publish` seconds.

**Constraints:** `collect` and `publish` must be positive integers, and `publish` must be ≥ `collect`. Invalid values produce an error on `/ERR` and the task is not created.

Request:
```json
{"method": "FLOW", "sensor": "temperatureSensor", "time": {"collect": 5, "publish": 30}}
```

Response (published every `publish` seconds):
```json
{
  "header": {
    "method": "FLOW", "device": "esp8266-01", "sensor": "temperatureSensor",
    "time": {"collect": 5, "publish": 30}
  },
  "payload": {"sensors": [{"temperatureSensor": [24.2, 24.5, 24.5, 24.8, 24.5, 24.5]}]}
}
```

Runs continuously until a STOP command is received. A read error does not end the task: the sample is left out of the batch (an empty list if every read of that sensor failed) and `SENSOR_READ_ERROR`, with the message `<sensor>: <error>`, is published on `/ERR` once per sensor per batch.

---

### EVENT — change detection

Polls the sensor every `collect` seconds and publishes when the value changes. The current value is published immediately on creation as a reference baseline.

**Constraints:** `collect` must be a positive integer and `publish` (if given) must be ≥ `collect`. Invalid values produce an error on `/ERR` and the task is not created.

#### Immediate mode (`publish` omitted or `0`)

Publishes as soon as a change is detected.

Request:
```json
{"method": "EVENT", "sensor": "lightSensor", "time": {"collect": 1}}
```

Response on creation (initial value):
```json
{
  "header": {"method": "EVENT", "device": "esp8266-01", "sensor": "lightSensor", "time": {"collect": 1, "publish": 0}},
  "payload": {"sensors": [{"lightSensor": [842]}]}
}
```

Response on each subsequent change (same header format).

#### Windowed mode (`publish` > 0)

Buffers only the values that changed within the window and publishes them in a single batch every `publish` seconds. Skips the publish if nothing changed in the window.

Request:
```json
{"method": "EVENT", "sensor": "lightSensor", "time": {"collect": 1, "publish": 30}}
```

Response every 30 s (only if changes occurred):
```json
{
  "header": {"method": "EVENT", "device": "esp8266-01", "sensor": "lightSensor", "time": {"collect": 1, "publish": 30}},
  "payload": {"sensors": [{"lightSensor": [842, 901, 876]}]}
}
```

Runs continuously until a STOP command is received. On a read error the sensor keeps its last value and `SENSOR_READ_ERROR` (`<sensor>: <error>`) is published on `/ERR` once, until the next good read.

---

### POST — actuator write

Request:
```json
{"method": "POST", "sensor": "ledActuator", "value": true}
```

Response:
```json
{
  "header": {"method": "POST", "device": "esp8266-01", "sensor": "ledActuator", "value": true},
  "payload": {"value": true}
}
```

---

### STOP — stop an ongoing operation

Stops a running FLOW or EVENT operation.

Request:
```json
{"method": "STOP", "sensor": "temperatureSensor", "target": "FLOW"}
```

- `target`: the method to stop (`"FLOW"` or `"EVENT"`). Defaults to `"FLOW"` if omitted.
- `sensor`: required — must match the sensor name used in the original FLOW/EVENT request. Omitting it produces a `INVALID_PARAMS` error. If the target task is not found, produces a `STOP_NOT_FOUND` error.

---

### Error response

Published to `/ERR` when a request cannot be fulfilled:
```json
{"code": "SENSOR_NOT_FOUND", "message": "unknownSensor"}
```

| Code | Cause |
|---|---|
| `SENSOR_NOT_FOUND` | Sensor name not in `config.json` |
| `INVALID_PARAMS` | Missing or invalid `time` fields; STOP without `sensor` |
| `UNKNOWN_METHOD` | Unrecognised `method` value |
| `STOP_NOT_FOUND` | STOP target task is not running |
| `SENSOR_READ_ERROR` | Exception while reading or writing the sensor |

### Presence and health

Same contract as the Raspberry Pi TATU (`soft-iot-tatu-python`) and the AI Box ([WiserUFBA/iot-infrastructure#49](https://github.com/WiserUFBA/iot-infrastructure/issues/49)).

After each connection to the broker the device publishes on `{topicPrefix}{deviceName}/HEARTBEAT`, retained:

```json
{"device": "esp8266-01", "status": "ok"}
```

Before connecting it leaves a Last Will on the same topic, retained and with QoS 1, that the broker publishes when the connection ends without DISCONNECT (device hung, no power or no network). With the 60 s keepalive it comes at most 90 s after the failure:

```json
{"device": "esp8266-01", "status": "error", "reason": "offline"}
```

The `ok` goes with QoS 0: in `umqtt.simple`, a QoS 1 publish waits for the PUBACK inside `publish()`. The Last Will can be QoS 1 because the broker delivers it.

Right after each connection and then every 5 minutes, the device publishes on `{topicPrefix}{deviceName}/HEALTH`, retained:

```json
{"device": "esp8266-01", "sinal": -61, "ap": "02:00:00:00:4c:d9", "freq": 2427, "heap_livre": 22736, "ligado_h": 38.8, "conexoes": 3, "reset": 1, "watchdog": null, "fase": "pub"}
```

| Field | Meaning |
|---|---|
| `sinal` | WiFi RSSI in dBm |
| `ap` | BSSID of the access point the device chose (see [Access point choice](#access-point-choice)), or `null` when the SDK chose it or the device has since moved to another channel. Same field as on the Raspberry Pi |
| `freq` | Frequency of the current channel in MHz (2412 to 2472), from `WLAN.config('channel')`. Same field as on the Raspberry Pi |
| `heap_livre` | `gc.mem_free()` after a `gc.collect()`, in bytes |
| `ligado_h` | Hours since boot |
| `conexoes` | Broker connections since boot (1 = no reconnection) |
| `reset` | `machine.reset_cause()` of the last boot: 1 hardware watchdog, 2 fatal exception, 3 software watchdog, 4 `machine.reset()`, 5 deep sleep wake-up, 6 reset pin. On NodeMCU boards, plugging in the power also gives 6 (0 does not show up) |
| `watchdog` | Why the TATU watchdog reset the device (`parado` or `sem_broker`, see [Watchdog](#watchdog)), or `null` |
| `fase` | Where the loop was when the last reset happened, or `null`: `wifi`, `ap` (choosing the access point), `mqtt` (connecting), `msg` (`check_msg()`), `ler` (reading a sensor), `pub` (publishing), `saude` (`HEALTH`), `ping`, `fecha` (closing the old socket) or `dorme` (the 200 ms pause). Meaningful after a fatal exception (2), a hardware or software watchdog reset (1, 3) or a TATU watchdog reset; after a power cut it is usually `null` |

To clear the retained messages of a device taken out of service: `mosquitto_pub -r -n -t dev/<deviceName>/HEARTBEAT` and the same for `HEALTH`.

---

## Platform notes

### ESP8266 RAM budget

After WiFi + MQTT connect, heap available is ~25–30 KB. The polling loop is designed to minimize allocations: it uses a single `MQTTClient` from `umqtt.simple`, calls `client.check_msg()` non-blocking each iteration, and runs `tatu.tick()` to advance all active tasks.

Practical limit: **4–6 concurrent FLOW/EVENT tasks** before heap pressure causes instability.

Presence, health and the watchdog add 1412 B to `tatu.mpy` (6008 B) and 6 lines to `boot.py`. Measured on two NodeMCU boards (MicroPython 1.29, one FLOW each) over 39 h of operation: `heap_livre` 23232 B right after connecting and 22688 to 22736 B from then on, with no downward trend. The loop phase in `HEALTH`, the reconnection that leaves the WiFi interface alone and publishing in bytes add 230 B to `tatu.mpy` (6238 B). The access point choice adds 1397 B to `tatu.mpy` (7635 B) and 18 lines to `boot.py`. On a NodeMCU with the lab network in reach, the heap right after connecting went from 22320 to 19392 B: about 1.1 KB of that is held from the first scan on (a second scan takes nothing more), the rest is the code. A scan holds about 4.5 KB more while it runs (41 networks in reach) and gives it back.

`tatu.py` is too large to be compiled on the device: imported as source, it raises `MemoryError` on a real ESP8266 (MicroPython 1.29, ~36 KB heap). It is uploaded precompiled as `tatu.mpy`, generated on the PC by `mpy-cross`. The `mpy-cross` version must match the firmware; otherwise the import fails with `ValueError: incompatible .mpy file`. `boot.py` and `sensors.py` stay as source: they are small and compile on the device. `boot.py` still runs `gc.collect()` and imports `tatu` before anything else, while the heap is still unfragmented. Keep this order.

### Reconnection

`boot.py` implements automatic reconnection at two points:

- **Boot time:** `_boot_connect()` retries WiFi + MQTT with exponential backoff (2 s → 4 → 8 → … → 30 s cap) until the device is connected. The device never halts on a failed first connection.
- **Connection timeout:** each MQTT connection attempt, at boot or at runtime, gives up after 10 s without an answer from the broker (`connect(timeout=10)`, which also covers the subscription), so a lost CONNACK does not freeze the device: the attempt fails and is retried. After that, `umqtt.simple` puts the socket back in blocking mode with no timeout; the loop does not depend on it, because `check_msg()` never blocks.
- **Message length:** every message goes to `publish()` as UTF-8 bytes (`ujson.dumps(...).encode()`, in `tatu._pub()`). `umqtt.simple` computes the packet length with `len()`, which on a `str` counts characters, not bytes: a message with an accented character (`inválido`, `°C`) went out 1 byte short per such character, the broker got the JSON without its last byte, read that byte as a malformed packet and closed the connection. The bytes copy lives only during the publish.
- **Runtime:** if 3 consecutive loop errors are detected, or a keepalive ping fails, the device reconnects without rebooting. It first closes the old MQTT socket (no `DISCONNECT`, so the broker publishes the Last Will). If the WiFi is down, it does not turn the interface off and on, which with the MQTT socket still open can crash the ESP8266 with a fatal exception: the firmware reconnects to the AP by itself, and `boot.py` waits up to 60 s for it, then calls `connect()` again, still without turning the interface off. Once the WiFi is back, it connects to the broker again. A failed connection attempt closes its socket, so failed attempts do not use up lwIP memory. A connection closed by the broker counts as one of these errors: `check_msg()` raises `OSError(-1)` at end of stream (with no data it returns `None`), so it is noticed in under a second. Active FLOW and EVENT tasks survive reconnection; their deadlines are advanced to skip missed periods. `defaultFlows` are started only on the first connection after boot.

### Access point choice

With more than one access point of the network in reach, `connect()` without a BSSID lets the Espressif SDK pick one, and it does not always pick the strongest: in the WISER lab about one connection in six went to an access point at -60 to -80 dBm while another one in the same place gave -30 to -45 dBm. The ESP8266 never moves to another access point by itself, and the SDK's own reconnection goes back to the same one, so the device stayed there until the next reboot (up to 20 h). With a weak link the devices froze far more often (hardware watchdog resets).

At boot, `tatu.conectar_wifi()` scans and tries the candidates by BSSID, strongest first, at most 4 of them:

- Candidates are the hidden networks and the ones with the configured SSID. A hidden network does not show its name in a scan, and one access point may announce several hidden networks with consecutive BSSIDs; a BSSID of another network fails with `STAT_NO_AP_FOUND` after about 7 s, and the device moves on to the next one.
- BSSIDs the device has connected to before are kept in the file `aps` on the device (6 bytes each, up to 8, the most recent first) and get 10 dB of bonus in the ordering, so the next boots go straight to them. The file is created by the device; do not upload it. To forget the known access points, remove it (`mpremote connect /dev/ttyUSB0 rm :aps`).
- Each attempt gives up after 10 s. If no candidate works, the device connects without a BSSID, as before.

While running, after two `HEALTH` messages in a row (5 minutes) below -60 dBm, the device scans again, at most once per hour, and moves to a known access point at least 15 dB stronger than the current one: it closes the MQTT socket, connects by BSSID and reconnects to the broker as after any other drop.

With a BSSID, the SDK's own reconnection after a WiFi drop stays on that access point. If it disappears, the SDK gives up on the BSSID after about 14 s and joins another one by itself, and the check above moves the device back once a known strong access point is in reach.

Measured with an ESP8266 on the lab network: a scan takes about 2 s; a connection by BSSID takes 2 to 4 s.

### Watchdog

A software watchdog (`machine.Timer(-1)`, checked every 30 s) resets the device when the `boot.py` loop has not turned for 5 minutes (for example, `umqtt.simple` waiting forever for the rest of a packet) or when there has been no broker for 30 minutes. Before `machine.reset()` it writes the reason (`parado` or `sem_broker`) to RTC memory, which survives the reset, and the next `HEALTH` reports it in `watchdog`. A reset that is not the watchdog's (power, exception) shows `watchdog: null`.

RTC memory also holds the phase of the loop (`tatu.fase()`, written only when it changes), as `<reason>/<phase>`. RTC memory survives every reset except a power cut, so after a fatal exception or a hardware watchdog reset the next `HEALTH` shows in `fase` where the device was when it stopped.

After Ctrl-C at the REPL the timer keeps running and resets the board within 5 minutes. To work at the REPL, stop it first:

```python
import tatu; tatu.parar_watchdog()
```

### Hidden SSIDs

`network.WLAN.connect()` on MicroPython supports hidden SSIDs natively, including a connection by BSSID: no extra configuration needed. See [Access point choice](#access-point-choice) for how the device picks among several access points of a hidden network.

### Installing files with ampy (alternative to mpremote)

```bash
ampy --port /dev/ttyUSB0 put examples/esp8266/sensors_grove.py /sensors.py
ampy --port /dev/ttyUSB0 put src/esp8266/config.json /config.json
ampy --port /dev/ttyUSB0 put src/esp8266/tatu.mpy /tatu.mpy
ampy --port /dev/ttyUSB0 put src/esp8266/boot.py /boot.py
```

---

## Related projects

- [soft-iot-tatu-spec](https://github.com/WiserUFBA/soft-iot-tatu-spec) — canonical protocol specification
- [soft-iot-tatu-python](https://github.com/WiserUFBA/soft-iot-tatu-python) — CPython version (Raspberry Pi, PC)
- [MicroPython documentation](https://docs.micropython.org/en/latest/)
- [umqtt library](https://github.com/micropython/micropython-lib/tree/master/micropython/umqtt.simple)
