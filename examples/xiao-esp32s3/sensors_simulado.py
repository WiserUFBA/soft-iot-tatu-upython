# sensors.py simulado, para testar o TATU no XIAO ESP32-S3 sem nenhum módulo Grove ligado.
# Só para bancada, com um broker de teste: os valores de temperatura e umidade são
# inventados.
#
#   mpremote connect <PORTA> cp examples/xiao-esp32s3/sensors_simulado.py :sensors.py
#
# temperatureSensor, humiditySensor   onda de 10 min com ruído (24 ± 3 °C, 60 ± 10 %)
# chipTemperatureSensor               leitura real do sensor interno do ESP32-S3
# ledActuator                         liga e desliga o LED laranja da placa (real)
# failActuator                        POST com o nome de um sensor: ele passa a dar erro;
#                                     "" volta ao normal
# hangActuator                        POST "laco": trava o laço do main.py (o Timer do
#                                     watchdog percebe em 1 min); "chip": trava com as
#                                     interrupções desligadas (o watchdog do chip
#                                     reinicia); "panico": escreve no endereço 0, o que
#                                     derruba a placa com exceção fatal
import machine
import math
import random
import time

import placa

_PERIODO_S = 600
_led = machine.Pin('LED', machine.Pin.OUT, value=1)  # o LED acende com o pino em 0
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
        _led.value(0 if value else 1)
    return not _led.value()


def failActuator(value=None):
    global _falha
    if value is not None:
        _falha = value
    return _falha


def hangActuator(value=None):
    if value == 'panico':
        machine.mem32[0] = 0
    if value == 'chip':
        machine.disable_irq()
    if value in ('laco', 'chip'):
        while True:
            pass
    return ''
