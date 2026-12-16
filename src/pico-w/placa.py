# placa.py: o que depende da placa, aqui o Raspberry Pi Pico W (RP2040 + CYW43439).
# Wi-Fi, watchdog, fase do laço e saúde. O main.py e o tatu.py não importam machine nem
# network: para levar o TATU a outra placa, este é o arquivo que muda.
import gc
import machine
import network
import time

# ---------------------------------------------------------------- watchdog e fase
#
# Duas camadas:
# - o watchdog do chip (WDT), de no máximo 8,4 s, alimentado por um Timer a cada 2 s.
#   Se o interpretador parar (driver travado, falha grave), o Timer para junto e o chip
#   reinicia a placa;
# - o próprio Timer confere o laço do main.py: parado há 1 min, ou sem broker há 30 min,
#   ele anota o motivo e reinicia. Com isso, as esperas de rede não precisam caber em 8 s.
#
# A marca (motivo e fase) fica no registrador SCRATCH0 do watchdog, que sobrevive ao
# reset e só se perde sem energia. É ela que separa um travamento de um machine.reset():
# para o reset_cause() do RP2040, os dois são WDT_RESET.
_WDT_MS = 8000
_TIMER_MS = 2000
_PARADO_MS = 60000
_SEM_BROKER_MS = 1800000

_CTRL = 0x40058000
_CTRL_CLR = 0x4005B000      # escrita aqui zera os bits do CTRL
_ENABLE = 1 << 30
_SCRATCH0 = 0x4005800C
_MAGICO = 0x2A000000        # separa a marca do lixo que houver ao ligar na tomada

_FASES = (None, 'wifi', 'ap', 'mqtt', 'msg', 'ler', 'pub', 'saude', 'ping', 'fecha', 'dorme')
_MOTIVOS = (None, 'parado', 'sem_broker')

# Códigos do campo reset da HEALTH, os mesmos do ESP8266, para quem lê não precisar
# saber qual é a placa: 1 watchdog do chip, 4 machine.reset(), 6 energia.
_marca = machine.mem32[_SCRATCH0]
if _marca & 0x7F000000 != _MAGICO:
    _marca = 0
_FASE = _FASES[_marca & 0xFF] if _marca & 0xFF < len(_FASES) else None
_MOTIVO = _MOTIVOS[_marca >> 8 & 0xFF] if _marca >> 8 & 0xFF < len(_MOTIVOS) else None
if machine.reset_cause() == machine.PWRON_RESET:
    _RESET = 6
    _FASE = _MOTIVO = None
elif _FASE and not _MOTIVO:
    _RESET = 1
else:
    _RESET = 4
machine.mem32[_SCRATCH0] = 0

_fase = None
_vivo_ms = time.ticks_ms()
_sem_broker_ms = None
_wdt = None
_timer = None


def fase(nome):
    # Ponto do laço em que o nó está. Depois de um travamento, sai na HEALTH do boot
    # seguinte e mostra onde foi.
    global _fase
    if nome != _fase:
        _fase = nome
        machine.mem32[_SCRATCH0] = _MAGICO | _FASES.index(nome)


def vivo(conectado):
    # A cada volta do laço do main.py e nas esperas.
    global _vivo_ms, _sem_broker_ms
    _vivo_ms = time.ticks_ms()
    if conectado:
        _sem_broker_ms = None
    elif _sem_broker_ms is None:
        _sem_broker_ms = _vivo_ms


def esperar(s):
    # Espera sem broker, com o laço contando como vivo.
    for _ in range(s * 10):
        vivo(False)
        time.sleep_ms(100)


def _conferir(t):
    now = time.ticks_ms()
    if time.ticks_diff(now, _vivo_ms) > _PARADO_MS:
        motivo = 1
    elif _sem_broker_ms is not None and time.ticks_diff(now, _sem_broker_ms) > _SEM_BROKER_MS:
        motivo = 2
    else:
        _wdt.feed()
        return
    machine.mem32[_SCRATCH0] = _MAGICO | motivo << 8 | _FASES.index(_fase)
    machine.reset()


