# TATU on the Seeed Studio XIAO ESP32-S3 Plus

MicroPython TATU for the Seeed Studio XIAO ESP32-S3 Plus (ESP32-S3R8, 16 MiB flash, 8 MiB PSRAM, 2.4 GHz WiFi), used with the Grove Base for XIAO. The configuration fields, the protocol and the `HEARTBEAT` and `HEALTH` messages, common to all boards, are in the [main README](../../README.md).

> **Not tested on the board yet.** The code and this guide were written from the MicroPython v1.29.0 source of the esp32 port and checked by the simulated test only. The steps marked *to confirm* are checked on the bench when the first board arrives.

| File | Goes to the board as | What it does |
|---|---|---|
| [`src/common/tatu.py`](../common/tatu.py) | `tatu.py` | The protocol: GET, FLOW, EVENT, POST, STOP, errors, `HEARTBEAT` and `HEALTH`. The same file as on the Pico W |
| [`placa.py`](placa.py) | `placa.py` | What depends on the board: WiFi, watchdog, loop phase, health values |
| [`main.py`](main.py) | `main.py` | The loop: connects, serves requests, reconnects. A copy of the Pico W one |
| [`config.json`](config.json) | `config.json` | Device name, network, broker, sensors and default flows |
| `examples/xiao-esp32s3/sensors_*.py` | `sensors.py` | One function per sensor or actuator |

## Install

Tools on the PC: Python 3 and `python -m pip install esptool mpremote`. On Windows replace `/dev/ttyACM0` with the COM port (e.g. `COM6`; `python -m mpremote connect list` shows it). Run everything from the root of the repository.

1. Connect the WiFi antenna that comes in the box to the U.FL connector of the board before you power it. The board has no antenna on the PCB.

2. Put the board in bootloader mode: hold BOOT, plug the USB cable in, release BOOT. A new serial port appears (the port in bootloader mode may have another number than the one MicroPython uses later).

3. Flash MicroPython: download `SEEED_XIAO_ESP32S3-*.bin` from https://micropython.org/download/SEEED_XIAO_ESP32S3/ (the same file serves the XIAO ESP32S3 and the Plus) and run:

```bash
python -m esptool --chip esp32s3 --port /dev/ttyACM0 erase_flash
python -m esptool --chip esp32s3 --port /dev/ttyACM0 write_flash 0 SEEED_XIAO_ESP32S3-*.bin
```

Then press RESET on the board (or unplug and plug it). The REPL is on the native USB port.

4. Check the board:

```bash
python -m mpremote connect /dev/ttyACM0 exec "import esp, gc, network; print(esp.flash_size(), gc.mem_free(), network.WLAN(network.AP_IF).active())"
```

Expected: `16777216`, about 8 MB, and `False`. `16777216` is the flash of the Plus (the XIAO ESP32S3 without Plus has 8 MiB). `False` means the board does not announce a WiFi network of its own (`MicroPython-xxxxxx`): the ESP32 firmware does not turn it on, and `placa.py` turns it off at every boot anyway. *To confirm.*

`umqtt.simple` comes with the firmware: no `mip install`.

5. Fill in `deviceName`, `ssid`, `ssidPassword` and `mqttBroker` in a copy of `src/xiao-esp32s3/config.json` outside the repository, so the password is never committed.

6. Upload, with `main.py` last:

```bash
python -m mpremote connect /dev/ttyACM0 cp src/common/tatu.py src/xiao-esp32s3/placa.py :
python -m mpremote connect /dev/ttyACM0 cp examples/xiao-esp32s3/sensors_simulado.py :sensors.py
python -m mpremote connect /dev/ttyACM0 cp <your copy>/config.json :config.json
python -m mpremote connect /dev/ttyACM0 cp src/xiao-esp32s3/main.py :
python -m mpremote connect /dev/ttyACM0 reset
```

7. Watch the log with `python -m mpremote connect /dev/ttyACM0` (leave with Ctrl-]). Expected: `wifi ok` with the IP address, then `mqtt ok`.

The files go as source: with the PSRAM the board compiles them at boot with room to spare. There is no `.mpy` step.

### Simulated sensors

`examples/xiao-esp32s3/sensors_simulado.py` needs no module on the board. Temperature and humidity are invented, so use it only with a test broker and with a `deviceName` that is not of a real node (e.g. `xiao-sim`).

| Name | What it does |
|---|---|
| `temperatureSensor`, `humiditySensor` | 10-minute wave with noise |
| `chipTemperatureSensor` | Internal sensor of the ESP32-S3 (real) |
| `ledActuator` | Orange LED of the board (real, lit with its pin at 0): POST `true` or `false` |
| `failActuator` | POST the name of a sensor and it starts to fail; POST `""` to go back |
| `hangActuator` | POST `"laco"` hangs the main loop; `"chip"` hangs the board with interrupts off; `"panico"` writes to address 0, which crashes the board with a fatal exception. All three end in a reset |

## Grove Base for XIAO

The XIAO sits on the Grove Base for XIAO, which has 8 Grove connectors (2 I2C, 1 UART and 5 for digital or analog modules), a power switch and pads for a 3.7 V battery. A node is powered by the USB-C port of the XIAO; the battery pads stay unused.

Seeed publishes the map of connectors to pins only as a picture, and does not state the voltage on the VCC of the connectors. The pins of the ESP32-S3 do not take 5 V. Before plugging in a module:

- measure VCC on a Grove connector with the board powered by USB;
- check which pins each connector carries (`D0` to `D10`, as printed on the base).

*To confirm on the first board, then written here.*

