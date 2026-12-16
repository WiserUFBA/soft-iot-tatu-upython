"""Simulated test of the Pico W TATU: runs the real src/pico-w/main.py, placa.py and
src/common/tatu.py on CPython (tests/pico_runner.py) against a minimal local MQTT broker.
It does not replace the test on the board. The protocol itself is in test_tatu_common.py.

    curl -o umqtt_simple.py https://raw.githubusercontent.com/micropython/micropython-lib/master/micropython/umqtt.simple/umqtt/simple.py
    python tests/test_pico_w.py umqtt_simple.py

Takes about 90 s. Exit code 1 on failure.
"""
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
from mini_broker import MiniBroker  # noqa: E402

UMQTT = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 else ""
DEV = "pico-test"
T = {k: "dev/%s/%s" % (DEV, k) for k in ("REQ", "RES", "ERR", "HEARTBEAT", "HEALTH")}
OK = {"device": DEV, "status": "ok"}
OFFLINE = {"device": DEV, "status": "error", "reason": "offline"}
FLOW1 = [{"method": "FLOW", "sensor": "chipTemperatureSensor", "time": {"collect": 1, "publish": 1}}]
FAST = "tatu._HEALTH_MS=1500 placa._TIMER_MS=300"
FAILS = []


def check(name, cond, extra=""):
    print(("ok    " if cond else "FAIL  ") + name + ("" if cond else "  " + str(extra)))
    if not cond:
        FAILS.append(name)


class Node:
    def __init__(self, port, flows=None, main=None, aps=None, known=()):
        self.d = tempfile.mkdtemp(prefix="tatu-pico-")
        for f in ("src/common/tatu.py", "src/pico-w/placa.py", "src/pico-w/main.py"):
            shutil.copy(os.path.join(ROOT, f), self.d)
        shutil.copy(os.path.join(ROOT, "examples", "pico-w", "sensors_simulado.py"), os.path.join(self.d, "sensors.py"))
        with open(os.path.join(ROOT, "src", "pico-w", "config.json")) as f:
            cfg = json.load(f)
        cfg.update(deviceName=DEV, ssid="rede", ssidPassword="x", mqttBroker="127.0.0.1", mqttPort=port,
                   defaultFlows=flows or [])
        self.write("config.json", json.dumps(cfg))
        for a, b in (main or {}).items():  # shorter constants in main.py
            src = self.read("main.py")
            new = re.sub(r"(?m)^%s = \d+" % a, "%s = %s" % (a, b), src)
            assert new != src, a
            self.write("main.py", new)
        if aps is not None:
            self.aps(aps)
        if known:
            with open(os.path.join(self.d, "aps"), "wb") as f:
                f.write(bytes.fromhex("".join(known).replace(":", "")))
        self.p = None

    def path(self, name):
        return os.path.join(self.d, name)

    def write(self, name, text=""):
        with open(self.path(name), "w", encoding="utf-8", newline="\n") as f:
            f.write(text)

    def read(self, name):
        try:
            with open(self.path(name), encoding="utf-8") as f:
                return f.read()
        except OSError:
            return ""

    def rm(self, name):
        if os.path.exists(self.path(name)):
            os.remove(self.path(name))

    def aps(self, aps):
        self.write("aps_sim.json.new", json.dumps(aps))
        os.replace(self.path("aps_sim.json.new"), self.path("aps_sim.json"))

    def known(self):
        try:
            with open(self.path("aps"), "rb") as f:
                x = f.read()
        except OSError:
            return []
        return [":".join("%02x" % c for c in x[i:i + 6]) for i in range(0, len(x), 6)]

    def start(self, sets=FAST, **env):
        self.rm("wlan_calls.txt")
        self.rm("stdout.txt")
        self.out = open(self.path("stdout.txt"), "w")
        e = dict(os.environ, TATU_SET=sets, PYTHONIOENCODING="utf-8", **env)
        self.p = subprocess.Popen([sys.executable, "-u", os.path.join(HERE, "pico_runner.py"), UMQTT],
                                  cwd=self.d, stdout=self.out, stderr=subprocess.STDOUT, env=e)
        self.t0 = time.monotonic()
        return self.t0

    def log(self):
        return self.read("stdout.txt")

    def calls(self):
        return [c for c in self.read("wlan_calls.txt").split("\n") if c]

    def wait_exit(self, timeout):
        t = time.monotonic()
        try:
            rc = self.p.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            rc = None
        self.kill()
        return rc, time.monotonic() - t

    def kill(self):  # like a power cut, seen from the broker
        self.p.kill()
        self.p.wait()
        self.out.close()

    def end(self):
        self.kill()
        shutil.rmtree(self.d, ignore_errors=True)


