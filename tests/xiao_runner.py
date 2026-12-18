"""Runs the XIAO ESP32-S3 TATU (main.py, placa.py, tatu.py) on CPython, with minimal
stand-ins for the MicroPython modules of the esp32 port (v1.29) and the original
umqtt.simple from micropython-lib.

Usage (cwd = device folder with the files above, sensors.py and config.json):
    python xiao_runner.py <path to umqtt/simple.py>

State that survives a reset lives in files of the device folder: reset_cause.txt (absent:
power on) and rtc_mem.bin (machine.RTC().memory()). A reset ends the process with exit
code 3. Files a test can write while the device runs:
    wifi_off.txt    the station is out of the access point
    aps_sim.json    access points in reach, read on every call (see _STA)
    ctrl_c.txt      Ctrl-C on the REPL
Every WLAN call is appended to wlan_calls.txt and every machine.WDT() timeout to
wdt_calls.txt.

What the stand-ins copy from the esp32 port, as read in its source:
- reset_cause(): machine.reset() and a fatal exception (panic) are both HARD_RESET;
  the task watchdog is WDT_RESET.
- machine.WDT(timeout) reconfigures the task watchdog; there is no way to stop it.
- machine.Timer needs an id (0 to 3); its callback is scheduled (soft).
- WLAN.status(): positive failure codes (201 no access point found), and the reason of the
  last failure stays until the next event of the driver, even after a new connect().
  disconnect() of a station that was connecting or connected posts the event
  ASSOC_LEAVE (8, read as STAT_IDLE) a moment later (here 150 ms, after the first poll
  of placa._tentar(), so that the stale code is seen).
- After a failure the driver keeps trying to connect by itself, and scan() fails
  ("Wifi Internal Error") while it tries.
- scan() returns hidden = False for every network; there is no WLAN.deinit().
"""
import _thread
import gc
import json
import os
import runpy
import socket as _socket
import sys
import threading
import time
import types

sys.path.insert(0, os.getcwd())
gc.mem_free = lambda: 8000000
json_dumps = json.dumps
json.dumps = lambda obj: json_dumps(obj, ensure_ascii=False)  # like MicroPython

_T0 = time.monotonic()
time.ticks_ms = lambda: int((time.monotonic() - _T0) * 1000)
time.ticks_add = lambda a, b: a + b
time.ticks_diff = lambda a, b: a - b
time.sleep_ms = lambda ms: time.sleep(ms / 1000)


# --- machine
def _read(name, default):
    try:
        with open(name, "rb") as f:
            return f.read()
    except OSError:
        return default


def _write(name, v):
    with open(name, "wb") as f:
        f.write(v)


machine = types.ModuleType("machine")
machine.PWRON_RESET, machine.HARD_RESET, machine.WDT_RESET = 1, 2, 3
machine.DEEPSLEEP_RESET, machine.SOFT_RESET = 4, 5
_cause = int(_read("reset_cause.txt", b"1"))
if os.path.exists("reset_cause.txt"):
    os.remove("reset_cause.txt")
machine.reset_cause = lambda: _cause

_wdt = {"on": False, "fed": 0.0, "ms": 0}
_irq = {"on": True}


def _die(cause, why):
    print("[chip] " + why)
    _write("reset_cause.txt", str(cause).encode())
    sys.stdout.flush()
    os._exit(3)


class _RTC:
    def memory(self, data=None):
        if data is None:
            return _read("rtc_mem.bin", b"")
        assert isinstance(data, bytes) and len(data) <= 2048
        _write("rtc_mem.bin", data)


class _Mem32:
    def __setitem__(self, addr, v):
        assert addr == 0, hex(addr)
        _die(machine.HARD_RESET, "panic: StoreProhibited")


class _WDT:
    _started = False

    def __init__(self, id=0, timeout=5000):
        assert id == 0 and timeout > 0
        with open("wdt_calls.txt", "a") as f:
            f.write("%d\n" % timeout)
        _wdt.update(on=True, fed=time.monotonic(), ms=timeout)
        if not _WDT._started:
            _WDT._started = True
            threading.Thread(target=self._run, daemon=True).start()

    @staticmethod
    def _run():
        while True:
            time.sleep(0.02)
            if _wdt["on"] and (time.monotonic() - _wdt["fed"]) * 1000 > _wdt["ms"]:
                _die(machine.WDT_RESET, "task watchdog")

    def feed(self):
        _wdt["fed"] = time.monotonic()


