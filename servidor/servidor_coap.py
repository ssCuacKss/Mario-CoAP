"""
Servidor CoAP + interfaz web para Mario IoT.

- Guarda los sprites, niveles, enemigos y músicas (carpeta datos/).
- El ESP32 se los pide por CoAP (UDP 5683) y los aplica en caliente.
- Cuando cambias algo en la web, el servidor avisa al ESP32 con una orden
  CoAP (POST /orden) para que recargue al momento.
- La web (http://localhost:8080) permite elegir nivel, enemigos y música.

Uso:  pip install aiocoap
      python servidor_coap.py              (CoAP 5683, web 8080)
      python servidor_coap.py --web 8000   (otro puerto web)
      python servidor_coap.py --sin-seguridad   (para enseñar los ataques sin protección)
"""
import argparse
import asyncio
import json
import os
import socket
import sys
import threading
import time
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import aiocoap
import aiocoap.resource as resource
from aiocoap import Code, Message

from seguridad import Seguridad

# ---------------------------------------------------------------------------
# Consola con colores: cada etiqueta ([coap], [web], [seguridad]...) en su color
# ---------------------------------------------------------------------------
COLORES = {"[coap]": "36", "[web]": "34", "[juego]": "32", "[seguridad]": "1;31"}


class ConsolaColor:
    def __init__(self, salida):
        self.salida = salida

    def write(self, texto):
        for tag, c in COLORES.items():
            if texto.startswith(tag):
                texto = "\033[%sm%s\033[0m%s" % (c, tag, texto[len(tag):])
                if tag == "[seguridad]":
                    texto = texto.replace("RECHAZADO", "\033[1;37;41m RECHAZADO \033[0m")
                break
        return self.salida.write(texto)

    def __getattr__(self, nombre):
        return getattr(self.salida, nombre)


if sys.stdout.isatty() and not os.environ.get("NO_COLOR"):
    if os.name == "nt":
        os.system("")          # activa los colores ANSI en la consola de Windows
    sys.stdout = ConsolaColor(sys.stdout)

BASE = os.path.dirname(os.path.abspath(__file__))
DATOS = os.path.join(BASE, "datos")
WEB = os.path.join(BASE, "web")
CONFIG_GUARDADA = os.path.join(BASE, "config_actual.json")

ARRANQUE = int(time.time()) % 100000   # identifica esta ejecución del servidor

# Sprites que el ESP32 siempre necesita (Mario)
SPRITES_MARIO = ["mario_quieto", "mario_andar_1", "mario_andar_2", "mario_andar_3", "mario_salto"]

NOTA_BASE = {"C": 0, "D": 2, "E": 4, "F": 5, "G": 7, "A": 9, "B": 11}


def nota_a_frecuencia(nombre):
    """'A4' -> 440, 'GS4' / 'G#4' -> 415, 'R' -> 0"""
    nombre = nombre.strip().upper()
    if nombre in ("R", "SILENCE", "-", ""):
        return 0
    semitono = NOTA_BASE[nombre[0]]
    resto = nombre[1:]
    if resto[:1] in ("S", "#"):
        semitono += 1
        resto = resto[1:]
    elif resto[:1] == "B" and len(resto) > 1:
        semitono -= 1
        resto = resto[1:]
    octava = int(resto)
    midi = 12 * (octava + 1) + semitono
    return int(round(440 * 2 ** ((midi - 69) / 12)))


def compilar_notas(texto, unidad_ms):
    """'E5:1 R:2' -> [(659, 140), (0, 280)]"""
    out = []
    for token in texto.split():
        nota, _, dur = token.partition(":")
        ms = int(round(float(dur or 1) * unidad_ms))
        if ms > 0:
            out.append((nota_a_frecuencia(nota), ms))
    return out


def empaquetar_sprite(filas):
    """16 filas de 16 dígitos (0-4) -> 128 caracteres (2 píxeles por carácter)."""
    plano = [int(c) for fila in filas for c in fila]
    if len(plano) != 256:
        raise ValueError("el sprite debe ser 16x16")
    return "".join(chr(65 + plano[i] * 5 + plano[i + 1]) for i in range(0, 256, 2))


