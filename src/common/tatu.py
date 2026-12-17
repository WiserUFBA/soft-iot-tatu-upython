# tatu.py: protocolo TATU v1.2 (WiserUFBA/soft-iot-tatu-spec) em MicroPython.
#
# Só o protocolo: pedidos, tarefas FLOW e EVENT, erros, presença e saúde. Não importa
# machine nem network. O que depende da placa (Wi-Fi, watchdog, causa do reset) fica no
# placa.py de cada uma, e o laço, no main.py.
#
# Erro de sensor nunca sai daqui como exceção: vira SENSOR_READ_ERROR no ERR. Assim, um
# OSError que chega ao main.py é sempre de rede. A distinção importa porque vários
# drivers (DHT22, I2C) também levantam OSError.
#
# O ESP8266 não usa este arquivo: tem o próprio tatu.py, em src/esp8266.
import json
import time

_MAX_BUF = 30         # amostras por sensor por janela (limite recomendado no protocolo)
_MAX_S = 500000       # limite de collect e publish: o ticks_diff só vale até uns 6 dias
_HEALTH_MS = 300000   # intervalo da HEALTH
_NO_VALUE = object()  # leitura com erro: a amostra é descartada

_cfg = None
_client = None
_fase = None
_tasks = {}           # (method, sensor) -> _Task
_defaults_started = False
_conexoes = 0
_health_ms = None


def init(cfg, fase=None):
    # fase(nome): chamada ao entrar em cada ponto em que o nó pode travar.
    global _cfg, _fase
    _cfg = cfg
    _fase = fase or (lambda nome: None)


def topic(campo, padrao=''):
    return (_cfg.get('topicPrefix', 'dev/') + _cfg['deviceName'] + _cfg.get(campo, padrao)).encode()


def _pub(top, obj, retain=False):
    # Em bytes: o umqtt.simple calcula o tamanho do pacote com len(), que numa str conta
    # caracteres. Com acento, o tamanho sairia curto e o broker fecharia a conexão.
    _fase('pub')
    _client.publish(top, json.dumps(obj).encode(), retain)


def _err(code, message=''):
    obj = {'code': code}
    if message:
        obj['message'] = message
    _pub(topic('topicErr', '/ERR'), obj)


def _res(method, sensor, payload, **extra):
    header = {'method': method, 'device': _cfg['deviceName'], 'sensor': sensor}
    header.update(extra)
    _pub(topic('topicRes', '/RES'), {'header': header, 'payload': payload})


def _valores(nomes, valores):
    # Uma entrada por sensor, na ordem do config.json.
    return {'sensors': [{n: valores[n]} for n in nomes if n in valores]}


def _nomes(sensor):
    # O nome do nó vale por todos os sensores, menos os atuadores ("actuator": true),
    # que só respondem pelo próprio nome.
    if sensor == _cfg['deviceName']:
        return [s['name'] for s in _cfg['sensors'] if not s.get('actuator')]
    return [s['name'] for s in _cfg['sensors'] if s['name'] == sensor]


def _chamar(nome, *args):
    # (valor, None) ou (_NO_VALUE, texto do erro)
    _fase('ler')
    try:
        import sensors
        return getattr(sensors, nome)(*args), None
    except Exception as e:
        return _NO_VALUE, nome + ': ' + (str(e) or type(e).__name__)


