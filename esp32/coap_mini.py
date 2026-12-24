# Implementación mínima de CoAP (RFC 7252) sobre UDP para MicroPython.
# Cliente: GET/POST confirmables con reintentos y descarga por bloques (Block2),
# así puede recibir recursos de más de 1 KB (músicas, niveles...).
# Servidor: recibe órdenes sin bloquear (socket no bloqueante).
# Funciona también en Python normal (sirve para probarlo en el PC).
import socket
import time
import hashlib
import binascii

try:
    import urandom as _rnd
except ImportError:
    import random as _rnd

CON, NON, ACK, RST = 0, 1, 2, 3
GET, POST, PUT = 1, 2, 3
CHANGED, CONTENT, NOT_FOUND = 68, 69, 132   # 2.04, 2.05, 4.04
UNAUTHORIZED = 129                           # 4.01

OPT_URI_PATH = 11
OPT_CONTENT_FORMAT = 12
OPT_URI_QUERY = 15
OPT_BLOCK2 = 23

try:                       # MicroPython: time.time() solo da segundos enteros
    _ms = time.ticks_ms
    _diff = time.ticks_diff
except AttributeError:     # Python de PC
    def _ms():
        return int(time.monotonic() * 1000)

    def _diff(a, b):
        return a - b

_mid = _rnd.getrandbits(16)


def _next_mid():
    global _mid
    _mid = (_mid + 1) & 0xFFFF
    return _mid


def _uint(v):
    out = b""
    while v:
        out = bytes((v & 0xFF,)) + out
        v >>= 8
    return out


def _ext(v):
    if v < 13:
        return v, b""
    if v < 269:
        return 13, bytes((v - 13,))
    v -= 269
    return 14, bytes((v >> 8, v & 0xFF))


def build(mtype, code, mid, token=b"", options=(), payload=b""):
    out = bytearray((0x40 | (mtype << 4) | len(token), code, mid >> 8, mid & 0xFF))
    out += token
    last = 0
    # Orden por número de opción SIN perder el orden original entre opciones iguales
    # (las Uri-Path "nivel" y "2" deben ir en ese orden; el sort de MicroPython no es estable)
    ordenadas = sorted(range(len(options)), key=lambda i: options[i][0] * 1000 + i)
    for num, val in [options[i] for i in ordenadas]:
        d, dx = _ext(num - last)
        l, lx = _ext(len(val))
        out.append((d << 4) | l)
        out += dx + lx + val
        last = num
    if payload:
        out.append(0xFF)
        out += payload
    return bytes(out)


def parse(data):
    """-> (tipo, código, mid, token, [(num, valor)], payload) o None si no es CoAP"""
    if len(data) < 4 or (data[0] >> 6) != 1:
        return None
    mtype = (data[0] >> 4) & 3
    tkl = data[0] & 0x0F
    code = data[1]
    mid = (data[2] << 8) | data[3]
    i = 4 + tkl
    token = bytes(data[4:i])
    opts = []
    num = 0
    n = len(data)
    while i < n:
        b = data[i]
        i += 1
        if b == 0xFF:
            break
        d, l = b >> 4, b & 0x0F
        if d == 13:
            d = data[i] + 13
            i += 1
        elif d == 14:
            d = ((data[i] << 8) | data[i + 1]) + 269
            i += 2
        if l == 13:
            l = data[i] + 13
            i += 1
        elif l == 14:
            l = ((data[i] << 8) | data[i + 1]) + 269
            i += 2
        num += d
        opts.append((num, bytes(data[i:i + l])))
        i += l
    return mtype, code, mid, token, opts, bytes(data[i:])


def _opt_uint(opts, num):
    for n, v in opts:
        if n == num:
            r = 0
            for b in v:
                r = (r << 8) | b
            return r
    return None


def path_of(opts):
    return "/".join(v.decode() for n, v in opts if n == OPT_URI_PATH)


# ---------------------------------------------------------------------------
# Seguridad: cada petición lleva en la Uri-Query  s=<sesión> c=<contador> h=<firma>
#   firma = HMAC-SHA256(clave, "método|ruta|s|c|" + payload), primeros 8 bytes en hex.
#   - Sin la clave no se puede firmar (autenticidad) ni cambiar nada (integridad).
#   - El contador solo puede subir: un mensaje capturado y reenviado se rechaza.
# ---------------------------------------------------------------------------
class Firmador:
    def __init__(self, clave):
        k = clave.encode() if isinstance(clave, str) else clave
        if len(k) > 64:
            k = hashlib.sha256(k).digest()
        k = k + bytes(64 - len(k))
        self._ipad = bytes(b ^ 0x36 for b in k)
        self._opad = bytes(b ^ 0x5C for b in k)

    def firma(self, code, ruta, sesion, contador, payload=b""):
        msg = ("%d|%s|%s|%s|" % (code, ruta, sesion, contador)).encode() + payload
        interior = hashlib.sha256(self._ipad + msg).digest()
        return binascii.hexlify(hashlib.sha256(self._opad + interior).digest()[:8]).decode()