def until(cond, timeout):
    t = time.monotonic()
    while time.monotonic() - t < timeout:
        if cond():
            return time.monotonic() - t
        time.sleep(0.1)
    return None


def main():
    b = MiniBroker(0)

    def got(kind, since):
        return [json.loads(p) for t, p in b.messages(T[kind]) if t >= since]

    def retained(kind):
        x = b.retained.get(T[kind])
        return json.loads(x) if x else None

    def ask(wait=1, **msg):
        t = time.monotonic()
        b.publish(T["REQ"], json.dumps(msg).encode())
        time.sleep(wait)
        return got("RES", t), got("ERR", t)

    print("== power on, presence, health and requests (simulated sensors)")
    n = Node(b.port, FLOW1)
    n.write("scratch0.txt", "3735928559")  # whatever is in the register at power on
    t = n.start()
    time.sleep(4)
    check("radio: country, name, on, scan and connection left to the firmware (nothing in the scan)",
          n.calls() == ["country BR", "hostname " + DEV, "active(True)", "scan", "disconnect", "connect"], n.calls())
    check("HEARTBEAT ok retained", retained("HEARTBEAT") == OK, retained("HEARTBEAT"))
    h = got("HEALTH", t)
    check("HEALTH right after connecting and every 1.5 s here (%d)" % len(h), len(h) >= 2)
    check("HEALTH fields", bool(h) and sorted(h[0]) == sorted(
        ["device", "temp", "sinal", "ap", "freq", "heap_livre", "ligado_h", "conexoes", "reset", "watchdog", "fase"]), h[:1])
    check("HEALTH at power on: reset 6, no watchdog, no phase, in spite of garbage in the register",
          bool(h) and (h[0]["reset"], h[0]["watchdog"], h[0]["fase"], h[0]["conexoes"], h[0]["sinal"], h[0]["freq"])
          == (6, None, None, 1, -55, 2437), h[:1])
    f = got("RES", t)
    check("default FLOW running (%d messages)" % len(f), len(f) >= 2 and all(
        m["header"]["method"] == "FLOW" and len(m["payload"]["sensors"][0]["chipTemperatureSensor"]) == 1 for m in f), f[:1])
    ask(method="STOP", sensor="chipTemperatureSensor")
    r, e = ask(method="GET")
    check("GET of the device: 3 sensors, no actuators", len(r) == 1 and [list(s)[0] for s in r[0]["payload"]["sensors"]]
          == ["temperatureSensor", "humiditySensor", "chipTemperatureSensor"], r)
    r, e = ask(method="POST", sensor="ledActuator", value=True)
    check("POST on the LED", len(r) == 1 and r[0]["payload"] == {"value": True}, (r, e))
    ask(method="POST", sensor="failActuator", value="temperatureSensor")
    r, e = ask(method="GET")
    check("sensor OSError becomes SENSOR_READ_ERROR and the others still answer",
          [x["code"] for x in e] == ["SENSOR_READ_ERROR"] and len(r) == 1 and len(r[0]["payload"]["sensors"]) == 2, (r, e))
    for raw in (b"{", b"5", b'{"method": "STOP", "sensor": [1], "target": {}}'):
        b.publish(T["REQ"], raw)
        time.sleep(0.3)
    check("no reconnection after sensor errors and broken requests", n.log().count("mqtt ok") == 1, n.log()[-300:])

    print("== broker closes the connection")
    t = time.monotonic()
    check("dropped", b.drop(DEV) == 1)
    dt = until(lambda: n.log().count("mqtt ok") == 2, 10)
    check("back in under 5 s (%s)" % dt, dt is not None and dt < 5, n.log()[-300:])
    time.sleep(0.5)
    check("no Wi-Fi call in this reconnection", len(n.calls()) == 6, n.calls())
    h = got("HEALTH", t)
    check("HEALTH with 2 connections", bool(h) and h[-1]["conexoes"] == 2, h[-1:])

    print("== power cut")
    n.kill()
    time.sleep(0.5)
    check("Last Will offline retained", retained("HEARTBEAT") == OFFLINE, retained("HEARTBEAT"))
    n.start()
    check("back on: HEARTBEAT ok", until(lambda: retained("HEARTBEAT") == OK, 5) is not None)
    n.end()

    print("== Wi-Fi drop: the radio is asked again and turned off and on after 3 failures")
    n = Node(b.port, FLOW1, main={"_ESPERA_MAX": 1})
    n.start(FAST + " placa._AP_S=1")
    until(lambda: "mqtt ok" in n.log(), 5)
    n.write("wifi_off.txt")
    b.drop(DEV)
    until(lambda: len(n.calls()) >= 21, 25)
    c = n.calls()[6:]
    check("three attempts, then deinit and the whole radio setup again",
          c[:3] == ["scan", "disconnect", "connect"] and c[9:15] ==
          ["deinit", "country BR", "hostname " + DEV, "active(True)", "scan", "disconnect"], c)
    check("no MQTT attempt without Wi-Fi", "mqtt err" not in n.log(), n.log()[-300:])
    n.rm("wifi_off.txt")
    t = time.monotonic()
    dt = until(lambda: n.log().count("mqtt ok") == 2, 10)
    time.sleep(2)
    check("back on MQTT after the Wi-Fi returns (%s s)" % dt, dt is not None, n.log()[-300:])
    check("FLOW goes on", len(got("RES", t)) >= 1)
    n.end()

    NEAR, NEAR_B, FAR, FAR_B = "02:00:00:00:aa:09", "02:00:00:00:aa:08", "02:00:00:00:bb:09", "02:00:00:00:bb:08"
    other = {"bssid": NEAR_B, "canal": 4, "sinal": -35, "nossa": False}
    near = {"bssid": NEAR, "canal": 4, "sinal": -36, "nossa": True}
    far = {"bssid": FAR, "canal": 9, "sinal": -72, "nossa": True, "sdk": True}
    named = {"bssid": FAR_B, "canal": 1, "sinal": -30, "nossa": False, "nome": "vizinho"}
    setup = ["country BR", "hostname " + DEV, "active(True)", "scan", "disconnect"]

    print("== access point choice with a hidden network")
    n = Node(b.port, FLOW1, aps=[named, far, near, other])
    t = n.start()
    time.sleep(3.5)
    check("first boot: the other hidden network fails, then the nearest of ours; the neighbour is not tried",
          n.calls() == setup + ["connect " + NEAR_B, "disconnect", "connect " + NEAR], n.calls())
    check("remembered in aps", n.known() == [NEAR], n.known())
    h = got("HEALTH", t)
    check("HEALTH with the access point, frequency and signal",
          bool(h) and (h[0]["ap"], h[0]["freq"], h[0]["sinal"]) == (NEAR, 2427, -36), h[:1])
    n.kill()
    n.start()
    time.sleep(2.5)
    check("second boot: straight to the known one", n.calls() == setup + ["connect " + NEAR], n.calls())
    n.end()

    print("== the network shows its name: hidden ones are not tried")
    n = Node(b.port, aps=[other, dict(far, nome="rede"), dict(near, nome="rede", sinal=-50)])
    n.start()
    time.sleep(2.5)
    check("only the strongest with the name", n.calls() == setup + ["connect " + NEAR], n.calls())
    n.end()

    print("== no access point answers by bssid")
    n = Node(b.port, aps=[other, dict(far, sem_varredura=True)])
    n.start("")
    time.sleep(2.5)
    check("choice left to the firmware", n.calls() == setup + ["connect " + NEAR_B, "disconnect", "connect"], n.calls())
    check("nothing remembered, HEALTH without ap", n.known() == [] and retained("HEALTH")["ap"] is None)
    n.end()

    print("== weak signal while running")
    n = Node(b.port, FLOW1, aps=[dict(near, fora=True), far], known=[NEAR, FAR])
    n.start("tatu._HEALTH_MS=700 placa._TIMER_MS=300 placa._AP_TROCA_MS=3000")
    time.sleep(4)
    check("no better one in reach: stays", "trocando" not in n.log() and n.calls().count("scan") == 2, n.calls())
    n.aps([near, far])
    dt = until(lambda: (retained("HEALTH") or {}).get("ap") == NEAR, 10)
    time.sleep(1)
    check("near one back: moves to it (%s s)" % dt, dt is not None and n.log().count("trocando") == 1, n.log()[-300:])
    check("one MQTT reconnection", n.log().count("mqtt ok") == 2, n.log()[-300:])
    time.sleep(3)
    check("good signal: no more scans", n.calls().count("scan") == 4, n.calls())
    n.end()

    print("== main loop hung (hangActuator laco): noticed by the Timer")
    n = Node(b.port)
    n.start(FAST + " placa._PARADO_MS=3000")
    until(lambda: "mqtt ok" in n.log(), 5)
    time.sleep(1)
    b.publish(T["REQ"], b'{"method": "POST", "sensor": "hangActuator", "value": "laco"}')
    rc, dt = n.wait_exit(10)
    check("reset after %.1f s" % dt, rc == 3 and 2.5 <= dt <= 5 and "[chip]" not in n.log(), (rc, n.log()[-200:]))
    t = n.start()
    time.sleep(2.5)
    h = got("HEALTH", t)
    check("next HEALTH: reset 4, watchdog parado, phase ler",
          bool(h) and (h[0]["reset"], h[0]["watchdog"], h[0]["fase"]) == (4, "parado", "ler"), h[:1])

    print("== chip hung with interrupts off (hangActuator chip): only the WDT is left")
    n.kill()
    n.start(FAST, TATU_WDT_MS="2000")
    until(lambda: "mqtt ok" in n.log(), 5)
    time.sleep(1)
    b.publish(T["REQ"], b'{"method": "POST", "sensor": "hangActuator", "value": "chip"}')
    rc, dt = n.wait_exit(10)
    check("reset by the chip after %.1f s" % dt, rc == 3 and dt <= 4 and "[chip]" in n.log(), (rc, n.log()[-200:]))
    t = n.start()
    time.sleep(2.5)
    h = got("HEALTH", t)
    check("next HEALTH: reset 1, no watchdog, phase ler",
          bool(h) and (h[0]["reset"], h[0]["watchdog"], h[0]["fase"]) == (1, None, "ler"), h[:1])

    print("== half a packet: the read gives up in 5 s and the device reconnects, no reset")
    k = n.log().count("mqtt ok")
    b.send_partial(DEV)
    dt = until(lambda: n.log().count("mqtt ok") == k + 1, 12)
    check("reconnected after %s s" % dt, dt is not None and 4 <= dt <= 10 and n.p.poll() is None, n.log()[-300:])

    print("== Ctrl-C")
    n.kill()
    n.start(FAST, TATU_WDT_MS="1000", TATU_REPL_S="4")
    until(lambda: "mqtt ok" in n.log(), 5)
    n.write("ctrl_c.txt")
    rc, dt = n.wait_exit(10)
    check("watchdog off: 4 s at the REPL with a 1 s WDT and no reset", rc == 0 and "TATU parado" in n.log(),
          (rc, n.log()[-300:]))
    check("mark cleared", n.read("scratch0.txt") == "0", n.read("scratch0.txt"))
    n.end()

    print("== no broker for too long")
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    n = Node(port, main={"_ESPERA_MAX": 1})
    n.start(FAST + " placa._SEM_BROKER_MS=5000")
    rc, dt = n.wait_exit(15)
    check("reset after %.1f s" % dt, rc == 3 and 4.5 <= dt <= 8, (rc, n.log()[-300:]))
    mark = int(n.read("scratch0.txt"))
    check("mark sem_broker", mark >> 8 & 0xFF == 2, hex(mark))
    n.end()

    print("== a broker that goes silent: no answer to the pings")
    silent = {"on": False}
    proxy = socket.socket()
    proxy.bind(("127.0.0.1", 0))
    proxy.listen(5)

    def pump(a, c, back):
        try:
            while True:
                d = a.recv(4096)
                if not d:
                    break
                if not (back and silent["on"]):
                    c.sendall(d)
        except OSError:
            pass

    def accept():
        while True:
            try:
                a, _ = proxy.accept()
            except OSError:
                return
            c = socket.create_connection(("127.0.0.1", b.port))
            threading.Thread(target=pump, args=(a, c, False), daemon=True).start()
            threading.Thread(target=pump, args=(c, a, True), daemon=True).start()
    threading.Thread(target=accept, daemon=True).start()
    n = Node(proxy.getsockname()[1], main={"_PING_MS": 1000, "_MUDO_MS": 2500})
    n.start()
    time.sleep(5)
    check("pings answered: connection kept", n.log().count("mqtt ok") == 1 and "perdida" not in n.log(), n.log()[-300:])
    silent["on"] = True
    dt = until(lambda: "broker sem resposta" in n.log(), 6)
    check("silence noticed (%s s)" % dt, dt is not None and dt <= 4, n.log()[-300:])
    silent["on"] = False
    check("reconnected", until(lambda: n.log().count("mqtt ok") >= 2, 10) is not None, n.log()[-300:])
    n.end()
    proxy.close()

    b.close()
    print("\n%d failure(s)" % len(FAILS))
    return 1 if FAILS else 0


if __name__ == "__main__":
    if not os.path.isfile(UMQTT):
        sys.exit(__doc__)
    sys.exit(main())