# ---------------------------------------------------------------------------
# Almacén de datos (se recarga solo si editas los JSON con el servidor en marcha)
# ---------------------------------------------------------------------------
class Almacen:
    ARCHIVOS = ("sprites", "enemigos", "niveles", "musica")

    def __init__(self):
        self.lock = threading.RLock()
        self.mtimes = {}
        self.version = 0
        self.datos = {}
        self.recargar_si_cambia(forzar=True)

    def recargar_si_cambia(self, forzar=False):
        with self.lock:
            cambios = False
            nuevos = {}
            for nombre in self.ARCHIVOS:
                ruta = os.path.join(DATOS, nombre + ".json")
                mt = os.path.getmtime(ruta)
                if forzar or self.mtimes.get(nombre) != mt:
                    try:
                        with open(ruta, encoding="utf-8") as f:
                            nuevos[nombre] = json.load(f)
                        self.mtimes[nombre] = mt
                        cambios = True
                    except (OSError, ValueError) as e:
                        print("[datos] No se pudo leer %s.json: %s (se mantiene la versión anterior)" % (nombre, e))
            if cambios:
                self.datos.update(nuevos)
                self.version += 1
                if not forzar:
                    print("[datos] Datos recargados (versión %d)" % self.version)
            return cambios

    # --- Catálogo para la web -------------------------------------------
    def catalogo(self):
        with self.lock:
            d = self.datos
            return {
                "niveles": {k: {**{c: x for c, x in v.items() if not c.startswith("_")},
                                "musica": v.get("musica"), "enemigos": v.get("enemigos", []),
                                "max_enemigos": v.get("max_enemigos", 2)}
                            for k, v in d["niveles"].items() if not k.startswith("_")},
                "enemigos": {k: {"nombre": v["nombre"], "sprite": v["sprites"][0]}
                             for k, v in d["enemigos"].items() if not k.startswith("_")},
                "musicas": {k: {"nombre": v["nombre"], "unidad_ms": v["unidad_ms"], "intro": v["intro"], "bucle": v["bucle"]}
                            for k, v in d["musica"]["pistas"].items()},
                "sprites": d["sprites"],
            }

    # --- Recursos en el formato compacto que entiende el ESP32 --------------
    def sprite(self, nombre):
        with self.lock:
            s = self.datos["sprites"][nombre]
            # paleta: hasta 4 colores hex separados por '.'; después ';' y los 128 caracteres
            return ".".join(s["paleta"][:4]) + ";" + empaquetar_sprite(s["pixeles"])

    def enemigo(self, nombre):
        with self.lock:
            e = self.datos["enemigos"][nombre]
            return "spr=%s\nmuerto=%s\nvel=%d\npisable=%d\nvuela=%d\ncaparazon=%d\n" % (
                ",".join(e["sprites"]), e["aplastado"], int(e["velocidad"]),
                1 if e["pisable"] else 0, 1 if e["vuela"] else 0, 1 if e.get("caparazon") else 0)

    def nivel(self, nid):
        with self.lock:
            n = self.datos["niveles"][nid]
            esc = n.get("escenario", {})
            lineas = ["modo=" + n["modo"]]
            info_cliente = {"modo": n["modo"], "nivel": nid}
            if n["modo"] == "h":
                lineas.append("ancho=%d" % n["ancho"])
                lineas.append("meta=%d" % n["meta"])
                lineas.append("plat=" + ";".join("%d,%d,%d" % tuple(p) for p in n.get("plataformas", [])))
                lineas.append("huecos=" + ";".join("%d,%d" % tuple(h) for h in n.get("huecos", [])))
                lineas.append("mon=" + ";".join("%d,%d" % tuple(m) for m in n.get("monedas", [])))
                info_cliente.update({"ancho": n["ancho"], "meta": n["meta"],
                                     "huecos": "|".join("%d-%d" % tuple(h) for h in n.get("huecos", []))})
            else:
                lineas.append("vel=%d" % n.get("velocidad", 3))
                lineas.append("sep=%d,%d" % tuple(n.get("separacion", [22, 30])))
                lineas.append("anch=%d,%d" % tuple(n.get("ancho_plataforma", [28, 48])))
                lineas.append("prob=%d" % n.get("prob_enemigo", 30))
                lineas.append("movil=%d" % n.get("prob_movil", 0))
                lineas.append("monp=%d" % n.get("prob_moneda", 0))
                lineas.append("rompe=%d" % n.get("prob_rompe", 0))
                lineas.append("muelle=%d" % n.get("prob_muelle", 0))
                lineas.append("meta=%d" % n.get("meta_altura", 0))
                lineas.append("acel=%d" % n.get("acelera_cada", 0))
            info_cliente.update(esc)
            # 'esc' se reenvía tal cual al cliente pygame por BLE
            lineas.append("esc=" + ";".join("%s:%s" % kv for kv in info_cliente.items()))
            return "\n".join(lineas) + "\n"

    def musica(self, nombre):
        with self.lock:
            p = self.datos["musica"]["pistas"][nombre]
            u = p["unidad_ms"]
            intro = compilar_notas(p["intro"], u)
            bucle = compilar_notas(p["bucle"], u)
            notas = intro + bucle
            # L = índice donde empieza el bucle
            out = "L=%d\n%s\n" % (len(intro), " ".join("%d:%d" % n for n in notas))
            if p.get("bajo_bucle"):
                b_intro = self._ajustar(compilar_notas(p.get("bajo_intro", ""), u), intro, nombre)
                b_bucle = self._ajustar(compilar_notas(p["bajo_bucle"], u), bucle, nombre)
                out += "BL=%d\nB=%s\n" % (len(b_intro), " ".join("%d:%d" % n for n in b_intro + b_bucle))
            return out

    @staticmethod
    def _ajustar(bajo, melodia, nombre):
        """El bajo tiene que durar lo mismo que la melodía para ir sincronizado."""
        falta = sum(ms for _, ms in melodia) - sum(ms for _, ms in bajo)
        if falta > 0:
            bajo = bajo + [(0, falta)]
        elif falta < 0:
            print("[datos] Aviso: el bajo de '%s' dura %d ms más que la melodía" % (nombre, -falta))
        return bajo

    def efectos(self):
        with self.lock:
            out = []
            for nombre, e in self.datos["musica"]["efectos"].items():
                notas = compilar_notas(e["notas"], e["unidad_ms"])
                out.append("%s=%s" % (nombre, " ".join("%d:%d" % n for n in notas)))
            return "\n".join(out) + "\n"

    def existe(self, tipo, nombre):
        with self.lock:
            if tipo == "musica":
                return nombre in self.datos["musica"]["pistas"]
            return nombre in self.datos[tipo] and not nombre.startswith("_")