def query_de(opts):
    q = {}
    for n, v in opts:
        if n == OPT_URI_QUERY:
            k, _, val = v.decode().partition("=")
            q[k] = val
    return q


def iguales(a, b):
    # comparación en tiempo constante (no revela cuántos caracteres acierta un atacante)
    if len(a) != len(b):
        return False
    r = 0
    for x, y in zip(a, b):
        r |= ord(x) ^ ord(y)
    return r == 0


class CoapError(Exception):
    pass


class CoapClient:
    """Cliente CoAP muy pequeño. request() devuelve (código, payload_bytes)."""

    def __init__(self, host, port=5683, timeout=0.6, retries=3, clave=""):
        self.firmador = Firmador(clave) if clave else None
        self.sesion = "%08x" % _rnd.getrandbits(32)   # nueva en cada arranque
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
        """Uri-Query firmada para una petición (la misma para todos sus bloques)."""
        if not self.firmador:
            return []
        self.contador += 1
        ruta = "/".join(p for p in path.strip("/").split("/") if p)
        h = self.firmador.firma(code, ruta, self.sesion, self.contador, payload)
        return [(OPT_URI_QUERY, b"s=" + self.sesion.encode()),
                (OPT_URI_QUERY, ("c=%d" % self.contador).encode()),
                (OPT_URI_QUERY, b"h=" + h.encode())]

    def _exchange(self, code, path, payload, block_num, query=()):
        mid = _next_mid()
        token = bytes((_rnd.getrandbits(8), _rnd.getrandbits(8)))
        opts = [(OPT_URI_PATH, p.encode()) for p in path.strip("/").split("/") if p]
        opts += query
        if payload:
            opts.append((OPT_CONTENT_FORMAT, b""))
        if block_num is not None:
            opts.append((OPT_BLOCK2, _uint((block_num << 4) | 6)))   # bloques de 1024 bytes
        pkt = build(CON, code, mid, token, opts, payload)
        for intento in range(self.retries):
            self.sock.sendto(pkt, self.addr)
            limite = _ms() + int(self.timeout * 1000) * (1 + intento)
            got_ack = False
            while _diff(limite, _ms()) > 0:
                try:
                    data, _ = self.sock.recvfrom(1300)
                except OSError:
                    break   # timeout
                m = parse(data)
                if m is None:
                    continue
                mtype, rcode, rmid, rtoken, ropts, rpayload = m
                if mtype == ACK and rmid == mid and rcode == 0:
                    got_ack = True              # ACK vacío: la respuesta llegará aparte
                    limite = _ms() + 3000
                    continue
                if rtoken != token:
                    continue
                if mtype == CON:                # respuesta separada: hay que confirmarla
                    self.sock.sendto(build(ACK, 0, rmid), self.addr)
                return rcode, ropts, rpayload
            if got_ack:
                break
        raise CoapError("sin respuesta de %s /%s" % (self.addr, path))

    # --- Peticiones sin bloquear: se mandan y la respuesta se recoge después ---
    def enviar_async(self, code, path, payload=b"", block_num=None, query=None):
        """Manda la petición y vuelve enseguida; la respuesta se recoge con recibir_async()."""
        if isinstance(payload, str):
            payload = payload.encode()
        mid = _next_mid()
        token = bytes((_rnd.getrandbits(8), _rnd.getrandbits(8)))
        opts = [(OPT_URI_PATH, p.encode()) for p in path.strip("/").split("/") if p]
        opts += self._firmar(code, path, payload) if query is None else query
        if block_num is not None:
            opts.append((OPT_BLOCK2, _uint((block_num << 4) | 6)))
        pkt = build(CON, code, mid, token, opts, payload)
        self._pend = [mid, token, pkt, _ms(), 0, False, path]
        self.sock.sendto(pkt, self.addr)

    def pendiente(self):
        return getattr(self, "_pend", None) is not None

    def recibir_async(self):
        """None mientras no haya respuesta; (código, opciones, payload) al llegar; CoapError si se agota."""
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
                if mtype == ACK and rmid == mid and rcode == 0:
                    pend[5] = got_ack = True
                    pend[3] = _ms()
                    continue
                if rtoken != token:
                    continue
                if mtype == CON:
                    self.sock.sendto(build(ACK, 0, rmid), self.addr)
                self._pend = None
                return rcode, ropts, rpayload
        finally:
            self.sock.settimeout(self.timeout)
        espera = 3000 if got_ack else int(self.timeout * 1000) * (1 + intento)
        if _diff(_ms(), t) > espera:
            if got_ack or intento + 1 >= self.retries:
                self._pend = None
                raise CoapError("sin respuesta de %s /%s" % (self.addr, path))
            pend[4] = intento + 1
            pend[3] = _ms()
            self.sock.sendto(pkt, self.addr)
        return None

    def get_async(self, path):
        """Empieza un GET (con todos sus bloques) sin bloquear; se avanza con get_paso()."""
        query = self._firmar(GET, path, b"")
        self._get = [path, [], query]
        self.enviar_async(GET, path, b"", None, query)

    def get_paso(self):
        """None mientras falte algo; el texto completo al terminar; CoapError si falla."""
        r = self.recibir_async()
        if r is None:
            return None
        code, opts, data = r
        path, partes, query = self._get
        if code != CONTENT:
            raise CoapError("GET /%s -> %d.%02d" % (path, code >> 5, code & 31))
        partes.append(data)
        b2 = _opt_uint(opts, OPT_BLOCK2)
        if b2 is not None and b2 & 0x08:                 # quedan bloques: se pide el siguiente
            if len(partes) >= 64:
                raise CoapError("recurso demasiado grande")
            self.enviar_async(GET, path, b"", (b2 >> 4) + 1, query)
            return None
        self._get = None
        return b"".join(partes).decode()

    def request(self, code, path, payload=b""):
        if isinstance(payload, str):
            payload = payload.encode()
        query = self._firmar(code, path, payload)
        rcode, opts, data = self._exchange(code, path, payload, None, query)
        b2 = _opt_uint(opts, OPT_BLOCK2)
        if b2 is None or not (b2 & 0x08):
            return rcode, data
        # Descarga por bloques (Block2)
        partes = [data]
        num = (b2 >> 4) + 1
        while True:
            rcode, opts, data = self._exchange(code, path, b"", num, query)
            partes.append(data)
            b2 = _opt_uint(opts, OPT_BLOCK2)
            if b2 is None or not (b2 & 0x08):
                break
            num = (b2 >> 4) + 1
            if num > 64:
                raise CoapError("recurso demasiado grande")
        return rcode, b"".join(partes)

    def get(self, path):
        code, data = self.request(GET, path)
        if code != CONTENT:
            raise CoapError("GET /%s -> %d.%02d" % (path, code >> 5, code & 31))
        return data.decode()

    def post(self, path, payload):
        code, data = self.request(POST, path, payload)
        if code >> 5 != 2:
            raise CoapError("POST /%s -> %d.%02d" % (path, code >> 5, code & 31))
        return data.decode()


