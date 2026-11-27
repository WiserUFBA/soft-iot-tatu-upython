# sensors.py: ESP8266 (NodeMCU) + Grove Base Shield for NodeMCU + Grove Ultrasonic Ranger
#
# Gravação no nó:
#   mpremote connect <PORTA> cp examples/sensors_esp8266_ultrassonico.py :sensors.py
#
# Ligação: conector D5 do shield = GPIO14 -> Ultrasonic Ranger (ultrasonicSensor)
# Não ligar sensor nos conectores D3 e D8 (pinos de boot do ESP8266).
#
# config.json deste nó:
#   "sensors": [
#     {"type": "float", "name": "ultrasonicSensor"}
#   ]
#
# Mesmo contrato do ultrasonicSensor do RPi4 (sensors_rpi4_grove.py): distância
# em cm com uma casa decimal, ou -1.0 quando não há eco.
#
# O Grove Ultrasonic Ranger usa um único pino: o nó manda o pulso de disparo e
# depois lê, no mesmo pino, um pulso cuja largura é o tempo de ida e volta do som.
# Sequência e cálculo (largura em us / 29 / 2) seguem o grove_ultrasonic_ranger.py
# da Seeed, mas com tempo limite: machine.time_pulse_us devolve -1 ou -2 quando
# o tempo estoura, sem lançar exceção, e o laço do TATU nunca fica preso.
#
# Validação em hardware: WiserUFBA/iot-infrastructure#30.

from machine import Pin, time_pulse_us
import utime

_PIN = 14                 # D5 do shield
_ECHO_TIMEOUT_US = 30000  # 30 ms, cerca de 5 m de ida e volta (o sensor mede até 3,5 m)
_MIN_INTERVAL_MS = 60     # intervalo mínimo entre disparos, para o eco anterior se dissipar

_last_ms = utime.ticks_ms()


def ultrasonicSensor():
    global _last_ms
    wait = _MIN_INTERVAL_MS - utime.ticks_diff(utime.ticks_ms(), _last_ms)
    if wait > 0:
        utime.sleep_ms(wait)

    pin = Pin(_PIN, Pin.OUT)
    pin.value(0)
    utime.sleep_us(2)
    pin.value(1)
    utime.sleep_us(10)
    pin.value(0)
    pin.init(Pin.IN)
    width = time_pulse_us(pin, 1, _ECHO_TIMEOUT_US)
    _last_ms = utime.ticks_ms()

    if width < 0:  # -2: o eco não começou; -1: o eco não terminou
        return -1.0
    return round(width / 29 / 2, 1)