# ---------------------------------------------------------------------------
# Estado: lo que se ha elegido en la web + lo que cuenta el ESP32
# ---------------------------------------------------------------------------
class Estado:
    def __init__(self, almacen):
        self.lock = threading.RLock()
        self.almacen = almacen
        self.config = {"nivel": "1", "enemigos": ["goomba", "tortuga"], "max_enemigos": 2,
                       "musica": "ninguna", "volumen": 50, "efectos": True, "auto_avance": True, "reinicios": 0}
        try:
            with open(CONFIG_GUARDADA, encoding="utf-8") as f:
                self.config.update(json.load(f))
        except (OSError, ValueError):
            pass
        self.version = 1
        self.esp32 = {"ip": None, "visto": 0, "datos": {}}
        self.ultimo_fin = None
        self.on_cambio = None   # callback para avisar al ESP32

    def payload_config(self):
        with self.lock:
            c = self.config
            return "v=%d;d=%d;nivel=%s;enem=%s;max=%d;mus=%s;vol=%d;sfx=%d;rst=%d" % (
                self.version, self.almacen.version, c["nivel"], ",".join(c["enemigos"]),
                c["max_enemigos"], c["musica"], c["volumen"], 1 if c.get("efectos", True) else 0, c["reinicios"])

    def version_total(self):
        # cambia si cambia la config, si se recargan los JSON o si se reinicia el servidor
        return "%d.%d.%d" % (ARRANQUE, self.version, self.almacen.version)

    def actualizar(self, cambios):
        with self.lock:
            c = dict(self.config)
            if "nivel" in cambios and self.almacen.existe("niveles", str(cambios["nivel"])):
                c["nivel"] = str(cambios["nivel"])
            if "enemigos" in cambios:
                c["enemigos"] = [e for e in cambios["enemigos"] if self.almacen.existe("enemigos", e)]
            if "max_enemigos" in cambios:
                c["max_enemigos"] = max(0, min(4, int(cambios["max_enemigos"])))
            if "musica" in cambios and self.almacen.existe("musica", cambios["musica"]):
                c["musica"] = cambios["musica"]
            if "volumen" in cambios:
                c["volumen"] = max(0, min(100, int(cambios["volumen"])))
            if "efectos" in cambios:
                c["efectos"] = bool(cambios["efectos"])
            if "auto_avance" in cambios:
                c["auto_avance"] = bool(cambios["auto_avance"])
            if cambios.get("reiniciar"):
                c["reinicios"] += 1
            if c == self.config:
                return False
            self.config = c
            self.version += 1
            try:
                with open(CONFIG_GUARDADA, "w", encoding="utf-8") as f:
                    json.dump(c, f, indent=1)
            except OSError:
                pass
        print("[web] Nueva configuración v%d: %s" % (self.version, self.payload_config()))
        if self.on_cambio:
            self.on_cambio()
        return True

    def recibir_estado_esp32(self, ip, datos):
        avanzar = None
        with self.lock:
            nuevo = self.esp32["ip"] != ip
            self.esp32 = {"ip": ip, "visto": time.time(), "datos": datos}
            # 'fin' es un contador de niveles completados: si sube, se acaba de completar uno
            fin = datos.get("fin")
            if fin is not None:
                try:
                    subio = self.ultimo_fin is not None and int(fin) > int(self.ultimo_fin)
                except ValueError:
                    subio = False
                self.ultimo_fin = fin
                if subio and self.config.get("auto_avance"):
                    niveles = sorted(k for k in self.almacen.datos["niveles"] if not k.startswith("_"))
                    actual = self.config["nivel"]
                    if actual in niveles and niveles.index(actual) + 1 < len(niveles):
                        avanzar = niveles[niveles.index(actual) + 1]
        if nuevo:
            print("[coap] ESP32 registrado desde %s" % ip)
        if avanzar:
            n = self.almacen.datos["niveles"][avanzar]
            print("[juego] Nivel completado -> pasando al nivel %s" % avanzar)
            # La música del nivel solo se pone si hay música activada (por defecto, sin música)
            musica = self.config["musica"] if self.config["musica"] == "ninguna" else n.get("musica", self.config["musica"])
            self.actualizar({"nivel": avanzar, "musica": musica,
                             "enemigos": n.get("enemigos", []), "max_enemigos": n.get("max_enemigos", 2)})

    def resumen(self):
        with self.lock:
            hace = time.time() - self.esp32["visto"] if self.esp32["visto"] else None
            return {"config": self.config, "version": self.version, "version_datos": self.almacen.version,
                    "esp32": {"ip": self.esp32["ip"], "hace_s": hace,
                              "conectado": hace is not None and hace < 8, "datos": self.esp32["datos"]}}