class _Task:
    def __init__(self, method, sensor, nomes, collect, publish):
        now = time.ticks_ms()
        self.method = method
        self.sensor = sensor
        self.nomes = nomes
        self.time = {'collect': collect, 'publish': publish}
        self.collect_ms = collect * 1000
        self.publish_ms = publish * 1000
        self.next_collect = time.ticks_add(now, self.collect_ms)
        self.next_publish = time.ticks_add(now, self.publish_ms)
        self.buf = {n: [] for n in nomes}
        self.last = {}     # EVENT: último valor publicado ou na janela
        self.failed = []   # sensores com erro já avisado no ERR

    def ler(self, nome):
        # Um erro não encerra a tarefa (FLOW e EVENT rodam até o STOP): a amostra é
        # descartada e SENSOR_READ_ERROR sai uma vez por sensor, até o nome sair de
        # self.failed (FLOW: a cada envio; EVENT: na próxima leitura boa).
        v, erro = _chamar(nome)
        if erro and nome not in self.failed:
            self.failed.append(nome)
            _err('SENSOR_READ_ERROR', erro)
        return v

    def publicar(self, valores):
        _res(self.method, self.sensor, _valores(self.nomes, valores), time=self.time)

    def mudancas(self):
        # EVENT: lê os sensores e devolve só os que mudaram. Na primeira leitura boa,
        # todos: é o valor inicial, a referência de quem consome.
        mudou = {}
        for n in self.nomes:
            v = self.ler(n)
            if v is _NO_VALUE:
                continue
            if n in self.failed:
                self.failed.remove(n)
            if n not in self.last or self.last[n] != v:
                self.last[n] = v
                mudou[n] = v
        return mudou

    def guardar(self, nome, v):
        # Cheio, descarta a amostra nova, como pede o protocolo.
        if len(self.buf[nome]) < _MAX_BUF:
            self.buf[nome].append(v)

    def tick(self, now):
        if time.ticks_diff(now, self.next_collect) >= 0:
            # Avança o prazo antes de ler: se o envio falhar, a tarefa segue no ritmo.
            self.next_collect = _avancar(self.next_collect, self.collect_ms, now)
            if self.method == 'FLOW':
                for n in self.nomes:
                    v = self.ler(n)
                    if v is not _NO_VALUE:
                        self.guardar(n, v)
            else:
                mudou = self.mudancas()
                if self.publish_ms:
                    for n in mudou:
                        self.guardar(n, mudou[n])
                elif mudou:
                    try:
                        self.publicar({n: [mudou[n]] for n in mudou})
                    except OSError:
                        # não chegou ao broker: volta a contar como mudança
                        for n in mudou:
                            del self.last[n]
                        raise

        if self.publish_ms and time.ticks_diff(now, self.next_publish) >= 0:
            if self.method == 'FLOW':
                self.publicar(self.buf)
                self.failed = []
            else:
                cheios = {n: self.buf[n] for n in self.nomes if self.buf[n]}
                if cheios:
                    self.publicar(cheios)
            # Só depois do envio: com OSError, a janela sai inteira na reconexão.
            self.next_publish = _avancar(self.next_publish, self.publish_ms, now)
            self.buf = {n: [] for n in self.nomes}


