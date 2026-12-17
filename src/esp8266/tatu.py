import gc, machine, network, ujson, utime
from micropython import const

_client = None
_data = None
_tasks = {}
_defaults_started = False

_MAX_BUF = 30    # amostras por sensor por buffer de FLOW/EVENT janela
_RETRY_MS = 5000  # espera antes de tentar de novo um envio que falhou
_NO_VALUE = object()  # leitura com erro: a amostra é descartada


def init(client, data):
    global _client, _data
    _client = client
    _data = data


def start_default_flows():
    # Inicia os pedidos da lista defaultFlows do config.json, cada um tratado
    # como se tivesse chegado no REQ; item sem 'sensor' cobre o nó inteiro.
    # Roda uma vez por boot: nas reconexões as tarefas continuam em _tasks.
    # Um OSError no meio (publish do valor inicial do EVENT) sobe para o boot.py,
    # que reconecta e chama de novo; o pedido repetido substitui a tarefa.
    global _defaults_started
    if _defaults_started:
        return
    for item in _data.get('defaultFlows', []):
        if isinstance(item, dict) and item.get('method') in ('FLOW', 'EVENT'):
            print('defaultFlows:', ujson.dumps(item))
            _do_start(item)
        else:
            print('defaultFlows: item ignorado (só FLOW e EVENT):', item)
    _defaults_started = True


def _topic(suffix):
    return (_data['topicPrefix'] + _data['deviceName'] + suffix).encode()


def _tid(method, sensor):
    return method + '_' + _data['deviceName'] + '_' + sensor


def _sensor_list(sensor_name):
    if sensor_name == _data['deviceName']:
        return list(_data['sensors'])
    return [s for s in _data['sensors'] if s['name'] == sensor_name]


def _read(name, *args):
    # Um OSError do sensor (DHT22, I2C) sai como ValueError: fora daqui, OSError é
    # sempre de rede, e o boot.py conta para reconectar.
    import sensors
    try:
        return getattr(sensors, name)(*args)
    except OSError as e:
        raise ValueError(str(e))


def _pub(topic, obj, retain=False):
    # Em bytes: o umqtt.simple calcula o tamanho do pacote com len(), que numa str
    # conta caracteres. Com acento (2 bytes em UTF-8), o tamanho saía curto, o
    # broker recebia o JSON sem o último byte e fechava a conexão.
    _client.publish(topic, ujson.dumps(obj).encode(), retain)


def _pub_err(code, message=''):
    try:
        payload = {'code': code}
        if message:
            payload['message'] = message
        _pub(_topic(_data['topicErr']), payload)
    except OSError:
        raise
    except Exception:
        pass


def _sample(task, name):
    # Leitura de FLOW e EVENT. Um erro não encerra a tarefa (rodam até o STOP):
    # a amostra é descartada e SENSOR_READ_ERROR, com o nome do sensor, vai para
    # o ERR uma vez por sensor, até a tarefa tirar o nome de task['failed']
    # (FLOW: a cada envio; EVENT: na próxima leitura boa). Um OSError do publish
    # do erro sobe para o boot.py, como os outros.
    try:
        fase(b'/ler')
        return _read(name)
    except Exception as e:
        if name not in task['failed']:
            fase(b'/pub')
            _pub_err('SENSOR_READ_ERROR', name + ': ' + str(e))
            task['failed'].append(name)
    return _NO_VALUE


