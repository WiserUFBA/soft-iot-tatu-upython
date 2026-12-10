import gc, machine, network, ujson, utime

_client = None
_data = None
_tasks = {}
_defaults_started = False

_MAX_BUF = 30    # amostras por sensor por buffer de FLOW/EVENT janela
_RETRY_MS = 5000  # atraso antes de nova tentativa após falha de publish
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


def _read(name):
    import sensors
    return getattr(sensors, name)()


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


def _validate_periods(collect_ms, publish_ms):
    return collect_ms > 0 and publish_ms >= collect_ms


def _new_metrics(now):
    return {
        'created_at': now,
        'last_collect': 0,
        'last_publish': 0,
        'samples': 0,
        'dropped': 0,
        'errors': 0,
        'total_errors': 0,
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
            collect_ms = int(time_cfg.get('collect', 1)) * 1000
            publish_ms = int(time_cfg.get('publish', time_cfg.get('collect', 1))) * 1000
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
            collect_ms = int(time_cfg.get('collect', 1)) * 1000
            publish_ms = int(time_cfg.get('publish', 0)) * 1000
        except Exception:
            _pub_err('INVALID_PARAMS', 'Invalid time parameters')
            return
        if collect_ms <= 0:
            _pub_err('INVALID_PARAMS', 'collect must be > 0')
            return
        if publish_ms > 0 and publish_ms < collect_ms:
            _pub_err('INVALID_PARAMS', 'publish must be >= collect')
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
                raise
            except Exception:
                pass

    elif method == 'POST':
        value = msg.get('value')
        try:
            import sensors
            fn = getattr(sensors, sensor_name)
            result = fn(value) if value is not None else fn()
            header = {'method': 'POST', 'device': device, 'sensor': sensor_name, 'value': result}
            _pub(topic, {'header': header, 'payload': {'value': result}})
        except OSError:
            raise
        except Exception as e:
            _pub_err('SENSOR_READ_ERROR', str(e))


def _tick_flow(task, now, device, topic):
    if utime.ticks_diff(now, task['next_collect']) >= 0:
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
        task['next_collect'] = _advance_deadline(task['next_collect'], task['collect_ms'], now)

    if utime.ticks_diff(now, task['next_publish']) >= 0:
        header = {
            'method': 'FLOW', 'device': device, 'sensor': task['sensor'],
            'time': {'collect': task['collect_ms'] // 1000, 'publish': task['publish_ms'] // 1000},
        }
        payload = {'sensors': [{k: list(v)} for k, v in task['buf'].items()]}
        fase(b'/pub')
        try:
            _pub(topic, {'header': header, 'payload': payload})
        except OSError:
            task['errors'] += 1
            task['total_errors'] += 1
            task['next_publish'] = utime.ticks_add(now, _RETRY_MS)
            raise
        task['last_publish'] = now
        task['errors'] = 0
        task['next_publish'] = _advance_deadline(task['next_publish'], task['publish_ms'], now)
        for name in task['buf']:
            task['buf'][name] = []
        task['failed'] = []


def _tick_event(task, now, device, topic):
    if utime.ticks_diff(now, task['next_collect']) >= 0:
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
            task['last'] = new_vals
            task['samples'] += 1
            if task['publish_ms'] == 0:
                # modo imediato: publica na mudança
                header = {
                    'method': 'EVENT', 'device': device, 'sensor': task['sensor'],
                    'time': {'collect': task['collect_ms'] // 1000, 'publish': 0},
                }
                payload = {'sensors': [{k: [v]} for k, v in new_vals.items()]}
                fase(b'/pub')
                try:
                    _pub(topic, {'header': header, 'payload': payload})
                except OSError:
                    task['errors'] += 1
                    task['total_errors'] += 1
                    task['next_collect'] = utime.ticks_add(now, _RETRY_MS)
                    raise
                task['last_publish'] = now
                task['errors'] = 0
            else:
                # modo janela: bufferiza só os que mudaram
                for k, v in new_vals.items():
                    buf = task['buf'][k]
                    if len(buf) < _MAX_BUF:
                        buf.append(v)
                    else:
                        task['dropped'] += 1

        task['last_collect'] = now
        task['next_collect'] = _advance_deadline(task['next_collect'], task['collect_ms'], now)

    if task['publish_ms'] > 0 and utime.ticks_diff(now, task['next_publish']) >= 0:
        has_data = any(task['buf'][s['name']] for s in task['sl'])
        if has_data:
            header = {
                'method': 'EVENT', 'device': device, 'sensor': task['sensor'],
                'time': {'collect': task['collect_ms'] // 1000, 'publish': task['publish_ms'] // 1000},
            }
            payload = {'sensors': [{k: list(v)} for k, v in task['buf'].items()]}
            fase(b'/pub')
            try:
                _pub(topic, {'header': header, 'payload': payload})
            except OSError:
                task['errors'] += 1
                task['total_errors'] += 1
                task['next_publish'] = utime.ticks_add(now, _RETRY_MS)
                raise
            task['last_publish'] = now
            task['errors'] = 0
            for name in task['buf']:
                task['buf'][name] = []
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
    global _health_ms
    now = utime.ticks_ms()
    if _health_ms is not None and utime.ticks_diff(now, _health_ms) < _HEALTH_MS:
        return
    _health_ms = now
    fase(b'/saude')
    gc.collect()
    _pub(_topic(_data.get('topicHealth', '/HEALTH')), {
        'device': _data['deviceName'],
        'sinal': network.WLAN(network.STA_IF).status('rssi'),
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
