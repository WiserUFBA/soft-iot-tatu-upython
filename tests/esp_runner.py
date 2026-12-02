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
import time as _time
import types

UMQTT_SRC = sys.argv[1]
sys.path.insert(0, os.getcwd())

# ujson -> json
sys.modules["ujson"] = json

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


# network: Wi-Fi always connected
class _WLAN:
    def __init__(self, iface):
        pass

    def active(self, v=None):
        return True

    def connect(self, ssid, pwd):
        pass

    def isconnected(self):
        return True

    def ifconfig(self):
        return ("127.0.0.1", "255.0.0.0", "127.0.0.1", "127.0.0.1")


network = types.ModuleType("network")
network.STA_IF = 0
network.WLAN = _WLAN
sys.modules["network"] = network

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

runpy.run_path("boot.py", run_name="__main__")
