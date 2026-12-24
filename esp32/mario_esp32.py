# =====================================================================
# Mario IoT - ESP32 (MicroPython) - TODO EN UN SOLO ARCHIVO
# Generado con servidor/generar_esp32_unico.py a partir de la carpeta esp32/.
# En Thonny: ábrelo, edita la configuración de abajo y guárdalo en el ESP32
# como main.py (File > Save as... > MicroPython device).
# =====================================================================

# ---------------------------------------------------------------
# Configuración del ESP32 (edítala antes de subir los archivos)
# ---------------------------------------------------------------

# WiFi (2,4 GHz; el ESP32 no se conecta a redes de 5 GHz)
WIFI_SSID = "TU_WIFI"
WIFI_PASS = "TU_CLAVE"

# IP del PC donde corre servidor_coap.py (el servidor la muestra al arrancar)
SERVIDOR_IP = "192.168.1.100"
SERVIDOR_PUERTO = 5683

# Puerto en el que el ESP32 escucha las órdenes CoAP del servidor
PUERTO_ORDENES = 5683

# Clave compartida con el servidor (la misma que "clave_coap" en servidor/seguridad.json).
# Con ella se firman todos los mensajes CoAP (HMAC-SHA256). Vacía = sin seguridad.
CLAVE = "mario-iot-2026"

# Nombre Bluetooth (tiene que coincidir con DEVICE_NAME del cliente pygame)
NOMBRE_BLE = "ESP32-Mario"

# ---------------------------------------------------------------
# Pines
# ---------------------------------------------------------------
# ¡OJO! Con el WiFi encendido el ESP32 NO puede leer los pines ADC2
# (GPIO 0, 2, 4, 12-15, 25-27). El joystick estaba en GPIO 15 y 2, que son ADC2,
# así que hay que moverlo a pines ADC1: GPIO 32-39. Recomendado: X -> 34, Y -> 35.
PIN_JOY_X = 34
PIN_JOY_Y = 35
PIN_BOTON = 4          # el botón es digital, puede seguir en el 4

PIN_BUZZER_MUSICA = 13
PIN_BUZZER_EFECTOS = 33

# Si el joystick está girado, cambia estos valores
INVERTIR_X = False
INVERTIR_Y = False


# ---------------- coap_mini ----------------
import socket
import time
import hashlib
import binascii
try:
    import urandom as _rnd
except ImportError:
    import random as _rnd
CON, NON, ACK, RST = (0, 1, 2, 3)
GET, POST, PUT = (1, 2, 3)
CHANGED, CONTENT, NOT_FOUND = (68, 69, 132)
UNAUTHORIZED = 129
OPT_URI_PATH = 11
OPT_CONTENT_FORMAT = 12
OPT_URI_QUERY = 15
OPT_BLOCK2 = 23
try:
    _ms = time.ticks_ms
    _diff = time.ticks_diff
except AttributeError:

    def _ms():
        return int(time.monotonic() * 1000)

    def _diff(a, b):
        return a - b
_mid = _rnd.getrandbits(16)

def _next_mid():
    global _mid
    _mid = _mid + 1 & 65535
    return _mid

def _uint(v):
    out = b''
    while v:
        out = bytes((v & 255,)) + out
        v >>= 8
    return out

def _ext(v):
    if v < 13:
        return (v, b'')
    if v < 269:
        return (13, bytes((v - 13,)))
    v -= 269
    return (14, bytes((v >> 8, v & 255)))

def build(mtype, code, mid, token=b'', options=(), payload=b''):
    out = bytearray((64 | mtype << 4 | len(token), code, mid >> 8, mid & 255))
    out += token
    last = 0
    ordenadas = sorted(range(len(options)), key=lambda i: options[i][0] * 1000 + i)
    for num, val in [options[i] for i in ordenadas]:
        d, dx = _ext(num - last)
        l, lx = _ext(len(val))
        out.append(d << 4 | l)
        out += dx + lx + val
        last = num
    if payload:
        out.append(255)
        out += payload
    return bytes(out)

def parse(data):
    if len(data) < 4 or data[0] >> 6 != 1:
        return None
    mtype = data[0] >> 4 & 3
    tkl = data[0] & 15
    code = data[1]
    mid = data[2] << 8 | data[3]
    i = 4 + tkl
    token = bytes(data[4:i])
    opts = []
    num = 0
    n = len(data)
    while i < n:
        b = data[i]
        i += 1
        if b == 255:
            break
        d, l = (b >> 4, b & 15)
        if d == 13:
            d = data[i] + 13
            i += 1
        elif d == 14:
            d = (data[i] << 8 | data[i + 1]) + 269
            i += 2
        if l == 13:
            l = data[i] + 13
            i += 1
        elif l == 14:
            l = (data[i] << 8 | data[i + 1]) + 269
            i += 2
        num += d
        opts.append((num, bytes(data[i:i + l])))
        i += l
    return (mtype, code, mid, token, opts, bytes(data[i:]))

def _opt_uint(opts, num):
    for n, v in opts:
        if n == num:
            r = 0
            for b in v:
                r = r << 8 | b
            return r
    return None

def path_of(opts):
    return '/'.join((v.decode() for n, v in opts if n == OPT_URI_PATH))

class Firmador:

    def __init__(self, clave):
        k = clave.encode() if isinstance(clave, str) else clave
        if len(k) > 64:
            k = hashlib.sha256(k).digest()
        k = k + bytes(64 - len(k))
        self._ipad = bytes((b ^ 54 for b in k))
        self._opad = bytes((b ^ 92 for b in k))

    def firma(self, code, ruta, sesion, contador, payload=b''):
        msg = ('%d|%s|%s|%s|' % (code, ruta, sesion, contador)).encode() + payload
        interior = hashlib.sha256(self._ipad + msg).digest()
        return binascii.hexlify(hashlib.sha256(self._opad + interior).digest()[:8]).decode()

def query_de(opts):
    q = {}
    for n, v in opts:
        if n == OPT_URI_QUERY:
            k, _, val = v.decode().partition('=')
            q[k] = val
    return q

def iguales(a, b):
    if len(a) != len(b):
        return False
    r = 0
    for x, y in zip(a, b):
        r |= ord(x) ^ ord(y)
    return r == 0

class CoapError(Exception):
    pass

