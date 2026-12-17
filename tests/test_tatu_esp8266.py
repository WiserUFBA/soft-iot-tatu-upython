"""Unit tests of src/esp8266/tatu.py (GET, POST, and the tasks when a publish fails), with
fake MicroPython modules, a fake MQTT client, a fake clock and fake sensors. No network
and no waiting:

    python tests/test_tatu_esp8266.py

The other rules of the tasks, presence, health and reconnection are in
test_default_flows.py.
"""
import importlib.util
import json
import os
import sys
import types
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.join(os.path.dirname(HERE), "src", "esp8266", "tatu.py")
DEV = "esp-test"
RES, ERR = b"dev/esp-test/RES", b"dev/esp-test/ERR"

# `time` of FLOW and EVENT: whole seconds. 5.0 is 5; nothing is truncated or converted.
REFUSED = [
    ("FLOW", {"collect": 1.9, "publish": 5}), ("FLOW", {"collect": 2, "publish": 5.9}),
    ("FLOW", {"collect": "2", "publish": 5}), ("FLOW", {"collect": 2, "publish": "5"}),
    ("FLOW", {"collect": True, "publish": 5}), ("FLOW", {"collect": None}),
    ("FLOW", {"collect": [2]}), ("FLOW", {"collect": float("inf")}), ("FLOW", {"collect": float("nan")}),
    ("FLOW", {"collect": 0}), ("FLOW", {"collect": -1, "publish": 5}), ("FLOW", {"collect": 5, "publish": 2}),
    ("EVENT", {"collect": 1.5}), ("EVENT", {"collect": 1, "publish": 0.5}), ("EVENT", {"collect": 1, "publish": False}),
    ("EVENT", {"collect": 1, "publish": -1}), ("EVENT", {"collect": 5, "publish": 2}), ("EVENT", {"collect": 0}),
    ("FLOW", {"collect": 60, "publish": 500001}), ("FLOW", {"collect": 604800}), ("FLOW", {"collect": 10 ** 12}),
    ("EVENT", {"collect": 500001}), ("EVENT", {"collect": 60, "publish": 604800}),
]
ACCEPTED = [  # request, (collect, publish)
    ("FLOW", {}, (1, 1)), ("FLOW", {"collect": 5}, (5, 5)), ("FLOW", {"collect": 5.0, "publish": 10.0}, (5, 10)),
    ("EVENT", {}, (1, 0)), ("EVENT", {"collect": 2, "publish": 0}, (2, 0)), ("EVENT", {"collect": 2.0, "publish": 4}, (2, 4)),
    ("FLOW", {"collect": 60, "publish": 500000}, (60, 500000)), ("EVENT", {"collect": 500000}, (500000, 0)),
]


def ticks_add(ticks, delta):
    """As in MicroPython: half the period of the clock (2**29 ms, 6.2 days) is an error."""
    if abs(delta) >= 2 ** 29:
        raise OverflowError("ticks interval overflow")
    return ticks + delta


class Clock:
    ms = 0


def fake_modules():
    def module(name, **attrs):
        m = types.ModuleType(name)
        m.__dict__.update(attrs)
        return m

    class RTC:
        def memory(self, *data):
            return b""

    return {
        "machine": module("machine", RTC=RTC, reset_cause=lambda: 6, reset=lambda: None),
        "micropython": module("micropython", const=lambda x: x),
        "network": module("network"),
        "ujson": module("ujson", loads=json.loads, dumps=lambda o: json.dumps(o, ensure_ascii=False)),
        "utime": module("utime", ticks_ms=lambda: Clock.ms, ticks_add=ticks_add, ticks_diff=lambda a, b: a - b),
    }


class Client:
    def __init__(self):
        self.log, self.down = [], False

    def publish(self, topic, msg, retain=False):
        if self.down:
            raise OSError(104)
        self.log.append((topic, json.loads(msg)))


class Base(unittest.TestCase):
    def setUp(self):
        Clock.ms = 0
        sys.modules.update(fake_modules())
        self.v = {"temperatureSensor": 25.0, "flameSensor": 0}
        self.calls = []
        s = types.ModuleType("sensors")

        def sensor(name):
            def f():
                if isinstance(self.v[name], Exception):
                    raise self.v[name]
                return self.v[name]
            return f

        def led(*args):
            self.calls.append(args)
            if args and isinstance(args[0], str):
                raise OSError(19, "ENODEV")
            return bool(args and args[0])

        s.temperatureSensor, s.flameSensor, s.ledActuator = sensor("temperatureSensor"), sensor("flameSensor"), led
        s.notRegistered = led
        sys.modules["sensors"] = s
        spec = importlib.util.spec_from_file_location("tatu_esp8266", SRC)
        self.t = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.t)
        self.c = Client()
        self.t.init(self.c, {
            "deviceName": DEV, "topicPrefix": "dev/", "topicReq": "/REQ", "topicRes": "/RES", "topicErr": "/ERR",
            "sensors": [{"name": "temperatureSensor"}, {"name": "flameSensor"}, {"name": "ledActuator"}]})

    def req(self, **msg):
        self.c.log = []
        self.t.on_message(json.dumps(msg).encode())
        return self.c.log


