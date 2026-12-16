"""Simulated test of defaultFlows: runs the real src/esp8266/boot.py and tatu.py on
CPython (tests/esp_runner.py) against a minimal local MQTT broker, with fake
sensors. It does not replace the test on a NodeMCU.

    curl -o /tmp/umqtt_simple.py https://raw.githubusercontent.com/micropython/micropython-lib/master/micropython/umqtt.simple/umqtt/simple.py
    python3 tests/test_default_flows.py /tmp/umqtt_simple.py

Takes about 110 s.
Exit code 1 on failure.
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
TATU_DIR = os.path.join(os.path.dirname(HERE), "src", "esp8266")
sys.path.insert(0, HERE)
from mini_broker import MiniBroker  # noqa: E402

UMQTT = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 else ""
DEV = "esp-test"
RES, REQ, ERR = "dev/%s/RES" % DEV, "dev/%s/REQ" % DEV, "dev/%s/ERR" % DEV
HB, HEALTH = "dev/%s/HEARTBEAT" % DEV, "dev/%s/HEALTH" % DEV
OFFLINE = {"device": DEV, "status": "error", "reason": "offline"}
FAILS = []

SENSORS = '''
def temperatureSensor():
    try:
        with open("temp_fail.txt") as f:
            msg = f.read().strip()
    except OSError:
        return 25.0
    if msg == "OSError":
        raise OSError(110, "ETIMEDOUT")
    raise RuntimeError(msg or "simulated failure")

def flameSensor():
    try:
        with open("flame.txt") as f:
            v = f.read().strip()
    except OSError:
        return 0
    if v == "erro":
        raise RuntimeError("chama sem leitura")
    try:
        return int(v)
    except ValueError:
        return 0
'''

PROFILE = [{"method": "FLOW", "time": {"collect": 1, "publish": 2}},
           {"method": "EVENT", "sensor": "flameSensor", "time": {"collect": 1}}]


class SilentServer:
    """Accepts TCP connections and never answers, like a broker whose CONNACK is lost."""

    def __init__(self):
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(5)
        self.port = self.sock.getsockname()[1]
        self.conns = []
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self):
        while True:
            try:
                c, _ = self.sock.accept()
            except OSError:
                return
            self.conns.append(c)

    def close(self):
        self.sock.close()
        for c in self.conns:
            c.close()


def check(name, cond, extra=""):
    print(("ok    " if cond else "FAIL  ") + name + ("" if cond else "  " + extra))
    if not cond:
        FAILS.append(name)


def make_node(port, default_flows):
    d = tempfile.mkdtemp(prefix="tatu-esp-")
    for f in ("boot.py", "tatu.py"):
        shutil.copy(os.path.join(TATU_DIR, f), d)
    with open(os.path.join(d, "sensors.py"), "w") as f:
        f.write(SENSORS)
    cfg = {
        "deviceName": DEV, "ssid": "x", "ssidPassword": "x",
        "mqttBroker": "127.0.0.1", "mqttPort": port,
        "mqttUsername": "", "mqttPassword": "",
        "topicPrefix": "dev/", "topicReq": "/REQ", "topicRes": "/RES", "topicErr": "/ERR",
        "sensors": [{"type": "float", "name": "temperatureSensor"},
                    {"type": "int", "name": "flameSensor"}],
    }
    if default_flows is not None:
        cfg["defaultFlows"] = default_flows
    with open(os.path.join(d, "config.json"), "w") as f:
        json.dump(cfg, f)
    return d


def start(d, times=None, ap_ms=None):
    # times: "health,parado,sem_broker,periodo" in ms, shorter than on the device;
    # ap_ms: interval between access point searches while running
    env = dict(os.environ)
    if times:
        env["TATU_TIMES"] = times
    if ap_ms:
        env["TATU_AP_TROCA_MS"] = str(ap_ms)
    out = open(os.path.join(d, "stdout.txt"), "a")
    return subprocess.Popen([sys.executable, "-u", os.path.join(HERE, "esp_runner.py"), UMQTT],
                            cwd=d, stdout=out, stderr=subprocess.STDOUT, env=env)


def wait_exit(p, timeout):
    t = time.monotonic()
    try:
        rc = p.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        stop(p)
        rc = None
    return rc, time.monotonic() - t


def stop(p):
    p.kill()
    p.wait()


def stdout(d):
    with open(os.path.join(d, "stdout.txt")) as f:
        return f.read()


def write_file(d, name, text):
    with open(os.path.join(d, name), "w") as f:
        f.write(text)


def set_flame(d, v):
    write_file(d, "flame.txt", str(v))


def merged(msg):
    return {k: v for item in msg["payload"]["sensors"] for k, v in item.items()}


def main():
    print("== const() names defined before any use (mpy-cross inlines a const only after its definition)")
    # On CPython const() is a plain value, so the simulation cannot catch this: on the
    # device, a _NAME = const(...) used above its definition is a NameError at run time.
    with open(os.path.join(TATU_DIR, "tatu.py"), encoding="utf-8") as f:
        lines = f.read().split("\n")
    defs = {m.group(1): i for i, line in enumerate(lines) for m in [re.match(r"(_\w+) = const\(", line)] if m}
    early = [(n, j + 1) for n, i in defs.items() for j, line in enumerate(lines[:i])
             if re.search(r"\b%s\b" % n, line.split("#")[0])]
    check("no const() name used before its definition (%d names)" % len(defs), bool(defs) and not early, str(early))

    broker = MiniBroker(0)

    def res(since):
        return [json.loads(p) for t, p in broker.messages(RES) if t >= since]

    def flows(msgs):
        return [m for m in msgs if m["header"]["method"] == "FLOW"]

    def events(msgs):
        return [m for m in msgs if m["header"]["method"] == "EVENT"]

    def errors(since):
        return [json.loads(p) for t, p in broker.messages(ERR) if t >= since]

    print("== device with defaultFlows (whole-device FLOW + EVENT on flameSensor)")
    d = make_node(broker.port, PROFILE)
    t0 = time.monotonic()
    p = start(d)
    time.sleep(6)
    m = res(t0)
    fl = flows(m)
    check("FLOW published with no external request (%d messages in 6 s)" % len(fl), len(fl) >= 2)
    check("whole-device FLOW: header.sensor is the deviceName",
          bool(fl) and all(x["header"]["sensor"] == DEV for x in fl))
    check("FLOW carries both sensors",
          bool(fl) and {list(s)[0] for s in fl[-1]["payload"]["sensors"]} == {"temperatureSensor", "flameSensor"})
    check("FLOW header has collect 1 and publish 2",
          bool(fl) and fl[-1]["header"]["time"] == {"collect": 1, "publish": 2})
    ev = events(m)
    check("EVENT publishes the initial value once",
          len(ev) == 1 and ev[0]["payload"]["sensors"] == [{"flameSensor": [0]}], str(ev))

    t1 = time.monotonic()
    set_flame(d, 1)
    time.sleep(2.5)
    set_flame(d, 0)
    time.sleep(2.5)
    vals = [x["payload"]["sensors"][0]["flameSensor"][0] for x in events(res(t1))]
    check("EVENT publishes on flame on and off (%s)" % vals, vals == [1, 0])

    print("== sensor read error in FLOW (the task goes on; SENSOR_READ_ERROR on ERR)")
    t_e = time.monotonic()
    write_file(d, "temp_fail.txt", "DHT sem resposta")
    time.sleep(6.5)
    temp = [e for e in errors(t_e) if "temperatureSensor" in e.get("message", "")]
    n_fl = len(flows(res(t_e)))
    check("FLOW read error published as SENSOR_READ_ERROR with the sensor name",
          bool(temp) and all(e == {"code": "SENSOR_READ_ERROR", "message": "temperatureSensor: DHT sem resposta"}
                             for e in temp), str(errors(t_e)))
    check("one error per sensor per FLOW window (%d errors, %d FLOW messages)" % (len(temp), n_fl),
          1 <= len(temp) <= n_fl + 1)
    fl = flows(res(t_e + 2.2))
    check("FLOW goes on without the failed samples and keeps the other sensor",
          len(fl) >= 2 and all(merged(x)["temperatureSensor"] == [] and merged(x)["flameSensor"] for x in fl),
          str([merged(x) for x in fl]))
    os.remove(os.path.join(d, "temp_fail.txt"))
    t_r = time.monotonic()
    time.sleep(4.5)
    fl = flows(res(t_r + 2.2))
    check("FLOW samples come back after the sensor recovers",
          bool(fl) and all(merged(x)["temperatureSensor"] and set(merged(x)["temperatureSensor"]) == {25.0}
                           for x in fl), str([merged(x) for x in fl]))
    check("no new error after the sensor recovers",
          [e for e in errors(t_r + 0.5) if "temperatureSensor" in e.get("message", "")] == [])

    print("== error message with accents (the MQTT length must count bytes, not characters)")
    t_a = time.monotonic()
    out0 = stdout(d)
    write_file(d, "temp_fail.txt", "leitura inválida: 85 °C")
    time.sleep(3.5)
    os.remove(os.path.join(d, "temp_fail.txt"))
    acc = []
    for ts, raw in broker.messages(ERR):
        if ts >= t_a:
            try:
                acc.append(json.loads(raw))
            except ValueError:
                acc.append({"invalid JSON": raw.decode("utf-8", "replace")})
    check("accented error arrives as whole JSON with the exact text",
          {"code": "SENSOR_READ_ERROR", "message": "temperatureSensor: leitura inválida: 85 °C"} in acc
          and all("invalid JSON" not in e for e in acc), str(acc))
    time.sleep(1.5)
    out = stdout(d)
    check("the broker keeps the connection after the accented message",
          out.count("mqtt ok, subscribed") == out0.count("mqtt ok, subscribed")
          and out.count("reconectando...") == out0.count("reconectando..."), out[-300:])

    print("== GET of a sensor that raises OSError, like the DHT22 (not a network error)")
    out0 = stdout(d)
    write_file(d, "temp_fail.txt", "OSError")
    time.sleep(0.5)
    t_g = time.monotonic()
    for _ in range(4):
        broker.publish(REQ, json.dumps({"method": "GET", "sensor": "temperatureSensor"}).encode())
        time.sleep(0.4)
    got = [e for e in errors(t_g) if "ETIMEDOUT" in e.get("message", "")
           and not e["message"].startswith("temperatureSensor: ")]  # with the name: from the FLOW
    check("each GET is answered with SENSOR_READ_ERROR", len(got) == 4
          and all(e["code"] == "SENSOR_READ_ERROR" for e in got), str(errors(t_g)))
    os.remove(os.path.join(d, "temp_fail.txt"))
    time.sleep(1)
    out = stdout(d)
    check("the sensor error is not counted as a network error",
          out.count("loop err:") == out0.count("loop err:")
          and out.count("reconectando...") == out0.count("reconectando..."), out[-300:])

    print("== sensor read error in EVENT (the task goes on)")
    t_v = time.monotonic()
    set_flame(d, "erro")
    time.sleep(2.5)
    check("EVENT read error published as SENSOR_READ_ERROR",
          {"code": "SENSOR_READ_ERROR", "message": "flameSensor: chama sem leitura"} in errors(t_v), str(errors(t_v)))
    check("no EVENT message while the sensor fails", events(res(t_v)) == [])
    set_flame(d, 1)
    time.sleep(2.5)
    set_flame(d, 0)
    time.sleep(2.5)
    vals = [x["payload"]["sensors"][0]["flameSensor"][0] for x in events(res(t_v))]
    check("EVENT goes on after the error (%s)" % vals, vals == [1, 0])

    print("== broker connection dropped (boot.py sees the closed socket and reconnects)")
    check("connection dropped", broker.drop(DEV) == 1)
    t2 = time.monotonic()
    reconnected = False
    for _ in range(250):
        time.sleep(0.2)
        if stdout(d).count("mqtt ok, subscribed") >= 2:
            reconnected = True
            break
    t_rec = time.monotonic()
    time.sleep(5)
    out = stdout(d)
    check("device reconnected in under 5 s (%.1f s)" % (t_rec - t2), reconnected and t_rec - t2 < 5, out[-500:])
    check("defaultFlows started only once per boot", out.count("defaultFlows:") == 2, out[-500:])
    check("no repeated EVENT initial value after reconnection", events(res(t2)) == [])
    n = len(flows(res(t_rec)))
    check("FLOW resumes after reconnection without duplicates (%d messages in ~5 s)" % n, 1 <= n <= 3)

    print("== external request and STOP over the default task")
    t3 = time.monotonic()
    broker.publish(REQ, json.dumps({"method": "FLOW", "time": {"collect": 1, "publish": 1}}).encode())
    time.sleep(4)
    fl = flows(res(t3 + 1.5))
    check("external whole-device FLOW replaces the default",
          bool(fl) and all(x["header"]["time"]["publish"] == 1 for x in fl), str([x["header"]["time"] for x in fl]))
    broker.publish(REQ, json.dumps({"method": "STOP", "sensor": DEV}).encode())
    time.sleep(1.5)
    t4 = time.monotonic()
    time.sleep(3)
    check("STOP with sensor = deviceName stops the device FLOW", flows(res(t4)) == [])

    print("== reboot (process restarted)")
    stop(p)
    t5 = time.monotonic()
    p = start(d)
    time.sleep(4)
    m = res(t5)
    check("after reboot the FLOW starts again by itself", len(flows(m)) >= 1)
    check("after reboot the EVENT publishes the initial value again", len(events(m)) == 1)
    stop(p)
    shutil.rmtree(d, ignore_errors=True)

    print("== device without defaultFlows")
    d = make_node(broker.port, None)
    t6 = time.monotonic()
    p = start(d)
    time.sleep(4)
    check("without defaultFlows nothing is published", res(t6) == [])
    check("without defaultFlows the device subscribes to REQ as before", "mqtt ok, subscribed" in stdout(d))
    stop(p)
    shutil.rmtree(d, ignore_errors=True)

    print("== invalid items")
    d = make_node(broker.port, [
        {"method": "GET"},
        {"method": "FLOW", "time": {"collect": 5, "publish": 2}},
        {"method": "FLOW", "sensor": "noSuchSensor", "time": {"collect": 1}},
        {"method": "EVENT", "sensor": "flameSensor", "time": {"collect": 1}},
    ])
    t7 = time.monotonic()
    p = start(d)
    time.sleep(4)
    out = stdout(d)
    errs = [json.loads(x) for t, x in broker.messages(ERR) if t >= t7]
    check("GET item ignored with a log line", "item ignorado" in out and "GET" in out, out[-500:])
    check("FLOW with publish < collect publishes INVALID_PARAMS",
          any(e["code"] == "INVALID_PARAMS" for e in errs), str(errs))
    check("unknown sensor publishes SENSOR_NOT_FOUND",
          any(e["code"] == "SENSOR_NOT_FOUND" for e in errs), str(errs))
    check("the next valid item still starts", len(events(res(t7))) == 1)
    stop(p)
    shutil.rmtree(d, ignore_errors=True)

    def health(since):
        return [json.loads(x) for t, x in broker.messages(HEALTH) if t >= since]

    def retained(topic):
        x = broker.retained.get(topic)
        return json.loads(x) if x else None

    print("== presence and health (HEARTBEAT with Last Will, HEALTH)")
    d = make_node(broker.port, None)
    t8 = time.monotonic()
    p = start(d, "1500,600000,600000,500")
    time.sleep(4)
    check("HEARTBEAT ok retained after connecting", retained(HB) == {"device": DEV, "status": "ok"}, str(retained(HB)))
    hs = health(t8)
    check("HEALTH right after connecting and every 1.5 s in the test (%d in 4 s)" % len(hs), len(hs) >= 2)
    check("HEALTH fields", bool(hs) and sorted(hs[0]) == sorted(
        ["device", "sinal", "ap", "freq", "heap_livre", "ligado_h", "conexoes", "reset", "watchdog", "fase"]), str(hs[:1]))
    check("HEALTH after power-on: reset 0, no watchdog, no phase, 1 connection",
          bool(hs) and (hs[0]["reset"], hs[0]["watchdog"], hs[0]["fase"], hs[0]["conexoes"], hs[0]["sinal"],
                        hs[0]["heap_livre"]) == (0, None, None, 1, -55, 30000), str(hs[:1]))
    check("HEALTH retained", retained(HEALTH) is not None)
    broker.drop(DEV)
    t_d = time.monotonic()
    for _ in range(50):
        time.sleep(0.2)
        if stdout(d).count("mqtt ok, subscribed") >= 2:
            break
    time.sleep(1)
    hs = health(t_d)
    check("after reconnecting: HEALTH again with 2 connections", bool(hs) and hs[0]["conexoes"] == 2, str(hs[:1]))
    check("after reconnecting: HEARTBEAT ok", retained(HB) == {"device": DEV, "status": "ok"}, str(retained(HB)))
    stop(p)  # like a power cut: the connection ends without DISCONNECT
    time.sleep(0.5)
    check("process killed: broker publishes the Last Will offline, retained", retained(HB) == OFFLINE, str(retained(HB)))
    p = start(d, "1500,600000,600000,500")
    time.sleep(2)
    check("back on: HEARTBEAT ok again", retained(HB) == {"device": DEV, "status": "ok"}, str(retained(HB)))
    stop(p)
    shutil.rmtree(d, ignore_errors=True)

    def wlan_calls(d):
        try:
            with open(os.path.join(d, "wlan_calls.txt")) as f:
                return [line.split(" ", 1)[1].strip() for line in f]
        except OSError:
            return []

    print("== Wi-Fi drop (the old socket is closed and the radio is left to the firmware)")
    d = make_node(broker.port, [{"method": "FLOW", "time": {"collect": 1, "publish": 1}}])
    p = start(d)
    time.sleep(3)
    boot_calls = wlan_calls(d)
    check("boot turns the interface off and on, scans (nothing found) and connects without bssid",
          boot_calls == ["active(False)", "active(True)", "disconnect", "scan", "disconnect", "connect"], str(boot_calls))
    write_file(d, "wifi_off.txt", "")
    broker.drop(DEV)
    time.sleep(4)
    out = stdout(d)
    check("the device notices the drop", "reconectando..." in out, out[-300:])
    check("no MQTT attempt while the Wi-Fi is down", out.count("mqtt ok, subscribed") == 1
          and "reconexao err" not in out, out[-300:])
    check("the interface is not turned off or reconnected by hand during the drop",
          wlan_calls(d) == boot_calls, str(wlan_calls(d)))
    os.remove(os.path.join(d, "wifi_off.txt"))
    t_w = time.monotonic()
    back = False
    for _ in range(25):
        time.sleep(0.2)
        if stdout(d).count("mqtt ok, subscribed") >= 2:
            back = True
            break
    time.sleep(2.5)
    out = stdout(d)
    check("back on MQTT in under 5 s after the Wi-Fi returns (%.1f s)" % (time.monotonic() - 2.5 - t_w),
          back and "wifi de volta" in out, out[-300:])
    check("still no active() or connect() after the drop", wlan_calls(d) == boot_calls, str(wlan_calls(d)))
    check("FLOW resumes after the Wi-Fi drop", len(flows(res(t_w + 1))) >= 1)
    stop(p)
    shutil.rmtree(d, ignore_errors=True)

    def write_aps(d, aps):
        with open(os.path.join(d, "aps_sim.json"), "w") as f:
            json.dump(aps, f)

    def known(d):
        # aps on the device: 6 bytes per BSSID, the most recent first
        try:
            with open(os.path.join(d, "aps"), "rb") as f:
                x = f.read()
        except OSError:
            return []
        return [":".join("%02x" % c for c in x[i:i + 6]) for i in range(0, len(x), 6)]

    NEAR, NEAR_OTHER = "02:00:00:00:4c:d9", "02:00:00:00:4c:d8"  # two hidden networks on one AP
    FAR, FAR_OTHER = "02:00:00:00:eb:09", "02:00:00:00:eb:08"

    print("== access point choice at boot (hidden network, another hidden network on the same AP)")
    d = make_node(broker.port, [{"method": "FLOW", "time": {"collect": 1, "publish": 1}}])
    write_aps(d, [{"bssid": NEAR_OTHER, "canal": 4, "sinal": -35, "nossa": False},
                  {"bssid": NEAR, "canal": 4, "sinal": -36, "nossa": True},
                  {"bssid": FAR, "canal": 9, "sinal": -70, "nossa": True, "sdk": True}])
    t_a = time.monotonic()
    p = start(d, "1500,600000,600000,500")
    time.sleep(3.5)
    calls = wlan_calls(d)
    check("first boot: scan, the other network fails, then the nearest AP of ours",
          calls == ["active(False)", "active(True)", "disconnect", "scan", "disconnect",
                    "connect bssid=" + NEAR_OTHER, "disconnect", "connect bssid=" + NEAR], str(calls))
    check("the AP that worked is saved in aps (and only it)", known(d) == [NEAR], str(known(d)))
    hs = health(t_a)
    check("HEALTH with the chosen AP, its frequency and signal",
          bool(hs) and (hs[0]["ap"], hs[0]["freq"], hs[0]["sinal"]) == (NEAR, 2427, -36), str(hs[:1]))
    check("FLOW published after the choice", len(flows(res(t_a))) >= 1)
    stop(p)
    os.remove(os.path.join(d, "wlan_calls.txt"))
    t_b = time.monotonic()
    p = start(d, "1500,600000,600000,500")
    time.sleep(3)
    calls = wlan_calls(d)
    check("second boot: the known AP goes first, no attempt on the other network",
          calls == ["active(False)", "active(True)", "disconnect", "scan", "disconnect",
                    "connect bssid=" + NEAR], str(calls))
    hs = health(t_b)
    check("second boot: HEALTH with the known AP", bool(hs) and hs[0]["ap"] == NEAR, str(hs[:1]))
    stop(p)
    shutil.rmtree(d, ignore_errors=True)

    print("== no AP of the network answers by bssid (falls back to the SDK choice)")
    d = make_node(broker.port, None)
    write_aps(d, [{"bssid": NEAR_OTHER, "canal": 4, "sinal": -35, "nossa": False},
                  {"bssid": FAR_OTHER, "canal": 9, "sinal": -64, "nossa": False},
                  {"bssid": FAR, "canal": 9, "sinal": -70, "nossa": True, "sem_varredura": True}])
    t_c = time.monotonic()
    p = start(d, "1500,600000,600000,500")
    time.sleep(3)
    calls = wlan_calls(d)
    check("both candidates fail and the device connects without bssid, as before",
          calls == ["active(False)", "active(True)", "disconnect", "scan", "disconnect",
                    "connect bssid=" + NEAR_OTHER, "disconnect", "connect bssid=" + FAR_OTHER,
                    "disconnect", "connect"], str(calls))
    check("nothing saved in aps", known(d) == [], str(known(d)))
    hs = health(t_c)
    check("HEALTH without ap (SDK choice) but with the frequency",
          bool(hs) and (hs[0]["ap"], hs[0]["freq"]) == (None, 2452), str(hs[:1]))
    stop(p)
    shutil.rmtree(d, ignore_errors=True)

    print("== weak signal while running: switch to a known AP 15 dB stronger, once per interval")
    d = make_node(broker.port, [{"method": "FLOW", "time": {"collect": 1, "publish": 1}}])
    with open(os.path.join(d, "aps"), "wb") as f:
        f.write(bytes.fromhex((NEAR + FAR).replace(":", "")))
    write_aps(d, [{"bssid": NEAR, "canal": 4, "sinal": -36, "nossa": True, "fora": True},
                  {"bssid": FAR, "canal": 9, "sinal": -72, "nossa": True}])
    t_e = time.monotonic()
    p = start(d, "1000,600000,600000,500", 4000)
    time.sleep(2.5)
    hs = health(t_e)
    check("boot with the near AP out of reach: on the far one", bool(hs) and hs[0]["ap"] == FAR, str(hs[:1]))
    time.sleep(2)
    out = stdout(d)
    check("weak signal but no better AP in reach: no switch",
          "trocando de ponto de acesso" not in out and wlan_calls(d).count("scan") == 2, str(wlan_calls(d)))
    write_aps(d, [{"bssid": NEAR, "canal": 4, "sinal": -36, "nossa": True},
                  {"bssid": FAR, "canal": 9, "sinal": -72, "nossa": True}])
    t_f2 = time.monotonic()
    ok = False
    for _ in range(40):
        time.sleep(0.25)
        if any(h["ap"] == NEAR for h in health(t_f2)):
            ok = True
            break
    out = stdout(d)
    hs = health(t_f2)
    check("near AP back in reach: switch within the interval (%.1f s)" % (time.monotonic() - t_f2),
          ok and "trocando de ponto de acesso" in out, out[-400:])
    check("after the switch: HEALTH on the near AP, 2 connections",
          bool(hs) and (hs[-1]["ap"], hs[-1]["sinal"], hs[-1]["conexoes"]) == (NEAR, -36, 2), str(hs[-1:]))
    check("only one MQTT reconnection", out.count("mqtt ok, subscribed") == 2, out[-400:])
    t_g = time.monotonic()
    time.sleep(2)
    check("FLOW goes on after the switch", len(flows(res(t_g))) >= 1)
    check("no further search while the signal is good",
          wlan_calls(d).count("scan") == 3, str(wlan_calls(d)))
    stop(p)
    shutil.rmtree(d, ignore_errors=True)

    print("== phase of the last reset (hardware watchdog in the middle of a publish)")
    d = make_node(broker.port, None)
    write_file(d, "reset_cause.txt", "1")
    with open(os.path.join(d, "rtc_memory.bin"), "wb") as f:
        f.write(b"/pub")
    t_f = time.monotonic()
    p = start(d, "1500,600000,600000,500")
    time.sleep(2.5)
    hs = health(t_f)
    check("HEALTH with reset 1, no watchdog mark and phase 'pub'",
          bool(hs) and (hs[0]["reset"], hs[0]["watchdog"], hs[0]["fase"]) == (1, None, "pub"), str(hs[:1]))
    stop(p)
    shutil.rmtree(d, ignore_errors=True)

    print("== watchdog: loop stuck waiting for the rest of a packet")
    d = make_node(broker.port, None)
    p = start(d, "600000,3000,600000,500")
    time.sleep(3)
    check("half a packet sent to the device", broker.send_partial(DEV) == 1)
    rc, dt = wait_exit(p, 10)
    check("watchdog restarts the stuck device (exit %s after %.1f s)" % (rc, dt), rc == 3 and 2.5 <= dt <= 6, stdout(d)[-300:])
    time.sleep(0.5)
    check("after the restart: Last Will offline", retained(HB) == OFFLINE, str(retained(HB)))
    t9 = time.monotonic()
    p = start(d, "600000,3000,600000,500")  # the boot after machine.reset()
    time.sleep(2.5)
    hs = health(t9)
    check("next boot: HEALTH with reset 4, watchdog 'parado' and phase 'msg' (stuck in check_msg)",
          bool(hs) and (hs[0]["reset"], hs[0]["watchdog"], hs[0]["fase"]) == (4, "parado", "msg"), str(hs[:1]))
    stop(p)
    t10 = time.monotonic()
    p = start(d, "600000,3000,600000,500")
    time.sleep(2.5)
    hs = health(t10)
    check("the boot after that: no watchdog mark, reset 0",
          bool(hs) and (hs[0]["reset"], hs[0]["watchdog"]) == (0, None), str(hs[:1]))
    stop(p)
    shutil.rmtree(d, ignore_errors=True)

    print("== watchdog: no broker for too long")
    closed = socket.socket()
    closed.bind(("127.0.0.1", 0))
    port = closed.getsockname()[1]
    closed.close()  # nobody listens: connection refused
    d = make_node(port, None)
    p = start(d, "600000,600000,4000,500")
    rc, dt = wait_exit(p, 15)
    with open(os.path.join(d, "rtc_memory.bin"), "rb") as f:
        mark = f.read()
    check("watchdog restarts a device that cannot reach the broker (exit %s after %.1f s)" % (rc, dt),
          rc == 3 and 4 <= dt <= 10, stdout(d)[-300:])
    check("RTC memory holds 'sem_broker' and the phase for the next boot",
          mark in (b"sem_broker/wifi", b"sem_broker/ap", b"sem_broker/mqtt"), str(mark))
    shutil.rmtree(d, ignore_errors=True)

    print("== broker accepts TCP but never answers (connect gives up after 10 s)")
    silent = SilentServer()
    d = make_node(silent.port, None)
    p = start(d)
    time.sleep(17)  # 10 s of timeout, 2 s of backoff, then the second attempt
    out = stdout(d)
    check("connect times out and boot.py logs it", "mqtt boot err" in out, out[-500:])
    check("boot.py tries again after the timeout (%d connections)" % len(silent.conns),
          len(silent.conns) >= 2)
    stop(p)
    silent.close()
    shutil.rmtree(d, ignore_errors=True)

    broker.close()
    print("\n%d failure(s)" % len(FAILS))
    return 1 if FAILS else 0


if __name__ == "__main__":
    if not os.path.isfile(UMQTT):
        sys.exit(__doc__)
    sys.exit(main())
