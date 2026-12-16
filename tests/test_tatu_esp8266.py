"""Unit tests of GET and POST in src/esp8266/tatu.py, with fake MicroPython modules, a
fake MQTT client and fake sensors. No network and no waiting:

    python tests/test_tatu_esp8266.py

The tasks (FLOW, EVENT), presence, health and reconnection are in test_default_flows.py.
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
        "utime": module("utime", ticks_ms=lambda: 0, ticks_add=lambda a, b: a + b, ticks_diff=lambda a, b: a - b),
    }


class Client:
    def __init__(self):
        self.log, self.down = [], False

    def publish(self, topic, msg, retain=False):
        if self.down:
            raise OSError(104)
        self.log.append((topic, json.loads(msg)))


class GetAndPost(unittest.TestCase):
    def setUp(self):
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


if __name__ == "__main__":
    unittest.main()
