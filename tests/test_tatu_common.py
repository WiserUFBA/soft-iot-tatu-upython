"""Unit tests of src/common/tatu.py (the protocol) with a fake clock, a fake MQTT client
and fake sensors. No network and no waiting:

    python tests/test_tatu_common.py
"""
import importlib.util
import json
import os
import sys
import types
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.join(os.path.dirname(HERE), "src", "common", "tatu.py")
DEV = "pico-test"
RES, ERR = b"dev/pico-test/RES", b"dev/pico-test/ERR"
HB, HEALTH = b"dev/pico-test/HEARTBEAT", b"dev/pico-test/HEALTH"


class Clock:
    """ticks_ms() with the wrap-around of MicroPython (2**30)."""
    P = 1 << 30

    def __init__(self, start=0):
        self.ms = start

    def ticks_ms(self):
        return self.ms % self.P

    def ticks_add(self, a, b):
        if not -self.P // 2 < b < self.P // 2:
            raise OverflowError("ticks interval overflow")
        return (a + b) % self.P

    def ticks_diff(self, a, b):
        return (a - b + self.P // 2) % self.P - self.P // 2


class Client:
    def __init__(self):
        self.log, self.down, self.will = [], False, None

    def set_last_will(self, topic, msg, retain, qos):
        self.will = (topic, json.loads(msg), retain, qos)

    def publish(self, topic, msg, retain=False):
        if self.down:
            raise OSError(104)
        assert isinstance(topic, bytes) and isinstance(msg, bytes)
        self.log.append((topic, json.loads(msg), retain))

    def take(self, topic=None):
        out = [m for t, m, _ in self.log if topic is None or t == topic]
        self.log = []
        return out


class Base(unittest.TestCase):
    start = 0
    flows = []

    def setUp(self):
        spec = importlib.util.spec_from_file_location("tatu", SRC)
        self.t = t = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(t)
        self.clock = t.time = Clock(self.start)
        self.v = {"temperatureSensor": 25.0, "flameSensor": 0, "ledActuator": False}
        s = types.ModuleType("sensors")

        def sensor(name):
            def f():
                if isinstance(self.v[name], Exception):
                    raise self.v[name]
                return self.v[name]
            return f

        def led(value=None):
            if value is not None:
                self.v["ledActuator"] = bool(value)
            return self.v["ledActuator"]
        s.temperatureSensor, s.flameSensor, s.ledActuator = sensor("temperatureSensor"), sensor("flameSensor"), led
        s.notRegistered = lambda: 1
        sys.modules["sensors"] = s
        self.phases = []
        t.init({"deviceName": DEV, "topicPrefix": "dev/", "topicReq": "/REQ", "topicRes": "/RES", "topicErr": "/ERR",
                "sensors": [{"name": "temperatureSensor"}, {"name": "flameSensor"},
                            {"name": "ledActuator", "actuator": True}],
                "defaultFlows": self.flows}, self.phases.append)
        self.c = Client()
        t.connected(self.c)
        self.boot = list(self.c.log)
        self.c.log = []

    def req(self, **msg):
        self.t.on_message(json.dumps(msg).encode())

    def run_s(self, seconds, step_ms=200):
        for _ in range(int(seconds * 1000 / step_ms)):
            self.clock.ms += step_ms
            self.t.tick()


# `time` of FLOW and EVENT: whole seconds. 5.0 is 5; nothing is truncated or converted.
REFUSED = [
    ("FLOW", {"collect": 1.9, "publish": 5}), ("FLOW", {"collect": 2, "publish": 5.9}),
    ("FLOW", {"collect": "2", "publish": 5}), ("FLOW", {"collect": 2, "publish": "5"}),
    ("FLOW", {"collect": True, "publish": 5}), ("FLOW", {"collect": None}),
    ("FLOW", {"collect": [2]}), ("FLOW", {"collect": float("inf")}), ("FLOW", {"collect": float("nan")}),
    ("FLOW", {"collect": 0}), ("FLOW", {"collect": -1, "publish": 5}), ("FLOW", {"collect": 5, "publish": 2}),
    ("EVENT", {"collect": 1.5}), ("EVENT", {"collect": 1, "publish": 0.5}), ("EVENT", {"collect": 1, "publish": False}),
    ("EVENT", {"collect": 1, "publish": -1}), ("EVENT", {"collect": 5, "publish": 2}), ("EVENT", {"collect": 0}),
    ("FLOW", {"collect": 60, "publish": 500001}), ("EVENT", {"collect": 60, "publish": 604800}),
]
ACCEPTED = [  # request, (collect, publish)
    ("FLOW", {}, (1, 1)), ("FLOW", {"collect": 5}, (5, 5)), ("FLOW", {"collect": 5.0, "publish": 10.0}, (5, 10)),
    ("EVENT", {}, (1, 0)), ("EVENT", {"collect": 2, "publish": 0}, (2, 0)), ("EVENT", {"collect": 2.0, "publish": 4}, (2, 4)),
    ("FLOW", {"collect": 60, "publish": 500000}, (60, 500000)),
]


class Requests(Base):
    def test_get_one_sensor(self):
        self.req(method="GET", sensor="temperatureSensor")
        self.assertEqual(self.c.take(), [{
            "header": {"method": "GET", "device": DEV, "sensor": "temperatureSensor"},
            "payload": {"sensors": [{"temperatureSensor": [25.0]}]}}])

    def test_get_device_reads_all_sensors_in_order_without_actuators(self):
        for msg in ({"method": "GET"}, {"method": "GET", "sensor": DEV}):
            self.req(**msg)
            m, = self.c.take(RES)
            self.assertEqual(m["payload"]["sensors"], [{"temperatureSensor": [25.0]}, {"flameSensor": [0]}])
            self.assertEqual(m["header"]["sensor"], DEV)

    def test_get_actuator_by_name(self):
        self.req(method="GET", sensor="ledActuator")
        self.assertEqual(self.c.take(RES)[0]["payload"]["sensors"], [{"ledActuator": [False]}])

    def test_sensor_oserror_is_a_read_error_not_a_network_error(self):
        self.v["temperatureSensor"] = OSError(110, "ETIMEDOUT")  # what dht.measure() raises
        self.req(method="GET", sensor="temperatureSensor")
        e, = self.c.take()
        self.assertEqual(e["code"], "SENSOR_READ_ERROR")
        self.assertTrue(e["message"].startswith("temperatureSensor: "))

    def test_get_device_with_one_failing_sensor_returns_the_others(self):
        self.v["temperatureSensor"] = RuntimeError("leitura inválida: 85 °C")
        self.req(method="GET")
        log = self.c.log
        self.assertEqual([m for t, m, _ in log if t == ERR],
                         [{"code": "SENSOR_READ_ERROR", "message": "temperatureSensor: leitura inválida: 85 °C"}])
        self.assertEqual([m["payload"]["sensors"] for t, m, _ in log if t == RES], [[{"flameSensor": [0]}]])

    def test_error_without_text_says_the_type(self):
        self.v["temperatureSensor"] = ValueError()
        self.req(method="GET", sensor="temperatureSensor")
        self.assertEqual(self.c.take(ERR)[0]["message"], "temperatureSensor: ValueError")

    def test_post(self):
        self.req(method="POST", sensor="ledActuator", value=True)
        self.assertEqual(self.c.take(), [{
            "header": {"method": "POST", "device": DEV, "sensor": "ledActuator", "value": True},
            "payload": {"value": True}}])
        self.req(method="POST", sensor="ledActuator")  # no value: current state
        self.assertEqual(self.c.take(RES)[0]["payload"], {"value": True})

    def test_post_only_reaches_registered_names(self):
        for name in ("notRegistered", "__name__", DEV):
            self.req(method="POST", sensor=name, value=1)
            self.assertEqual(self.c.take(), [{"code": "SENSOR_NOT_FOUND", "message": name}])

    def test_post_to_a_read_only_sensor(self):
        self.req(method="POST", sensor="flameSensor", value=1)
        self.assertEqual(self.c.take()[0]["code"], "SENSOR_READ_ERROR")

    def test_errors(self):
        cases = [
            ({"method": "PUT"}, "UNKNOWN_METHOD"),
            ({"method": ["GET"]}, "UNKNOWN_METHOD"),
            ({"method": "GET", "sensor": "noSuchSensor"}, "SENSOR_NOT_FOUND"),
            ({"method": "GET", "sensor": ["x"]}, "SENSOR_NOT_FOUND"),
            ({"method": "FLOW", "sensor": "noSuchSensor"}, "SENSOR_NOT_FOUND"),
            ({"method": "FLOW", "time": {"collect": 0}}, "INVALID_PARAMS"),
            ({"method": "FLOW", "time": {"collect": -1, "publish": 5}}, "INVALID_PARAMS"),
            ({"method": "FLOW", "time": {"collect": 5, "publish": 2}}, "INVALID_PARAMS"),
            ({"method": "FLOW", "time": {"collect": "x"}}, "INVALID_PARAMS"),
            ({"method": "FLOW", "time": 5}, "INVALID_PARAMS"),
            ({"method": "FLOW", "time": {"collect": 10 ** 9}}, "INVALID_PARAMS"),
            ({"method": "EVENT", "time": {"collect": 5, "publish": 2}}, "INVALID_PARAMS"),
            ({"method": "EVENT", "time": {"collect": 5, "publish": -1}}, "INVALID_PARAMS"),
            ({"method": "STOP"}, "INVALID_PARAMS"),
            ({"method": "STOP", "sensor": "temperatureSensor"}, "STOP_NOT_FOUND"),
            ({"method": "STOP", "sensor": ["x"], "target": ["y"]}, "STOP_NOT_FOUND"),
        ]
        for msg, code in cases:
            with self.subTest(msg=msg):
                self.req(**msg)
                got = self.c.take()
                self.assertEqual([e.get("code") for e in got], [code])
        self.assertEqual(self.t._tasks, {})

    def test_times_refused(self):
        for method, time_cfg in REFUSED:
            with self.subTest(method=method, time=time_cfg):
                self.req(method=method, sensor="temperatureSensor", time=time_cfg)
                self.assertEqual([e.get("code") for e in self.c.take()], ["INVALID_PARAMS"])
                self.assertEqual(self.t._tasks, {})

    def test_times_accepted(self):
        for method, time_cfg, periods in ACCEPTED:
            with self.subTest(method=method, time=time_cfg):
                self.t._tasks.clear()
                self.req(method=method, sensor="temperatureSensor", time=time_cfg)
                task, = self.t._tasks.values()
                self.assertEqual((task.collect_ms // 1000, task.publish_ms // 1000), periods)

    def test_garbage_is_ignored(self):
        for raw in (b"", b"{", b"5", b"[]", b"null", b'"GET"', b"{}", b'{"method": ""}', b'{"sensor": "x"}'):
            self.t.on_message(raw)
        self.assertEqual(self.c.take(), [])


class Flow(Base):
    def test_window_and_header(self):
        self.req(method="FLOW", sensor="temperatureSensor", time={"collect": 5, "publish": 30})
        self.assertEqual(self.c.take(), [])  # nothing on creation
        self.run_s(29)
        self.assertEqual(self.c.take(), [])
        self.run_s(1)
        self.assertEqual(self.c.take(), [{
            "header": {"method": "FLOW", "device": DEV, "sensor": "temperatureSensor",
                       "time": {"collect": 5, "publish": 30}},
            "payload": {"sensors": [{"temperatureSensor": [25.0] * 6}]}}])

    def test_publish_defaults_to_collect(self):
        self.req(method="FLOW", time={"collect": 2})
        self.run_s(6)
        m = self.c.take(RES)
        self.assertEqual(len(m), 3)
        self.assertEqual(m[0]["payload"]["sensors"], [{"temperatureSensor": [25.0]}, {"flameSensor": [0]}])

    def test_error_once_per_window_and_the_task_goes_on(self):
        self.req(method="FLOW", time={"collect": 1, "publish": 5})
        self.v["temperatureSensor"] = OSError(110)
        self.run_s(10)
        log, self.c.log = self.c.log, []
        self.assertEqual(len([1 for t, _, _ in log if t == ERR]), 2)
        for m in [m for t, m, _ in log if t == RES]:
            self.assertEqual(m["payload"]["sensors"], [{"temperatureSensor": []}, {"flameSensor": [0] * 5}])
        self.v["temperatureSensor"] = 26.0
        self.run_s(5)
        self.assertEqual(self.c.take(), [{
            "header": {"method": "FLOW", "device": DEV, "sensor": DEV, "time": {"collect": 1, "publish": 5}},
            "payload": {"sensors": [{"temperatureSensor": [26.0] * 5}, {"flameSensor": [0] * 5}]}}])

    def test_buffer_limit(self):
        self.req(method="FLOW", sensor="temperatureSensor", time={"collect": 1, "publish": 60})
        self.run_s(60)
        self.assertEqual(len(self.c.take(RES)[0]["payload"]["sensors"][0]["temperatureSensor"]), 30)

    def test_schedule_does_not_drift_and_skips_missed_deadlines(self):
        self.req(method="FLOW", sensor="temperatureSensor", time={"collect": 10, "publish": 10})
        times = []
        for _ in range(400):
            self.clock.ms += 137
            self.t.tick()
            if self.c.take(RES):
                times.append(self.clock.ms)
        self.assertEqual([t // 10000 for t in times], [1, 2, 3, 4, 5])
        self.clock.ms = 93000  # stopped for a while: one message, then back to the grid
        self.t.tick()
        self.assertEqual(len(self.c.take(RES)), 1)
        self.clock.ms = 99999
        self.t.tick()
        self.assertEqual(self.c.take(RES), [])
        self.clock.ms = 100000
        self.t.tick()
        self.assertEqual(len(self.c.take(RES)), 1)

    def test_network_error_keeps_the_window(self):
        self.req(method="FLOW", sensor="temperatureSensor", time={"collect": 1, "publish": 5})
        self.run_s(4.8)
        self.c.down = True
        self.clock.ms += 200
        with self.assertRaises(OSError):
            self.t.tick()
        self.c.down = False
        self.clock.ms += 200
        self.t.tick()
        self.assertEqual(self.c.take(RES)[0]["payload"]["sensors"], [{"temperatureSensor": [25.0] * 5}])

    def test_new_flow_replaces_and_stop_ends(self):
        self.req(method="FLOW", time={"collect": 1, "publish": 1})
        self.req(method="FLOW", time={"collect": 2, "publish": 2})
        self.run_s(4)
        self.assertEqual([m["header"]["time"]["publish"] for m in self.c.take(RES)], [2, 2])
        self.req(method="STOP", sensor=DEV)
        self.assertEqual(self.c.take(), [])
        self.run_s(4)
        self.assertEqual(self.c.take(), [])

    def test_flow_and_event_of_the_same_sensor_coexist(self):
        self.req(method="FLOW", sensor="flameSensor", time={"collect": 1, "publish": 1})
        self.req(method="EVENT", sensor="flameSensor", time={"collect": 1})
        self.c.take()
        self.req(method="STOP", sensor="flameSensor", target="EVENT")
        self.run_s(2)
        self.assertEqual([m["header"]["method"] for m in self.c.take()], ["FLOW", "FLOW"])


class FlowAcrossTicksWrap(Flow):
    start = (1 << 30) - 7000  # ticks_ms() wraps around during the tests

    # these two use absolute times
    test_schedule_does_not_drift_and_skips_missed_deadlines = None


class Event(Base):
    def values(self):
        return [m["payload"]["sensors"] for m in self.c.take(RES)]

    def test_immediate(self):
        self.req(method="EVENT", sensor="flameSensor", time={"collect": 1})
        m, = self.c.take()
        self.assertEqual(m["header"]["time"], {"collect": 1, "publish": 0})
        self.assertEqual(m["payload"]["sensors"], [{"flameSensor": [0]}])
        self.run_s(5)
        self.assertEqual(self.values(), [])
        self.v["flameSensor"] = 1
        self.run_s(3)
        self.v["flameSensor"] = 0
        self.run_s(3)
        self.assertEqual(self.values(), [[{"flameSensor": [1]}], [{"flameSensor": [0]}]])

    def test_device_event_publishes_only_what_changed(self):
        self.req(method="EVENT", time={"collect": 1})
        self.assertEqual(self.values(), [[{"temperatureSensor": [25.0]}, {"flameSensor": [0]}]])
        self.v["flameSensor"] = 1
        self.run_s(2)
        self.assertEqual(self.values(), [[{"flameSensor": [1]}]])

    def test_window(self):
        self.req(method="EVENT", sensor="flameSensor", time={"collect": 1, "publish": 10})
        self.assertEqual(self.values(), [[{"flameSensor": [0]}]])
        for v in (1, 1, 2, 2, 3):
            self.v["flameSensor"] = v
            self.run_s(1)
        self.run_s(5)
        self.assertEqual(self.values(), [[{"flameSensor": [1, 2, 3]}]])
        self.run_s(10)
        self.assertEqual(self.values(), [])  # nothing changed: no message

    def test_read_error_reported_once_until_a_good_read(self):
        self.req(method="EVENT", sensor="flameSensor", time={"collect": 1})
        self.c.take()
        self.v["flameSensor"] = OSError(5)
        self.run_s(5)
        self.assertEqual([e["code"] for e in self.c.take()], ["SENSOR_READ_ERROR"])
        self.v["flameSensor"] = 0  # same value as before: not a change
        self.run_s(2)
        self.assertEqual(self.c.take(), [])
        self.v["flameSensor"] = OSError(5)
        self.run_s(2)
        self.assertEqual([e["code"] for e in self.c.take()], ["SENSOR_READ_ERROR"])

    def test_first_read_fails(self):
        self.v["flameSensor"] = OSError(5)
        self.req(method="EVENT", sensor="flameSensor", time={"collect": 1})
        self.assertEqual([e["code"] for e in self.c.take()], ["SENSOR_READ_ERROR"])
        self.v["flameSensor"] = 0
        self.run_s(1)
        self.assertEqual(self.values(), [[{"flameSensor": [0]}]])

    def test_change_lost_with_the_network_is_published_later(self):
        self.req(method="EVENT", sensor="flameSensor", time={"collect": 1})
        self.c.take()
        self.v["flameSensor"] = 1
        self.c.down = True
        self.clock.ms += 1000
        with self.assertRaises(OSError):
            self.t.tick()
        self.c.down = False
        self.run_s(2)
        self.assertEqual(self.values(), [[{"flameSensor": [1]}]])


class Presence(Base):
    flows = [{"method": "FLOW", "time": {"collect": 1, "publish": 2}}, {"method": "GET"},
             {"method": "EVENT", "sensor": "flameSensor", "time": {"collect": 1}}]

    def test_boot_and_reconnection(self):
        self.assertEqual(self.boot[0], (HB, {"device": DEV, "status": "ok"}, True))
        self.assertEqual([(t, m["header"]["method"]) for t, m, _ in self.boot[1:]], [(RES, "EVENT")])
        self.run_s(1)
        c2 = Client()
        self.t.connected(c2)  # reconnection: heartbeat again, tasks untouched
        self.assertEqual(c2.log, [(HB, {"device": DEV, "status": "ok"}, True)])
        self.run_s(1)
        self.assertEqual(c2.take(RES)[0]["payload"]["sensors"], [{"temperatureSensor": [25.0] * 2},
                                                                 {"flameSensor": [0] * 2}])

    def test_will(self):
        self.t.set_will(self.c)
        self.assertEqual(self.c.will, (HB, {"device": DEV, "status": "error", "reason": "offline"}, True, 1))

    def test_health(self):
        self.t.health_tick(lambda: {"sinal": -50})
        self.assertEqual(self.c.log, [(HEALTH, {"device": DEV, "sinal": -50, "conexoes": 1}, True)])
        self.c.take()
        self.clock.ms += 299000
        self.t.health_tick(lambda: {})
        self.assertEqual(self.c.take(), [])
        self.clock.ms += 1000
        self.t.health_tick(lambda: {})
        self.assertEqual(len(self.c.take()), 1)
        self.t.connected(self.c)
        self.c.take()
        self.t.health_tick(lambda: {})
        self.assertEqual(self.c.take()[0]["conexoes"], 2)


if __name__ == "__main__":
    unittest.main()