With the MicroPython firmware of the XIAO, pins go by the names printed on the board: `machine.Pin('D0')`, `machine.Pin('A0')`, `machine.Pin('LED')`. I2C is `machine.I2C(0)` on D4 (SDA) and D5 (SCL), the I2C connectors of the base. D0 to D5 and D8 to D10 are on ADC1, which works with the WiFi on, so any connector with one of them can read an analog module (the ESP8266 has a single analog input). `ADC.read()` gives 12 bits (0 to 4095), the scale of the Grove Base HATs of the Raspberry Pi nodes.

## Configuration

Same fields as in the [main README](../../README.md#configuration), plus:

| Field | Description |
|---|---|
| `country` | Optional, default `BR`. On MicroPython v1.29 for the ESP32 the value is only stored: the radio takes the country announced by the access point |

Use `"actuator": true` in the actuators, so a GET or FLOW of the whole device does not call them. POST only reaches names listed in `sensors`; any other name returns `SENSOR_NOT_FOUND`.

## Protocol version and limits

This board follows [TATU v1.2](https://github.com/WiserUFBA/soft-iot-tatu-spec/blob/main/PROTOCOL.md#protocol-versioning), with the same code as the Pico W (`src/common/tatu.py`):

- at most 30 samples per sensor per window in FLOW and in windowed EVENT ([buffer limits](https://github.com/WiserUFBA/soft-iot-tatu-spec/blob/main/PROTOCOL.md#buffer-limits));
- `collect` and `publish` up to 500,000 s ([time values](https://github.com/WiserUFBA/soft-iot-tatu-spec/blob/main/PROTOCOL.md#time-values)): `time.ticks_ms()` wraps around after about 12 days on the ESP32 as on the RP2040.

## Differences from the Pico W version

`tatu.py` and `main.py` are the same. `placa.py` differs where the ESP32 port of MicroPython v1.29 differs from the RP2040 one:

- **Reconnection of the driver:** after a WiFi drop the ESP32 driver keeps trying to connect by itself, and a scan fails while it tries. Before each scan and each attempt, `placa.py` cancels the pending connection (`disconnect()`).
- **Connection status:** failures are positive codes (201 no access point found, 202 wrong password), not negative ones. A failure is any status other than `STAT_IDLE`, `STAT_CONNECTING` and `STAT_GOT_IP`. The status keeps the code of the last failure until the next event of the driver, even after a new `connect()`: the same code as before the attempt only counts as a new failure once the status has gone through `STAT_IDLE` or `STAT_CONNECTING`, or after 3 s.
- **Radio off and on** after 3 failed attempts in a row: `active(False)` and `active(True)` (the ESP32 `WLAN` has no `deinit()`).
- **Hidden networks:** the `hidden` field of the scan is always `False`; as on the Pico W, a hidden network is one with an empty name.
- **Own WiFi network:** turned off every time the radio is turned on.
- **Power saving of the radio:** disabled, as on the Pico W. The ESP32-S3 runs warmer: watch `temp` in `HEALTH`.

## Watchdog

Two layers, as on the Pico W:

- The task watchdog of ESP-IDF (`machine.WDT`, 30 s), fed every 2 s by `machine.Timer(0)`. The timer callback only runs while the interpreter runs: if it stops, the timer stops with it and the watchdog resets the board. The ESP32 has no 8.4 s cap like the RP2040; 30 s leave room for a DNS query with no answer and, later, a TLS handshake.
- The same timer checks the main loop. With the loop stopped for 1 minute (`parado`) or no broker for 30 minutes (`sem_broker`), it notes the reason and resets.

The reason and the phase of the loop stay in the RTC memory (`machine.RTC().memory()`), which survives every reset except a power cut, and go out in the next `HEALTH`.

Ctrl-C stops TATU. MicroPython cannot turn the watchdog of the ESP32 off, and a soft reset does not turn it off either: Ctrl-C sets it to 24 hours, so the REPL and `mpremote cp` work with no reset in the middle. Ctrl-D or a reset starts TATU again, with the watchdog back at 30 s. *To confirm.*

## Health

`HEALTH` has all the fields of the [main README](../../README.md#presence-and-health). `temp` comes from the internal sensor of the ESP32-S3, calibrated by ESP-IDF and rounded by MicroPython to whole degrees. `heap_livre` counts the PSRAM: about 8 MB. `reset` is one of these:

| `reset` | `watchdog` | What happened |
|---|---|---|
| 6 | `null` | Power on, RESET button or brownout (MicroPython reports the three the same way) |
| 1 | `null` | Watchdog of the chip: the board hung. `fase` says where |
| 2 | `null` | Fatal exception with TATU running. `fase` says where |
| 4 | `parado` or `sem_broker` | TATU watchdog. `fase` says where |
| 4 | `null` | `machine.reset()` or `mpremote reset` at the REPL, or Ctrl-D |

For MicroPython on the ESP32, `machine.reset()` and a fatal exception are the same reset cause. `placa.py` tells them apart by the mark in the RTC memory: a reset with a loop phase and no reason is a fatal exception. A `machine.reset()` called by a sensor function while TATU runs is therefore reported as 2.

## Tests

```bash
curl -o umqtt_simple.py https://raw.githubusercontent.com/micropython/micropython-lib/master/micropython/umqtt.simple/umqtt/simple.py
python tests/test_tatu_common.py                     # the protocol, with a fake clock
python tests/test_xiao_esp32s3.py umqtt_simple.py    # main.py and placa.py against a local broker, about 2 min
```

[`tests/xiao_runner.py`](../../tests/xiao_runner.py) stands in for the MicroPython modules of the esp32 port and lists what it copies from them. The tests run on the PC and do not replace the test on the board.
