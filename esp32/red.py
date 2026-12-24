# Red: WiFi + CoAP con el servidor del PC. Sin hilos (no hay memoria para
# ellos con BLE + WiFi): el juego llama a paso() en cada fotograma y aquí
# solo se hace trabajo corto; las esperas de red tienen tiempos muy cortos.
#
#  - Cada ~2 s (o al momento si llega una orden) hace POST /estado con cómo va
#    la partida. El servidor contesta con su versión ("v=...").
#  - Si la versión cambió, descarga por CoAP la config y lo que haga falta
#    (nivel, enemigos, sprites, música, efectos) y lo deja en `pendiente`
#    para que el bucle del juego lo aplique en caliente.
#  - Además escucha en el puerto 5683 las órdenes del servidor (POST /orden).
import time
import gc
import coap_mini

SPRITES_MARIO = ("mario_quieto", "mario_andar_1", "mario_andar_2", "mario_andar_3", "mario_salto")


# ---------------------------------------------------------------
# Formatos de texto compartidos con el servidor
# ---------------------------------------------------------------
def parse_kv(texto, sep=";"):
    out = {}
    for parte in texto.replace("\n", sep).split(sep):
        i = parte.find("=")
        if i > 0:
            out[parte[:i].strip()] = parte[i + 1:].strip()
    return out


def _lista_notas(linea, notas):
    for tok in linea.split():
        i = tok.find(":")
        notas.append((int(tok[:i]), int(tok[i + 1:])))


def parse_notas(texto):
    """'L=3\n659:140 0:140 ...\nBL=1\nB=262:280 ...'
    -> (melodía, inicio_bucle, bajo, inicio_bucle_bajo)"""
    bucle = bucle_bajo = 0
    notas = []
    bajo = []
    for linea in texto.split("\n"):
        linea = linea.strip()
        if linea.startswith("BL="):
            bucle_bajo = int(linea[3:])
        elif linea.startswith("B="):
            _lista_notas(linea[2:], bajo)
        elif linea.startswith("L="):
            bucle = int(linea[2:])
        elif linea:
            _lista_notas(linea, notas)
    return notas, bucle, bajo, bucle_bajo


def parse_efectos(texto):
    out = {}
    for linea in texto.split("\n"):
        i = linea.find("=")
        if i > 0:
            out[linea[:i]] = parse_notas(linea[i + 1:])[0]
    return out


def parse_nivel(texto):
    kv = parse_kv(texto, "\n")
    n = {"modo": kv.get("modo", "h"), "esc": kv.get("esc", "")}
    if n["modo"] == "h":
        n["ancho"] = int(kv.get("ancho", 1280))
        n["meta"] = int(kv.get("meta", n["ancho"] - 64))
        plats = []
        for p in kv.get("plat", "").split(";"):
            if p:
                x, y, w = p.split(",")
                plats.append([int(x), int(y), int(w)])
        n["plat"] = plats
        n["huecos"] = _pares(kv.get("huecos", ""))
        n["mon"] = _pares(kv.get("mon", ""))
    else:
        n["vel"] = int(kv.get("vel", 3))
        a, b = kv.get("sep", "22,30").split(",")
        n["sep"] = (int(a), int(b))
        a, b = kv.get("anch", "28,48").split(",")
        n["anch"] = (int(a), int(b))
        n["prob"] = int(kv.get("prob", 30))
        n["movil"] = int(kv.get("movil", 0))
        n["monp"] = int(kv.get("monp", 0))
        n["rompe"] = int(kv.get("rompe", 0))
        n["muelle"] = int(kv.get("muelle", 0))
        n["meta"] = int(kv.get("meta", 0))
        n["acel"] = int(kv.get("acel", 0))
    return n


def _pares(texto):
    out = []
    for p in texto.split(";"):
        if p:
            a, b = p.split(",")
            out.append([int(a), int(b)])
    return out


