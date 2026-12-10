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
# folder (station out of the AP, status STAT_NO_AP_FOUND). Calls to active() and
# connect() are appended to wlan_calls.txt, so a test can see what boot.py did.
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

    def connect(self, ssid, pwd):
        self._log("connect")

    def isconnected(self):
        return not os.path.exists("wifi_off.txt")

    def ifconfig(self):
        return ("127.0.0.1", "255.0.0.0", "127.0.0.1", "127.0.0.1")

    def status(self, param=None):
        if param == "rssi":
            return -55
        return 5 if self.isconnected() else 3


network = types.ModuleType("network")
network.STA_IF = 0
network.STAT_CONNECTING = 1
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

runpy.run_path("boot.py", run_name="__main__")