def parse_kv(texto, sep=";"):
    out = {}
    for parte in texto.replace("\n", sep).split(sep):
        k, igual, v = parte.partition("=")
        if igual:
            out[k.strip()] = v.strip()
    return out


# ---------------------------------------------------------------------------
# Recursos CoAP
# ---------------------------------------------------------------------------
def texto(payload, code=Code.CONTENT):
    return Message(code=code, payload=payload.encode(), content_format=0)


class RecursoConfig(resource.Resource):
    """GET /config -> configuración actual"""

    def __init__(self, estado):
        super().__init__()
        self.estado = estado

    async def render_get(self, request):
        return texto(self.estado.payload_config())


def ip_de(request):
    ip = request.remote.hostinfo.rsplit(":", 1)[0].strip("[]")
    return ip[7:] if ip.startswith("::ffff:") else ip


class Trafico:
    """Últimos mensajes CoAP, para enseñarlos en la web y en la consola."""

    def __init__(self):
        self.lock = threading.Lock()
        self.ultimos = deque(maxlen=40)
        self.marcas = deque(maxlen=2000)       # instantes de cada mensaje (para la gráfica)
        self.total = 0
        self.bytes = 0

    def apuntar(self, sentido, ip, metodo, ruta, codigo, nbytes, firmado):
        with self.lock:
            self.total += 1
            self.bytes += nbytes
            self.marcas.append(time.time())
            self.ultimos.append({"hora": time.strftime("%H:%M:%S"), "sentido": sentido, "ip": ip,
                                 "metodo": metodo, "ruta": ruta, "codigo": codigo,
                                 "bytes": nbytes, "firmado": firmado})

    def resumen(self):
        ahora = time.time()
        with self.lock:
            por_seg = [0] * 30
            for t in self.marcas:
                hace = int(ahora - t)
                if 0 <= hace < 30:
                    por_seg[29 - hace] += 1
            return {"ultimos": list(self.ultimos)[-12:][::-1], "por_segundo": por_seg,
                    "total": self.total, "bytes": self.bytes}


