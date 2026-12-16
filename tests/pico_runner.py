"""Runs the Pico W TATU (main.py, placa.py, tatu.py) on CPython, with minimal stand-ins
for the MicroPython modules and the original umqtt.simple from micropython-lib.

Usage (cwd = device folder with the files above, sensors.py and config.json):
    python pico_runner.py <path to umqtt/simple.py>

State that survives a reset lives in files of the device folder: reset_cause.txt (absent:
power on) and scratch0.txt (watchdog scratch register). A reset ends the process with
exit code 3. Files a test can write while the device runs:
    wifi_off.txt    the station is out of the access point
    aps_sim.json    access points in reach, read on every call (see _WLAN)
    ctrl_c.txt      Ctrl-C on the REPL
Every WLAN call is appended to wlan_calls.txt.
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
gc.mem_free = lambda: 150000
json_dumps = json.dumps
json.dumps = lambda obj: json_dumps(obj, ensure_ascii=False)  # like MicroPython

_T0 = time.monotonic()
time.ticks_ms = lambda: int((time.monotonic() - _T0) * 1000)
time.ticks_add = lambda a, b: a + b
time.ticks_diff = lambda a, b: a - b
time.sleep_ms = lambda ms: time.sleep(ms / 1000)


# --- machine
def _read_int(name, default):
    try:
        with open(name) as f:
            return int(f.read())
    except (OSError, ValueError):
        return default


def _write(name, v):
    with open(name, "w") as f:
        f.write(str(v))


machine = types.ModuleType("machine")
machine.PWRON_RESET, machine.WDT_RESET = 1, 3
_cause = _read_int("reset_cause.txt", machine.PWRON_RESET)
if os.path.exists("reset_cause.txt"):
    os.remove("reset_cause.txt")
machine.reset_cause = lambda: _cause

_CTRL, _CTRL_CLR, _SCRATCH0 = 0x40058000, 0x4005B000, 0x4005800C
_wdt = {"on": False, "fed": 0.0, "ms": 0}
_irq = {"on": True}


def _die():
    _write("reset_cause.txt", machine.WDT_RESET)
    sys.stdout.flush()
    os._exit(3)


class _Mem32:
    def __getitem__(self, addr):
        assert addr == _SCRATCH0, hex(addr)
        return _read_int("scratch0.txt", 0)

    def __setitem__(self, addr, v):
        if addr == _CTRL_CLR:
            assert v == 1 << 30
            _wdt["on"] = False
        else:
            assert addr == _SCRATCH0, hex(addr)
            _write("scratch0.txt", v)


class _WDT:
    def __init__(self, timeout):
        assert 0 < timeout <= 8388
        # TATU_WDT_MS: shorter than on the device
        _wdt.update(on=True, fed=time.monotonic(), ms=int(os.environ.get("TATU_WDT_MS", timeout)))
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self):
        while True:
            time.sleep(0.02)
            if _wdt["on"] and (time.monotonic() - _wdt["fed"]) * 1000 > _wdt["ms"]:
                print("[chip] watchdog reset")
                _die()

    def feed(self):
        _wdt["fed"] = time.monotonic()


class _Timer:
    PERIODIC = 1

    def __init__(self, period, mode, callback):
        self._on = True

        def run():
            while self._on:
                time.sleep(period / 1000)
                if self._on and _irq["on"]:
                    callback(self)
        threading.Thread(target=run, daemon=True).start()

    def deinit(self):
        self._on = False


class _ADC:
    def __init__(self, n):
        assert n == 4

    def read_u16(self):
        return 14000  # 27.6 °C


class _Pin:
    OUT = 1

    def __init__(self, name, mode):
        self._v = 0

    def value(self, v=None):
        if v is None:
            return self._v
        self._v = v


machine.mem32, machine.WDT, machine.Timer, machine.ADC, machine.Pin = _Mem32(), _WDT, _Timer, _ADC, _Pin
machine.reset = _die
machine.disable_irq = lambda: _irq.update(on=False)
sys.modules["machine"] = machine


# --- network
#
# aps_sim.json: list of {"bssid": "aa:bb:..", "canal": 4, "sinal": -36, "nossa": true}.
# "nome" gives it a visible name (absent: hidden network). "nossa": false is another
# network (connecting to its bssid fails with STAT_NO_AP_FOUND), "fora": true leaves it
# out of reach, "sem_varredura": true hides it from the scan. connect() without bssid joins
# the one marked "sdk": true, else the first of the network. Without the file the scan
# finds nothing and connect() without bssid joins a default one (-55 dBm, channel 6).
_DEFAULT_AP = {"bssid": None, "canal": 6, "sinal": -55}


class _WLAN:
    PM_NONE = 0xA11140
    _on, _ap, _ready, _failed = False, None, float("inf"), False

    def __init__(self, iface):
        pass

    @staticmethod
    def _log(call):
        with open("wlan_calls.txt", "a") as f:
            f.write(call + "\n")

    @staticmethod
    def _aps():
        try:
            with open("aps_sim.json") as f:
                return [a for a in json.load(f) if not a.get("fora")]
        except OSError:
            return None

    def _current(self):
        aps = self._aps()
        if self._ap is None or aps is None:
            return _DEFAULT_AP if self._ap is None else None
        return next((a for a in aps if a["bssid"] == self._ap), None)

    def active(self, v=None):
        if v is None:
            return self._on
        self._log("active(%s)" % v)
        self._on = v

    def deinit(self):
        self._log("deinit")
        self._on = False
        self.disconnect(False)

    def config(self, param=None, pm=None):
        if pm is not None:
            assert self._on and pm == self.PM_NONE
            return None
        assert param == "channel"
        return (self._current() or _DEFAULT_AP)["canal"]

    def scan(self):
        assert self._on
        self._log("scan")
        return [(a.get("nome", "").encode() or b"\x00" * 8, bytes.fromhex(a["bssid"].replace(":", "")),
                 a["canal"], a["sinal"], 5, 1) for a in self._aps() or [] if not a.get("sem_varredura")]

    def connect(self, ssid, key=None, bssid=None):
        assert self._on and (key is None or key)
        aps = self._aps()
        self._ready, self._failed = time.monotonic() + 0.3, False
        if bssid is not None:
            b = ":".join("%02x" % x for x in bssid)
            self._log("connect " + b)
            a = next((a for a in aps or [] if a["bssid"] == b), None)
            self._ap = b
            self._failed = not (a and a.get("nossa"))
            return
        self._log("connect")
        self._ap = None
        if aps is not None:
            ours = [a for a in aps if a.get("nossa")]
            pick = next((a for a in ours if a.get("sdk")), ours[0] if ours else None)
            self._ap, self._failed = (pick["bssid"], False) if pick else (None, True)

    def disconnect(self, log=True):
        if log:
            self._log("disconnect")
        self._ap, self._ready, self._failed = None, float("inf"), False

    def isconnected(self):
        return (self._on and not os.path.exists("wifi_off.txt") and not self._failed
                and time.monotonic() >= self._ready and self._current() is not None)

    def ifconfig(self):
        return ("127.0.0.1", "255.0.0.0", "127.0.0.1", "127.0.0.1")

    def status(self, param=None):
        if param == "rssi":
            return (self._current() or _DEFAULT_AP)["sinal"] if self.isconnected() else 0
        if self.isconnected():
            return 3
        if time.monotonic() < self._ready:
            return 1 if self._ready != float("inf") else 0
        return -2


network = types.ModuleType("network")
network.STA_IF = 0
network.WLAN = _WLAN
network.country = lambda c: _WLAN._log("country " + c)
network.hostname = lambda h: _WLAN._log("hostname " + h)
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