class CoapClient:

    def __init__(self, host, port=5683, timeout=0.6, retries=3, clave=''):
        self.firmador = Firmador(clave) if clave else None
        self.sesion = '%08x' % _rnd.getrandbits(32)
        self.contador = 0
        self.addr = socket.getaddrinfo(host, port)[0][-1]
        self.timeout = timeout
        self.retries = retries
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.settimeout(timeout)

    def close(self):
        try:
            self.sock.close()
        except Exception:
            pass

    def _firmar(self, code, path, payload):
        if not self.firmador:
            return []
        self.contador += 1
        ruta = '/'.join((p for p in path.strip('/').split('/') if p))
        h = self.firmador.firma(code, ruta, self.sesion, self.contador, payload)
        return [(OPT_URI_QUERY, b's=' + self.sesion.encode()), (OPT_URI_QUERY, ('c=%d' % self.contador).encode()), (OPT_URI_QUERY, b'h=' + h.encode())]

    def _exchange(self, code, path, payload, block_num, query=()):
        mid = _next_mid()
        token = bytes((_rnd.getrandbits(8), _rnd.getrandbits(8)))
        opts = [(OPT_URI_PATH, p.encode()) for p in path.strip('/').split('/') if p]
        opts += query
        if payload:
            opts.append((OPT_CONTENT_FORMAT, b''))
        if block_num is not None:
            opts.append((OPT_BLOCK2, _uint(block_num << 4 | 6)))
        pkt = build(CON, code, mid, token, opts, payload)
        for intento in range(self.retries):
            self.sock.sendto(pkt, self.addr)
            limite = _ms() + int(self.timeout * 1000) * (1 + intento)
            got_ack = False
            while _diff(limite, _ms()) > 0:
                try:
                    data, _ = self.sock.recvfrom(1300)
                except OSError:
                    break
                m = parse(data)
                if m is None:
                    continue
                mtype, rcode, rmid, rtoken, ropts, rpayload = m
                if mtype == ACK and rmid == mid and (rcode == 0):
                    got_ack = True
                    limite = _ms() + 3000
                    continue
                if rtoken != token:
                    continue
                if mtype == CON:
                    self.sock.sendto(build(ACK, 0, rmid), self.addr)
                return (rcode, ropts, rpayload)
            if got_ack:
                break
        raise CoapError('sin respuesta de %s /%s' % (self.addr, path))

    def enviar_async(self, code, path, payload=b'', block_num=None, query=None):
        if isinstance(payload, str):
            payload = payload.encode()
        mid = _next_mid()
        token = bytes((_rnd.getrandbits(8), _rnd.getrandbits(8)))
        opts = [(OPT_URI_PATH, p.encode()) for p in path.strip('/').split('/') if p]
        opts += self._firmar(code, path, payload) if query is None else query
        if block_num is not None:
            opts.append((OPT_BLOCK2, _uint(block_num << 4 | 6)))
        pkt = build(CON, code, mid, token, opts, payload)
        self._pend = [mid, token, pkt, _ms(), 0, False, path]
        self.sock.sendto(pkt, self.addr)

    def pendiente(self):
        return getattr(self, '_pend', None) is not None

    def recibir_async(self):
        pend = self._pend
        mid, token, pkt, t, intento, got_ack, path = pend
        self.sock.settimeout(0)
        try:
            while True:
                try:
                    data, _ = self.sock.recvfrom(1300)
                except OSError:
                    break
                m = parse(data)
                if m is None:
                    continue
                mtype, rcode, rmid, rtoken, ropts, rpayload = m
                if mtype == ACK and rmid == mid and (rcode == 0):
                    pend[5] = got_ack = True
                    pend[3] = _ms()
                    continue
                if rtoken != token:
                    continue
                if mtype == CON:
                    self.sock.sendto(build(ACK, 0, rmid), self.addr)
                self._pend = None
                return (rcode, ropts, rpayload)
        finally:
            self.sock.settimeout(self.timeout)
        espera = 3000 if got_ack else int(self.timeout * 1000) * (1 + intento)
        if _diff(_ms(), t) > espera:
            if got_ack or intento + 1 >= self.retries:
                self._pend = None
                raise CoapError('sin respuesta de %s /%s' % (self.addr, path))
            pend[4] = intento + 1
            pend[3] = _ms()
            self.sock.sendto(pkt, self.addr)
        return None

    def get_async(self, path):
        query = self._firmar(GET, path, b'')
        self._get = [path, [], query]
        self.enviar_async(GET, path, b'', None, query)

    def get_paso(self):
        r = self.recibir_async()
        if r is None:
            return None
        code, opts, data = r
        path, partes, query = self._get
        if code != CONTENT:
            raise CoapError('GET /%s -> %d.%02d' % (path, code >> 5, code & 31))
        partes.append(data)
        b2 = _opt_uint(opts, OPT_BLOCK2)
        if b2 is not None and b2 & 8:
            if len(partes) >= 64:
                raise CoapError('recurso demasiado grande')
            self.enviar_async(GET, path, b'', (b2 >> 4) + 1, query)
            return None
        self._get = None
        return b''.join(partes).decode()

    def request(self, code, path, payload=b''):
        if isinstance(payload, str):
            payload = payload.encode()
        query = self._firmar(code, path, payload)
        rcode, opts, data = self._exchange(code, path, payload, None, query)
        b2 = _opt_uint(opts, OPT_BLOCK2)
        if b2 is None or not b2 & 8:
            return (rcode, data)
        partes = [data]
        num = (b2 >> 4) + 1
        while True:
            rcode, opts, data = self._exchange(code, path, b'', num, query)
            partes.append(data)
            b2 = _opt_uint(opts, OPT_BLOCK2)
            if b2 is None or not b2 & 8:
                break
            num = (b2 >> 4) + 1
            if num > 64:
                raise CoapError('recurso demasiado grande')
        return (rcode, b''.join(partes))

    def get(self, path):
        code, data = self.request(GET, path)
        if code != CONTENT:
            raise CoapError('GET /%s -> %d.%02d' % (path, code >> 5, code & 31))
        return data.decode()

    def post(self, path, payload):
        code, data = self.request(POST, path, payload)
        if code >> 5 != 2:
            raise CoapError('POST /%s -> %d.%02d' % (path, code >> 5, code & 31))
        return data.decode()

class CoapServer:

    def __init__(self, handler, port=5683, clave=''):
        self.handler = handler
        self.firmador = Firmador(clave) if clave else None
        self.ultimo_c = 0
        self.rechazos = 0
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind(('0.0.0.0', port))
        self.sock.setblocking(False)

    def poll(self):
        n = 0
        while True:
            try:
                data, addr = self.sock.recvfrom(1300)
            except OSError:
                return n
            m = parse(data)
            if m is None:
                continue
            mtype, code, mid, token, opts, payload = m
            if mtype not in (CON, NON) or code == 0:
                if mtype == CON:
                    self.sock.sendto(build(RST, 0, mid), addr)
                continue
            motivo = self._comprobar(code, opts, payload) if self.firmador else None
            if motivo:
                self.rechazos += 1
                print('[seguridad] Orden RECHAZADA de %s: %s' % (addr[0], motivo))
                rcode, texto = (UNAUTHORIZED, motivo)
            else:
                try:
                    rcode, texto = self.handler(code, path_of(opts), payload.decode())
                except Exception as e:
                    rcode, texto = (160, str(e))
            rtype = ACK if mtype == CON else NON
            rmid = mid if mtype == CON else _next_mid()
            self.sock.sendto(build(rtype, rcode, rmid, token, [], texto.encode()), addr)
            n += 1

    def _comprobar(self, code, opts, payload):
        q = query_de(opts)
        if 'h' not in q or 'c' not in q:
            return 'sin firma'
        try:
            c = int(q['c'])
        except ValueError:
            return 'contador no valido'
        if not iguales(q['h'], self.firmador.firma(code, path_of(opts), q.get('s', ''), q['c'], payload)):
            return 'firma incorrecta'
        if c <= self.ultimo_c:
            return 'mensaje repetido'
        self.ultimo_c = c
        return None

# ---------------- ble_uart ----------------
import gc
import time
import bluetooth
from micropython import const
_IRQ_CENTRAL_CONNECT = const(1)
_IRQ_CENTRAL_DISCONNECT = const(2)
_IRQ_GATTS_WRITE = const(3)
_IRQ_MTU_EXCHANGED = const(21)
_NUS_SERVICE = (bluetooth.UUID('6E400001-B5A3-F393-E0A9-E50E24DCCA9E'), ((bluetooth.UUID('6E400003-B5A3-F393-E0A9-E50E24DCCA9E'), bluetooth.FLAG_NOTIFY), (bluetooth.UUID('6E400002-B5A3-F393-E0A9-E50E24DCCA9E'), bluetooth.FLAG_WRITE)))

class BLEUart:

    def __init__(self, name='ESP32-Mario'):
        self._name = name
        self._ble = bluetooth.BLE()
        for intento in range(5):
            try:
                self._ble.active(True)
                break
            except OSError as e:
                print('[ble] No arranca (%s), reintentando...' % e)
                try:
                    self._ble.active(False)
                except OSError:
                    pass
                gc.collect()
                time.sleep_ms(500)
        else:
            try:
                import esp32
                libre = max((h[2] for h in esp32.idf_heap_info(esp32.HEAP_DATA)))
                print('[ble] Bloque libre más grande del sistema: %d bytes' % libre)
            except Exception:
                pass
            raise OSError('El Bluetooth no arranca: pulsa el botón EN/RST de la placa y vuelve a ejecutar')
        try:
            self._ble.config(mtu=247)
        except Exception:
            pass
        self._ble.irq(self._irq)
        (self._tx, self._rx), = self._ble.gatts_register_services((_NUS_SERVICE,))
        self._ble.gatts_set_buffer(self._rx, 64, True)
        self._conns = set()
        self._chunk = 20
        self.sync_pedido = False
        self._advertise()

    def _irq(self, event, data):
        if event == _IRQ_CENTRAL_CONNECT:
            self._conns.add(data[0])
        elif event == _IRQ_CENTRAL_DISCONNECT:
            self._conns.discard(data[0])
            self._chunk = 20
            self._advertise()
        elif event == _IRQ_GATTS_WRITE:
            if data[1] == self._rx and b'SYNC' in self._ble.gatts_read(self._rx):
                self.sync_pedido = True
        elif event == _IRQ_MTU_EXCHANGED:
            self._chunk = max(20, data[1] - 3)

    def _advertise(self):
        n = self._name.encode()
        adv = b'\x02\x01\x06' + bytes((len(n) + 1, 9)) + n
        self._ble.gap_advertise(100000, adv_data=adv)

    def conectado(self):
        return bool(self._conns)

    def send(self, text):
        if not self._conns:
            return False
        data = text.encode()
        for conn in list(self._conns):
            for i in range(0, len(data), self._chunk):
                part = data[i:i + self._chunk]
                for _ in range(40):
                    try:
                        self._ble.gatts_notify(conn, self._tx, part)
                        break
                    except OSError:
                        time.sleep_ms(5)
                else:
                    return False
        return True