class _Timer:
    PERIODIC = 1

    def __init__(self, id, mode, period, callback):
        assert id in range(4) and mode == self.PERIODIC
        self._on = True

        def run():
            while self._on:
                time.sleep(period / 1000)
                if self._on and _irq["on"]:
                    callback(self)
        threading.Thread(target=run, daemon=True).start()

    def deinit(self):
        self._on = False


class _Pin:
    OUT = 1

    def __init__(self, name, mode, value=None):
        assert name in ("LED",) or name.startswith(("D", "A")), name
        self._v = value or 0

    def value(self, v=None):
        if v is None:
            return self._v
        self._v = v


machine.RTC, machine.mem32, machine.WDT, machine.Timer, machine.Pin = _RTC, _Mem32(), _WDT, _Timer, _Pin
machine.reset = lambda: _die(machine.HARD_RESET, "machine.reset()")
machine.disable_irq = lambda: _irq.update(on=False)
sys.modules["machine"] = machine

esp32 = types.ModuleType("esp32")
esp32.mcu_temperature = lambda: 41
sys.modules["esp32"] = esp32


# --- network
#
# aps_sim.json: list of {"bssid": "aa:bb:..", "canal": 4, "sinal": -36, "nossa": true}.
# "nome" gives it a visible name (absent: hidden network). "nossa": false is another
# network (connecting to its bssid fails with STAT_NO_AP_FOUND), "fora": true leaves it
# out of reach, "sem_varredura": true hides it from the scan. connect() without bssid joins
# the one marked "sdk": true, else the first of the network. Without the file the scan
# finds nothing and connect() without bssid joins a default one (-55 dBm, channel 6).
_DEFAULT_AP = {"bssid": None, "canal": 6, "sinal": -55}
_IDLE, _CONNECTING, _GOT_IP, _NO_AP_FOUND, _AUTH_FAIL, _ASSOC_LEAVE = 1000, 1001, 1010, 201, 202, 8


def _log(call):
    with open("wlan_calls.txt", "a") as f:
        f.write(call + "\n")


def _aps():
    try:
        with open("aps_sim.json") as f:
            return [a for a in json.load(f) if not a.get("fora")]
    except OSError:
        return None


class _STA:
    PM_NONE = 0
    _on, _requested, _ap, _ok, _ready = False, False, None, False, float("inf")
    _reason, _event = 0, None   # _event: (time, reason) of a disconnect event on its way

    def _current(self):
        aps = _aps()
        if self._ap is None or aps is None:
            return _DEFAULT_AP if self._ap is None else None
        return next((a for a in aps if a["bssid"] == self._ap), None)

    def active(self, v=None):
        if v is None:
            return self._on
        _log("active(%s)" % v)
        self._on = v
        if not v:
            self._requested = False

    def config(self, param=None, pm=None):
        if pm is not None:
            assert self._on and pm == self.PM_NONE
            return None
        assert param == "channel"
        return (self._current() or _DEFAULT_AP)["canal"]

    def scan(self):
        assert self._on
        if self._requested and not self.isconnected():
            raise OSError("Wifi Internal Error")
        _log("scan")
        return [(a.get("nome", "").encode(), bytes.fromhex(a["bssid"].replace(":", "")),
                 a["canal"], a["sinal"], 3, False) for a in _aps() or [] if not a.get("sem_varredura")]

    def connect(self, ssid, key=None, bssid=None):
        assert self._on and (key is None or key)
        aps = _aps()
        self._requested, self._ready = True, time.monotonic() + 0.3
        if bssid is not None:
            assert isinstance(bssid, bytes) and len(bssid) == 6
            b = ":".join("%02x" % x for x in bssid)
            _log("connect " + b)
            a = next((a for a in aps or [] if a["bssid"] == b), None)
            self._ap, self._ok = b, bool(a and a.get("nossa"))
            return
        _log("connect")
        self._ap, self._ok = None, True
        if aps is not None:
            ours = [a for a in aps if a.get("nossa")]
            pick = next((a for a in ours if a.get("sdk")), ours[0] if ours else None)
            self._ap, self._ok = (pick["bssid"], True) if pick else (None, False)

    def disconnect(self):
        _log("disconnect")
        if self._requested:
            self._event = (time.monotonic() + 0.15, _ASSOC_LEAVE)
        self._requested, self._ap, self._ready = False, None, float("inf")

    def isconnected(self):
        return (self._on and self._requested and self._ok and not os.path.exists("wifi_off.txt")
                and time.monotonic() >= self._ready and self._current() is not None)

    def ifconfig(self):
        return ("127.0.0.1", "255.0.0.0", "127.0.0.1", "127.0.0.1")

    def status(self, param=None):
        if param == "rssi":
            return (self._current() or _DEFAULT_AP)["sinal"] if self.isconnected() else 0
        assert param is None
        if self._event and time.monotonic() >= self._event[0]:
            self._reason, self._event = self._event[1], None
        if self.isconnected():
            self._reason = 0
            return _GOT_IP
        if self._requested and time.monotonic() >= self._ready:
            self._reason = _NO_AP_FOUND   # and the driver keeps trying
        if self._reason in (_NO_AP_FOUND, _AUTH_FAIL):
            return self._reason
        if self._reason == _ASSOC_LEAVE:
            return _IDLE
        if self._requested:
            return _CONNECTING
        return _IDLE if self._reason == 0 else self._reason


