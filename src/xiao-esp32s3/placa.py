# placa.py: o que depende da placa, aqui o Seeed Studio XIAO ESP32-S3 Plus (ESP32-S3R8,
# 16 MiB de flash, 8 MiB de PSRAM), com o firmware SEEED_XIAO_ESP32S3 do MicroPython.
# Wi-Fi, watchdog, fase do laço e saúde. O main.py e o tatu.py não importam machine nem
# network: para levar o TATU a outra placa, este é o arquivo que muda.
#
# Parte do placa.py do Pico W. As diferenças do ESP32 foram conferidas no código do
# MicroPython v1.29.0 (porta esp32).
import esp32
import gc
import machine
import network
import time

# ---------------------------------------------------------------- watchdog e fase
#
# Duas camadas, como no Pico W:
# - o watchdog de tarefas do ESP-IDF (machine.WDT), alimentado por um Timer a cada 2 s.
#   O callback do Timer é agendado: só roda com o interpretador andando. Se ele parar
#   (driver travado, falha grave), o Timer para junto e o WDT reinicia a placa. Não há o
#   teto de 8,4 s do RP2040: 30 s cabem uma resolução de nome sem resposta e, no futuro,
#   o aperto de mão do TLS;
# - o próprio Timer confere o laço do main.py: parado há 1 min, ou sem broker há 30 min,
#   ele anota o motivo e reinicia.
#
# A marca (motivo e fase) fica na memória do RTC (RTC.memory(), RTC_NOINIT no ESP32), que
# sobrevive ao watchdog, à exceção fatal e ao reset por software e só se perde sem
# energia. É ela que separa uma exceção fatal de um machine.reset(): para o reset_cause()
# do ESP32, os dois são HARD_RESET.
_WDT_MS = 30000
_TIMER_MS = 2000
_PARADO_MS = 60000
_SEM_BROKER_MS = 1800000
_REPL_MS = 86400000    # o WDT do ESP32 não desliga: no Ctrl-C ele passa a 24 h
_TIMER_ID = 0          # no ESP32 o Timer precisa de número (0 a 3)

_MAGICO = 0x2A         # separa a marca do que houver na memória
_FASES = (None, 'wifi', 'ap', 'mqtt', 'msg', 'ler', 'pub', 'saude', 'ping', 'fecha', 'dorme')
_MOTIVOS = (None, 'parado', 'sem_broker')
_MARCAS = [bytes((_MAGICO, 0, i)) for i in range(len(_FASES))]  # sem alocar a cada fase

_rtc = machine.RTC()


def _ler_marca():
    m = _rtc.memory()
    if len(m) != 3 or m[0] != _MAGICO:
        return None, None
    return (_MOTIVOS[m[1]] if m[1] < len(_MOTIVOS) else None,
            _FASES[m[2]] if m[2] < len(_FASES) else None)


# Códigos do campo reset da HEALTH, os mesmos do ESP8266, para quem lê não precisar
# saber qual é a placa: 1 watchdog do chip, 2 exceção fatal, 4 reset por software,
# 5 deep sleep, 6 energia ou botão de reset.
_MOTIVO, _FASE = _ler_marca()
_causa = machine.reset_cause()
if _causa == machine.WDT_RESET:
    _RESET = 1
    _MOTIVO = None
elif _causa == machine.HARD_RESET:
    # O watchdog do TATU deixa o motivo. Uma exceção fatal com o TATU rodando deixa só a
    # fase. Um reset pedido no REPL (mpremote reset) não deixa nada: o Ctrl-C apaga a marca.
    _RESET = 2 if _FASE and not _MOTIVO else 4
elif _causa == machine.SOFT_RESET:
    _RESET = 4
elif _causa == machine.DEEPSLEEP_RESET:
    _RESET = 5
else:
    # PWRON_RESET: energia, botão de reset ou queda de tensão (o MicroPython junta os
    # três); 0: causa que o MicroPython não traduz.
    _RESET = 6
    _MOTIVO = _FASE = None
_rtc.memory(b'')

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
        _rtc.memory(_MARCAS[_FASES.index(nome)])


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
    _rtc.memory(bytes((_MAGICO, motivo, _FASES.index(_fase))))
    machine.reset()


def iniciar_watchdog():
    global _wdt, _timer
    vivo(False)
    _wdt = machine.WDT(timeout=_WDT_MS)
    _timer = machine.Timer(_TIMER_ID, mode=machine.Timer.PERIODIC, period=_TIMER_MS, callback=_conferir)


def parar_watchdog():
    # Para o REPL e para gravar arquivos. O MicroPython não tem como desligar o WDT do
    # ESP32, e o soft reset também não o desliga: o prazo passa a 24 h. O próximo boot do
    # TATU o devolve a 30 s.
    global _fase
    if _timer is not None:
        _timer.deinit()
    if _wdt is not None:
        machine.WDT(timeout=_REPL_MS).feed()
    _rtc.memory(b'')
    _fase = None


