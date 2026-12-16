# TATU on the Raspberry Pi Pico W

MicroPython TATU for the Raspberry Pi Pico W (RP2040 + CYW43439, 2.4 GHz WiFi). Same protocol, topics and `config.json` format as the ESP8266 version, so the broker, the gateway and the dashboard need no change.

| File | Goes to the board as | What it does |
|---|---|---|
| [`src/common/tatu.py`](../common/tatu.py) | `tatu.py` | The protocol: GET, FLOW, EVENT, POST, STOP, errors, `HEARTBEAT` and `HEALTH`. Does not import `machine` or `network`, so it runs on any board with enough RAM |
| [`placa.py`](placa.py) | `placa.py` | What depends on the board: WiFi, watchdog, loop phase, health values |
| [`main.py`](main.py) | `main.py` | The loop: connects, serves requests, reconnects |
| [`config.json`](config.json) | `config.json` | Device name, network, broker, sensors and default flows |
| `examples/pico-w/sensors_*.py` | `sensors.py` | One function per sensor or actuator |

To port TATU to another board, write another `placa.py` with the same functions.

## Install

Tools on the PC: Python 3 and `python -m pip install mpremote`. On Windows replace `/dev/ttyACM0` with the COM port (e.g. `COM5`; `python -m mpremote connect list` shows it). Run everything from the root of the repository.

1. Flash MicroPython: hold BOOTSEL while plugging the board in and copy `RPI_PICO_W-*.uf2`, from https://micropython.org/download/RPI_PICO_W/, to the `RPI-RP2` drive. Use the Pico W file, not the Pico one. The board restarts as a serial port.

2. Install the MQTT client. It does not come with the Pico W firmware:

```bash
python -m mpremote connect /dev/ttyACM0 mip install umqtt.simple
```

3. Fill in `deviceName`, `ssid`, `ssidPassword` and `mqttBroker` in a copy of `src/pico-w/config.json` outside the repository, so the password is never committed.

4. Upload, with `main.py` last:

```bash
python -m mpremote connect /dev/ttyACM0 cp src/common/tatu.py src/pico-w/placa.py :
python -m mpremote connect /dev/ttyACM0 cp examples/pico-w/sensors_simulado.py :sensors.py
python -m mpremote connect /dev/ttyACM0 cp <your copy>/config.json :config.json
python -m mpremote connect /dev/ttyACM0 cp src/pico-w/main.py :
python -m mpremote connect /dev/ttyACM0 reset
```

5. Watch the log with `python -m mpremote connect /dev/ttyACM0` (leave with Ctrl-]). Expected: `wifi ok` with the IP address, then `mqtt ok`.

The files go as source: the board compiles them at boot. There is no `.mpy` step.

### Simulated sensors

`examples/pico-w/sensors_simulado.py` needs no module on the board. Temperature and humidity are invented, so use it only with a test broker and with a `deviceName` that is not of a real node.

| Name | What it does |
|---|---|
| `temperatureSensor`, `humiditySensor` | 10-minute wave with noise |
| `chipTemperatureSensor` | Internal sensor of the RP2040 (real) |
| `ledActuator` | LED of the board (real): POST `true` or `false` |
| `failActuator` | POST the name of a sensor and it starts to fail; POST `""` to go back |
| `hangActuator` | POST `"laco"` hangs the main loop; POST `"chip"` hangs the board with interrupts off. Both end in a watchdog reset |

## Configuration

Same fields as in the [main README](../../README.md#configuration), plus:

| Field | Description |
|---|---|
| `"actuator": true` in an item of `sensors` | The function only answers to its own name (GET, POST, FLOW, EVENT) and stays out of the requests for the whole device |
| `country` | Optional, default `BR`. Regulatory domain of the radio: defines the channels it may use |

POST only reaches names listed in `sensors`; any other name returns `SENSOR_NOT_FOUND`.

## Differences from the ESP8266 version

- **Sensor errors:** any exception of a sensor function, including `OSError` (what the DHT22 and I2C drivers raise), becomes `SENSOR_READ_ERROR`. A GET of the whole device still returns the sensors that worked.
- **EVENT of the whole device:** publishes only the sensors that changed.
- **Reconnection:** any network error closes the connection and opens another at once, then with waits of 2, 4, 8, 16 and 30 s. Every read and write on the socket gives up after 5 s. With no byte from the broker for 75 s, not even the answer to a ping, the connection is considered dead. What was in a FLOW window goes out after the reconnection.
- **WiFi:** after 3 failed attempts in a row the radio is turned off and on. The power saving mode of the radio is disabled.
- **Access point choice:** same idea as on the [ESP8266](../../README.md#access-point-choice). If the network shows its name, only those access points are tried; otherwise, the hidden ones. The `hidden` field of the scan is not used: on the CYW43 it is not 0 even for networks with a name.

## Watchdog

Two layers:

- The hardware watchdog (8 s), fed every 2 s by a `machine.Timer`. If the interpreter stops, the timer stops with it and the chip resets the board.
- The same timer checks the main loop. With the loop stopped for 1 minute (`parado`) or no broker for 30 minutes (`sem_broker`), it notes the reason and resets.

The reason and the phase of the loop stay in a scratch register of the RP2040 watchdog, which survives every reset except a power cut, and go out in the next `HEALTH`.

Ctrl-C stops TATU and turns both layers off, so the REPL and `mpremote cp` work with no reset in the middle. Ctrl-D or a reset starts TATU again.

## Health

`HEALTH` has the [fields of the ESP8266](../../README.md#presence-and-health), plus `temp`, the temperature of the chip in °C. `reset` uses the ESP8266 codes, so whoever reads it does not need to know the board:

| `reset` | `watchdog` | What happened |
|---|---|---|
| 6 | `null` | Power on |
| 1 | `null` | Hardware watchdog: the board hung. `fase` says where |
| 4 | `parado` or `sem_broker` | TATU watchdog. `fase` says where |
| 4 | `null` | `machine.reset()` or `mpremote reset` |

## Tests

```bash
curl -o umqtt_simple.py https://raw.githubusercontent.com/micropython/micropython-lib/master/micropython/umqtt.simple/umqtt/simple.py
python tests/test_tatu_common.py                 # the protocol, with a fake clock
python tests/test_pico_w.py umqtt_simple.py      # main.py and placa.py against a local broker, about 2 min
```

They run on the PC and do not replace the test on the board.
