# main.py: laço do TATU no XIAO ESP32-S3. Conecta o Wi-Fi e o broker, atende os pedidos
# e reconecta quando a rede cai. Ctrl-C para o TATU e desliga o watchdog.
#
# Cópia do main.py do Pico W, só com este cabeçalho diferente: o que muda de uma placa
# para a outra está no placa.py.
import gc
import json
import time

import placa
import tatu
from umqtt.simple import MQTTClient

_REDE_S = 5         # limite de cada leitura ou escrita no socket
_PING_MS = 30000
_MUDO_MS = 75000    # sem receber nada, nem a resposta de dois pings: conexão morta
_ESPERA_MAX = 30    # s entre tentativas
_LACO_MS = 100


class _Sock:
    # O umqtt.simple devolve o socket ao modo bloqueante sem limite a cada check_msg().
    # Aqui todo modo bloqueante tem limite, e fica anotado quando chegou o último dado.
    def __init__(self, s):
        self._s = s
        self.rx_ms = time.ticks_ms()

    def setblocking(self, b):
        self._s.settimeout(_REDE_S if b else 0)

    def read(self, n):
        d = self._s.read(n)
        if d:
            self.rx_ms = time.ticks_ms()
        return d

    def write(self, *a):
        return self._s.write(*a)

    def close(self):
        self._s.close()


def _fechar(c):
    # Sem DISCONNECT: com a rede caída a escrita pode travar, e sem ele o broker publica
    # o Last Will.
    placa.fase('fecha')
    try:
        c.sock.close()
    except Exception:
        pass
    gc.collect()


def _conectar(cfg):
    if not placa.wifi_ok() and not placa.conectar_wifi(cfg):
        return None
    placa.fase('mqtt')
    c = MQTTClient(
        cfg['deviceName'], cfg['mqttBroker'], port=cfg.get('mqttPort', 1883),
        user=cfg.get('mqttUsername') or None, password=cfg.get('mqttPassword') or None,
        keepalive=60)
    c.set_callback(lambda topico, msg: tatu.on_message(msg))
    tatu.set_will(c)
    try:
        c.connect(True, _REDE_S)
        c.sock = _Sock(c.sock)
        c.subscribe(tatu.topic('topicReq', '/REQ') + b'/#')
        print('mqtt ok')
        tatu.connected(c)
        return c
    except Exception as e:
        print('mqtt err:', repr(e))
        _fechar(c)
        return None


def _volta(c, ping_ms):
    # Uma volta do laço com o broker conectado. Qualquer exceção é de rede ou de pacote
    # quebrado: quem chama fecha a conexão e abre outra.
    placa.fase('msg')
    c.check_msg()
    tatu.tick()
    tatu.health_tick(placa.saude)
    now = time.ticks_ms()
    if time.ticks_diff(now, c.sock.rx_ms) > _MUDO_MS:
        raise OSError('broker sem resposta')
    if time.ticks_diff(now, ping_ms) >= _PING_MS:
        placa.fase('ping')
        c.ping()
        return now
    return ping_ms


def rodar():
    with open('config.json') as f:
        cfg = json.load(f)
    tatu.init(cfg, placa.fase)
    placa.iniciar_watchdog()
    c = None
    espera = 0
    while True:
        if c is None:
            placa.vivo(False)
            placa.esperar(espera)
            espera = min(_ESPERA_MAX, espera * 2 or 2)
            c = _conectar(cfg)
            ping_ms = time.ticks_ms()
            continue
        placa.vivo(True)
        try:
            novo = _volta(c, ping_ms)
        except Exception as e:
            print('conexão perdida:', repr(e))
            _fechar(c)
            c = None
            continue
        if novo != ping_ms:
            # 30 s de conexão boa: a próxima queda volta a ser tratada sem espera
            ping_ms = novo
            espera = 0
        if placa.ap_melhor(cfg):
            print('trocando de ponto de acesso')
            _fechar(c)
            c = None
            espera = 0
            placa.desconectar_wifi()
            continue
        placa.fase('dorme')
        time.sleep_ms(_LACO_MS)


try:
    rodar()
except KeyboardInterrupt:
    placa.parar_watchdog()
    print('TATU parado, watchdog desligado. Para voltar: Ctrl-D')