# ---------------------------------------------------------------- Wi-Fi
#
# Com mais de um ponto de acesso da rede ao alcance, a placa escolhe pelo bssid, do sinal
# mais forte para o mais fraco (no ESP8266, deixar a escolha com o firmware levava 17 %
# das conexões a um ponto de acesso distante). Rede oculta não mostra o nome na
# varredura, e o campo hidden do ESP32 vem sempre falso: oculta é a que tem o nome vazio.
# Um ponto de acesso pode anunciar mais de uma rede oculta, então os BSSIDs em que a
# placa já conectou ficam no arquivo aps (6 bytes cada, o mais recente primeiro) e ganham
# 10 dB na ordem.
#
# Diferenças do ESP32, no MicroPython v1.29:
# - depois de uma queda, o próprio driver tenta reconectar sem parar, e a varredura falha
#   enquanto ele tenta: _soltar() antes de varrer;
# - os códigos de falha do status() são positivos (201 rede ou BSSID não encontrado, 202
#   senha errada), e o motivo da última falha fica no status() até o próximo evento do
#   driver, mesmo depois de um connect() novo: ver _tentar().
_APS = 'aps'
_APS_MAX = 8
_AP_S = 12             # limite de cada tentativa, com o DHCP
_AP_TENTATIVAS = 4
_AP_BONUS = 10         # dB a mais na ordem para um BSSID conhecido
_AP_FRACO = -60        # dBm; duas HEALTH seguidas abaixo disso procuram outro
_AP_GANHO = 15         # dB a mais que o atual para trocar com o nó rodando
_AP_TROCA_MS = 3600000  # no máximo uma procura por hora com o nó rodando
_RELIGAR = 3           # falhas seguidas até religar o rádio
_FALHA_VELHA = 30      # décimos de segundo: até aqui, o mesmo código de antes pode ser velho

_sta = network.WLAN(network.STA_IF)
_rede_propria = network.WLAN(network.AP_IF)
_TENTANDO = (network.STAT_IDLE, network.STAT_CONNECTING, network.STAT_GOT_IP)
_radio = False         # rádio configurado neste boot
_ap = None             # (bssid, canal) da última escolha; None: escolha do firmware
_falhas = 0
_fracos = 0
_troca_ms = None


def _ligar_radio(cfg):
    global _radio
    # No v1.29 o país só fica guardado: o ESP-IDF adota o do ponto de acesso. A chamada
    # fica para valer quando o firmware passar a usá-lo.
    network.country(cfg.get('country', 'BR'))
    network.hostname(cfg['deviceName'])
    _sta.active(True)
    # A rede Wi-Fi própria da placa (AP_IF): o firmware do ESP32 não a liga sozinho e não
    # guarda o Wi-Fi na flash, mas fica desligada aqui toda vez que o rádio liga, para
    # nenhum teste no REPL a deixar no ar.
    _rede_propria.active(False)
    # Sem economia de energia: a placa fica na tomada, e o rádio dormindo atrasa e perde
    # pacotes.
    _sta.config(pm=network.WLAN.PM_NONE)
    _radio = True


def wifi_ok():
    return _sta.isconnected()


def _soltar():
    # Desfaz o pedido de conexão e, com ele, a reconexão automática do driver.
    try:
        _sta.disconnect()
    except OSError:
        pass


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
    # Sucesso só com IP. Falha é um status fora de IDLE, CONNECTING e GOT_IP, mas o
    # connect() não limpa o motivo da falha anterior: o mesmo código de antes do connect()
    # só conta como falha nova depois que o status passou por IDLE ou CONNECTING, ou
    # depois de 3 s.
    _soltar()
    antes = _sta.status()
    if bssid is None:
        _sta.connect(cfg['ssid'], cfg['ssidPassword'] or None)
    else:
        _sta.connect(cfg['ssid'], cfg['ssidPassword'] or None, bssid=bssid)
    nova = antes in _TENTANDO
    for i in range(_AP_S * 10):
        vivo(False)
        time.sleep_ms(100)
        if _sta.isconnected():
            return True
        s = _sta.status()
        if s in _TENTANDO:
            nova = True
        elif nova or s != antes or i >= _FALHA_VELHA:
            return False
    return False


def conectar_wifi(cfg):
    global _ap, _falhas, _radio
    fase('wifi')
    _ap = None
    if _falhas >= _RELIGAR:
        print('religando o rádio')
        _soltar()
        _sta.active(False)
        _radio = False
        esperar(1)
        _falhas = 0
    try:
        if not _radio:
            _ligar_radio(cfg)
        fase('ap')
        _soltar()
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
    # a reconexão do main.py, que escolhe de novo. Conectado, a varredura funciona.
    global _fracos, _troca_ms
    now = time.ticks_ms()
    if _fracos < 2 or (_troca_ms is not None and time.ticks_diff(now, _troca_ms) < _AP_TROCA_MS):
        return False
    _fracos = 0
    _troca_ms = now
    fase('ap')
    try:
        atual = _sta.status('rssi')
        c, conhecidos = _candidatas(cfg)
    except OSError as e:
        print('varredura err:', e)
        return False
    return any(bssid in conhecidos and sinal >= atual + _AP_GANHO for _, sinal, bssid, _ in c)


def desconectar_wifi():
    _soltar()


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
    # Sensor interno do ESP32-S3, com a calibração do ESP-IDF. O MicroPython arredonda
    # para graus inteiros.
    return esp32.mcu_temperature()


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