class SitioSeguro(resource.Site):
    """Antes de atender cualquier recurso comprueba la firma HMAC de la petición."""

    def __init__(self, seg, trafico):
        super().__init__()
        self.seg = seg
        self.trafico = trafico

    def rechazo(self, request):
        ruta = "/".join(request.opt.uri_path)
        if ruta == ".well-known/core":
            return None
        bloque = request.opt.block2.block_number if request.opt.block2 else 0
        motivo = self.seg.comprobar_coap(int(request.code), ruta, request.opt.uri_query, request.payload, bloque)
        if motivo:
            self.seg.alerta("CoAP %s /%s" % (ip_de(request), ruta), motivo)
            return Message(code=Code.UNAUTHORIZED, payload=motivo.encode())
        return None

    async def render(self, request):                  # aiocoap antiguo
        return self.rechazo(request) or await super().render(request)

    async def render_to_pipe(self, pipe):             # aiocoap 0.4.x
        req = pipe.request
        ruta = "/".join(req.opt.uri_path)
        if req.opt.block2 and req.opt.block2.block_number:
            ruta += " (bloque %d)" % req.opt.block2.block_number
        firmado = any(q.startswith("h=") for q in req.opt.uri_query)
        ip, metodo = ip_de(req), req.code.name
        original = pipe.add_response

        def apuntar_respuesta(resp, is_last=False):
            self.trafico.apuntar("in", ip, metodo, ruta, resp.code.dotted, len(req.payload) + len(resp.payload), firmado)
            return original(resp, is_last)

        pipe.add_response = apuntar_respuesta
        respuesta = self.rechazo(req)
        if respuesta is not None:
            pipe.add_response(respuesta, is_last=True)
            return
        return await super().render_to_pipe(pipe)


class RecursoEstado(resource.Resource):
    """POST /estado (el ESP32 cuenta cómo va y así el servidor aprende su IP).
    Respuesta: versión actual, para que el ESP32 sepa si tiene que recargar."""

    def __init__(self, estado, seg):
        super().__init__()
        self.estado = estado
        self.seg = seg

    async def render_post(self, request):
        ip = ip_de(request)
        datos = parse_kv(request.payload.decode(errors="ignore"))
        motivo = self.seg.validar_estado(datos) if self.seg.activa else None
        if motivo:
            self.seg.alerta("CoAP %s /estado" % ip, motivo)
            return Message(code=Code.BAD_REQUEST, payload=motivo.encode())
        self.estado.recibir_estado_esp32(ip, datos)
        return texto("v=" + self.estado.version_total(), Code.CHANGED)


