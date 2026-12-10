import gc
gc.collect()
import tatu  # primeiro, com o heap ainda inteiro. Vai como tatu.mpy: a placa não tem RAM para compilar o tatu.py
import ujson, network, utime, esp
from umqtt.simple import MQTTClient

esp.osdebug(None)
gc.collect()

with open('config.json') as f:
    _cfg = ujson.load(f)


def _connect_wifi():
    # Só no boot, sem socket aberto: liga a interface do zero e escolhe o ponto de
    # acesso (tatu.conectar_wifi).
    sta = network.WLAN(network.STA_IF)
    sta.active(False)
    utime.sleep_ms(200)
    sta.active(True)
    gc.collect()
    tatu.conectar_wifi(sta, _cfg['ssid'], _cfg['ssidPassword'])
    tatu.fase(b'/wifi')
    for _ in range(15):
        utime.sleep(1)
        if sta.isconnected():
            print('wifi ok', sta.ifconfig()[0])
            return True
    print('wifi sem ip')
    return False


def _esperar_wifi():
    # Depois de uma queda do Wi-Fi, o próprio firmware reconecta ao AP. Desligar e
    # religar a interface nessa hora pode derrubar a placa com exceção fatal
    # (reset 2), então aqui só se espera. Se em 60 s não voltar, pede a conexão
    # de novo, ainda sem desligar a interface.
    sta = network.WLAN(network.STA_IF)
    for _ in range(60):
        if sta.isconnected():
            print('wifi de volta', sta.ifconfig()[0])
            return True
        tatu.alive(False)
        utime.sleep(1)
    if sta.status() != network.STAT_CONNECTING:
        sta.connect(_cfg['ssid'], _cfg['ssidPassword'])
    print('wifi sem ip')
    return False


client = None


def _on_msg(topic, msg):
    tatu.on_message(msg)


def _fechar(c):
    # Fecha o socket sem mandar DISCONNECT: com a rede caída a escrita pode
    # travar ou falhar, e sem DISCONNECT o broker publica o Last Will.
    try:
        c.sock.close()
    except Exception:
        pass


def _fechar_mqtt():
    global client
    if client is not None:
        _fechar(client)
        client = None
    gc.collect()


def _mqtt_connect():
    global client
    _fechar_mqtt()
    c = MQTTClient(
        _cfg['deviceName'],
        _cfg['mqttBroker'],
        port=_cfg['mqttPort'],
        user=_cfg.get('mqttUsername') or None,
        password=_cfg.get('mqttPassword') or None,
        keepalive=60,
    )
    c.set_callback(_on_msg)
    tatu.set_will(c, _cfg)
    # Sem resposta do broker em 10 s, o connect ou o subscribe levantam OSError e
    # quem chamou tenta de novo. Sem timeout, o nó ficaria esperando para sempre.
    # Na falha o socket da tentativa é fechado: cada um aberto ocupa memória do lwIP.
    sub = (_cfg['topicPrefix'] + _cfg['deviceName'] + _cfg['topicReq'] + '/#').encode()
    try:
        c.connect(clean_session=True, timeout=10)
        c.subscribe(sub)
    except Exception:
        _fechar(c)
        raise
    client = c
    tatu.init(client, _cfg)
    tatu.connected()
    print('mqtt ok, subscribed', sub)
    tatu.start_default_flows()


def _boot_connect():
    delay = 2
    while True:
        tatu.alive(False)
        tatu.fase(b'/wifi')
        if not _connect_wifi():
            print('wifi falhou, retry em', delay, 's')
            utime.sleep(delay)
            delay = min(30, delay * 2)
            continue
        try:
            tatu.fase(b'/mqtt')
            _mqtt_connect()
            return
        except Exception as e:
            print('mqtt boot err:', e)
            utime.sleep(delay)
            delay = min(30, delay * 2)


print('heap livre:', gc.mem_free())
tatu.start_watchdog()
_boot_connect()

_dead_count = 0
_last_ping_ms = utime.ticks_ms()
_PING_MS = 30000
_sta = network.WLAN(network.STA_IF)

while True:
    now = utime.ticks_ms()
    tatu.alive(client is not None and _dead_count == 0)

    if client is None:
        _dead_count += 1
    else:
        try:
            tatu.fase(b'/msg')
            client.check_msg()
            tatu.tick()
            tatu.health_tick()
            _dead_count = 0
        except OSError as e:
            # Sem dados, o check_msg devolve None. O OSError(-1) do umqtt.simple
            # quer dizer que o broker fechou a conexão: conta como os outros.
            print('loop err:', e)
            _dead_count += 1
            gc.collect()
        except Exception as e:
            print('loop err:', e)
            _dead_count += 1
            gc.collect()

    if client is not None and _dead_count == 0:
        _novo = tatu.ap_melhor(_sta)
        if _novo:
            # Sinal fraco e um ponto de acesso conhecido bem mais forte: fecha o MQTT,
            # troca e deixa a reconexão abaixo voltar ao broker.
            print('trocando de ponto de acesso')
            _fechar_mqtt()
            try:
                if not tatu.tentar_ap(_sta, _cfg['ssid'], _cfg['ssidPassword'], _novo[0], _novo[1]):
                    _sta.connect(_cfg['ssid'], _cfg['ssidPassword'])
            except OSError as e:
                print('troca err:', e)
            _dead_count = 3

    if client is not None and utime.ticks_diff(now, _last_ping_ms) >= _PING_MS:
        try:
            tatu.fase(b'/ping')
            client.ping()
        except Exception:
            _dead_count += 3
        _last_ping_ms = now

    if _dead_count >= 3:
        _dead_count = 0
        print('reconectando...')
        # Primeiro fecha o socket antigo, depois cuida do Wi-Fi.
        tatu.fase(b'/fecha')
        _fechar_mqtt()
        tatu.fase(b'/wifi')
        if network.WLAN(network.STA_IF).isconnected() or _esperar_wifi():
            try:
                tatu.fase(b'/mqtt')
                _mqtt_connect()
                _last_ping_ms = utime.ticks_ms()
            except Exception as e2:
                print('reconexao err:', e2)
                utime.sleep(5)

    tatu.fase(b'/dorme')
    utime.sleep_ms(200)