def _advance_deadline(deadline, period, now):
    diff = utime.ticks_diff(now, deadline)
    if diff < 0:
        return deadline
    skip = (diff // period + 1) * period
    return utime.ticks_add(deadline, skip)


# Maior collect e publish, em ms: 500.000 s (5,8 dias). O ticks_add dá OverflowError
# a partir de 2**29 ms (6,2 dias).
_MAX_MS = const(500000000)


def _periodo_ms(v):
    # Segundos inteiros, em ms. 5.0 vale 5; fração, texto e true são erro, sem cortar.
    if type(v) not in (int, float) or v != int(v):
        raise ValueError
    return int(v) * 1000


def _validate_periods(collect_ms, publish_ms):
    return 0 < collect_ms <= publish_ms <= _MAX_MS


def _new_metrics(now):
    return {
        'created_at': now,
        'last_collect': 0,
        'last_publish': 0,
        'samples': 0,
        'dropped': 0,
        'due': None,   # prazo original do envio que falhou e espera nova tentativa
        'failed': [],  # sensores com erro de leitura já avisado no ERR
    }


def on_message(raw_msg):
    try:
        msg = ujson.loads(raw_msg)
    except Exception:
        return
    method = msg.get('method', '')
    if not method:
        return
    if method == 'STOP':
        _do_stop(msg)
    elif method in ('GET', 'FLOW', 'EVENT', 'POST'):
        _do_start(msg)
    else:
        _pub_err('UNKNOWN_METHOD', method)


def _do_stop(msg):
    target = msg.get('target', 'FLOW')
    sensor = msg.get('sensor', '')
    if not sensor:
        _pub_err('INVALID_PARAMS', 'STOP requires sensor field')
        return
    tid = _tid(target, sensor)
    if tid not in _tasks:
        _pub_err('STOP_NOT_FOUND', target + ' not found for sensor: ' + sensor)
        return
    _tasks.pop(tid)


def _do_start(msg):
    method = msg.get('method', '')
    sensor_name = msg.get('sensor', _data['deviceName'])
    device = _data['deviceName']
    topic = _topic(_data['topicRes'])
    now = utime.ticks_ms()

    if method == 'GET':
        sl = _sensor_list(sensor_name)
        if not sl:
            _pub_err('SENSOR_NOT_FOUND', sensor_name)
            return
        try:
            data = {s['name']: [_read(s['name'])] for s in sl}
            header = {'method': 'GET', 'device': device, 'sensor': sensor_name}
            payload = {'sensors': [{k: v} for k, v in data.items()]}
            _pub(topic, {'header': header, 'payload': payload})
        except OSError:
            raise
        except Exception as e:
            _pub_err('SENSOR_READ_ERROR', str(e))

    elif method == 'FLOW':
        sl = _sensor_list(sensor_name)
        if not sl:
            _pub_err('SENSOR_NOT_FOUND', sensor_name)
            return
        time_cfg = msg.get('time', {})
        try:
            collect_ms = _periodo_ms(time_cfg.get('collect', 1))
            publish_ms = _periodo_ms(time_cfg.get('publish', time_cfg.get('collect', 1)))
        except Exception:
            _pub_err('INVALID_PARAMS', 'Invalid time parameters')
            return
        if not _validate_periods(collect_ms, publish_ms):
            _pub_err('INVALID_PARAMS', 'collect=' + str(collect_ms // 1000) + ' publish=' + str(publish_ms // 1000))
            return
        task = _new_metrics(now)
        task.update({
            'method': 'FLOW', 'sensor': sensor_name, 'sl': sl,
            'collect_ms': collect_ms, 'publish_ms': publish_ms,
            'next_collect': utime.ticks_add(now, collect_ms),
            'next_publish': utime.ticks_add(now, publish_ms),
            'buf': {s['name']: [] for s in sl},
        })
        _tasks[_tid('FLOW', sensor_name)] = task

    elif method == 'EVENT':
        sl = _sensor_list(sensor_name)
        if not sl:
            _pub_err('SENSOR_NOT_FOUND', sensor_name)
            return
        time_cfg = msg.get('time', {})
        try:
            collect_ms = _periodo_ms(time_cfg.get('collect', 1))
            publish_ms = _periodo_ms(time_cfg.get('publish', 0))
        except Exception:
            _pub_err('INVALID_PARAMS', 'Invalid time parameters')
            return
        # publish 0: modo imediato
        if not _validate_periods(collect_ms, publish_ms or collect_ms):
            _pub_err('INVALID_PARAMS', 'collect=' + str(collect_ms // 1000) + ' publish=' + str(publish_ms // 1000))
            return
        task = _new_metrics(now)
        last = {}
        for s in sl:
            val = _sample(task, s['name'])
            last[s['name']] = None if val is _NO_VALUE else val
        task.update({
            'method': 'EVENT', 'sensor': sensor_name, 'sl': sl,
            'collect_ms': collect_ms,
            'publish_ms': publish_ms,
            'next_collect': utime.ticks_add(now, collect_ms),
            'next_publish': utime.ticks_add(now, publish_ms) if publish_ms > 0 else 0,
            'buf': {s['name']: [] for s in sl} if publish_ms > 0 else None,
            'last': last,
        })
        _tasks[_tid('EVENT', sensor_name)] = task
        # publica valor inicial como referência
        initial = {k: v for k, v in last.items() if v is not None}
        if initial:
            try:
                header = {
                    'method': 'EVENT', 'device': device, 'sensor': sensor_name,
                    'time': {'collect': collect_ms // 1000, 'publish': publish_ms // 1000},
                }
                payload = {'sensors': [{k: [v]} for k, v in initial.items()]}
                _pub(topic, {'header': header, 'payload': payload})
            except OSError:
                task['last'] = {}  # sai na próxima coleta, como mudança
                raise
            except Exception:
                pass

    elif method == 'POST':
        # Só nomes da lista sensors, um por vez: o nome do nó não vale.
        if sensor_name == device or not _sensor_list(sensor_name):
            _pub_err('SENSOR_NOT_FOUND', sensor_name)
            return
        value = msg.get('value')
        try:
            result = _read(sensor_name, value) if value is not None else _read(sensor_name)
            header = {'method': 'POST', 'device': device, 'sensor': sensor_name, 'value': result}
            _pub(topic, {'header': header, 'payload': {'value': result}})
        except OSError:
            raise
        except Exception as e:
            _pub_err('SENSOR_READ_ERROR', str(e))


def _pub_window(task, now, topic, header):
    # Um envio que falha espera _RETRY_MS: repetido a cada volta do laço, somaria os 3
    # erros seguidos que fazem o boot.py reconectar. A janela fica guardada, e o prazo
    # seguinte sai do original, então a espera não muda o ritmo.
    if task['due'] is None:
        task['due'] = task['next_publish']
    fase(b'/pub')
    try:
        _pub(topic, {'header': header, 'payload': {'sensors': [{k: list(v)} for k, v in task['buf'].items()]}})
    except OSError:
        task['next_publish'] = utime.ticks_add(now, _RETRY_MS)
        raise
    task['last_publish'] = now
    task['next_publish'] = _advance_deadline(task['due'], task['publish_ms'], now)
    task['due'] = None
    for name in task['buf']:
        task['buf'][name] = []


def _tick_flow(task, now, device, topic):
    # O prazo avança antes de ler: um erro no meio da coleta não repete as leituras.
    if utime.ticks_diff(now, task['next_collect']) >= 0:
        task['next_collect'] = _advance_deadline(task['next_collect'], task['collect_ms'], now)
        for s in task['sl']:
            val = _sample(task, s['name'])
            if val is _NO_VALUE:
                continue
            buf = task['buf'][s['name']]
            if len(buf) < _MAX_BUF:
                buf.append(val)
                task['samples'] += 1
            else:
                task['dropped'] += 1
        task['last_collect'] = now

    if utime.ticks_diff(now, task['next_publish']) >= 0:
        header = {
            'method': 'FLOW', 'device': device, 'sensor': task['sensor'],
            'time': {'collect': task['collect_ms'] // 1000, 'publish': task['publish_ms'] // 1000},
        }
        _pub_window(task, now, topic, header)
        task['failed'] = []


def _tick_event(task, now, device, topic):
    # O prazo avança antes de ler, como no FLOW.
    if utime.ticks_diff(now, task['next_collect']) >= 0:
        task['next_collect'] = _advance_deadline(task['next_collect'], task['collect_ms'], now)
        new_vals = {}
        changed = False
        for s in task['sl']:
            name = s['name']
            val = _sample(task, name)
            if val is _NO_VALUE:
                new_vals[name] = task['last'].get(name)
                continue
            if name in task['failed']:
                task['failed'].remove(name)
            new_vals[name] = val
            if val != task['last'].get(name):
                changed = True

        if changed:
            task['samples'] += 1
            if task['publish_ms'] == 0:
                # modo imediato: publica na mudança
                header = {
                    'method': 'EVENT', 'device': device, 'sensor': task['sensor'],
                    'time': {'collect': task['collect_ms'] // 1000, 'publish': 0},
                }
                payload = {'sensors': [{k: [v]} for k, v in new_vals.items()]}
                fase(b'/pub')
                _pub(topic, {'header': header, 'payload': payload})
                task['last_publish'] = now
            else:
                # modo janela: bufferiza só os que mudaram
                for k, v in new_vals.items():
                    buf = task['buf'][k]
                    if len(buf) < _MAX_BUF:
                        buf.append(v)
                    else:
                        task['dropped'] += 1
            # Só depois do envio: com OSError, a próxima coleta ainda vê a mudança.
            task['last'] = new_vals

        task['last_collect'] = now

    if task['publish_ms'] > 0 and utime.ticks_diff(now, task['next_publish']) >= 0:
        has_data = any(task['buf'][s['name']] for s in task['sl'])
        if has_data:
            header = {
                'method': 'EVENT', 'device': device, 'sensor': task['sensor'],
                'time': {'collect': task['collect_ms'] // 1000, 'publish': task['publish_ms'] // 1000},
            }
            _pub_window(task, now, topic, header)
        else:
            task['next_publish'] = _advance_deadline(task['next_publish'], task['publish_ms'], now)


def tick():
    now = utime.ticks_ms()
    device = _data['deviceName']
    topic = _topic(_data['topicRes'])

    for task in list(_tasks.values()):
        try:
            if task['method'] == 'FLOW':
                _tick_flow(task, now, device, topic)
            elif task['method'] == 'EVENT':
                _tick_event(task, now, device, topic)
        except OSError:
            raise
        except Exception:
            pass


# Escolha do ponto de acesso. Sem bssid, o SDK do ESP8266 às vezes conecta num ponto
# de acesso distante (-60 a -80 dBm, com outro a -35 no mesmo lugar) e só sai dele
# reiniciando; nesse estado o nó travou bem mais (reset 1). Com a rede oculta, a
# varredura não mostra o nome e cada ponto de acesso anuncia mais de uma rede oculta,
# então a placa guarda no arquivo aps (6 bytes por BSSID, o mais recente primeiro) os
# pontos de acesso em que já conectou: eles ganham 10 dB na ordem das tentativas. Um
# bssid de outra rede dá STAT_NO_AP_FOUND em uns 7 s.
_APS = 'aps'
_APS_MAX = const(8)
_AP_MS = const(10000)          # limite de cada tentativa por bssid
_AP_TENTATIVAS = const(4)
_AP_BONUS = const(10)          # dB a mais na ordem para um BSSID conhecido
_AP_FRACO = const(-60)         # dBm; dois HEALTH seguidos abaixo disso procuram outro
_AP_GANHO = const(15)          # dB a mais que o atual para trocar com o nó rodando
_AP_TROCA_MS = const(3600000)  # no máximo uma procura por hora com o nó rodando
_ap = None              # (bssid, canal) da última escolha; None: escolha do SDK
_fracos = 0
_troca_ms = None


# Presença, saúde e watchdog (WiserUFBA/iot-infrastructure#49). Tópicos retidos:
# - HEARTBEAT: 'ok' depois de cada conexão; o Last Will 'offline' o broker publica
#   quando a conexão cai sem DISCONNECT (nó travado, sem energia ou sem rede).
# - HEALTH: logo depois de cada conexão e a cada 5 min (sinal, heap, horas ligado,
#   conexões desde o boot, causa do último reset e a fase em que ele aconteceu).
# O watchdog reinicia o nó com o laço do boot.py parado há 5 min (por exemplo, o
# umqtt.simple esperando para sempre o resto de um pacote) ou sem broker há 30 min.
# A memória do RTC, que sobrevive aos resets (só se perde sem energia), guarda
# b'<motivo do watchdog>/<fase>'. A fase é o ponto do laço em que o nó está
# (fase()); o motivo, o watchdog grava antes do machine.reset(). Os dois saem no
# HEALTH do boot seguinte: depois de um reset por exceção (2) ou pelo watchdog do
# hardware (1), a fase mostra onde o nó travou.
_HEALTH_MS = 300000
_PARADO_MS = 300000
_SEM_BROKER_MS = 1800000
_WD_PERIODO_MS = 30000

_rtc = machine.RTC()
_RESET = machine.reset_cause()
try:
    _m = _rtc.memory().decode().split('/', 1)
except Exception:
    _m = ['']
_WD = _m[0] or None
_FASE = _m[1] if len(_m) > 1 and _m[1] else None
del _m
_rtc.memory(b'')
_fase = b''
_conexoes = 0
_health_ms = None
_up_s = 0
_up_ms = utime.ticks_ms()
_vivo_ms = _up_ms
_sem_broker_ms = None
_wd_timer = None


def set_will(c, data):
    # Antes do connect.
    c.set_last_will(
        (data['topicPrefix'] + data['deviceName'] + data.get('topicHeartbeat', '/HEARTBEAT')).encode(),
        ujson.dumps({'device': data['deviceName'], 'status': 'error', 'reason': 'offline'}).encode(),
        True, 1)


def connected():
    # Depois de cada conexão. QoS 0: no umqtt.simple, o QoS 1 espera o PUBACK dentro do publish.
    global _conexoes, _health_ms
    _conexoes += 1
    _health_ms = None
    _pub(_topic(_data.get('topicHeartbeat', '/HEARTBEAT')),
         {'device': _data['deviceName'], 'status': 'ok'}, True)


def _ligado_h():
    global _up_s, _up_ms
    d = utime.ticks_diff(utime.ticks_ms(), _up_ms)
    if d >= 1000:
        _up_s += d // 1000
        _up_ms = utime.ticks_add(_up_ms, d // 1000 * 1000)
    return round(_up_s / 3600, 1)


def health_tick():
    global _health_ms, _fracos
    now = utime.ticks_ms()
    if _health_ms is not None and utime.ticks_diff(now, _health_ms) < _HEALTH_MS:
        return
    _health_ms = now
    fase(b'/saude')
    gc.collect()
    sta = network.WLAN(network.STA_IF)
    sinal = sta.status('rssi')
    canal = sta.config('channel')
    _fracos = _fracos + 1 if sinal < _AP_FRACO else 0
    _pub(_topic(_data.get('topicHealth', '/HEALTH')), {
        'device': _data['deviceName'],
        'sinal': sinal,
        'ap': _hex(_ap[0]) if _ap and _ap[1] == canal else None,
        'freq': 2407 + 5 * canal,
        'heap_livre': gc.mem_free(),
        'ligado_h': _ligado_h(),
        'conexoes': _conexoes,
        'reset': _RESET,
        'watchdog': _WD,
        'fase': _FASE,
    }, True)


def fase(f):
    # f: b'/<nome>'. Grava na memória do RTC só quando muda.
    global _fase
    if f != _fase:
        _fase = f
        _rtc.memory(f)


def alive(conectado):
    # A cada volta do laço do boot.py.
    global _vivo_ms, _sem_broker_ms
    _vivo_ms = utime.ticks_ms()
    if conectado:
        _sem_broker_ms = None
    elif _sem_broker_ms is None:
        _sem_broker_ms = _vivo_ms


def _wd(t):
    now = utime.ticks_ms()
    if utime.ticks_diff(now, _vivo_ms) > _PARADO_MS:
        motivo = b'parado'
    elif _sem_broker_ms is not None and utime.ticks_diff(now, _sem_broker_ms) > _SEM_BROKER_MS:
        motivo = b'sem_broker'
    else:
        return
    _rtc.memory(motivo + _fase)
    machine.reset()


def start_watchdog():
    global _wd_timer
    _wd_timer = machine.Timer(-1)
    _wd_timer.init(period=_WD_PERIODO_MS, mode=machine.Timer.PERIODIC, callback=_wd)


def parar_watchdog():
    # No REPL, depois do Ctrl-C, para a placa não reiniciar sozinha em 5 min.
    if _wd_timer is not None:
        _wd_timer.deinit()


# Escolha do ponto de acesso: as constantes e o estado estão antes do health_tick,
# que usa _AP_FRACO (o mpy-cross só troca um const() pelo valor depois da definição).


def _hex(b):
    return ':'.join('%02x' % x for x in b)


def _aps():
    try:
        with open(_APS, 'rb') as f:
            d = f.read()
    except OSError:
        return []
    return [d[i:i + 6] for i in range(0, len(d) - 5, 6)]


def _candidatas(sta, ssid):
    # Redes ocultas e as que têm o nome da rede, da melhor para a pior:
    # (sinal + bônus de conhecido, sinal, bssid, canal). A lista completa da
    # varredura (uns 4,5 KB com 41 redes) é solta logo aqui.
    conhecidos = _aps()
    nome = ssid.encode()
    l = None
    for _ in range(3):
        try:
            l = sta.scan()
            break
        except OSError:
            utime.sleep(1)
    if not l:
        return [], conhecidos
    c = [(r[3] + (_AP_BONUS if r[1] in conhecidos else 0), r[3], r[1], r[2])
         for r in l if r[5] or r[0] == nome]
    l = None
    gc.collect()
    c.sort(reverse=True)
    return c, conhecidos


def tentar_ap(sta, ssid, senha, b, canal):
    # Conecta só no ponto de acesso b. Desiste com senha errada, ponto de acesso não
    # encontrado (outra rede oculta) ou falha, ou em 10 s.
    global _ap
    sta.disconnect()
    sta.connect(ssid, senha, bssid=b)
    for _ in range(_AP_MS // 250):
        utime.sleep_ms(250)
        if sta.isconnected():
            _ap = (b, canal)
            return True
        if sta.status() in (network.STAT_WRONG_PASSWORD, network.STAT_NO_AP_FOUND, network.STAT_CONNECT_FAIL):
            break
    return False


def conectar_wifi(sta, ssid, senha):
    # No boot, com a interface recém-ligada: tenta os pontos de acesso da rede pelo
    # bssid e, se nenhum der certo, deixa a escolha com o SDK, como antes. Quem chama
    # espera o isconnected().
    global _ap
    fase(b'/ap')
    _ap = None
    sta.disconnect()  # a conexão automática do SDK, em andamento, faz a varredura falhar
    try:
        c, conhecidos = _candidatas(sta, ssid)
        for _, sinal, b, canal in c[:_AP_TENTATIVAS]:
            if tentar_ap(sta, ssid, senha, b, canal):
                print('ponto de acesso', _hex(b), sinal)
                if b not in conhecidos:
                    conhecidos.insert(0, b)
                    with open(_APS, 'wb') as f:
                        f.write(b''.join(conhecidos[:_APS_MAX]))
                return True
    except OSError as e:
        print('ponto de acesso err:', e)
    sta.disconnect()
    sta.connect(ssid, senha)
    return False


def ap_melhor(sta):
    # Com o nó rodando, depois de dois HEALTH seguidos com sinal fraco e no máximo
    # uma vez por hora: um ponto de acesso conhecido pelo menos 15 dB mais forte que
    # o atual, ou None.
    global _fracos, _troca_ms
    if _fracos < 2 or (_troca_ms is not None and utime.ticks_diff(utime.ticks_ms(), _troca_ms) < _AP_TROCA_MS):
        return None
    _fracos = 0
    _troca_ms = utime.ticks_ms()
    fase(b'/ap')
    atual = sta.status('rssi')
    c, conhecidos = _candidatas(sta, _data['ssid'])
    for _, sinal, b, canal in c:
        if b in conhecidos and sinal >= atual + _AP_GANHO:
            return b, canal
    return None