class CoapServer:
    """Servidor CoAP mínimo y no bloqueante. handler(método, ruta, payload_str) -> (código, texto)"""

    def __init__(self, handler, port=5683, clave=""):
        self.handler = handler
        self.firmador = Firmador(clave) if clave else None
        self.ultimo_c = 0       # último contador aceptado del servidor
        self.rechazos = 0
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind(("0.0.0.0", port))
        self.sock.setblocking(False)

    def poll(self):
        """Atiende todos los mensajes pendientes. Devuelve cuántos ha atendido."""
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
                if mtype == CON:     # ping CoAP -> RST
                    self.sock.sendto(build(RST, 0, mid), addr)
                continue
            motivo = self._comprobar(code, opts, payload) if self.firmador else None
            if motivo:
                self.rechazos += 1
                print("[seguridad] Orden RECHAZADA de %s: %s" % (addr[0], motivo))
                rcode, texto = UNAUTHORIZED, motivo
            else:
                try:
                    rcode, texto = self.handler(code, path_of(opts), payload.decode())
                except Exception as e:
                    rcode, texto = 160, str(e)   # 5.00
            rtype = ACK if mtype == CON else NON
            rmid = mid if mtype == CON else _next_mid()
            self.sock.sendto(build(rtype, rcode, rmid, token, [], texto.encode()), addr)
            n += 1

    def _comprobar(self, code, opts, payload):
        """None si la orden viene firmada por el servidor; si no, el motivo del rechazo."""
        q = query_de(opts)
        if "h" not in q or "c" not in q:
            return "sin firma"
        try:
            c = int(q["c"])
        except ValueError:
            return "contador no valido"
        if not iguales(q["h"], self.firmador.firma(code, path_of(opts), q.get("s", ""), q["c"], payload)):
            return "firma incorrecta"
        if c <= self.ultimo_c:
            return "mensaje repetido"
        self.ultimo_c = c
        return None