class RecursoCatalogo(resource.Resource, resource.PathCapable):
    """GET /sprite/<n>, /enemigo/<n>, /nivel/<n>, /musica/<n>"""

    def __init__(self, almacen, tipo):
        super().__init__()
        self.almacen = almacen
        self.tipo = tipo

    async def render_get(self, request):
        ruta = request.opt.uri_path
        try:
            if len(ruta) != 1:
                raise KeyError
            nombre = ruta[0]
            if self.tipo == "sprite":
                return texto(self.almacen.sprite(nombre))
            if self.tipo == "enemigo":
                return texto(self.almacen.enemigo(nombre))
            if self.tipo == "nivel":
                return texto(self.almacen.nivel(nombre))
            if self.tipo == "musica":
                return texto(self.almacen.musica(nombre))
        except KeyError:
            pass
        return Message(code=Code.NOT_FOUND, payload=b"no existe")


class RecursoEfectos(resource.Resource):
    """GET /efectos -> todos los efectos de sonido"""

    def __init__(self, almacen):
        super().__init__()
        self.almacen = almacen

    async def render_get(self, request):
        return texto(self.almacen.efectos())


# ---------------------------------------------------------------------------
# Web (HTTP) para elegir nivel, enemigos y música
# ---------------------------------------------------------------------------
def crear_handler(estado, almacen, seg, trafico):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def _json(self, obj, code=200):
            data = json.dumps(obj).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)

        def _autorizado(self):
            """La API pide la contraseña de la web en la cabecera X-Clave."""
            code, motivo = seg.comprobar_web(self.client_address[0], self.headers.get("X-Clave", ""))
            if code != 200:
                self._json({"error": motivo, "login": True}, code)
                return False
            return True

        def do_GET(self):
            if self.path.startswith("/api/") and not self._autorizado():
                return
            if self.path in ("/", "/index.html"):
                with open(os.path.join(WEB, "index.html"), "rb") as f:
                    data = f.read()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
            elif self.path == "/api/estado":
                self._json({**estado.resumen(), "seguridad": seg.resumen(), "trafico": trafico.resumen()})
            elif self.path == "/api/catalogo":
                self._json(almacen.catalogo())
            else:
                self._json({"error": "no encontrado"}, 404)

        def do_POST(self):
            if not self._autorizado():
                return
            largo = int(self.headers.get("Content-Length", 0) or 0)
            if largo > 4096:
                return self._json({"error": "petición demasiado grande"}, 413)
            try:
                cuerpo = json.loads(self.rfile.read(largo) or b"{}")
                if not isinstance(cuerpo, dict):
                    raise ValueError
            except ValueError:
                return self._json({"error": "JSON no válido"}, 400)
            if self.path == "/api/config":
                try:
                    cambiado = estado.actualizar(cuerpo)
                except (TypeError, ValueError):
                    return self._json({"error": "valores no válidos"}, 400)
                self._json({"ok": True, "cambiado": cambiado, **estado.resumen()})
            elif self.path == "/api/reiniciar":
                estado.actualizar({"reiniciar": True})
                self._json({"ok": True, **estado.resumen()})
            else:
                self._json({"error": "no encontrado"}, 404)

    return Handler


def ip_local():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("8.8.8.8", 80))   # no envía nada, solo elige la interfaz de salida
        return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        s.close()


