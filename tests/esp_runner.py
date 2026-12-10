"""Runs the MicroPython TATU boot.py on CPython, with minimal stand-ins for the
MicroPython modules and the original umqtt.simple from micropython-lib.

Usage (cwd = device folder with boot.py, tatu.py, sensors.py and config.json):
    python esp_runner.py <path to umqtt/simple.py>
"""
import gc
import json
import os
import runpy
import socket as _socket
import sys
import threading
import time as _time
import types

UMQTT_SRC = sys.argv[1]
sys.path.insert(0, os.getcwd())

# ujson -> json, but dumps keeps non-ASCII characters as they are, like MicroPython
# (CPython escapes them by default, which would hide a length counted in characters)
ujson = types.ModuleType("ujson")
ujson.load, ujson.loads = json.load, json.loads
ujson.dumps = lambda obj: json.dumps(obj, ensure_ascii=False)
sys.modules["ujson"] = ujson

# micropython.const: inlined by mpy-cross on the device, a plain value here
micropython = types.ModuleType("micropython")
micropython.const = lambda x: x
sys.modules["micropython"] = micropython

# gc.mem_free does not exist on CPython
gc.mem_free = lambda: 30000

# utime
utime = types.ModuleType("utime")
_T0 = _time.monotonic()
utime.ticks_ms = lambda: int((_time.monotonic() - _T0) * 1000)
utime.ticks_add = lambda a, b: a + b
utime.ticks_diff = lambda a, b: a - b
utime.sleep = _time.sleep
utime.sleep_ms = lambda ms: _time.sleep(ms / 1000)
utime.sleep_us = lambda us: _time.sleep(us / 1e6)
sys.modules["utime"] = utime


# network: Wi-Fi connected, except while the file wifi_off.txt exists in the device
# folder (station out of the AP, status STAT_NO_AP_FOUND). Calls to active(),
# connect(), disconnect() and scan() are appended to wlan_calls.txt, so a test can
# see what boot.py did.
#
# Access points come from aps_sim.json in the device folder, read on every call so a
# test can change them while the device runs: a list of {"bssid": "aa:bb:..",
# "canal": 4, "sinal": -36, "nossa": true}, all hidden networks. "nossa": false is
# another hidden network on the same AP (connect with its bssid fails with
# STAT_NO_AP_FOUND), "fora": true leaves the AP out of reach and "sem_varredura": true
# hides it from the scan (only connect() without bssid finds it). Without the file the
# scan finds nothing and connect() without bssid joins a default AP (-55 dBm,
# channel 6). connect() without bssid joins the AP marked "sdk": true, else the
# first one of the network in reach, like the SDK that does not pick the strongest.
_DEFAULT_AP = {"bssid": None, "canal": 6, "sinal": -55}
_wlan = {"ap": None, "pronto": 0.0, "falha": False}


def _aps_sim():
    try:
        with open("aps_sim.json") as f:
            return [a for a in json.load(f) if not a.get("fora")]
    except OSError:
        return None


def _ap_atual():
    aps = _aps_sim()
    b = _wlan["ap"]
    if b is None or aps is None:
        return _DEFAULT_AP if b is None else None
    return next((a for a in aps if a["bssid"] == b), None)


class _WLAN:
    def __init__(self, iface):
        pass

    def _log(self, call):
        with open("wlan_calls.txt", "a") as f:
            f.write("%.3f %s\n" % (_time.time(), call))

    def active(self, v=None):
        if v is not None:
            self._log("active(%s)" % v)
        return True

    def connect(self, ssid, pwd, bssid=None):
        aps = _aps_sim()
        _wlan["pronto"] = _time.monotonic() + 0.3
        _wlan["falha"] = False
        if bssid is not None:
            b = ":".join("%02x" % x for x in bssid)
            self._log("connect bssid=%s" % b)
            a = next((a for a in aps or [] if a["bssid"] == b), None)
            if a and a.get("nossa"):
                _wlan["ap"] = b
            else:
                _wlan["ap"], _wlan["falha"] = None, True
            return
        self._log("connect")
        if aps is None:
            _wlan["ap"] = None
            return
        nossas = [a for a in aps if a.get("nossa")]
        escolha = next((a for a in nossas if a.get("sdk")), nossas[0] if nossas else None)
        _wlan["ap"] = escolha["bssid"] if escolha else None
        _wlan["falha"] = escolha is None

    def disconnect(self):
        self._log("disconnect")
        _wlan["ap"], _wlan["falha"], _wlan["pronto"] = None, True, float("inf")

    def scan(self):
        self._log("scan")
        return [(b"", bytes(int(x, 16) for x in a["bssid"].split(":")), a["canal"], a["sinal"], 3, 1)
                for a in _aps_sim() or [] if not a.get("sem_varredura")]

    def isconnected(self):
        return (not os.path.exists("wifi_off.txt") and not _wlan["falha"]
                and _time.monotonic() >= _wlan["pronto"] and _ap_atual() is not None)

    def ifconfig(self):
        return ("127.0.0.1", "255.0.0.0", "127.0.0.1", "127.0.0.1")

    def config(self, param):
        a = _ap_atual() or _DEFAULT_AP
        return a["canal"]

    def status(self, param=None):
        if param == "rssi":
            a = _ap_atual() or _DEFAULT_AP
            return a["sinal"]
        if self.isconnected():
            return 5
        if os.path.exists("wifi_off.txt") or _wlan["falha"]:
            return 3
        return 1


