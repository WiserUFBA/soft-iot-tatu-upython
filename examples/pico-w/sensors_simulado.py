# sensors.py simulado, para testar o TATU no Pico W sem nenhum módulo ligado. Só para
# bancada, com um broker de teste: os valores de temperatura e umidade são inventados.
#
#   mpremote connect <PORTA> cp examples/pico-w/sensors_simulado.py :sensors.py
#
# temperatureSensor, humiditySensor   onda de 10 min com ruído (24 ± 3 °C, 60 ± 10 %)
# chipTemperatureSensor               leitura real do sensor interno do RP2040
# ledActuator                         liga e desliga o LED da placa (real)
# failActuator                        POST com o nome de um sensor: ele passa a dar erro;
#                                     "" volta ao normal
# hangActuator                        POST "laco": trava o laço do main.py (o Timer do
#                                     watchdog percebe em 1 min); "chip": trava com as
#                                     interrupções desligadas (o WDT reinicia em 8 s)
import machine
import math
import random
import time

import placa

_PERIODO_S = 600
_led = machine.Pin('LED', machine.Pin.OUT)
_falha = ''


def _onda(nome, meio, amplitude, ruido):
    if _falha == nome:
        raise OSError('falha simulada')
    fase = 2 * math.pi * (time.ticks_ms() // 1000 % _PERIODO_S) / _PERIODO_S
    return round(meio + amplitude * math.sin(fase) + random.uniform(-ruido, ruido), 1)


def temperatureSensor():
    return _onda('temperatureSensor', 24, 3, 0.2)


def humiditySensor():
    return _onda('humiditySensor', 60, -10, 1)


def chipTemperatureSensor():
    return placa.temperatura_chip()


def ledActuator(value=None):
    if value is not None:
        _led.value(1 if value else 0)
    return bool(_led.value())


def failActuator(value=None):
    global _falha
    if value is not None:
        _falha = value
    return _falha


def hangActuator(value=None):
    if value == 'chip':
        machine.disable_irq()
    if value in ('laco', 'chip'):
        while True:
            pass
    return ''