async def main(args):
    almacen = Almacen()
    estado = Estado(almacen)
    seg = Seguridad(activa=not args.sin_seguridad)
    trafico = Trafico()

    root = SitioSeguro(seg, trafico)
    root.add_resource([".well-known", "core"], resource.WKCResource(root.get_resources_as_linkheader))
    root.add_resource(["config"], RecursoConfig(estado))
    root.add_resource(["estado"], RecursoEstado(estado, seg))
    root.add_resource(["efectos"], RecursoEfectos(almacen))
    for tipo in ("sprite", "enemigo", "nivel", "musica"):
        root.add_resource([tipo], RecursoCatalogo(almacen, tipo))

    ip = ip_local()
    # En Linux con IPv6, aiocoap puede escuchar en todas las interfaces ("::").
    # Si no (Windows, macOS o sin IPv6), su transporte UDP sencillo necesita una IP
    # concreta: la de la red local, que es la que debe usar el ESP32.
    opciones = []
    if sys.platform == "linux" and not args.host:
        opciones.append((["udp6"], "::"))
    opciones.append((["simple6", "simplesocketserver"], args.host or ip))
    ctx = None
    for transportes, host in opciones:
        try:
            ctx = await aiocoap.Context.create_server_context(
                root, bind=(host, args.puerto), transports=transportes)
            break
        except Exception as e:   # aiocoap lanza sus propios tipos de error
            error = e
    if ctx is None:
        raise SystemExit("No se pudo abrir el puerto CoAP %d: %s" % (args.puerto, error))
    loop = asyncio.get_running_loop()

    async def avisar_esp32():
        ip = estado.esp32["ip"]
        if not ip:
            return
        payload = ("v=" + estado.version_total()).encode()
        datos = dict(code=Code.POST, uri="coap://%s:%d/orden" % (ip, args.puerto_esp32), payload=payload)
        if hasattr(aiocoap, "Unreliable"):        # aiocoap >= 0.4.17
            msg = Message(transport_tuning=aiocoap.Unreliable, **datos)
        else:
            msg = Message(mtype=aiocoap.NON, **datos)
        msg.opt.uri_query = tuple(seg.query_orden("orden", payload))   # orden firmada
        try:
            resp = await asyncio.wait_for(ctx.request(msg).response, 2)
            trafico.apuntar("out", ip, "POST", "orden", resp.code.dotted, len(payload) + len(resp.payload), True)
            print("[coap] Orden enviada al ESP32 (%s)" % ip)
        except Exception:
            # Si no llega, el ESP32 lo verá igualmente en su siguiente consulta (cada ~2 s)
            trafico.apuntar("out", ip, "POST", "orden", "sin respuesta", len(payload), True)
            print("[coap] El ESP32 no respondió a la orden; la recogerá en su próxima consulta")

    def on_cambio():
        asyncio.run_coroutine_threadsafe(avisar_esp32(), loop)

    estado.on_cambio = on_cambio

    httpd = ThreadingHTTPServer(("0.0.0.0", args.web), crear_handler(estado, almacen, seg, trafico))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()

    print("=" * 60)
    print(" Servidor CoAP de Mario IoT")
    print("   CoAP : coap://%s:%d   (pon SERVIDOR_IP = \"%s\" en config.py del ESP32)" % (ip, args.puerto, ip))
    print("   Web  : http://localhost:%d   (contraseña en seguridad.json)" % args.web)
    if seg.activa:
        print("   Seguridad: CoAP firmado con HMAC-SHA256, anti-repetición y web con contraseña")
    else:
        print("   Seguridad: DESACTIVADA (--sin-seguridad). Cualquiera en la red puede mandar órdenes")
    print("=" * 60)

    # Vigila los JSON: si los editas, el ESP32 recarga solo
    while True:
        await asyncio.sleep(1)
        if almacen.recargar_si_cambia():
            on_cambio()


if __name__ == "__main__":
    p = argparse.ArgumentParser(description="Servidor CoAP de Mario IoT")
    p.add_argument("--host", default=None, help="IP donde escucha CoAP (por defecto la de tu red local)")
    p.add_argument("--puerto", type=int, default=5683, help="puerto CoAP (por defecto 5683)")
    p.add_argument("--puerto-esp32", type=int, default=5683, help="puerto CoAP del ESP32 para las órdenes")
    p.add_argument("--web", type=int, default=8080, help="puerto de la web (por defecto 8080)")
    p.add_argument("--sin-seguridad", action="store_true",
                   help="desactiva firmas y contraseña (solo para enseñar los ataques)")
    try:
        asyncio.run(main(p.parse_args()))
    except KeyboardInterrupt:
        pass