# ---------------- audio ----------------
import time
from machine import PWM, Pin, Timer
EFECTOS_LARGOS = ('victoria', 'game_over')

def _set_duty(pwm, vol):
    try:
        pwm.duty_u16(vol * 32767 // 100)
    except AttributeError:
        pwm.duty(vol * 512 // 100)

class _Salida:

    def __init__(self, pin_num, freq):
        try:
            self.pwm = PWM(Pin(pin_num), freq=freq, duty_u16=0)
        except TypeError:
            self.pwm = PWM(Pin(pin_num), freq=freq, duty=0)
        self.f = freq
        self.vol = 0
        self.otra = None

    def poner(self, f, vol):
        if f <= 0 or vol <= 0:
            if self.vol:
                _set_duty(self.pwm, 0)
                self.vol = 0
            return
        if f == self.otra.f:
            f += 1
        if f != self.f:
            try:
                self.pwm.freq(f)
                self.f = f
            except Exception as e:
                print('[audio] freq(%d) ha fallado: %s' % (f, e))
                _set_duty(self.pwm, 0)
                self.vol = 0
                return
        if vol != self.vol:
            _set_duty(self.pwm, vol)
            self.vol = vol

class _Voz:

    def __init__(self):
        self.notas = None
        self.bucle = None
        self.i = 0
        self.t_sig = 0
        self.t_off = 0
        self.f = 0
        self.pend = None

    def poner(self, notas, bucle):
        self.pend = (notas, bucle)

    def activa(self):
        return self.notas is not None

    def tick(self, now):
        if self.pend is not None:
            self.notas, self.bucle = self.pend
            self.pend = None
            self.i = 0
            self.t_sig = now
            self.f = 0
        if self.notas is None:
            return
        if self.f and time.ticks_diff(now, self.t_off) >= 0:
            self.f = 0
        if time.ticks_diff(now, self.t_sig) < 0:
            return
        if self.i >= len(self.notas):
            if self.bucle is None or self.bucle >= len(self.notas):
                self.notas = None
                self.f = 0
                return
            self.i = self.bucle
        f, ms = self.notas[self.i]
        self.i += 1
        self.f = f
        self.t_off = time.ticks_add(now, ms - min(25, max(6, ms >> 3)))
        self.t_sig = time.ticks_add(self.t_sig, ms)
        if time.ticks_diff(now, self.t_sig) > 200:
            self.t_sig = time.ticks_add(now, ms)

class Audio:

    def __init__(self, pin_musica, pin_efectos):
        self.volumen = 50
        self.efectos = {}
        self.sfx = True
        self._s1 = _Salida(pin_musica, 440)
        self._s2 = _Salida(pin_efectos, 523)
        self._s1.otra = self._s2
        self._s2.otra = self._s1
        self._melodia = _Voz()
        self._bajo = _Voz()
        self._sfx = _Voz()
        self._sfx_largo = False
        self._activo = True
        self._tim = None

    def iniciar(self):
        self._tim = Timer(0)
        self._tim.init(period=5, mode=Timer.PERIODIC, callback=self._tick)

    def _tick(self, _t):
        if not self._activo:
            return
        now = time.ticks_ms()
        try:
            self._melodia.tick(now)
            self._bajo.tick(now)
            self._sfx.tick(now)
            v = self.volumen
            if self._sfx.activa():
                self._s2.poner(self._sfx.f, v)
                self._s1.poner(0 if self._sfx_largo else self._melodia.f, v)
            else:
                self._s2.poner(self._bajo.f, v * 3 // 4)
                self._s1.poner(self._melodia.f, v)
        except Exception as e:
            print('[audio] error:', e)

    def musica(self, notas, bucle=0, bajo=None, bucle_bajo=0):
        self._melodia.poner(notas, bucle)
        self._bajo.poner(bajo or [], bucle_bajo)

    def efecto(self, nombre):
        if not self.sfx:
            return
        notas = self.efectos.get(nombre)
        if notas:
            self._sfx_largo = nombre in EFECTOS_LARGOS
            self._sfx.poner(notas, None)

    def set_volumen(self, v):
        self.volumen = max(0, min(100, int(v)))

    def parar(self):
        self._activo = False
        try:
            self._tim.deinit()
        except Exception:
            pass
        for s in (self._s1, self._s2):
            try:
                _set_duty(s.pwm, 0)
            except Exception:
                pass

# ---------------- red ----------------
import time
import gc
SPRITES_MARIO = ('mario_quieto', 'mario_andar_1', 'mario_andar_2', 'mario_andar_3', 'mario_salto')

def parse_kv(texto, sep=';'):
    out = {}
    for parte in texto.replace('\n', sep).split(sep):
        i = parte.find('=')
        if i > 0:
            out[parte[:i].strip()] = parte[i + 1:].strip()
    return out

def _lista_notas(linea, notas):
    for tok in linea.split():
        i = tok.find(':')
        notas.append((int(tok[:i]), int(tok[i + 1:])))

def parse_notas(texto):
    bucle = bucle_bajo = 0
    notas = []
    bajo = []
    for linea in texto.split('\n'):
        linea = linea.strip()
        if linea.startswith('BL='):
            bucle_bajo = int(linea[3:])
        elif linea.startswith('B='):
            _lista_notas(linea[2:], bajo)
        elif linea.startswith('L='):
            bucle = int(linea[2:])
        elif linea:
            _lista_notas(linea, notas)
    return (notas, bucle, bajo, bucle_bajo)

def parse_efectos(texto):
    out = {}
    for linea in texto.split('\n'):
        i = linea.find('=')
        if i > 0:
            out[linea[:i]] = parse_notas(linea[i + 1:])[0]
    return out

def parse_nivel(texto):
    kv = parse_kv(texto, '\n')
    n = {'modo': kv.get('modo', 'h'), 'esc': kv.get('esc', '')}
    if n['modo'] == 'h':
        n['ancho'] = int(kv.get('ancho', 1280))
        n['meta'] = int(kv.get('meta', n['ancho'] - 64))
        plats = []
        for p in kv.get('plat', '').split(';'):
            if p:
                x, y, w = p.split(',')
                plats.append([int(x), int(y), int(w)])
        n['plat'] = plats
        n['huecos'] = _pares(kv.get('huecos', ''))
        n['mon'] = _pares(kv.get('mon', ''))
    else:
        n['vel'] = int(kv.get('vel', 3))
        a, b = kv.get('sep', '22,30').split(',')
        n['sep'] = (int(a), int(b))
        a, b = kv.get('anch', '28,48').split(',')
        n['anch'] = (int(a), int(b))
        n['prob'] = int(kv.get('prob', 30))
        n['movil'] = int(kv.get('movil', 0))
        n['monp'] = int(kv.get('monp', 0))
        n['rompe'] = int(kv.get('rompe', 0))
        n['muelle'] = int(kv.get('muelle', 0))
        n['meta'] = int(kv.get('meta', 0))
        n['acel'] = int(kv.get('acel', 0))
    return n

def _pares(texto):
    out = []
    for p in texto.split(';'):
        if p:
            a, b = p.split(',')
            out.append([int(a), int(b)])
    return out

def parse_enemigo(texto):
    kv = parse_kv(texto, '\n')
    return {'spr': [s for s in kv.get('spr', '').split(',') if s], 'muerto': kv.get('muerto', ''), 'vel': int(kv.get('vel', 1)), 'pisable': kv.get('pisable', '1') == '1', 'vuela': kv.get('vuela', '0') == '1', 'caparazon': kv.get('caparazon', '0') == '1'}

def construir_paquete(cfg, nivel_txt, enemigos_txt, sprites_txt, musica_txt, efectos_txt):
    return {'cfg': cfg, 'nivel': parse_nivel(nivel_txt), 'enemigos': dict(((k, parse_enemigo(v)) for k, v in enemigos_txt.items())), 'sprites': sprites_txt, 'musica': parse_notas(musica_txt) if musica_txt is not None else None, 'efectos': parse_efectos(efectos_txt) if efectos_txt is not None else None}

class Red:

    def __init__(self, config):
        self.c = config
        self.pendiente = None
        self.info = {}
        self.avisar_ya = False
        self.wifi_ok = False
        self.servidor_ok = False
        self._orden = False
        self._token = None
        self._cache = {}
        self._datos = None
        self._ult = {}
        self._carga = None
        self._ruta = None
        self._fallos = 0

    def iniciar(self):
        import network
        self._wlan = network.WLAN(network.STA_IF)
        self._wlan.active(True)
        try:
            self._wlan.config(pm=self._wlan.PM_NONE)
        except Exception:
            pass
        self._cli = None
        self._srv = None
        self._t_wifi = None
        self._t_estado = time.ticks_add(time.ticks_ms(), -10000)
        self._intervalo = 2000

    def _revisar_wifi(self, now):
        if self._wlan.isconnected():
            if not self.wifi_ok:
                self.wifi_ok = True
                print('[red] WiFi OK, IP del ESP32:', self._wlan.ifconfig()[0])
                self._cli = CoapClient(SERVIDOR_IP, SERVIDOR_PUERTO, timeout=0.25, retries=3, clave=CLAVE)
                if self._srv is None:
                    self._srv = CoapServer(self._orden_recibida, PUERTO_ORDENES, clave=CLAVE)
                print('[red] Seguridad:', 'mensajes firmados con HMAC-SHA256' if CLAVE else 'DESACTIVADA (CLAVE vacia)')
            return True
        if self.wifi_ok:
            print('[red] WiFi perdido')
        self.wifi_ok = self.servidor_ok = False
        if self._t_wifi is None or time.ticks_diff(now, self._t_wifi) > 15000:
            self._t_wifi = now
            print("[red] Conectando a WiFi '%s'..." % WIFI_SSID)
            try:
                self._wlan.disconnect()
            except Exception:
                pass
            try:
                self._wlan.connect(WIFI_SSID, WIFI_PASS)
            except OSError as e:
                print('[red] Error WiFi:', e)
        return False

    def _orden_recibida(self, code, ruta, payload):
        if ruta == 'orden' and code == POST:
            self._orden = True
            return (CHANGED, 'ok')
        return (NOT_FOUND, 'no existe')

    def _texto_estado(self):
        i = self.info
        if self._srv is not None:
            i['sec'] = self._srv.rechazos
        return ';'.join(('%s=%s' % (k, i[k]) for k in i))

    def _cargar(self, token):
        cfg = parse_kv((yield 'config'))
        datos = token.split('.')[0] + '.' + cfg.get('d', '')
        if datos != self._datos:
            self._cache = {}
            ult = {}
        else:
            ult = dict(self._ult)
        nivel = cfg.get('nivel', '1')
        if ult.get('nivel') != nivel:
            ult['nivel'] = nivel
            ult['nivel_txt'] = (yield ('nivel/' + nivel))
        enemigos = {}
        for nombre in cfg.get('enem', '').split(','):
            if nombre:
                if 'e:' + nombre not in self._cache:
                    self._cache['e:' + nombre] = (yield ('enemigo/' + nombre))
                enemigos[nombre] = self._cache['e:' + nombre]
        nombres = list(SPRITES_MARIO)
        for txt in enemigos.values():
            e = parse_enemigo(txt)
            nombres += e['spr'] + [e['muerto']]
        sprites = {}
        for n in nombres:
            if n and n not in sprites:
                if n not in self._cache:
                    self._cache[n] = (yield ('sprite/' + n))
                sprites[n] = self._cache[n]
        musica_txt = None
        if ult.get('mus') != cfg.get('mus'):
            musica_txt = (yield ('musica/' + cfg.get('mus', 'ninguna')))
            ult['mus'] = cfg.get('mus')
        efectos_txt = None
        if not ult.get('efectos'):
            efectos_txt = (yield 'efectos')
            ult['efectos'] = True
        self.pendiente = construir_paquete(cfg, ult['nivel_txt'], enemigos, sprites, musica_txt, efectos_txt)
        self._ult = ult
        self._datos = datos
        self._token = token
        print('[red] Nueva configuración recibida:', cfg.get('v'))

    def paso(self):
        now = time.ticks_ms()
        try:
            if not self._revisar_wifi(now):
                return
            self._srv.poll()
            cli = self._cli
            if self._carga is not None:
                txt = cli.get_paso()
                if txt is None:
                    return
                try:
                    siguiente = self._carga.send(txt)
                except StopIteration:
                    siguiente = None
                self._fallos = 0
                if siguiente is None:
                    self._carga = None
                    gc.collect()
                else:
                    self._ruta = siguiente
                    cli.get_async(siguiente)
                return
            if not cli.pendiente():
                if not (self._orden or self.avisar_ya or time.ticks_diff(now, self._t_estado) > self._intervalo):
                    return
                self._orden = False
                self.avisar_ya = False
                self._t_estado = now
                cli.retries = 3 if self.servidor_ok else 1
                cli.enviar_async(POST, 'estado', self._texto_estado())
                return
            r = cli.recibir_async()
            if r is None:
                return
            code, _, data = r
            if code == UNAUTHORIZED:
                raise CoapError('el servidor rechaza la firma: CLAVE distinta de la de seguridad.json')
            if code >> 5 != 2:
                raise CoapError('POST /estado -> %d.%02d' % (code >> 5, code & 31))
            resp = parse_kv(data.decode())
            if not self.servidor_ok:
                print('[red] Servidor CoAP encontrado en', SERVIDOR_IP)
            self.servidor_ok = True
            self._fallos = 0
            self._intervalo = 500
            token = resp.get('v')
            if token != self._token and self.pendiente is None:
                cli.retries = 3
                self._carga = self._cargar(token)
                self._ruta = next(self._carga)
                cli.get_async(self._ruta)
        except Exception as e:
            if self._cli is not None:
                self._cli._pend = None
            self._fallos += 1
            if self._fallos < 3 and self.servidor_ok:
                if self._carga is not None:
                    try:
                        self._cli.get_async(self._ruta)
                    except Exception:
                        self._carga = None
                else:
                    self._t_estado = time.ticks_add(time.ticks_ms(), -self._intervalo)
                return
            self._carga = None
            if self.servidor_ok:
                print('[red] Sin respuesta del servidor:', e)
            self.servidor_ok = False
            self._intervalo = 2000
            self._t_estado = time.ticks_ms()

# ---------------- assets_base ----------------
CONFIG = 'v=0;d=0;nivel=1;enem=goomba,tortuga;max=2;mus=ninguna;vol=50;sfx=1;rst=0'
NIVEL = 'modo=h\nancho=1280\nmeta=1216\nplat=176,88,48;272,64,48;368,88,32;480,88,64;576,60,32;672,88,48;784,72,48;880,88,32;960,64,48;1072,88,64\nhuecos=328,24;624,28;912,28\nmon=200,78;296,54;384,78;512,78;592,50;696,78;808,62;896,78;984,54;1104,78;326,98;340,88;354,98;624,98;638,88;652,98;912,98;926,88;940,98\nesc=modo:h;nivel:1;ancho:1280;meta:1216;huecos:328-24|624-28|912-28;cielo:5c94fc;nubes:ffffff;colinas:00a800;contorno:005800;arbustos:b8f818;suelo:c84c0c;brillo:fcbcb0;plataforma:c84c0c\n'
ENEMIGOS = {'goomba': 'spr=goomba_1,goomba_2\nmuerto=goomba_aplastado\nvel=1\npisable=1\nvuela=0\ncaparazon=0\n', 'tortuga': 'spr=tortuga_1,tortuga_2\nmuerto=tortuga_caparazon\nvel=2\npisable=1\nvuela=0\ncaparazon=1\n'}
SPRITES = {'mario_quieto': 'ff0000.8b4513.ffc68c.ffff00;AABGGAAAAAGGGGFAAAMNRPAAACRSRSPAACRNSNSAACNSRMKAAADSSSAAAAMHMAAAACMHLMKAAMMGGMMAASLVJHSAASQGGISAASGGGGSAAAGFBGAAACMAAMKAAMMAAMMA', 'mario_andar_1': 'ff0000.8b4513.ffc68c.ffff00;AABGGAAAAAGGGGFAAAMNRPAAACRSRSPAACRNSNSAACNSRMKAAADSSSAAAAMHMAAAACMHLMKAAMMGGMMAASLVJHSAASQGGISAASGGGGSAAAGFBGAAACMAAMKAAMMAAMMA', 'mario_andar_2': 'ff0000.8b4513.ffc68c.ffff00;AABGGAAAAAGGGGFAAAMNRPAAACRSRSPAACRNSNSAACNSRMKAAADSSSAAAACLMKPAAAMLMHSAACMLGHRAADRJGGKAASSGGGAAASBGGGMAAALLGCMAAMMKACMAAMKAAAAA', 'mario_andar_3': 'ff0000.8b4513.ffc68c.ffff00;AABGGAAAAAGGGGFAAAMNRPAAACRSRSPAACRNSNSAACNSRMKAAADSSSAAAACLMAAAAAMLMNAAADRLGIPAASRJGISAASBGGFSAAAGGGGAAABGABGAAAMKAAMKAMMAAACMK', 'mario_salto': 'ff0000.8b4513.ffc68c.ffff00;AAAAAADSAABGGADSAAGGGGIPAAMNRPAAACRSRSPAACRNSNSAACNSRMKAAADSSSAAAMMHMFAACMMLMLACSMMLGGAMSPMJGVHMDCGGGGHMAMGGGGHKCMGGGFAACKBGFAAA', 'goomba_1': '994c00.ffdead.28140a.000000;AAAGGAAAAABGGFAAAAGGGGAAABGGGGFAAIQGGIQABHQGGILFBHSSSSLFGHRGGRLGGHMGGMLGGGGGGGGGBGHMMLGFAAMMMMAAAAMMMMSAASMMMSSPASRMNSSPADSPDSSA', 'goomba_2': '994c00.ffdead.28140a.000000;AAAGGAAAAABGGFAAAAGGGGAAABGGGGFAAIQGGIQABHQGGILFBHSSSSLFGHNGGNLGGHMGGMLGGGGGGGGGBGHMMLGFAAMMMMAAASMMMMAADSSMMMSADSSRMNSAASSPDSPA', 'goomba_aplastado': '994c00.ffdead.28140a.000000;AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAGGAAAAAGGGGAAAIQGGIQABHSSSSLFGHMGGMLGBGHMMLGFAAMMMMSAASRMNSSP', 'tortuga_1': '00a800.f8f8f8.f8b800.000000;AAAAAAAAAAAAAASPAAAAADTSAAAAADSSAABGGASPABHHGFSAAGLLLLSABHHHHHIABLLLLLLAHMMMMMMFBMMMMMLAAEYYYYUAAASPASPAADSPDSPAASSADSPAAAAAAAAA', 'tortuga_2': '00a800.f8f8f8.f8b800.000000;AAAAAAAAAAAAAASPAAAAADTSAAAAADSSAABGGASPABHHGFSAAGLLLLSABHHHHHIABLLLLLLAHMMMMMMFBMMMMMLAAEYYYYUAAADSADSAAASSASSAADSPADSPAAAAAAAA', 'tortuga_caparazon': '00a800.f8f8f8.f8b800.000000;AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAABGGFAAABHHHGFAAGLLLLLABHHHHHHFBLLLLLLFHMMMMMMLBMMMMMMFAEYYYYUAAAAAAAAAAAAAAAAA'}
MUSICA = 'L=0\n\n'
EFECTOS = 'salto=523:30 659:30 784:40\npisoton=784:40 523:60\ndano=440:60 330:80 262:120\ngame_over=523:150 392:150 330:150 262:400\npower_up=392:40 523:40 659:40 784:40 1047:40 1319:40 415:40 554:40 698:40 831:40 1109:40 1397:40 466:40 622:40 784:40 932:40 1245:40 1568:60\nvictoria=392:120 523:120 659:120 784:120 1047:120 1319:120 1568:360 1319:360\ncambio=1047:50 784:50 1047:80\nmoneda=988:70 1319:280\nmuelle=523:30 659:30 784:30 1047:30 1319:30 1568:30 2093:80\ncrujido=220:30 0:20 196:30 0:20 165:50\n'

# ---------------- main ----------------
import time
import gc
import random
from machine import ADC, Pin
W, H = (160, 144)
SUELO = 120
JUMP_V = -8
GRAVEDAD = 1
CAIDA_MAX = 6
REBOTE_V = -5
HURT_V = -5
EMPUJON = 16
MAX_VIDAS = 3
INVUL_FRAMES = 40
FRAME_MS = 50
COYOTE = 3
BUFFER_SALTO = 3
SALTO_CORTE = -3
CAPARAZON_VEL = 4
MONEDAS_VIDA = 20
MSG_NADA, MSG_GAME_OVER, MSG_META = (0, 1, 2)
VAIVEN = (0, 2, 4, 5, 6, 5, 4, 2, 0, -2, -4, -5, -6, -5, -4, -2)
P_X, P_Y, P_W, P_V, P_MIN, P_MAX, P_TIPO, P_DX, P_T = range(9)
TIPO_NORMAL, TIPO_META, TIPO_ROMPE, TIPO_MUELLE, TIPO_ROMPIENDO = (0, 1, 3, 4, 5)
ROMPE_FRAMES = 12
MUELLE_V = -14

def rnd(a, b):
    return a + random.getrandbits(16) % (b - a + 1)

def limitar(v, a, b):
    return a if v < a else b if v > b else v

def plataforma(x, y, w, vel=0, xmin=0, xmax=0, tipo=TIPO_NORMAL):
    return [x, y, w, vel, xmin, xmax, tipo, 0, 0]

class Enemigo:
    __slots__ = ('tipo', 'x', 'y', 'dir', 'estado', 'timer', 'frame', 'vy', 'base_y', 'fase')

    def __init__(self, tipo, x, y, d):
        self.tipo = tipo
        self.x = x
        self.y = y
        self.dir = d
        self.estado = 1
        self.timer = 0
        self.frame = 0
        self.vy = 0
        self.base_y = y
        self.fase = rnd(0, 15)

class Juego:

    def __init__(self, ble, audio, red):
        self.ble = ble
        self.audio = audio
        self.red = red
        self.cfg = {}
        self.nivel = None
        self.sprites = []
        self.sprites_nuevos = True
        self.idx = {}
        self.tipos = {}
        self.max_enem = 2
        self.enem = []
        self.plats = []
        self.monedas = []
        self.huecos = []
        self.plat_ver = 0
        self.mon_ver = 0
        self.sync = True
        self.cola = []
        self.fin = 0
        self.ultimo_p = ''
        self.ultimo_f = -1
        self.ultimo_c = -1
        self.vidas = MAX_VIDAS
        self.suelo = plataforma(-1000, SUELO, 100000)
        self.reiniciar()

    def aplicar(self, p, arranque=False):
        cfg = p['cfg']
        nombres = list(SPRITES_MARIO) + [n for n in p['sprites'] if n not in SPRITES_MARIO]
        sprites = [p['sprites'][n] for n in nombres]
        self.sprites_nuevos = sprites != self.sprites
        self.sprites = sprites
        self.idx = dict(((n, i) for i, n in enumerate(nombres)))
        tipos = {}
        for nombre, e in p['enemigos'].items():
            if not e['spr']:
                continue
            e['spr_i'] = [self.idx[s] for s in e['spr']]
            e['muerto_i'] = self.idx.get(e['muerto'], e['spr_i'][0])
            tipos[nombre] = e
        self.tipos = tipos
        self.max_enem = int(cfg.get('max', 2))
        cambia_nivel = p['nivel'] != self.nivel
        reinicio = cfg.get('rst') != self.cfg.get('rst')
        self.nivel = p['nivel']
        if p['efectos']:
            self.audio.efectos = p['efectos']
        if p['musica'] is not None:
            self.audio.musica(*p['musica'])
        self.audio.set_volumen(int(cfg.get('vol', 50)))
        self.audio.sfx = cfg.get('sfx', '1') != '0'
        self.enem = [e for e in self.enem if e.tipo in self.tipos]
        self.cfg = cfg
        if cambia_nivel or reinicio or arranque:
            self.reiniciar(completo=True)
        if not arranque:
            self.audio.efecto('cambio')
        self.sync = True

    def reiniciar(self, completo=True):
        if completo:
            self.vidas = MAX_VIDAS
            self.monedas_n = 0
        self.puntos = 0
        self.bonus = 0
        self.mx = 24
        self.my = SUELO - 16
        self.vy = 0
        self.en_suelo = True
        self.sobre = None
        self.coyote = 0
        self.buffer = 0
        self.saltando = False
        self.derecha = True
        self.invul = 0
        self.anim = 0
        self.anim_t = 0
        self.moviendo = False
        self.msg = MSG_NADA
        self.msg_t = 0
        self.cam_x = 0
        self.cam_y = 0
        self.cam_acc = 0
        self.t_juego = 0
        self.enem = []
        self.spawn_t = 40
        self.altura = 0
        self.meta_y = None
        n = self.nivel
        if n and n['modo'] == 'v':
            self.mx = 72
            self.plats = [plataforma(0, SUELO, W)]
            self.monedas = []
            self.huecos = []
            self.plat_top = SUELO
            self.plat_cx = W // 2
            self.generar_plataformas()
        elif n:
            self.plats = [plataforma(x, y, w) for x, y, w in n['plat']]
            self.monedas = [list(m) for m in n['mon']]
            self.huecos = n['huecos']
        else:
            self.plats = []
            self.monedas = []
            self.huecos = []
        self.plat_ver += 1
        self.mon_ver += 1

    def en_hueco(self, x):
        for gx, gw in self.huecos:
            if x + 4 >= gx and x + 12 <= gx + gw:
                return True
        return False

    def soporte(self, x, y):
        pies = y + 16
        if self.nivel['modo'] == 'h' and pies == SUELO and (not self.en_hueco(x)):
            return self.suelo
        for p in self.plats:
            if p[P_Y] == pies and x + 12 > p[P_X] and (x + 4 < p[P_X] + p[P_W]):
                return p
        return None

    def aterrizar(self, x, pies_antes, pies):
        if self.nivel['modo'] == 'h' and pies_antes <= SUELO <= pies and (not self.en_hueco(x)):
            return self.suelo
        for p in self.plats:
            if pies_antes <= p[P_Y] <= pies and x + 12 > p[P_X] and (x + 4 < p[P_X] + p[P_W]):
                return p
        return None

    def mover_plataformas(self):
        rotas = False
        for p in self.plats:
            if p[P_TIPO] == TIPO_ROMPIENDO:
                p[P_T] -= 1
                if p[P_T] <= 0:
                    rotas = True
                continue
            if p[P_V]:
                x = p[P_X] + p[P_V]
                if x <= p[P_MIN] or x >= p[P_MAX]:
                    x = limitar(x, p[P_MIN], p[P_MAX])
                    p[P_V] = -p[P_V]
                p[P_DX] = x - p[P_X]
                p[P_X] = x
        if rotas:
            self.plats = [p for p in self.plats if p[P_TIPO] != TIPO_ROMPIENDO or p[P_T] > 0]
            if self.sobre is not None and self.sobre not in self.plats:
                self.sobre = None
            self.plat_ver += 1

    def generar_plataformas(self):
        n = self.nivel
        dif = self.altura // n['acel'] if n['acel'] else 0
        while self.meta_y is None and self.plat_top > self.cam_y - 24:
            y = self.plat_top - rnd(n['sep'][0], n['sep'][1])
            if n['meta'] and y <= SUELO - n['meta'] * 8:
                y = SUELO - n['meta'] * 8
                self.plats.append(plataforma(0, y, W, tipo=TIPO_META))
                self.meta_y = y
                self.plat_top = y
                self.plat_ver += 1
                break
            wmax = max(n['anch'][0], n['anch'][1] - dif * 4)
            w = rnd(n['anch'][0], wmax)
            x = limitar(self.plat_cx + rnd(-44, 44) - w // 2, 0, W - w)
            tipo = TIPO_NORMAL
            dado = rnd(1, 100)
            if len(self.plats) <= 3:
                p = plataforma(x, y, w)
            elif dado <= n['movil']:
                p = plataforma(x, y, w, 1 if rnd(0, 1) else -1, max(0, x - 28), min(W - w, x + 28))
            elif dado <= n['movil'] + n['rompe'] and self.plats[-1][P_TIPO] != TIPO_ROMPE:
                tipo = TIPO_ROMPE
                p = plataforma(x, y, w, tipo=tipo)
            elif dado <= n['movil'] + n['rompe'] + n['muelle'] and self.altura > 8:
                tipo = TIPO_MUELLE
                p = plataforma(x, y, w, tipo=tipo)
            else:
                p = plataforma(x, y, w)
            self.plats.append(p)
            self.plat_top = y
            self.plat_cx = x + w // 2
            self.plat_ver += 1
            if n['monp'] and rnd(1, 100) <= n['monp']:
                self.monedas.append([x + w // 2, y - 10])
                self.mon_ver += 1
            andantes = [k for k in self.tipos if not self.tipos[k]['vuela']]
            if andantes and tipo == TIPO_NORMAL and (not p[P_V]) and (self.vivos() < self.max_enem) and (rnd(1, 100) <= n['prob']) and (self.t_juego > 20):
                t = andantes[rnd(0, len(andantes) - 1)]
                self.enem.append(Enemigo(t, x + w // 2 - 8, y - 16, 1 if rnd(0, 1) else -1))
        limite = self.cam_y + H + 8
        antes = len(self.plats)
        self.plats = [p for p in self.plats if p[P_Y] < limite]
        if len(self.plats) != antes:
            self.plat_ver += 1
            if self.sobre is not None and self.sobre not in self.plats:
                self.sobre = None
        antes = len(self.monedas)
        self.monedas = [m for m in self.monedas if m[1] < limite]
        if len(self.monedas) != antes:
            self.mon_ver += 1

    def vivos(self):
        return sum((1 for e in self.enem if e.estado == 1))

    def perder_vida(self, dx=0, caida=False):
        self.vidas -= 1
        self.invul = INVUL_FRAMES
        if self.vidas <= 0:
            self.vidas = 0
            self.msg = MSG_GAME_OVER
            self.msg_t = 0
            self.vy = 0
            self.audio.efecto('game_over')
            return
        self.audio.efecto('dano')
        if caida:
            self.reaparecer()
        else:
            self.vy = HURT_V
            self.mx += EMPUJON if dx >= 0 else -EMPUJON

    def reaparecer(self):
        self.vy = 0
        self.saltando = False
        if self.nivel['modo'] == 'h':
            x = self.mx
            for gx, gw in self.huecos:
                if gx - 16 <= x <= gx + gw:
                    x = gx - 24
            self.mx = limitar(x, 0, self.nivel['ancho'] - 16)
            self.my = SUELO - 16
            return
        mejor = None
        for p in self.plats:
            sy = p[P_Y] - self.cam_y
            if 50 <= sy <= 120 and p[P_TIPO] == TIPO_NORMAL and (mejor is None or (not p[P_V] and mejor[P_V]) or abs(sy - 90) < abs(mejor[P_Y] - self.cam_y - 90)):
                mejor = p
        if mejor is None:
            mejor = plataforma(56, self.cam_y + 100, 48)
            self.plats.append(mejor)
            self.plat_ver += 1
        self.mx = mejor[P_X] + mejor[P_W] // 2 - 8
        self.my = mejor[P_Y] - 16

    def coger_monedas(self):
        cx = self.mx + 8
        cy = self.my + 8
        quedan = []
        for m in self.monedas:
            if abs(cx - m[0]) < 10 and abs(cy - m[1]) < 12:
                self.bonus += 50
                self.monedas_n += 1
                if self.monedas_n % MONEDAS_VIDA == 0:
                    if self.vidas < MAX_VIDAS:
                        self.vidas += 1
                    else:
                        self.bonus += 500
                    self.audio.efecto('power_up')
                else:
                    self.audio.efecto('moneda')
            else:
                quedan.append(m)
        if len(quedan) != len(self.monedas):
            self.monedas = quedan
            self.mon_ver += 1

    def ganar(self):
        self.msg = MSG_META
        self.msg_t = 0
        self.fin += 1
        self.bonus += 1000
        self.audio.efecto('victoria')
        self.red.avisar_ya = True

    def paso(self, jx, jy):
        if self.nivel is None:
            return
        vertical = self.nivel['modo'] == 'v'
        if self.msg != MSG_NADA:
            self.msg_t += 1
            if self.msg_t >= 60:
                self.reiniciar(completo=True)
            return
        self.t_juego += 1
        self.mover_plataformas()
        if self.sobre is not None and self.sobre[P_DX]:
            self.mx += self.sobre[P_DX]
        self.moviendo = jx != 0
        if jx:
            self.derecha = jx > 0
            nx = self.mx + 2 * jx
            if not vertical and self.my + 16 > SUELO and (not self.en_hueco(nx)):
                if self.my + 16 <= SUELO + 8 and self.vy >= 0:
                    self.my = SUELO - 16
                    self.vy = 0
                else:
                    nx = self.mx
            self.mx = nx
        ancho = W if vertical else self.nivel['ancho']
        self.mx = limitar(self.mx, 0, ancho - 16)
        self.buffer = BUFFER_SALTO if jy < 0 else max(0, self.buffer - 1)
        if self.buffer and (self.en_suelo or self.coyote > 0):
            self.vy = JUMP_V
            self.buffer = 0
            self.coyote = 0
            self.saltando = True
            self.en_suelo = False
            self.sobre = None
            self.audio.efecto('salto')
        if self.saltando and jy >= 0 and (self.vy < SALTO_CORTE):
            self.vy = SALTO_CORTE
        if self.vy >= 0:
            self.saltando = False
        pies_antes = self.my + 16
        self.my += self.vy
        self.vy = min(self.vy + GRAVEDAD, CAIDA_MAX)
        estaba = self.en_suelo
        self.en_suelo = False
        self.sobre = None
        if self.vy > 0:
            p = self.aterrizar(self.mx, pies_antes, self.my + 16)
            if p is not None:
                self.my = p[P_Y] - 16
                self.vy = 0
                self.en_suelo = True
                self.sobre = p if p is not self.suelo else None
                if p[P_TIPO] == TIPO_META:
                    self.ganar()
                    return
                if p[P_TIPO] == TIPO_MUELLE:
                    self.vy = MUELLE_V
                    self.en_suelo = False
                    self.sobre = None
                    self.saltando = False
                    p[P_TIPO] = TIPO_NORMAL
                    self.plat_ver += 1
                    self.audio.efecto('muelle')
                elif p[P_TIPO] == TIPO_ROMPE:
                    p[P_TIPO] = TIPO_ROMPIENDO
                    p[P_T] = ROMPE_FRAMES
                    self.plat_ver += 1
                    self.audio.efecto('crujido')
        if self.en_suelo:
            self.coyote = COYOTE
        elif estaba or self.coyote:
            self.coyote = max(0, self.coyote - 1)
        if self.invul > 0:
            self.invul -= 1
        self.coger_monedas()
        if vertical:
            n = self.nivel
            if self.t_juego > 40:
                dif = self.altura // n['acel'] if n['acel'] else 0
                self.cam_acc += min(n['vel'] + dif, n['vel'] * 2 + 2)
                while self.cam_acc >= 8:
                    self.cam_acc -= 8
                    self.cam_y -= 1
            if self.my - self.cam_y < 40:
                self.cam_y = self.my - 40
            if self.meta_y is not None and self.cam_y < self.meta_y - 40:
                self.cam_y = self.meta_y - 40
            self.generar_plataformas()
            self.altura = max(self.altura, (SUELO - 16 - self.my) // 8)
            self.puntos = self.altura * 10 + self.bonus
            if self.my - self.cam_y > H:
                self.vidas = 1
                self.perder_vida()
        else:
            self.cam_x = limitar(self.mx - 64, 0, self.nivel['ancho'] - W)
            self.puntos = self.bonus
            if self.my > H:
                self.perder_vida(caida=True)
            elif self.mx >= self.nivel['meta']:
                self.ganar()
                self.puntos = self.bonus
        self.mover_enemigos(vertical)
        if self.moviendo:
            self.anim_t += 1
            if self.anim_t >= 2:
                self.anim = (self.anim + 1) % 3
                self.anim_t = 0
        else:
            self.anim = 0

    def crear_enemigos(self, vertical):
        self.spawn_t -= 1
        if self.spawn_t > 0 or not self.tipos or self.vivos() >= self.max_enem:
            return
        self.spawn_t = rnd(30, 70)
        nombres = list(self.tipos)
        if vertical:
            nombres = [k for k in nombres if self.tipos[k]['vuela']]
        if not nombres:
            return
        t = nombres[rnd(0, len(nombres) - 1)]
        vuela = self.tipos[t]['vuela']
        if vertical:
            izq = rnd(0, 1) == 1
            self.enem.append(Enemigo(t, -16 if izq else W, self.cam_y + rnd(16, 70), 1 if izq else -1))
            return
        atras = self.cam_x > 48 and rnd(1, 100) <= 20
        x = self.cam_x - 16 if atras else self.cam_x + W + rnd(0, 24)
        d = 1 if atras else -1
        y = rnd(36, 84) if vuela else SUELO - 16
        if not vuela and (not atras) and (rnd(1, 100) <= 40):
            for p in self.plats:
                if self.cam_x + W - 8 <= p[P_X] <= self.cam_x + W + 64:
                    x = p[P_X] + p[P_W] - 16
                    y = p[P_Y] - 16
                    break
        if x >= self.nivel['meta'] - 48 or x < 0:
            return
        if not vuela and y == SUELO - 16 and self.en_hueco(x):
            return
        self.enem.append(Enemigo(t, x, y, d))

    def mover_enemigos(self, vertical):
        self.crear_enemigos(vertical)
        ancho = W if vertical else self.nivel['ancho']
        quedan = []
        for e in self.enem:
            tipo = self.tipos.get(e.tipo)
            if tipo is None:
                continue
            if e.estado == 2:
                e.timer += 1
                if tipo['vuela']:
                    e.y += 3
                if e.timer < 10:
                    quedan.append(e)
                continue
            if e.estado == 1 and tipo['vuela']:
                e.x += e.dir * tipo['vel']
                e.fase += 1
                if e.fase & 3 == 0 and abs(self.mx - e.x) < 96:
                    e.base_y += 1 if self.my > e.base_y else -1 if self.my < e.base_y else 0
                    if not vertical:
                        e.base_y = limitar(e.base_y, 20, SUELO - 30)
                e.y = e.base_y + VAIVEN[e.fase >> 1 & 15]
            else:
                self.mover_andante(e, tipo, ancho)
            e.timer += 1
            if e.estado == 1 and e.timer & 3 == 0:
                e.frame ^= 1
            if vertical:
                if e.y > self.cam_y + H + 16 or e.x < -24 or e.x > W + 8:
                    continue
            elif e.x < self.cam_x - 40 or e.x > self.cam_x + W + 48 or e.y > H:
                continue
            quedan.append(e)
        self.enem = quedan
        self.choques()

    def mover_andante(self, e, tipo, ancho):
        vel = CAPARAZON_VEL if e.estado == 3 else tipo['vel']
        sop = self.soporte(e.x, e.y)
        if sop is not None:
            e.vy = 0
            e.x += sop[P_DX]
            nx = e.x + e.dir * vel
            if e.estado == 1 and self.soporte(nx, e.y) is None:
                e.dir = -e.dir
            else:
                e.x = nx
        else:
            y0 = e.y
            e.vy = min(e.vy + 1, CAIDA_MAX)
            e.y += e.vy
            e.x += e.dir * vel
            p = self.aterrizar(e.x, y0 + 16, e.y + 16)
            if p is not None:
                e.y = p[P_Y] - 16
                e.vy = 0
        if e.x <= 0 or e.x >= ancho - 16:
            e.x = limitar(e.x, 0, ancho - 16)
            e.dir = -e.dir

    def choques(self):
        enem = self.enem
        n = len(enem)
        for i in range(n):
            a = enem[i]
            if a.estado == 2:
                continue
            for j in range(i + 1, n):
                b = enem[j]
                if b.estado == 2 or abs(a.x - b.x) >= 14 or abs(a.y - b.y) >= 12:
                    continue
                if a.estado == 3 or b.estado == 3:
                    victima = b if a.estado == 3 else a
                    if victima.estado == 1:
                        victima.estado = 2
                        victima.timer = 0
                        self.bonus += 100
                        self.audio.efecto('pisoton')
                elif not self.tipos[a.tipo]['vuela'] and (not self.tipos[b.tipo]['vuela']):
                    if (b.x - a.x) * a.dir > 0:
                        a.dir = -a.dir
                    if (a.x - b.x) * b.dir > 0:
                        b.dir = -b.dir
        if self.msg != MSG_NADA:
            return
        for e in enem:
            if e.estado == 2:
                continue
            dx = self.mx - e.x
            if abs(dx) >= 12 or abs(self.my - e.y) >= 14:
                continue
            tipo = self.tipos[e.tipo]
            pisa = self.vy > 0 and self.my + 16 - e.y < 10
            if e.estado == 3:
                if pisa:
                    e.estado = 2
                    e.timer = 0
                    self.vy = REBOTE_V
                    self.bonus += 100
                    self.audio.efecto('pisoton')
                elif e.timer > 8 and self.invul == 0:
                    self.perder_vida(dx)
            elif pisa and tipo['pisable']:
                self.vy = REBOTE_V
                self.saltando = False
                self.bonus += 100
                self.audio.efecto('pisoton')
                e.timer = 0
                if tipo.get('caparazon') and (not tipo['vuela']):
                    e.estado = 3
                    e.dir = -1 if dx > 0 else 1
                else:
                    e.estado = 2
            elif self.invul == 0:
                self.perder_vida(dx)
            if self.msg != MSG_NADA:
                return

    def sprite_mario(self):
        i = self.idx
        if not self.en_suelo:
            return i['mario_salto']
        if self.moviendo:
            return i[SPRITES_MARIO[1 + self.anim]]
        return i['mario_quieto']

    def enviar(self):
        ble = self.ble
        if not ble.conectado():
            self.sync = True
            self.sprites_nuevos = True
            return
        if self.sync:
            self.cola = ['K,%d,%s\n' % (n, s) for n, s in enumerate(self.sprites)] if self.sprites_nuevos else []
            self.cola.append('E,' + self.nivel['esc'] + '\n')
            self.sprites_nuevos = False
            self.ultimo_f = self.ultimo_c = -1
            self.ultimo_p = ''
            self.sync = False
        if self.cola:
            enviados = 0
            while self.cola and enviados < 1200:
                linea = self.cola.pop(0)
                ble.send(linea)
                enviados += len(linea)
            if self.cola:
                return
        if self.plat_ver != self.ultimo_f:
            ble.send('F,' + '/'.join(('%d:%d:%d:%d' % (p[P_X], p[P_Y], p[P_W], p[P_TIPO] or (2 if p[P_V] else 0)) for p in self.plats)) + '\n')
            self.ultimo_f = self.plat_ver
        if self.mon_ver != self.ultimo_c:
            ble.send('C,' + '/'.join(('%d:%d' % (m[0], m[1]) for m in self.monedas)) + '\n')
            self.ultimo_c = self.mon_ver
        partes = []
        for e in self.enem:
            t = self.tipos.get(e.tipo)
            if t:
                spr = t['muerto_i'] if e.estado != 1 else t['spr_i'][e.frame % len(t['spr_i'])]
                partes.append('%d:%d:%d:%d' % (spr, e.x, e.y, 1 if e.dir < 0 else 0))
        moviles = ['%d:%d' % (i, p[P_X]) for i, p in enumerate(self.plats) if p[P_V]]
        linea = 'P,%d,%d,%d,%d,%d,%d,%d,%d,%d,%d,%d;%s;%s\n' % (self.cam_x, self.cam_y, self.mx, self.my, self.sprite_mario(), 0 if self.derecha else 1, 1 if self.invul > 0 else 0, self.vidas, self.puntos, self.msg, self.monedas_n, '/'.join(partes), '/'.join(moviles))
        if linea != self.ultimo_p:
            ble.send(linea)
            self.ultimo_p = linea

def crear_adc(pin):
    a = ADC(Pin(pin))
    a.atten(ADC.ATTN_11DB)
    try:
        a.width(ADC.WIDTH_12BIT)
    except Exception:
        pass
    return a

def leer_adc(a):
    try:
        return a.read()
    except AttributeError:
        return a.read_u16() >> 4

def arrancar():
    gc.collect()
    try:
        import machine
        machine.freq(240000000)
    except Exception:
        pass
    print('[1/5] Bluetooth')
    ble = BLEUart(NOMBRE_BLE)
    print('[2/5] Joystick')
    joy_x = crear_adc(PIN_JOY_X)
    joy_y = crear_adc(PIN_JOY_Y)
    boton = Pin(PIN_BOTON, Pin.IN, Pin.PULL_UP)
    print('[3/5] Buzzers (PWM)')
    audio = Audio(PIN_BUZZER_MUSICA, PIN_BUZZER_EFECTOS)
    red = Red(None)
    juego = Juego(ble, audio, red)
    base = construir_paquete(parse_kv(CONFIG), NIVEL, ENEMIGOS, SPRITES, MUSICA, EFECTOS)
    juego.aplicar(base, arranque=True)
    base = None
    gc.collect()
    print('[4/5] Audio (temporizador)')
    audio.iniciar()
    print('[5/5] WiFi y CoAP')
    red.iniciar()
    print('Mario IoT en marcha. Memoria libre:', gc.mem_free())
    boton_antes = 1
    aviso_adc = False
    frame = 0
    importante = None
    t_aviso = time.ticks_ms()
    try:
        while True:
            t0 = time.ticks_ms()
            red.paso()
            p = red.pendiente
            if p is not None:
                red.pendiente = None
                juego.aplicar(p)
                p = None
                gc.collect()
            if ble.sync_pedido:
                ble.sync_pedido = False
                juego.sync = True
                juego.sprites_nuevos = True
            try:
                xv = leer_adc(joy_x)
                yv = leer_adc(joy_y)
            except OSError:
                xv = yv = 2048
                if not aviso_adc:
                    aviso_adc = True
                    print('¡No se puede leer el joystick! Con WiFi usa pines ADC1 (32-39), mira config.py')
            jx = 1 if xv > 3000 else -1 if xv < 1000 else 0
            jy = -1 if yv < 1000 else 1 if yv > 3000 else 0
            if INVERTIR_X:
                jx = -jx
            if INVERTIR_Y:
                jy = -jy
            b = boton.value()
            if b == 0 and boton_antes == 1:
                if juego.msg == MSG_GAME_OVER:
                    juego.reiniciar(completo=True)
                else:
                    audio.efecto('power_up')
            boton_antes = b
            juego.paso(jx, jy)
            juego.enviar()
            red.paso()
            frame += 1
            clave = (juego.vidas, juego.puntos, juego.fin, juego.cfg.get('nivel'), juego.monedas_n)
            if frame % 4 == 0 or clave != importante:
                red.info = {'nivel': juego.cfg.get('nivel', '?'), 'vidas': juego.vidas, 'punt': juego.puntos, 'ble': 1 if ble.conectado() else 0, 'fin': juego.fin, 'mon': juego.monedas_n, 'ver': juego.cfg.get('v', '0'), 'mem': gc.mem_free(), 'x': juego.mx, 'alt': juego.altura}
                if clave != importante:
                    if time.ticks_diff(t0, t_aviso) > 150:
                        red.avisar_ya = True
                        t_aviso = t0
                        importante = clave
            espera = FRAME_MS - time.ticks_diff(time.ticks_ms(), t0)
            if espera > 20 and (frame % 20 == 0 or gc.mem_free() < 40000):
                gc.collect()
                espera = FRAME_MS - time.ticks_diff(time.ticks_ms(), t0)
            while espera > 4:
                red.paso()
                time.sleep_ms(3)
                espera = FRAME_MS - time.ticks_diff(time.ticks_ms(), t0)
            if espera > 0:
                time.sleep_ms(espera)
    finally:
        audio.parar()
if __name__ == '__main__':
    arrancar()