def iniciar_watchdog():
    global _wdt, _timer
    vivo(False)
    _wdt = machine.WDT(timeout=_WDT_MS)
    _timer = machine.Timer(period=_TIMER_MS, mode=machine.Timer.PERIODIC, callback=_conferir)


def parar_watchdog():
    # Para o REPL e para gravar arquivos. O MicroPython não tem como parar o WDT, mas o
    # registrador do RP2040 aceita. Sem isso, a placa reiniciaria no meio da gravação: o
    # mpremote faz um soft reset, que acaba com o Timer e deixa o WDT contando.
    global _fase
    if _timer is not None:
        _timer.deinit()
    machine.mem32[_CTRL_CLR] = _ENABLE
    machine.mem32[_SCRATCH0] = 0
    _fase = None


# ---------------------------------------------------------------- Wi-Fi
#
# Com mais de um ponto de acesso da rede ao alcance, a placa escolhe pelo bssid, do sinal
# mais forte para o mais fraco (no ESP8266, deixar a escolha com o firmware levava 17 %
# das conexões a um ponto de acesso distante). Rede oculta não mostra o nome na
# varredura, e o campo hidden do CYW43 não serve (vem diferente de 0 até em rede com nome): oculta é
# a que tem o nome vazio. Um ponto de acesso pode anunciar mais de uma rede oculta, então
# os BSSIDs em que a placa já conectou ficam no arquivo aps (6 bytes cada, o mais recente
# primeiro) e ganham 10 dB na ordem.
_APS = 'aps'
_APS_MAX = 8
_AP_S = 12             # limite de cada tentativa, com o DHCP
_AP_TENTATIVAS = 4
_AP_BONUS = 10         # dB a mais na ordem para um BSSID conhecido
_AP_FRACO = -60        # dBm; duas HEALTH seguidas abaixo disso procuram outro
_AP_GANHO = 15         # dB a mais que o atual para trocar com o nó rodando
_AP_TROCA_MS = 3600000  # no máximo uma procura por hora com o nó rodando
_RELIGAR = 3           # falhas seguidas até religar o chip de rádio

_sta = network.WLAN(network.STA_IF)
_radio = False         # rádio configurado neste boot
_ap = None             # (bssid, canal) da última escolha; None: escolha do firmware
_falhas = 0
_fracos = 0
_troca_ms = None


def _ligar_radio(cfg):
    global _radio
    network.country(cfg.get('country', 'BR'))
    network.hostname(cfg['deviceName'])
    _sta.active(True)
    # Sem economia de energia: a placa fica na tomada, e o rádio dormindo atrasa e perde
    # pacotes.
    _sta.config(pm=network.WLAN.PM_NONE)
    _radio = True


def wifi_ok():
    return _sta.isconnected()


def _aps():
    try:
        with open(_APS, 'rb') as f:
            d = f.read()
    except OSError:
        return []
    return [d[i:i + 6] for i in range(0, len(d) - 5, 6)]


def _candidatas(cfg):
    # As redes com o nome do config.json ou, se nenhuma aparecer com esse nome, as
    # ocultas: (sinal + bônus, sinal, bssid, canal), da melhor para a pior.
    conhecidos = _aps()
    com_nome, ocultas = [], []
    for nome, bssid, canal, sinal, _, _ in _sta.scan():
        nome = nome.strip(b'\x00')
        item = (sinal + (_AP_BONUS if bssid in conhecidos else 0), sinal, bssid, canal)
        if nome == cfg['ssid'].encode():
            com_nome.append(item)
        elif not nome:
            ocultas.append(item)
    c = com_nome or ocultas
    c.sort(reverse=True)
    return c, conhecidos