class GetAndPost(Base):
    def test_get_one_sensor(self):
        self.assertEqual(self.req(method="GET", sensor="temperatureSensor"), [(RES, {
            "header": {"method": "GET", "device": DEV, "sensor": "temperatureSensor"},
            "payload": {"sensors": [{"temperatureSensor": [25.0]}]}})])

    def test_get_device(self):
        for msg in ({"method": "GET"}, {"method": "GET", "sensor": DEV}):
            (topic, m), = self.req(**msg)
            self.assertEqual((topic, m["header"]["sensor"]), (RES, DEV))
            self.assertEqual([list(x)[0] for x in m["payload"]["sensors"]],
                             ["temperatureSensor", "flameSensor", "ledActuator"])

    def test_get_sensor_oserror_is_a_read_error_not_a_network_error(self):
        # What dht.measure() and I2C reads raise. Before, it reached boot.py as a network
        # error, and the request got no answer.
        self.v["temperatureSensor"] = OSError(110, "ETIMEDOUT")
        for sensor in ("temperatureSensor", DEV):
            (topic, e), = self.req(method="GET", sensor=sensor)
            self.assertEqual((topic, e["code"]), (ERR, "SENSOR_READ_ERROR"))
            self.assertIn("ETIMEDOUT", e["message"])

    def test_get_other_sensor_error(self):
        self.v["temperatureSensor"] = RuntimeError("leitura inválida")
        self.assertEqual(self.req(method="GET", sensor="temperatureSensor"),
                         [(ERR, {"code": "SENSOR_READ_ERROR", "message": "leitura inválida"})])

    def test_post(self):
        for value in (True, False, 0):
            self.calls.clear()
            self.assertEqual(self.req(method="POST", sensor="ledActuator", value=value), [(RES, {
                "header": {"method": "POST", "device": DEV, "sensor": "ledActuator", "value": bool(value)},
                "payload": {"value": bool(value)}})])
            self.assertEqual(self.calls, [(value,)])

    def test_post_without_value_calls_the_function_without_arguments(self):
        (topic, _), = self.req(method="POST", sensor="ledActuator")
        self.assertEqual((topic, self.calls), (RES, [()]))

    def test_post_only_reaches_registered_names(self):
        for sensor in ("notRegistered", "unknown", DEV):
            self.assertEqual(self.req(method="POST", sensor=sensor, value=1),
                             [(ERR, {"code": "SENSOR_NOT_FOUND", "message": sensor})])
        self.assertEqual(self.req(method="POST", value=1),
                         [(ERR, {"code": "SENSOR_NOT_FOUND", "message": DEV})])
        self.assertEqual(self.calls, [])

    def test_post_oserror_is_a_read_error(self):
        (topic, e), = self.req(method="POST", sensor="ledActuator", value="x")
        self.assertEqual((topic, e["code"]), (ERR, "SENSOR_READ_ERROR"))
        self.assertIn("ENODEV", e["message"])

    def test_network_error_still_reaches_boot(self):
        # boot.py counts it to reconnect
        self.c.down = True
        with self.assertRaises(OSError):
            self.req(method="GET", sensor="temperatureSensor")
        with self.assertRaises(OSError):
            self.req(method="POST", sensor="ledActuator", value=True)
        self.v["temperatureSensor"] = OSError(110, "ETIMEDOUT")
        with self.assertRaises(OSError):  # the sensor fails and the error cannot be published
            self.req(method="GET", sensor="temperatureSensor")