class _AP:
    _on = False

    def active(self, v=None):
        if v is None:
            return self._on
        _log("ap active(%s)" % v)
        self._on = v


_IFACES = {0: _STA(), 1: _AP()}

network = types.ModuleType("network")
network.STA_IF, network.AP_IF = 0, 1
network.STAT_IDLE, network.STAT_CONNECTING, network.STAT_GOT_IP = _IDLE, _CONNECTING, _GOT_IP
network.STAT_NO_AP_FOUND, network.STAT_WRONG_PASSWORD = _NO_AP_FOUND, _AUTH_FAIL
network.WLAN = lambda iface: _IFACES[iface]
network.WLAN.PM_NONE = _STA.PM_NONE
network.country = lambda c: _log("country " + c)
network.hostname = lambda h: _log("hostname " + h)
sys.modules["network"] = network


# --- socket: read() returns None with no data in non-blocking mode and b"" at end of
# connection; write() takes the length as second argument.
class _USock:
    def __init__(self, *a):
        self._s = _socket.socket(_socket.AF_INET, _socket.SOCK_STREAM)
        self._t = None

    def settimeout(self, t):
        self._s.settimeout(t)
        self._t = t

    def setblocking(self, b):
        self.settimeout(None if b else 0)

    def connect(self, addr):
        self._s.connect(addr)

    def read(self, n):
        if self._t == 0:
            try:
                return self._s.recv(n)
            except BlockingIOError:
                return None
        buf = b""
        while len(buf) < n:
            d = self._s.recv(n - len(buf))
            if not d:
                break
            buf += d
        return buf

    def write(self, data, n=None):
        if isinstance(data, str):
            data = data.encode()
        data = bytes(data if n is None else data[:n])
        self._s.sendall(data)
        return len(data)

    def close(self):
        self._s.close()


_usocket = types.ModuleType("usocket_shim")
_usocket.socket = _USock
_usocket.getaddrinfo = lambda h, p, *a: _socket.getaddrinfo(h, p, _socket.AF_INET, _socket.SOCK_STREAM)
with open(sys.argv[1]) as f:
    _src = f.read()
_simple = types.ModuleType("umqtt.simple")
_simple.__dict__["socket"] = _usocket
exec(compile(_src.replace("import socket\n", "", 1), sys.argv[1], "exec"), _simple.__dict__)
sys.modules["umqtt"] = types.ModuleType("umqtt")
sys.modules["umqtt.simple"] = _simple


def _watch_ctrl_c():
    while not os.path.exists("ctrl_c.txt"):
        time.sleep(0.05)
    _thread.interrupt_main()


threading.Thread(target=_watch_ctrl_c, daemon=True).start()

# Shorter times than on the device, in ms: TATU_SET="placa._PARADO_MS=3000 tatu._HEALTH_MS=1500"
for item in os.environ.get("TATU_SET", "").split():
    name, v = item.split("=")
    mod, name = name.split(".")
    m = __import__(mod)
    assert hasattr(m, name), item
    setattr(m, name, int(v))
# main.py constants are set in the file copied by the test

runpy.run_path("main.py", run_name="__main__")
if os.path.exists("ctrl_c.txt"):
    time.sleep(float(os.environ.get("TATU_REPL_S", "0")))  # sitting at the REPL
