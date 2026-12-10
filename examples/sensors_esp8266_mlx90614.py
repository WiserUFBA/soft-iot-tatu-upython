# sensors.py: ESP8266 (NodeMCU) + Grove Base Shield for NodeMCU + MLX90614
#
# Gravação no nó:
#   mpremote connect <PORTA> cp examples/sensors_esp8266_mlx90614.py :sensors.py
#
# Ligação: conector I2C do shield, D1 = GPIO5 (SCL) e D2 = GPIO4 (SDA), endereço 0x5A
#   objectTemperatureSensor   temperatura da superfície apontada, °C (registrador 0x07)
#   ambientTemperatureSensor  temperatura do próprio sensor, °C (registrador 0x06)
# Não ligar sensor nos conectores D3 e D8 (pinos de boot do ESP8266).
#
# config.json deste nó:
#   "sensors": [
#     {"type": "float", "name": "objectTemperatureSensor"},
#     {"type": "float", "name": "ambientTemperatureSensor"}
#   ]
#
# Erro de I2C (OSError) é convertido em RuntimeError: o tatu.py trata OSError no
# GET como queda de conexão, não publica o erro e reconecta depois de 3 falhas.
# Com RuntimeError, o TATU publica SENSOR_READ_ERROR.
#
# Se o scan do I2C mostrar 0x5B em vez de 0x5A, o módulo é um MLX90615, que usa
# outros registradores.
#
# Validação em hardware: WiserUFBA/iot-infrastructure#35.

import utime
from machine import Pin, SoftI2C

_ADDR = 0x5A
_REG_AMBIENT = 0x06
_REG_OBJECT = 0x07

_i2c = SoftI2C(scl=Pin(5), sda=Pin(4), freq=100000)  # o MLX90614 aceita até 100 kHz


def _pec(data):
    """CRC-8 do SMBus (PEC): polinômio 0x07, valor inicial 0."""
    crc = 0
    for byte in data:
        crc ^= byte
        for _ in range(8):
            crc = ((crc << 1) ^ 0x07) & 0xFF if (crc & 0x80) else (crc << 1) & 0xFF
    return crc


def _read_celsius(reg):
    # PEC inválido aparece na primeira leitura depois de ligar o nó: a leitura é
    # repetida uma vez antes de virar SENSOR_READ_ERROR.
    for _ in range(2):
        try:
            data = _i2c.readfrom_mem(_ADDR, reg, 3)  # LSB, MSB, PEC
        except OSError as e:
            raise RuntimeError('MLX90614 sem resposta no I2C (0x5A): %s' % e)
        if _pec(bytes([_ADDR << 1, reg, (_ADDR << 1) | 1, data[0], data[1]])) == data[2]:
            break
        utime.sleep_ms(10)
    else:
        raise RuntimeError('MLX90614: PEC inválido no registrador 0x%02x' % reg)
    raw = data[0] | (data[1] << 8)
    if raw & 0x8000:
        raise RuntimeError('MLX90614 sinalizou erro no registrador 0x%02x' % reg)
    return round(raw * 0.02 - 273.15, 2)


def objectTemperatureSensor():
    return _read_celsius(_REG_OBJECT)


def ambientTemperatureSensor():
    return _read_celsius(_REG_AMBIENT)
