# sensors.py: ESP8266 (NodeMCU) + Grove Base Shield for NodeMCU + Grove Temperature Sensor v1.2
#
# Gravação no nó:
#   mpremote connect <PORTA> cp examples/sensors_esp8266_temperatura.py :sensors.py
#
# Ligação: conector A0 do shield (único ADC do ESP8266) -> Temperature Sensor v1.2
#   temperatureSensor  °C
# Não ligar sensor nos conectores D3 e D8 (pinos de boot do ESP8266).
#
# config.json deste nó (temperatureOffset em °C, medido na calibração de cada unidade):
#   "temperatureOffset": 0.0,
#   "sensors": [
#     {"type": "float", "name": "temperatureSensor"}
#   ]
#
# Conversão pela fórmula da Seeed para a v1.2 (termistor NTC, B = 4275, R0 = 100 kohm):
#   R = R0 * (1023 / leitura - 1)
#   T = 1 / (log(R / R0) / B + 1 / 298.15) - 273.15
# A leitura é a média de 8 amostras do ADC (0 a 1024), para reduzir o ruído.
#
# Leitura fora da faixa do sensor (-40 a 125 °C) lança exceção, e o TATU publica
# SENSOR_READ_ERROR. Com o sensor desconectado, o A0 fica perto de 0, abaixo do
# limite de -40 °C. Em 3,3 V, o LM358 da placa não travou a leitura na faixa de
# temperatura de uma sala (ver WiserUFBA/iot-infrastructure#25).
#
# Validação em hardware: WiserUFBA/iot-infrastructure#36.

from machine import ADC
import math
import ujson

_B = 4275
_R0 = 100000
_SAMPLES = 8
_MIN_COUNT = 18   # cerca de -40 °C, limite inferior do sensor
_MAX_COUNT = 996  # cerca de 125 °C, limite superior do sensor

_adc = ADC(0)


def _load_offset():
    try:
        with open('config.json') as f:
            return float(ujson.load(f).get('temperatureOffset', 0.0))
    except (OSError, ValueError):
        return 0.0


_OFFSET = _load_offset()


def temperatureSensor():
    total = 0
    for _ in range(_SAMPLES):
        total += _adc.read()
    reading = total / _SAMPLES
    if reading < _MIN_COUNT:
        raise RuntimeError('A0 em %d, abaixo de -40 °C: sensor desconectado' % int(reading))
    if reading > _MAX_COUNT:
        raise RuntimeError('A0 em %d, acima de 125 °C: fora da faixa do sensor' % int(reading))
    r = _R0 * (1023 / reading - 1)
    t = 1 / (math.log(r / _R0) / _B + 1 / 298.15) - 273.15
    return round(t + _OFFSET, 2)