def _avancar(prazo, periodo, now):
    # A partir do prazo anterior, para não acumular atraso; pula os que já passaram.
    return time.ticks_add(prazo, (time.ticks_diff(now, prazo) // periodo + 1) * periodo)


def on_message(raw):
    try:
        msg = json.loads(raw)
    except ValueError:
        return
    if isinstance(msg, dict) and msg.get('method'):
        _pedido(msg)


def _pedido(msg):
    method = msg['method']
    if method == 'STOP':
        return _stop(msg)
    if method not in ('GET', 'FLOW', 'EVENT', 'POST'):
        return _err('UNKNOWN_METHOD', str(method))
    sensor = msg.get('sensor', _cfg['deviceName'])
    nomes = _nomes(sensor)
    if not nomes:
        return _err('SENSOR_NOT_FOUND', str(sensor))
    if method == 'GET':
        _get(sensor, nomes)
    elif method == 'POST':
        _post(sensor, msg)
    else:
        _iniciar(method, sensor, nomes, msg)


def _get(sensor, nomes):
    # Com vários sensores, um erro não esconde a leitura dos outros.
    valores = {}
    for n in nomes:
        v, erro = _chamar(n)
        if erro:
            _err('SENSOR_READ_ERROR', erro)
        else:
            valores[n] = [v]
    if valores:
        _res('GET', sensor, _valores(nomes, valores))


def _post(sensor, msg):
    if sensor == _cfg['deviceName']:
        return _err('SENSOR_NOT_FOUND', sensor)
    v = msg.get('value')
    r, erro = _chamar(sensor) if v is None else _chamar(sensor, v)
    if erro:
        _err('SENSOR_READ_ERROR', erro)
    else:
        _res('POST', sensor, {'value': r}, value=r)


def _segundos(v):
    # Segundos inteiros. 5.0 vale 5; fração, texto e true são erro, sem cortar.
    if type(v) not in (int, float) or v != int(v):
        raise ValueError
    return int(v)


def _iniciar(method, sensor, nomes, msg):
    try:
        t = msg.get('time', {})
        collect = _segundos(t.get('collect', 1))
        publish = _segundos(t.get('publish', collect if method == 'FLOW' else 0))
    except Exception:
        return _err('INVALID_PARAMS', 'Invalid time parameters')
    ok = 0 < collect <= _MAX_S and publish <= _MAX_S
    if not ok or (publish < collect and not (method == 'EVENT' and publish == 0)):
        return _err('INVALID_PARAMS', 'collect=%d publish=%d' % (collect, publish))
    task = _Task(method, sensor, nomes, collect, publish)
    _tasks[(method, sensor)] = task  # substitui a que houver
    if method == 'EVENT':
        # O valor inicial sai logo, nos dois modos. Se o envio falhar, a tarefa já está
        # em _tasks e o valor sai na próxima coleta.
        inicial = task.mudancas()
        if inicial:
            try:
                task.publicar({n: [inicial[n]] for n in inicial})
            except OSError:
                task.last = {}
                raise


def _stop(msg):
    target = msg.get('target', 'FLOW')
    sensor = msg.get('sensor')
    if not sensor:
        return _err('INVALID_PARAMS', 'STOP requires sensor field')
    tid = (str(target), str(sensor))
    if tid not in _tasks:
        return _err('STOP_NOT_FOUND', '%s not found for sensor: %s' % tid)
    del _tasks[tid]


def tick():
    now = time.ticks_ms()
    for task in list(_tasks.values()):
        task.tick(now)


# Presença e saúde (WiserUFBA/iot-infrastructure#49), em tópicos retidos.
# - HEARTBEAT: 'ok' depois de cada conexão; o Last Will 'offline' o broker publica
#   quando a conexão cai sem DISCONNECT (nó travado, sem energia ou sem rede).
# - HEALTH: logo depois de cada conexão e a cada 5 min.

def set_will(client):
    # Antes do connect.
    client.set_last_will(
        topic('topicHeartbeat', '/HEARTBEAT'),
        json.dumps({'device': _cfg['deviceName'], 'status': 'error', 'reason': 'offline'}).encode(),
        True, 1)


def connected(client):
    # Depois de cada conexão. Os defaultFlows começam uma vez por boot: nas reconexões
    # as tarefas continuam em _tasks.
    global _client, _conexoes, _health_ms, _defaults_started
    _client = client
    _conexoes += 1
    _health_ms = None
    _pub(topic('topicHeartbeat', '/HEARTBEAT'), {'device': _cfg['deviceName'], 'status': 'ok'}, True)
    if _defaults_started:
        return
    for item in _cfg.get('defaultFlows', []):
        if isinstance(item, dict) and item.get('method') in ('FLOW', 'EVENT'):
            print('defaultFlows:', json.dumps(item))
            _pedido(item)
        else:
            print('defaultFlows: item ignorado (só FLOW e EVENT):', item)
    # Com OSError no meio, a próxima conexão repete a lista: o pedido repetido substitui.
    _defaults_started = True


def health_tick(saude):
    # saude(): o dicionário da placa.
    global _health_ms
    now = time.ticks_ms()
    if _health_ms is not None and time.ticks_diff(now, _health_ms) < _HEALTH_MS:
        return
    _fase('saude')
    obj = saude()
    obj['device'] = _cfg['deviceName']
    obj['conexoes'] = _conexoes
    _pub(topic('topicHealth', '/HEALTH'), obj, True)
    _health_ms = now