network = types.ModuleType("network")
network.STA_IF = 0
network.STAT_CONNECTING = 1
network.STAT_WRONG_PASSWORD = 2
network.STAT_NO_AP_FOUND = 3
network.STAT_CONNECT_FAIL = 4
network.STAT_GOT_IP = 5
network.WLAN = _WLAN
sys.modules["network"] = network

# machine: the RTC memory and the reset cause live in files in the device folder,
# so they survive the process restart that stands for a reboot. machine.reset()
# ends the process with exit code 3 and leaves reset cause 4 (SOFT_RESTART) for
# the next start; without that file the cause is 0 (power on).
machine = types.ModuleType("machine")
_CAUSE_FILE, _RTC_FILE = "reset_cause.txt", "rtc_memory.bin"
try:
    with open(_CAUSE_FILE) as f:
        _cause = int(f.read())
    os.remove(_CAUSE_FILE)
except OSError:
    _cause = 0
machine.reset_cause = lambda: _cause


class _RTC:
    def memory(self, data=None):
        if data is None:
            try:
                with open(_RTC_FILE, "rb") as f:
                    return f.read()
            except OSError:
                return b""
        with open(_RTC_FILE, "wb") as f:
            f.write(data)


def _reset():
    with open(_CAUSE_FILE, "w") as f:
        f.write("4")
    sys.stdout.flush()
    os._exit(3)


class _Timer:
    PERIODIC = 1

    def __init__(self, tid):
        self._on = False

    def init(self, period, mode, callback):
        self._on = True

        def run():
            while self._on:
                _time.sleep(period / 1000)
                if self._on:
                    callback(self)
        threading.Thread(target=run, daemon=True).start()

    def deinit(self):
        self._on = False


machine.RTC = _RTC
machine.reset = _reset
machine.Timer = _Timer
sys.modules["machine"] = machine

esp = types.ModuleType("esp")
esp.osdebug = lambda x: None
sys.modules["esp"] = esp


# MicroPython socket: read() returns None with no data in non-blocking mode and
# b"" at end of connection; write() takes the length as second argument.
class _USock:
    def __init__(self, *a):
        self._s = _socket.socket(_socket.AF_INET, _socket.SOCK_STREAM)
        self._blocking = True

    def settimeout(self, t):
        # None: blocking; 0: non-blocking; > 0: blocking for up to t s, then OSError
        self._s.settimeout(t)
        self._blocking = t != 0

    def setblocking(self, b):
        self._s.setblocking(b)
        self._blocking = b

    def connect(self, addr):
        self._s.connect(addr)

    def read(self, n):
        if not self._blocking:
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
        if isinstance(data, str):  # the MicroPython socket accepts str
            data = data.encode()
        data = bytes(data if n is None else data[:n])
        self._s.sendall(data)
        return len(data)

    def close(self):
        self._s.close()


usocket = types.ModuleType("usocket_shim")
usocket.socket = _USock
usocket.getaddrinfo = lambda host, port, *a: _socket.getaddrinfo(host, port, _socket.AF_INET, _socket.SOCK_STREAM)

with open(UMQTT_SRC) as f:
    src = f.read()
umqtt = types.ModuleType("umqtt")
simple = types.ModuleType("umqtt.simple")
simple.__dict__["socket"] = usocket
exec(compile(src.replace("import socket\n", "", 1), UMQTT_SRC, "exec"), simple.__dict__)
umqtt.simple = simple
sys.modules["umqtt"] = umqtt
sys.modules["umqtt.simple"] = simple

# Shorter health and watchdog times for the test: TATU_TIMES="health,parado,sem_broker,periodo" in ms
if os.environ.get("TATU_TIMES"):
    import tatu
    tatu._HEALTH_MS, tatu._PARADO_MS, tatu._SEM_BROKER_MS, tatu._WD_PERIODO_MS = (
        int(x) for x in os.environ["TATU_TIMES"].split(","))
# Shorter interval between access point searches while running, in ms
if os.environ.get("TATU_AP_TROCA_MS"):
    import tatu
    tatu._AP_TROCA_MS = int(os.environ["TATU_AP_TROCA_MS"])

runpy.run_path("boot.py", run_name="__main__")