def _tentar(cfg, bssid=None):
    # Sucesso só com IP. Status negativo é falha: senha errada, rede ou BSSID não
    # encontrado ou conexão recusada.
    _sta.disconnect()
    if bssid is None:
        _sta.connect(cfg['ssid'], cfg['ssidPassword'] or None)
    else:
        _sta.connect(cfg['ssid'], cfg['ssidPassword'] or None, bssid=bssid)
    for _ in range(_AP_S * 10):
        vivo(False)
        time.sleep_ms(100)
        if _sta.isconnected():
            return True
        if _sta.status() < 0:
            return False
    return False


def conectar_wifi(cfg):
    global _ap, _falhas, _radio
    fase('wifi')
    _ap = None
    if _falhas >= _RELIGAR:
        print('religando o rádio')
        _sta.deinit()
        _radio = False
        esperar(1)
        _falhas = 0
    try:
        if not _radio:
            _ligar_radio(cfg)
        fase('ap')
        c, conhecidos = _candidatas(cfg)
        for _, sinal, bssid, canal in c[:_AP_TENTATIVAS]:
            if _tentar(cfg, bssid):
                _ap = (bssid, canal)
                _lembrar(bssid, conhecidos)
                print('wifi ok', _sta.ifconfig()[0], 'ponto de acesso', _hex(bssid), sinal)
                _falhas = 0
                return True
        # Nenhuma deu certo: a escolha fica com o firmware.
        fase('wifi')
        if _tentar(cfg):
            print('wifi ok', _sta.ifconfig()[0])
            _falhas = 0
            return True
    except OSError as e:
        print('wifi err:', e)
    _falhas += 1
    print('wifi sem conexão, status', _sta.status())
    return False


def _lembrar(bssid, conhecidos):
    if bssid not in conhecidos:
        with open(_APS, 'wb') as f:
            f.write(b''.join(([bssid] + conhecidos)[:_APS_MAX]))


def ap_melhor(cfg):
    # Com o nó rodando e o sinal fraco em duas HEALTH seguidas, no máximo uma vez por
    # hora: True se há um ponto de acesso conhecido bem mais forte que o atual. A troca é
    # a reconexão do main.py, que escolhe de novo.
    global _fracos, _troca_ms
    now = time.ticks_ms()
    if _fracos < 2 or (_troca_ms is not None and time.ticks_diff(now, _troca_ms) < _AP_TROCA_MS):
        return False
    _fracos = 0
    _troca_ms = now
    fase('ap')
    atual = _sta.status('rssi')
    try:
        c, conhecidos = _candidatas(cfg)
    except OSError as e:
        print('varredura err:', e)
        return False
    return any(bssid in conhecidos and sinal >= atual + _AP_GANHO for _, sinal, bssid, _ in c)


def desconectar_wifi():
    _sta.disconnect()


# ---------------------------------------------------------------- saúde

_up_s = 0
_up_ms = time.ticks_ms()


def _ligado_h():
    # Soma em segundos, porque o ticks_ms dá a volta em uns 12 dias.
    global _up_s, _up_ms
    s = time.ticks_diff(time.ticks_ms(), _up_ms) // 1000
    _up_s += s
    _up_ms = time.ticks_add(_up_ms, s * 1000)
    return round(_up_s / 3600, 1)


def _hex(b):
    return ':'.join('%02x' % x for x in b)


def temperatura_chip():
    # Média de 32 leituras: um passo do ADC vale quase 0,5 °C.
    adc = machine.ADC(4)
    v = sum(adc.read_u16() for _ in range(32)) / 32 * 3.3 / 65535
    return round(27 - (v - 0.706) / 0.001721, 1)


def saude():
    global _fracos
    gc.collect()
    sinal = _sta.status('rssi')
    canal = _sta.config('channel')
    _fracos = _fracos + 1 if sinal < _AP_FRACO else 0
    return {
        'temp': temperatura_chip(),
        'sinal': sinal,
        'ap': _hex(_ap[0]) if _ap and _ap[1] == canal else None,
        'freq': 2407 + 5 * canal,
        'heap_livre': gc.mem_free(),
        'ligado_h': _ligado_h(),
        'reset': _RESET,
        'watchdog': _MOTIVO,
        'fase': _FASE,
    }