def parse_enemigo(texto):
    kv = parse_kv(texto, "\n")
    return {"spr": [s for s in kv.get("spr", "").split(",") if s],
            "muerto": kv.get("muerto", ""),
            "vel": int(kv.get("vel", 1)),
            "pisable": kv.get("pisable", "1") == "1",
            "vuela": kv.get("vuela", "0") == "1",
            "caparazon": kv.get("caparazon", "0") == "1"}


def construir_paquete(cfg, nivel_txt, enemigos_txt, sprites_txt, musica_txt, efectos_txt):
    """Junta todo en el diccionario que aplica el juego."""
    return {
        "cfg": cfg,
        "nivel": parse_nivel(nivel_txt),
        "enemigos": dict((k, parse_enemigo(v)) for k, v in enemigos_txt.items()),
        "sprites": sprites_txt,                    # nombre -> "paleta;pixeles"
        "musica": parse_notas(musica_txt) if musica_txt is not None else None,
        "efectos": parse_efectos(efectos_txt) if efectos_txt is not None else None,
    }


# ---------------------------------------------------------------
# Hilo de red
# ---------------------------------------------------------------
class Red:
    def __init__(self, config):
        self.c = config
        self.pendiente = None        # paquete nuevo para el juego
        self.info = {}               # lo rellena el juego: nivel, vidas, puntos...
        self.avisar_ya = False       # el juego pide mandar el estado ya (p. ej. meta)
        self.wifi_ok = False
        self.servidor_ok = False
        self._orden = False
        self._token = None           # versión del servidor ya aplicada
        self._cache = {}             # sprites ya descargados
        self._datos = None
        self._ult = {}               # último nivel/música/efectos descargados
        self._carga = None           # descarga en curso (generador)
        self._ruta = None            # petición de la descarga en curso
        self._fallos = 0             # fallos seguidos (uno suelto no es "servidor caído")

    def iniciar(self):
        import network
        self._wlan = network.WLAN(network.STA_IF)
        self._wlan.active(True)
        try:
            # Sin ahorro de energía: con él, el ESP32 solo mira la radio cada ~100-300 ms
            # y cada respuesta CoAP llega con ese retraso (todo parece ir a cámara lenta)
            self._wlan.config(pm=self._wlan.PM_NONE)
        except Exception:
            pass
        self._cli = None
        self._srv = None
        self._t_wifi = None
        self._t_estado = time.ticks_add(time.ticks_ms(), -10000)
        self._intervalo = 2000

    def _revisar_wifi(self, now):
        """Conecta al WiFi sin bloquear. Devuelve True si hay conexión."""
        if self._wlan.isconnected():
            if not self.wifi_ok:
                self.wifi_ok = True
                print("[red] WiFi OK, IP del ESP32:", self._wlan.ifconfig()[0])
                self._cli = coap_mini.CoapClient(self.c.SERVIDOR_IP, self.c.SERVIDOR_PUERTO,
                                                 timeout=0.25, retries=3, clave=self.c.CLAVE)
                if self._srv is None:
                    self._srv = coap_mini.CoapServer(self._orden_recibida, self.c.PUERTO_ORDENES,
                                                     clave=self.c.CLAVE)
                print("[red] Seguridad:", "mensajes firmados con HMAC-SHA256" if self.c.CLAVE else "DESACTIVADA (CLAVE vacia)")
            return True
        if self.wifi_ok:
            print("[red] WiFi perdido")
        self.wifi_ok = self.servidor_ok = False
        if self._t_wifi is None or time.ticks_diff(now, self._t_wifi) > 15000:
            self._t_wifi = now
            print("[red] Conectando a WiFi '%s'..." % self.c.WIFI_SSID)
            try:
                self._wlan.disconnect()
            except Exception:
                pass
            try:
                self._wlan.connect(self.c.WIFI_SSID, self.c.WIFI_PASS)
            except OSError as e:
                print("[red] Error WiFi:", e)
        return False

    # --- Órdenes que llegan del servidor ---
    def _orden_recibida(self, code, ruta, payload):
        if ruta == "orden" and code == coap_mini.POST:
            self._orden = True
            return coap_mini.CHANGED, "ok"
        return coap_mini.NOT_FOUND, "no existe"

    def _texto_estado(self):
        i = self.info
        if self._srv is not None:
            i["sec"] = self._srv.rechazos      # órdenes falsas rechazadas
        return ";".join("%s=%s" % (k, i[k]) for k in i)

    # --- Descarga de recursos ---
    def _cargar(self, token):
        """Generador: va pidiendo (yield ruta) lo necesario, una petición cada vez, sin
        bloquear el juego. Solo da por buenos los cambios si todo llega bien."""
        cfg = parse_kv((yield "config"))
        datos = token.split(".")[0] + "." + cfg.get("d", "")
        if datos != self._datos:            # servidor reiniciado o JSON editados
            self._cache = {}
            ult = {}
        else:
            ult = dict(self._ult)
        nivel = cfg.get("nivel", "1")
        if ult.get("nivel") != nivel:
            ult["nivel"] = nivel
            ult["nivel_txt"] = (yield "nivel/" + nivel)
        enemigos = {}
        for nombre in cfg.get("enem", "").split(","):
            if nombre:
                if ("e:" + nombre) not in self._cache:
                    self._cache["e:" + nombre] = (yield "enemigo/" + nombre)
                enemigos[nombre] = self._cache["e:" + nombre]
        nombres = list(SPRITES_MARIO)
        for txt in enemigos.values():
            e = parse_enemigo(txt)
            nombres += e["spr"] + [e["muerto"]]
        sprites = {}
        for n in nombres:
            if n and n not in sprites:
                if n not in self._cache:
                    self._cache[n] = (yield "sprite/" + n)
                sprites[n] = self._cache[n]
        musica_txt = None
        if ult.get("mus") != cfg.get("mus"):
            musica_txt = (yield "musica/" + cfg.get("mus", "ninguna"))
            ult["mus"] = cfg.get("mus")
        efectos_txt = None
        if not ult.get("efectos"):
            efectos_txt = (yield "efectos")
            ult["efectos"] = True
        self.pendiente = construir_paquete(cfg, ult["nivel_txt"], enemigos, sprites, musica_txt, efectos_txt)
        self._ult = ult
        self._datos = datos
        self._token = token
        print("[red] Nueva configuración recibida:", cfg.get("v"))

    def paso(self):
        now = time.ticks_ms()
        try:
            if not self._revisar_wifi(now):
                return
            self._srv.poll()
            cli = self._cli
            if self._carga is not None:                    # descargando una configuración nueva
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
                cli.retries = 3 if self.servidor_ok else 1    # si el servidor no está, se pregunta rápido
                # El aviso no bloquea: se manda ahora y la respuesta se recoge en otro fotograma
                cli.enviar_async(coap_mini.POST, "estado", self._texto_estado())
                return
            r = cli.recibir_async()
            if r is None:
                return
            code, _, data = r
            if code == coap_mini.UNAUTHORIZED:
                raise coap_mini.CoapError("el servidor rechaza la firma: CLAVE distinta de la de seguridad.json")
            if code >> 5 != 2:
                raise coap_mini.CoapError("POST /estado -> %d.%02d" % (code >> 5, code & 31))
            resp = parse_kv(data.decode())
            if not self.servidor_ok:
                print("[red] Servidor CoAP encontrado en", self.c.SERVIDOR_IP)
            self.servidor_ok = True
            self._fallos = 0
            self._intervalo = 500
            token = resp.get("v")
            if token != self._token and self.pendiente is None:
                cli.retries = 3
                self._carga = self._cargar(token)          # empieza la descarga, petición a petición
                self._ruta = next(self._carga)
                cli.get_async(self._ruta)
        except Exception as e:     # servidor apagado, WiFi caído, paquete perdido...
            if self._cli is not None:
                self._cli._pend = None
            self._fallos += 1
            if self._fallos < 3 and self.servidor_ok:
                # Un fallo suelto (un paquete perdido en la WiFi): se reintenta enseguida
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
                print("[red] Sin respuesta del servidor:", e)
            self.servidor_ok = False
            self._intervalo = 2000
            self._t_estado = time.ticks_ms()
