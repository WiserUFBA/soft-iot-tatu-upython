# soft-iot-tatu-upython

MicroPython implementation of the TATU protocol for microcontroller boards with WiFi.

TATU is a lightweight IoT protocol built on top of MQTT that lets a gateway or broker send commands to embedded devices to read sensors (GET, FLOW, EVENT) and write actuators (POST), and stop ongoing operations (STOP). The canonical specification is in [soft-iot-tatu-spec](https://github.com/WiserUFBA/soft-iot-tatu-spec). Each board follows a version of it (see [Boards](#boards)).

This page has what is the same on every board. How to flash, upload and operate each board is in its guide.

## Boards

| Board | TATU version | Guide | Code | Sensor files |
|---|---|---|---|---|
| ESP8266 (NodeMCU, WeMos D1 Mini) | 1.1 | [src/esp8266/README.md](src/esp8266/README.md) | [`src/esp8266/`](src/esp8266) | [`examples/esp8266/`](examples/esp8266) |
| Raspberry Pi Pico W | 1.2 | [src/pico-w/README.md](src/pico-w/README.md) | [`src/common/`](src/common), [`src/pico-w/`](src/pico-w) | [`examples/pico-w/`](examples/pico-w) |
| Seeed Studio XIAO ESP32-S3 Plus, with the Grove Base for XIAO (not tested on the board yet) | 1.2 | [src/xiao-esp32s3/README.md](src/xiao-esp32s3/README.md) | [`src/common/`](src/common), [`src/xiao-esp32s3/`](src/xiao-esp32s3) | [`examples/xiao-esp32s3/`](examples/xiao-esp32s3) |

All boards use the same topics, messages and `config.json` format, so the broker, the gateway and the dashboard do not need to know which board is behind a device. The exceptions are some requests for the whole device on the ESP8266: see [its guide](src/esp8266/README.md#protocol-version).

## Getting started

1. Choose the board in the table above and open its guide.
2. Flash MicroPython.
3. Fill in a copy of the `config.json` of the board (see [Configuration](#configuration)). Never commit the WiFi password.
4. Choose a sensor file from `examples/<board>/`, or write one (see [Adding sensors](#adding-sensors)).
5. Upload the files in the order given in the guide and reset the board.

You need a WiFi network in the band of the board (2.4 GHz on all the boards above), an MQTT broker the board can reach (e.g. Mosquitto), and Python 3 with [`mpremote`](https://docs.micropython.org/en/latest/reference/mpremote.html) on the PC.

## Configuration

```json
{
    "deviceName": "node-01",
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
| `deviceName` | Unique identifier for the device. Used in MQTT topics. Convention: board prefix and label ID, in lower case (`esp8266-n01`, `pico-w01`, `xiao-x01`). |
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
| `sensors` | List of sensor/actuator functions available on this device. Each `name` must match a function in `sensors.py`. On boards that use `src/common/tatu.py`, `"actuator": true` leaves the function out of the requests for the whole device: it only answers to its own name. |
| `defaultFlows` | Optional. FLOW or EVENT requests the device starts by itself at boot (see [Default flows](#default-flows)). |

With the default config, the topics are:
- Subscribe: `dev/node-01/REQ/#`
- Publish responses: `dev/node-01/RES`
- Publish errors: `dev/node-01/ERR`
- Publish presence, retained: `dev/node-01/HEARTBEAT`
- Publish health, retained: `dev/node-01/HEALTH`

Some boards have extra fields: see their guides.

### Default flows

Specified in [TATU v1.1, Default flows](https://github.com/WiserUFBA/soft-iot-tatu-spec/blob/main/PROTOCOL.md#default-flows).

`defaultFlows` lists FLOW or EVENT requests that the device starts by itself after the first successful MQTT connection, without any external request. Each item is exactly a TATU request payload; an item without `sensor` covers the whole device (one task with all sensors, same as `"sensor": "<deviceName>"`).

```json
"defaultFlows": [
    {"method": "FLOW", "time": {"collect": 10, "publish": 60}}
]
```

- Started once per boot. Reconnections do not restart or duplicate them: tasks stay in memory across reconnections.
- Messages on `RES` are identical to those of a requested FLOW or EVENT. Invalid items publish the usual errors on `ERR`; items with another method are ignored.
- A FLOW or EVENT request for the same sensor replaces the default task, and STOP ends it, until the next boot.
- One FLOW of the whole device is usually enough. Boards with little RAM, such as the ESP8266, take only a few tasks at the same time: see the guide.

## Adding sensors

Edit `sensors.py`. Each function name must match an entry in the `sensors` list in `config.json`, and follow the [naming convention](https://github.com/WiserUFBA/soft-iot-tatu-spec/blob/main/SENSOR-NAMING.md).

**Sensor (read-only):** return a value.

```python
from machine import Pin, ADC

_adc = ADC(0)   # the pin depends on the board

def lightSensor():
    return _adc.read_u16()
```

**Actuator (write):** accept an optional value, apply it, return the result.

```python
from machine import Pin

_led = Pin(2, Pin.OUT)   # the pin depends on the board

def ledActuator(value=None):
    if value is not None:
        _led.value(1 if value else 0)
    return bool(_led.value())
```

The files in `examples/<board>/` are ready to use: upload one of them as `sensors.py`. The guide of each board lists them.

## TATU protocol reference

All requests are JSON published to `{topicPrefix}{deviceName}{topicReq}/...`.
All responses are JSON published to `{topicPrefix}{deviceName}{topicRes}`.
Errors are published to `{topicPrefix}{deviceName}{topicErr}`.

### GET: one-shot read

Request:
```json
{"method": "GET", "sensor": "temperatureSensor"}
```

Response:
```json
{
  "header": {"method": "GET", "device": "node-01", "sensor": "temperatureSensor"},
  "payload": {"sensors": [{"temperatureSensor": [24.2]}]}
}
```

Use `"sensor": "node-01"` (the device name), or leave `sensor` out, to read **all** sensors at once. If one of them fails, the response carries the others, and `SENSOR_READ_ERROR` is published on `/ERR` for each one that failed (see [Requests for the whole device](https://github.com/WiserUFBA/soft-iot-tatu-spec/blob/main/PROTOCOL.md#requests-for-the-whole-device)).

### FLOW: periodic collection

Collects values every `collect` seconds and publishes a batch every `publish` seconds.

**Constraints:** `collect` and `publish` must be positive integers, and `publish` must be ≥ `collect` ([time values](https://github.com/WiserUFBA/soft-iot-tatu-spec/blob/main/PROTOCOL.md#time-values)). `1.9`, `"5"` and `true` are refused; `5.0` is 5. The maximum period is 500,000 s (5.8 days), on every board. Invalid values produce an error on `/ERR` and the task is not created.

Request:
```json
{"method": "FLOW", "sensor": "temperatureSensor", "time": {"collect": 5, "publish": 30}}
```

Response (published every `publish` seconds):
```json
{
  "header": {
    "method": "FLOW", "device": "node-01", "sensor": "temperatureSensor",
    "time": {"collect": 5, "publish": 30}
  },
  "payload": {"sensors": [{"temperatureSensor": [24.2, 24.5, 24.5, 24.8, 24.5, 24.5]}]}
}
```

Runs continuously until a STOP command is received. A read error does not end the task: the sample is left out of the batch (an empty list if every read of that sensor failed) and `SENSOR_READ_ERROR`, with the message `<sensor>: <error>`, is published on `/ERR` once per sensor per batch.

FLOW and EVENT in windowed mode keep at most 30 samples per sensor per window; the ones collected beyond that are dropped ([buffer limits](https://github.com/WiserUFBA/soft-iot-tatu-spec/blob/main/PROTOCOL.md#buffer-limits)). To receive them all, keep `publish` at or below 30 times `collect`.

### EVENT: change detection

Polls the sensor every `collect` seconds and publishes when the value changes. The current value is published immediately on creation as a reference baseline.

**Constraints:** `collect` must be a positive integer and `publish` (if given) must be `0` or an integer ≥ `collect`, with the same maximum as in FLOW. Invalid values produce an error on `/ERR` and the task is not created.

#### Immediate mode (`publish` omitted or `0`)

Publishes as soon as a change is detected.

Request:
```json
{"method": "EVENT", "sensor": "lightSensor", "time": {"collect": 1}}
```

Response on creation (initial value):
```json
{
  "header": {"method": "EVENT", "device": "node-01", "sensor": "lightSensor", "time": {"collect": 1, "publish": 0}},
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
  "header": {"method": "EVENT", "device": "node-01", "sensor": "lightSensor", "time": {"collect": 1, "publish": 30}},
  "payload": {"sensors": [{"lightSensor": [842, 901, 876]}]}
}
```

For the whole device, the initial response carries all the sensors, and each of the next ones only those that changed.

Runs continuously until a STOP command is received. On a read error the sensor keeps its last value and `SENSOR_READ_ERROR` (`<sensor>: <error>`) is published on `/ERR` once, until the next good read.

### POST: actuator write

Request:
```json
{"method": "POST", "sensor": "ledActuator", "value": true}
```

Response:
```json
{
  "header": {"method": "POST", "device": "node-01", "sensor": "ledActuator", "value": true},
  "payload": {"value": true}
}
```

### STOP: stop an ongoing operation

Stops a running FLOW or EVENT operation.

Request:
```json
{"method": "STOP", "sensor": "temperatureSensor", "target": "FLOW"}
```

- `target`: the method to stop (`"FLOW"` or `"EVENT"`). Defaults to `"FLOW"` if omitted.
- `sensor`: required, must match the sensor name used in the original FLOW/EVENT request. Omitting it produces a `INVALID_PARAMS` error. If the target task is not found, produces a `STOP_NOT_FOUND` error.

### Error response

Published to `/ERR` when a request cannot be fulfilled:
```json
{"code": "SENSOR_NOT_FOUND", "message": "unknownSensor"}
```

| Code | Cause |
|---|---|
| `SENSOR_NOT_FOUND` | Sensor name not in `config.json`; POST without `sensor` or with the device name |
| `INVALID_PARAMS` | Missing or invalid `time` fields; STOP without `sensor` |
| `UNKNOWN_METHOD` | Unrecognised `method` value |
| `STOP_NOT_FOUND` | STOP target task is not running |
| `SENSOR_READ_ERROR` | Exception while reading or writing the sensor |

## Presence and health

Specified in TATU v1.1, [Presence](https://github.com/WiserUFBA/soft-iot-tatu-spec/blob/main/PROTOCOL.md#presence-heartbeat) and [Health](https://github.com/WiserUFBA/soft-iot-tatu-spec/blob/main/PROTOCOL.md#health-health).

Same contract as the Raspberry Pi TATU (`soft-iot-tatu-python`) and the AI Box ([WiserUFBA/iot-infrastructure#49](https://github.com/WiserUFBA/iot-infrastructure/issues/49)).

After each connection to the broker the device publishes on `{topicPrefix}{deviceName}/HEARTBEAT`, retained:

```json
{"device": "node-01", "status": "ok"}
```

Before connecting it leaves a Last Will on the same topic, retained and with QoS 1, that the broker publishes when the connection ends without DISCONNECT (device hung, no power or no network). With the 60 s keepalive it comes at most 90 s after the failure:

```json
{"device": "node-01", "status": "error", "reason": "offline"}
```

The `ok` goes with QoS 0: in `umqtt.simple`, a QoS 1 publish waits for the PUBACK inside `publish()`. The Last Will can be QoS 1 because the broker delivers it.

Right after each connection and then every 5 minutes, the device publishes on `{topicPrefix}{deviceName}/HEALTH`, retained:

```json
{"device": "node-01", "sinal": -61, "ap": "02:00:00:00:aa:09", "freq": 2427, "heap_livre": 166192, "temp": 33.6, "ligado_h": 38.8, "conexoes": 3, "reset": 6, "watchdog": null, "fase": null}
```

| Field | Meaning |
|---|---|
| `sinal` | WiFi RSSI in dBm |
| `ap` | BSSID of the access point, or `null` when the device does not know it. Same field as on the Raspberry Pi |
| `freq` | Frequency of the current channel in MHz (2412 to 2472). Same field as on the Raspberry Pi |
| `heap_livre` | `gc.mem_free()` after a `gc.collect()`, in bytes |
| `temp` | Temperature of the chip in °C, on boards that can measure it |
| `ligado_h` | Hours since boot |
| `conexoes` | Broker connections since boot (1 = no reconnection) |
| `reset` | Why the board last started, with the codes of the ESP8266 on every board: 1 hardware watchdog, 2 fatal exception, 3 software watchdog, 4 `machine.reset()`, 5 deep sleep wake-up, 6 power or reset pin |
| `watchdog` | Why the TATU watchdog reset the device, or `null`: `parado` (the loop stopped) or `sem_broker` (30 minutes without a broker) |
| `fase` | Where the loop was when the last reset happened, or `null`: `wifi`, `ap` (choosing the access point), `mqtt` (connecting), `msg` (`check_msg()`), `ler` (reading a sensor), `pub` (publishing), `saude` (`HEALTH`), `ping`, `fecha` (closing the old socket) or `dorme` (the pause of the loop). After a power cut it is usually `null` |

The guide of each board says which of these values it produces and how.

To clear the retained messages of a device taken out of service: `mosquitto_pub -r -n -t dev/<deviceName>/HEARTBEAT` and the same for `HEALTH`.

## Adding a board

1. Create `src/<board>/` with:
   - `placa.py`: what depends on the board. It needs the same functions as [`src/pico-w/placa.py`](src/pico-w/placa.py): WiFi (`wifi_ok`, `conectar_wifi`, `desconectar_wifi`, `ap_melhor`), watchdog (`iniciar_watchdog`, `parar_watchdog`, `vivo`, `esperar`), `fase` and `saude`.
   - `main.py`: the loop. Start from [`src/pico-w/main.py`](src/pico-w/main.py).
   - `config.json`, with placeholders in place of the network and the broker.
   - `README.md`: requirements, installation, sensor files, watchdog and health of the board.
2. Use [`src/common/tatu.py`](src/common/tatu.py) without changes. It does not import `machine` or `network`. The ESP8266 has its own `tatu.py` because it does not have enough RAM for this one.
3. Put the sensor files in `examples/<board>/sensors_<name>.py`.
4. Add a line to the [boards table](#boards).

## Tests

The tests run on the PC, with CPython, against a minimal local broker. They do not replace the test on the board.

```bash
curl -o umqtt_simple.py https://raw.githubusercontent.com/micropython/micropython-lib/master/micropython/umqtt.simple/umqtt/simple.py
python tests/test_tatu_common.py                    # src/common/tatu.py, with a fake clock
python tests/test_tatu_esp8266.py                   # src/esp8266/tatu.py, GET and POST
python tests/test_pico_w.py umqtt_simple.py         # Pico W, about 2 min
python tests/test_xiao_esp32s3.py umqtt_simple.py   # XIAO ESP32-S3, about 2 min
python tests/test_default_flows.py umqtt_simple.py  # ESP8266, about 2 min
```

## Related projects

- [soft-iot-tatu-spec](https://github.com/WiserUFBA/soft-iot-tatu-spec): canonical protocol specification
- [soft-iot-tatu-python](https://github.com/WiserUFBA/soft-iot-tatu-python): CPython version (Raspberry Pi, PC)
- [MicroPython documentation](https://docs.micropython.org/en/latest/)
- [umqtt library](https://github.com/micropython/micropython-lib/tree/master/micropython/umqtt.simple)
