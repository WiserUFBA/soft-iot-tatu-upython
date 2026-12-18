# TATU on the ESP8266

MicroPython TATU for the ESP8266 (NodeMCU, WeMos D1 Mini; 2.4 GHz WiFi). The configuration fields, the protocol and the `HEARTBEAT` and `HEALTH` messages, common to all boards, are in the [main README](../../README.md).

| File | Goes to the board as | What it does |
|---|---|---|
| [`tatu.py`](tatu.py) | `tatu.mpy` (precompiled) | The protocol, the choice of the access point, the health and the watchdog |
| [`boot.py`](boot.py) | `boot.py` | The loop: connects, serves requests, reconnects |
| [`config.json`](config.json) | `config.json` | Device name, network, broker and sensors |
| [`sensors.py`](sensors.py) or `examples/esp8266/sensors_*.py` | `sensors.py` | One function per sensor or actuator |

## Protocol version

This board follows [TATU v1.1](https://github.com/WiserUFBA/soft-iot-tatu-spec/blob/main/PROTOCOL.md#protocol-versioning). It does not follow these rules of v1.2, all of them in requests for the whole device (`sensor` with the device name, or absent):

| Request | v1.2 | ESP8266 |
|---|---|---|
| EVENT | Each response carries only the sensors that changed | When one sensor changes, the response carries all of them, with `null` in a sensor that was never read |
| GET with a failing sensor | The sensors that were read, and one error for each of the others | Only one error, without the sensor name |
| GET, FLOW and EVENT with an actuator in `sensors` | `"actuator": true` leaves the actuator out | The key is ignored: the actuator function is called with no value, so it must accept that (`def ledActuator(value=None)`) |

Requests for a sensor by its name follow the specification.

## Requirements

### Hardware

- **ESP8266** (WeMos D1 Mini / NodeMCU)
- Grove Shield for ESP8266, used with Grove sensors

### Software

- [MicroPython](https://micropython.org/download/ESP8266_GENERIC/) ≥ 1.24.1 for ESP8266
- `umqtt.simple`, which ships with the ESP8266 firmware
- [`mpy-cross`](https://pypi.org/project/mpy-cross/) of the same version as the firmware, to precompile `tatu.py` (`pip install mpy-cross==1.29.0.post2` for MicroPython 1.29)
- An MQTT broker reachable from the device (e.g. Mosquitto)
- One of these tools to upload files to the device:
  - [`mpremote`](https://docs.micropython.org/en/latest/reference/mpremote.html) (recommended)
  - [`ampy`](https://github.com/scientifichackers/ampy)
  - [Thonny IDE](https://thonny.org/) (GUI)

## Install

### 1. Flash MicroPython

Download `ESP8266_GENERIC-*.bin` from https://micropython.org/download/ESP8266_GENERIC/ and flash:

```bash
esptool --chip esp8266 erase_flash
esptool --chip esp8266 --flash-mode dout --flash-size 4MB write_flash 0 ESP8266_GENERIC-*.bin
```

> **Note:** on many ESP8266 modules, `dio` causes a crash loop on boot, and `dout` works. The [profile guides](https://github.com/WiserUFBA/iot-infrastructure/tree/main/devices) of the WISER NodeMCU boards use `dio`.

Then turn off the board's own WiFi network (`MicroPython-xxxxxx`, with the factory password published in the MicroPython documentation). TATU does not use it, and the setting stays on the board across power cycles:

```bash
mpremote connect /dev/ttyUSB0 exec "import network; network.WLAN(network.AP_IF).active(False); print(network.WLAN(network.AP_IF).active())"
```

Expected: `False`. `erase_flash` turns the network back on, so run this again whenever you flash the firmware.

### 2. Configure the device

Fill in a copy of `src/esp8266/config.json`, outside the repository, with your network and broker settings, so the password is never committed (see [Configuration](../../README.md#configuration)).

### 3. Implement your sensors

Copy the appropriate example from `examples/esp8266/` to `sensors.py` (see [Sensor files](#sensor-files)), or edit `src/esp8266/sensors.py` directly.

### 4. Upload the files

```bash
python -m mpy_cross src/esp8266/tatu.py   # writes src/esp8266/tatu.mpy
mpremote connect /dev/ttyUSB0 cp examples/esp8266/sensors_grove.py :sensors.py
mpremote connect /dev/ttyUSB0 cp <your copy>/config.json :config.json
mpremote connect /dev/ttyUSB0 cp src/esp8266/tatu.mpy :tatu.mpy
mpremote connect /dev/ttyUSB0 cp src/esp8266/boot.py :boot.py
```

On Windows, replace `/dev/ttyUSB0` with the COM port (e.g. `COM3`).

`tatu.py` goes precompiled as `tatu.mpy`: the ESP8266 does not have enough RAM to compile it on import (see [RAM budget](#ram-budget)). Generate `tatu.mpy` again after every change to `tatu.py`. On a device that still has `tatu.py` from an earlier upload, remove it (`mpremote connect /dev/ttyUSB0 rm :tatu.py`): MicroPython imports `tatu.py` before `tatu.mpy`.

### 5. Reset the device

```bash
mpremote connect /dev/ttyUSB0 reset
```

The device connects to WiFi, subscribes to its MQTT request topic, and waits for commands. The shell output shows the IP address, heap free, and broker reachability before the main loop starts.

### Installing files with ampy (alternative to mpremote)

```bash
ampy --port /dev/ttyUSB0 put examples/esp8266/sensors_grove.py /sensors.py
ampy --port /dev/ttyUSB0 put <your copy>/config.json /config.json
ampy --port /dev/ttyUSB0 put src/esp8266/tatu.mpy /tatu.mpy
ampy --port /dev/ttyUSB0 put src/esp8266/boot.py /boot.py
```

## Sensor files

| File | Hardware | TATU variables | Notes |
|------|----------|----------------|-------|
| [`src/esp8266/sensors.py`](sensors.py) | Any ESP8266 | DHT22 on GPIO12 (D6) → `temperatureSensor`, `humiditySensor` | Default. Float values; cache expires after 30 s without a valid read |
| [`examples/esp8266/sensors_dht22.py`](../../examples/esp8266/sensors_dht22.py) | Any ESP8266 | DHT22 on GPIO15 → `temperatureSensor`, `humiditySensor` | Float values, higher precision |
| [`examples/esp8266/sensors_grove.py`](../../examples/esp8266/sensors_grove.py) | ESP8266 + Grove Shield (WeMos D1 Mini) | DHT22 on D4/GPIO2 → `temperatureSensor`, `humiditySensor`; Light on A0 → `lightSensor` | Ready for Grove Shield |
| [`examples/esp8266/sensors_ultrassonico.py`](../../examples/esp8266/sensors_ultrassonico.py) | NodeMCU + Grove Base Shield for NodeMCU | Ultrasonic Ranger on D5/GPIO14 → `ultrasonicSensor` | cm, -1.0 without echo |
| [`examples/esp8266/sensors_mlx90614.py`](../../examples/esp8266/sensors_mlx90614.py) | NodeMCU + Grove Base Shield for NodeMCU | MLX90614 on I2C (D1/D2, 0x5A) → `objectTemperatureSensor`, `ambientTemperatureSensor` | °C, PEC checked, one retry |
| [`examples/esp8266/sensors_temperatura.py`](../../examples/esp8266/sensors_temperatura.py) | NodeMCU + Grove Base Shield for NodeMCU | Temperature Sensor v1.2 on A0 → `temperatureSensor` | °C, `temperatureOffset` from `config.json` |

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
| Temperature range | 0 to 50 °C ±2 °C | -40 to 80 °C ±0.5 °C |
| Humidity range | 20 to 90 % ±5 % | 0 to 100 % ±2 to 5 % |
| Return type | `int` | `float` |
| MicroPython class | `dht.DHT11` | `dht.DHT22` |
| Minimum read interval | 2 s | 2 s |

Both use the same wiring: VCC (3.3 V), GND, DATA + 10 kΩ pull-up resistor on DATA (the Grove Shield already includes the pull-up).

## Polling loop

This implementation uses a **polling/tasks loop**, with no threads and no uasyncio. `boot.py` drives a single tight loop calling `client.check_msg()` and `tatu.tick()` every 200 ms; `tatu.py` manages all active tasks using timestamps and a dict, with no blocking calls.

> **Why not `_thread` or `uasyncio`?**
> `_thread` on MicroPython/ESP8266 is not stable under concurrent MQTT + sensor workloads: it causes hard crashes.
> `uasyncio` with `mqtt_as` exceeds the available heap (~25 KB) when WiFi and MQTT stacks are active, causing `MemoryError` on startup.
> The polling loop avoids both issues and has been validated on hardware at IC/UFBA.

## RAM budget

After WiFi + MQTT connect, heap available is ~25 to 30 KB. The polling loop is designed to minimize allocations: it uses a single `MQTTClient` from `umqtt.simple`, calls `client.check_msg()` non-blocking each iteration, and runs `tatu.tick()` to advance all active tasks.

Practical limit: **4 to 6 concurrent FLOW/EVENT tasks** before heap pressure causes instability.

Presence, health and the watchdog add 1412 B to `tatu.mpy` (6008 B) and 6 lines to `boot.py`. Measured on two NodeMCU boards (MicroPython 1.29, one FLOW each) over 39 h of operation: `heap_livre` 23232 B right after connecting and 22688 to 22736 B from then on, with no downward trend. The loop phase in `HEALTH`, the reconnection that leaves the WiFi interface alone and publishing in bytes add 230 B to `tatu.mpy` (6238 B). The access point choice adds 1397 B to `tatu.mpy` (7635 B) and 18 lines to `boot.py`. On a NodeMCU with the lab network in reach, the heap right after connecting went from 22320 to 19392 B: about 1.1 KB of that is held from the first scan on (a second scan takes nothing more), the rest is the code. A scan holds about 4.5 KB more while it runs (41 networks in reach) and gives it back.

`tatu.py` is too large to be compiled on the device: imported as source, it raises `MemoryError` on a real ESP8266 (MicroPython 1.29, ~36 KB heap). It is uploaded precompiled as `tatu.mpy`, generated on the PC by `mpy-cross`. The `mpy-cross` version must match the firmware; otherwise the import fails with `ValueError: incompatible .mpy file`. `boot.py` and `sensors.py` stay as source: they are small and compile on the device. `boot.py` still runs `gc.collect()` and imports `tatu` before anything else, while the heap is still unfragmented. Keep this order.

## Reconnection

`boot.py` implements automatic reconnection at two points:

- **Boot time:** `_boot_connect()` retries WiFi + MQTT with exponential backoff (2 s → 4 → 8 → … → 30 s cap) until the device is connected. The device never halts on a failed first connection.
- **Connection timeout:** each MQTT connection attempt, at boot or at runtime, gives up after 10 s without an answer from the broker (`connect(timeout=10)`, which also covers the subscription), so a lost CONNACK does not freeze the device: the attempt fails and is retried. After that, `umqtt.simple` puts the socket back in blocking mode with no timeout; the loop does not depend on it, because `check_msg()` never blocks.
- **Message length:** every message goes to `publish()` as UTF-8 bytes (`ujson.dumps(...).encode()`, in `tatu._pub()`). `umqtt.simple` computes the packet length with `len()`, which on a `str` counts characters, not bytes: a message with an accented character (`inválido`, `°C`) went out 1 byte short per such character, the broker got the JSON without its last byte, read that byte as a malformed packet and closed the connection. The bytes copy lives only during the publish.
- **Runtime:** if 3 consecutive loop errors are detected, or a keepalive ping fails, the device reconnects without rebooting. It first closes the old MQTT socket (no `DISCONNECT`, so the broker publishes the Last Will). If the WiFi is down, it does not turn the interface off and on, which with the MQTT socket still open can crash the ESP8266 with a fatal exception: the firmware reconnects to the AP by itself, and `boot.py` waits up to 60 s for it, then calls `connect()` again, still without turning the interface off. Once the WiFi is back, it connects to the broker again. A failed connection attempt closes its socket, so failed attempts do not use up lwIP memory. A connection closed by the broker counts as one of these errors: `check_msg()` raises `OSError(-1)` at end of stream (with no data it returns `None`), so it is noticed in under a second. Active FLOW and EVENT tasks survive reconnection; their deadlines are advanced to skip missed periods. A FLOW or windowed EVENT message that could not be sent is tried again after 5 s with the samples kept so far, and the following ones stay on the original schedule; a change that an EVENT could not send goes out on the next collect. `defaultFlows` are started only on the first connection after boot.

## Access point choice

With more than one access point of the network in reach, `connect()` without a BSSID lets the Espressif SDK pick one, and it does not always pick the strongest: in the WISER lab about one connection in six went to an access point at -60 to -80 dBm while another one in the same place gave -30 to -45 dBm. The ESP8266 never moves to another access point by itself, and the SDK's own reconnection goes back to the same one, so the device stayed there until the next reboot (up to 20 h). With a weak link the devices froze far more often (hardware watchdog resets).

At boot, `tatu.conectar_wifi()` scans and tries the candidates by BSSID, strongest first, at most 4 of them:

- Candidates are the hidden networks and the ones with the configured SSID. A hidden network does not show its name in a scan, and one access point may announce several hidden networks with consecutive BSSIDs; a BSSID of another network fails with `STAT_NO_AP_FOUND` after about 7 s, and the device moves on to the next one.
- BSSIDs the device has connected to before are kept in the file `aps` on the device (6 bytes each, up to 8, the most recent first) and get 10 dB of bonus in the ordering, so the next boots go straight to them. The file is created by the device; do not upload it. To forget the known access points, remove it (`mpremote connect /dev/ttyUSB0 rm :aps`).
- Each attempt gives up after 10 s. If no candidate works, the device connects without a BSSID, as before.

While running, after two `HEALTH` messages in a row (5 minutes) below -60 dBm, the device scans again, at most once per hour, and moves to a known access point at least 15 dB stronger than the current one: it closes the MQTT socket, connects by BSSID and reconnects to the broker as after any other drop.

With a BSSID, the SDK's own reconnection after a WiFi drop stays on that access point. If it disappears, the SDK gives up on the BSSID after about 14 s and joins another one by itself, and the check above moves the device back once a known strong access point is in reach.

Measured with an ESP8266 on the lab network: a scan takes about 2 s; a connection by BSSID takes 2 to 4 s.

### Hidden SSIDs

`network.WLAN.connect()` on MicroPython supports hidden SSIDs natively, including a connection by BSSID: no extra configuration needed. See [Access point choice](#access-point-choice) for how the device picks among several access points of a hidden network.

## Watchdog

A software watchdog (`machine.Timer(-1)`, checked every 30 s) resets the device when the `boot.py` loop has not turned for 5 minutes (for example, `umqtt.simple` waiting forever for the rest of a packet) or when there has been no broker for 30 minutes. Before `machine.reset()` it writes the reason (`parado` or `sem_broker`) to RTC memory, which survives the reset, and the next `HEALTH` reports it in `watchdog`. A reset that is not the watchdog's (power, exception) shows `watchdog: null`.

RTC memory also holds the phase of the loop (`tatu.fase()`, written only when it changes), as `<reason>/<phase>`. RTC memory survives every reset except a power cut, so after a fatal exception or a hardware watchdog reset the next `HEALTH` shows in `fase` where the device was when it stopped.

After Ctrl-C at the REPL the timer keeps running and resets the board within 5 minutes. To work at the REPL, stop it first:

```python
import tatu; tatu.parar_watchdog()
```

## Health

`HEALTH` has the fields of the [main README](../../README.md#presence-and-health), without `temp`. On the ESP8266:

| Field | Meaning |
|---|---|
| `ap` | `null` when the SDK chose the access point or the device has since moved to another channel |
| `freq` | Computed from `WLAN.config('channel')` |
| `reset` | `machine.reset_cause()`, with no translation. On NodeMCU boards, plugging in the power also gives 6 (0 does not show up) |
| `fase` | Meaningful after a fatal exception (2), a hardware or software watchdog reset (1, 3) or a TATU watchdog reset |

## Tests

[`tests/test_default_flows.py`](../../tests/test_default_flows.py) runs `boot.py` and `tatu.py` on CPython against a minimal local broker. It does not replace the test on a NodeMCU. The command is in the [main README](../../README.md#tests).
