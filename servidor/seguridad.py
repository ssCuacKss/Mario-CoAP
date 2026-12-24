"""
Seguridad de Mario IoT (lado del servidor).

1. CoAP firmado con HMAC-SHA256 y clave compartida con el ESP32.
   Cada petición lleva en la Uri-Query:  s=<sesión>  c=<contador>  h=<firma>
       firma = HMAC-SHA256(clave, "método|ruta|s|c|" + payload)  (8 primeros bytes, hex)
   - Sin la clave no se puede crear una firma válida  -> nadie puede suplantar al ESP32.
   - Si se cambia un solo byte, la firma ya no coincide -> integridad.
   - El contador de cada sesión solo puede subir       -> un mensaje capturado y
     reenviado (ataque de repetición) se rechaza.
2. La web pide contraseña para usar la API. Tras 5 fallos seguidos, esa IP queda
   bloqueada 30 s (contra ataques de fuerza bruta).
3. Validación de lo que llega: tamaño máximo, claves conocidas y valores numéricos.

Las claves están en seguridad.json (se crea al arrancar si no existe).
"""
import hashlib
import hmac
import json
import os
import threading
import time

BASE = os.path.dirname(os.path.abspath(__file__))
ARCHIVO = os.path.join(BASE, "seguridad.json")
POR_DEFECTO = {
    "clave_coap": "mario-iot-2026",
    "clave_web": "admin",
    "_ayuda": "clave_coap tiene que ser igual que CLAVE en el main.py del ESP32. "
              "clave_web es la contraseña de la página de control. Cámbialas las dos.",
}

# Lo que el ESP32 puede contar en POST /estado: clave -> longitud máxima del valor
CAMPOS_ESTADO = {"nivel": 8, "vidas": 2, "punt": 7, "ble": 1, "fin": 6, "mon": 6,
                 "ver": 8, "mem": 7, "sec": 6, "x": 5, "alt": 4}
MAX_PAYLOAD = 256


def firma(clave, code, ruta, sesion, contador, payload=b""):
    msg = ("%d|%s|%s|%s|" % (code, ruta, sesion, contador)).encode() + payload
    return hmac.new(clave.encode(), msg, hashlib.sha256).hexdigest()[:16]


class Seguridad:
    def __init__(self, activa=True):
        self.activa = activa
        self.lock = threading.Lock()
        conf = dict(POR_DEFECTO)
        try:
            with open(ARCHIVO, encoding="utf-8") as f:
                conf.update(json.load(f))
        except (OSError, ValueError):
            try:
                with open(ARCHIVO, "w", encoding="utf-8") as f:
                    json.dump(POR_DEFECTO, f, indent=2, ensure_ascii=False)
            except OSError:
                pass
        self.clave_coap = conf["clave_coap"]
        self.clave_web = conf["clave_web"]
        self.sesiones = {}          # sesión del ESP32 -> último contador aceptado
        self.fallos_web = {}        # ip -> (fallos seguidos, bloqueado_hasta)
        self.eventos = []           # últimos rechazos, para la web
        self.rechazos = 0
        self.contador_ordenes = int(time.time() * 1000)

    # --- Registro de ataques ---------------------------------------------
    def alerta(self, origen, motivo):
        with self.lock:
            self.rechazos += 1
            self.eventos.insert(0, {"hora": time.strftime("%H:%M:%S"), "origen": origen, "motivo": motivo})
            del self.eventos[12:]
        print("[seguridad] RECHAZADO %s: %s" % (origen, motivo))

    def resumen(self):
        with self.lock:
            return {"activa": self.activa, "rechazos": self.rechazos, "eventos": list(self.eventos)}

    # --- CoAP --------------------------------------------------------------
    def comprobar_coap(self, code, ruta, query, payload, bloque=0):
        """None si la petición es válida; si no, el motivo del rechazo.
        bloque > 0: es la continuación (Block2) de una descarga ya firmada, que reutiliza
        la firma y el contador de su primer bloque."""
        if not self.activa:
            return None
        if len(payload) > MAX_PAYLOAD:
            return "mensaje demasiado grande"
        q = {}
        for parte in query:
            k, _, v = parte.partition("=")
            q[k] = v
        if not all(k in q for k in ("s", "c", "h")):
            return "sin firma"
        try:
            c = int(q["c"])
        except ValueError:
            return "contador no válido"
        esperada = firma(self.clave_coap, code, ruta, q["s"], q["c"], payload)
        if not hmac.compare_digest(q["h"], esperada):
            return "firma incorrecta (clave equivocada o mensaje modificado)"
        with self.lock:
            ultimo = self.sesiones.get(q["s"], 0)
            if c < ultimo or (c == ultimo and not bloque):
                return "mensaje repetido (ataque de repetición)"
            self.sesiones[q["s"]] = c
            if len(self.sesiones) > 50:                  # olvida las sesiones más viejas
                for s in list(self.sesiones)[:10]:
                    del self.sesiones[s]
        return None

    def query_orden(self, ruta, payload):
        """Uri-Query firmada para las órdenes que el servidor manda al ESP32.
        Se firman siempre (también con --sin-seguridad) para que el ESP32 las acepte."""
        with self.lock:
            self.contador_ordenes = max(self.contador_ordenes + 1, int(time.time() * 1000))
            c = self.contador_ordenes
        h = firma(self.clave_coap, 2, ruta, "srv", c, payload)
        return ["s=srv", "c=%d" % c, "h=" + h]

    @staticmethod
    def validar_estado(datos):
        """Comprueba lo que manda el ESP32 en /estado. None si está bien."""
        for k, v in datos.items():
            if k not in CAMPOS_ESTADO:
                return "campo desconocido en /estado: %r" % k[:20]
            if len(v) > CAMPOS_ESTADO[k] or (k != "nivel" and not v.lstrip("-").isdigit()):
                return "valor no válido en /estado: %s=%r" % (k, v[:20])
        return None

    # --- Web ---------------------------------------------------------------
    def comprobar_web(self, ip, clave):
        """-> (código HTTP, motivo). 200 si la contraseña es correcta."""
        if not self.activa:
            return 200, None
        ahora = time.time()
        with self.lock:
            fallos, hasta = self.fallos_web.get(ip, (0, 0))
            if hasta > ahora:
                return 429, "demasiados intentos, espera %d s" % (hasta - ahora + 1)
        if clave and hmac.compare_digest(clave.encode(), self.clave_web.encode()):
            with self.lock:
                self.fallos_web.pop(ip, None)
            return 200, None
        if not clave:
            return 401, "falta la contraseña"
        with self.lock:
            fallos += 1
            hasta = ahora + 30 if fallos >= 5 else 0
            self.fallos_web[ip] = (0 if hasta else fallos, hasta)
        self.alerta("web " + ip, "contraseña incorrecta" + (" (bloqueado 30 s)" if hasta else ""))
        return 401, "contraseña incorrecta"