class PublishFailure(Base):
    """The broker is out of reach from `down` to `up` (seconds). As in boot.py: the loop
    runs every 200 ms, and after 3 errors in a row there is no client and no tick()."""

    def run_s(self, until, down, up, script=()):
        script, errors, out = dict(script), 0, []
        while Clock.ms < until * 1000:
            Clock.ms += 200
            now = Clock.ms / 1000
            for at in [x for x in script if x <= now]:
                self.v.update(script.pop(at))
            self.c.down = down <= now < up
            if not self.c.down:
                errors = 0
            if errors >= 3:
                continue
            self.c.log = []
            try:
                self.t.tick()
                errors = 0
            except OSError:
                errors += 1
            out += [(now, m["payload"]["sensors"]) for topic, m in self.c.log if topic == RES]
        return out

    def test_flow_keeps_its_schedule(self):
        self.req(method="FLOW", sensor="flameSensor", time={"collect": 5, "publish": 10})
        out = self.run_s(62, 30, 33)
        # fails at 30, tries again 5 s later, and the next ones are back on schedule
        self.assertEqual([t for t, _ in out], [10, 20, 35, 40, 50, 60])
        self.assertEqual([len(s[0]["flameSensor"]) for _, s in out], [2, 2, 3, 1, 2, 2])  # no sample is lost

    def test_flow_keeps_the_samples_of_a_long_outage(self):
        self.req(method="FLOW", sensor="flameSensor", time={"collect": 5, "publish": 10})
        self.assertEqual([t for t, _ in self.run_s(82, 20, 54)], [10, 55, 60, 70, 80])

    def test_windowed_event_keeps_its_schedule(self):
        self.req(method="EVENT", sensor="flameSensor", time={"collect": 1, "publish": 10})
        out = self.run_s(62, 30, 33, {i: {"flameSensor": i} for i in range(5, 62, 10)})
        self.assertEqual(out, [(10, [{"flameSensor": [5]}]), (20, [{"flameSensor": [15]}]),
                               (35, [{"flameSensor": [25, 35]}]), (50, [{"flameSensor": [45]}]), (60, [{"flameSensor": [55]}])])

    def test_failed_publish_is_not_repeated_on_every_loop(self):
        for time_cfg in ({"method": "FLOW", "time": {"collect": 1, "publish": 10}},
                         {"method": "EVENT", "time": {"collect": 1, "publish": 10}},
                         {"method": "EVENT", "time": {"collect": 1}}):
            self.setUp()
            self.req(sensor="flameSensor", **time_cfg)
            in_a_row = worst = 0
            while Clock.ms < 60000:
                Clock.ms += 200
                self.v["flameSensor"] = Clock.ms // 1000
                self.c.down = 10000 <= Clock.ms < 40000  # only publish() fails: the connection is up
                try:
                    self.t.tick()
                    in_a_row = 0
                except OSError:
                    in_a_row += 1
                    worst = max(worst, in_a_row)
            self.assertEqual(worst, 1, time_cfg)  # boot.py reconnects at 3

    def test_event_change_lost_with_the_network_is_published_later(self):
        self.req(method="EVENT", sensor="flameSensor", time={"collect": 1})
        self.assertEqual(self.run_s(30, 2, 4.4, {2: {"flameSensor": 1}}), [(5, [{"flameSensor": [1]}])])

    def test_event_initial_value_lost_with_the_network_is_published_later(self):
        self.c.down = True
        with self.assertRaises(OSError):
            self.req(method="EVENT", sensor="flameSensor", time={"collect": 1})
        self.assertEqual(self.run_s(10, 0, 3.4), [(4, [{"flameSensor": [0]}])])

    def test_event_keeps_its_schedule(self):
        self.req(method="EVENT", sensor="flameSensor", time={"collect": 10})
        out = self.run_s(62, 30, 33, {i: {"flameSensor": i} for i in (5, 25, 45)})
        self.assertEqual(out, [(10, [{"flameSensor": [5]}]), (40, [{"flameSensor": [25]}]), (50, [{"flameSensor": [45]}])])

    def test_error_that_cannot_be_published_does_not_repeat_the_reads(self):
        self.req(method="FLOW", sensor=DEV, time={"collect": 5, "publish": 10})
        self.v["flameSensor"] = RuntimeError("x")  # read after temperatureSensor
        out = self.run_s(10, 5, 6)
        self.assertEqual(out[0][1][0], {"temperatureSensor": [25.0, 25.0]})


class Times(Base):
    def periods(self):
        return [(x["collect_ms"] // 1000, x["publish_ms"] // 1000) for x in self.t._tasks.values()]

    def test_refused(self):
        for method, time_cfg in REFUSED:
            with self.subTest(method=method, time=time_cfg):
                log = self.req(method=method, sensor="temperatureSensor", time=time_cfg)
                self.assertEqual([(topic, m.get("code")) for topic, m in log], [(ERR, "INVALID_PARAMS")])
                self.assertEqual(self.t._tasks, {})

    def test_accepted(self):
        for method, time_cfg, periods in ACCEPTED:
            with self.subTest(method=method, time=time_cfg):
                self.t._tasks.clear()
                self.req(method=method, sensor="temperatureSensor", time=time_cfg)
                self.assertEqual(self.periods(), [periods])

    def test_refused_request_keeps_the_task_that_is_running(self):
        self.req(method="FLOW", sensor="temperatureSensor", time={"collect": 5, "publish": 10})
        self.req(method="FLOW", sensor="temperatureSensor", time={"collect": 60, "publish": 604800})
        self.assertEqual(self.periods(), [(5, 10)])

    def test_default_flow_beyond_the_maximum_does_not_stop_the_others(self):
        self.t._data["defaultFlows"] = [
            {"method": "FLOW", "sensor": "flameSensor", "time": {"collect": 60, "publish": 604800}},
            {"method": "FLOW", "sensor": "temperatureSensor", "time": {"collect": 5, "publish": 10}}]
        self.c.log = []
        self.t.start_default_flows()
        self.assertEqual([m.get("code") for _, m in self.c.log], ["INVALID_PARAMS"])
        self.assertEqual(self.periods(), [(5, 10)])


if __name__ == "__main__":
    unittest.main()
