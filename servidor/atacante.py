"""
Demo de seguridad: intenta atacar el sistema como lo haría alguien conectado a la misma WiFi.

  python atacante.py                      (ataca al servidor de este PC)
  python atacante.py --esp32 172.16.22.103   (además manda órdenes falsas al ESP32)

Pruébalo dos veces:
  1. Con el servidor arrancado con  --sin-seguridad  -> los ataques funcionan.
  2. Con el servidor normal                          -> todos se bloquean.

Ataques:
  1. Suplantar al ESP32: POST /estado sin firma con puntos falsos y "nivel completado".
  2. Firmar con una clave inventada.
  3. Repetir un mensaje válido capturado (ataque de repetición).
  4. Modificar un mensaje válido capturado.
  5. Mandar una orden falsa al ESP32 (si se indica --esp32).
  6. Usar la web sin contraseña y probar contraseñas por fuerza bruta.

Para los ataques 3 y 4 el script tiene que fabricar primero un mensaje "legítimo"
(como si lo hubiera capturado con Wireshark), así que lee la clave de seguridad.json.
Un atacante real lo capturaría de la red, pero lo que pasa después es lo mismo.
"""
import argparse
import json
import os
import random
import socket
import sys
import urllib.error
import urllib.request

BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(BASE, "..", "esp32"))
import coap_mini as C          # noqa: E402  (el mismo CoAP que usa el ESP32)
from seguridad import firma    # noqa: E402

resultados = []


def coap(ip, puerto, code, ruta, payload=b"", query=(), mid=None):
    """Manda una petición CoAP en crudo y devuelve el código de respuesta como texto."""
    opts = [(C.OPT_URI_PATH, p.encode()) for p in ruta.split("/")]
    opts += [(C.OPT_URI_QUERY, q.encode()) for q in query]
    token = bytes(random.getrandbits(8) for _ in range(2))
    pkt = C.build(C.CON, code, mid if mid is not None else random.getrandbits(16), token, opts, payload)
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.settimeout(1.5)
    try:
        s.sendto(pkt, (ip, puerto))
        while True:
            data, _ = s.recvfrom(1500)
            m = C.parse(data)
            if m and m[3] == token:
                rc, txt = m[1], m[5].decode(errors="ignore")
                return "%d.%02d" % (rc >> 5, rc & 31), txt
    except OSError:
        return "sin respuesta", ""
    finally:
        s.close()


def informe(nombre, codigo, detalle=""):
    bloqueado = codigo.startswith("4.") or codigo in ("401", "429", "sin respuesta")
    marca = "[BLOQUEADO]" if bloqueado else "[ACEPTADO ] <- vulnerable"
    print("  %-46s %-14s %s" % (nombre, codigo, marca))
    if detalle:
        print("  %-46s %s" % ("", detalle.replace("\n", " | ")[:70]))
    resultados.append(bloqueado)


def web(url, ruta, clave=None, cuerpo=None):
    req = urllib.request.Request(url + ruta, data=json.dumps(cuerpo or {}).encode(),
                                 headers={"Content-Type": "application/json", "X-Clave": clave or ""})
    try:
        with urllib.request.urlopen(req, timeout=3) as r:
            return str(r.status)
    except urllib.error.HTTPError as e:
        return str(e.code)
    except OSError:
        return "sin respuesta"


def main():
    p = argparse.ArgumentParser(description="Demo de ataques a Mario IoT")
    p.add_argument("--servidor", default=None, help="IP del servidor CoAP (por defecto la de este PC)")
    p.add_argument("--puerto", type=int, default=5683)
    p.add_argument("--esp32", default=None, help="IP del ESP32 para mandarle órdenes falsas")
    p.add_argument("--puerto-esp32", type=int, default=5683)
    p.add_argument("--web", default="http://localhost:8080")
    a = p.parse_args()

    if a.servidor is None:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.connect(("8.8.8.8", 80))
            a.servidor = s.getsockname()[0]
        except OSError:
            a.servidor = "127.0.0.1"
        finally:
            s.close()
    try:
        with open(os.path.join(BASE, "seguridad.json"), encoding="utf-8") as f:
            clave = json.load(f)["clave_coap"]
    except (OSError, ValueError, KeyError):
        clave = "mario-iot-2026"
    srv = (a.servidor, a.puerto)
    print("=" * 76)
    print(" Atacando a coap://%s:%d" % srv)
    print("=" * 76)

    print("\n1) Suplantar al ESP32 (mensaje sin firma)")
    cod, txt = coap(*srv, C.POST, "estado", b"nivel=1;vidas=3;punt=999999;fin=1000;ble=1")
    informe("POST /estado con 999999 puntos y nivel superado", cod, txt)

    print("\n2) Firmar con una clave inventada")
    q = ["s=hacker", "c=1", "h=" + firma("1234", C.POST, "estado", "hacker", 1, b"punt=999999")]
    cod, txt = coap(*srv, C.POST, "estado", b"punt=999999", q)
    informe("POST /estado firmado con la clave '1234'", cod, txt)

    print("\n3) Repetir un mensaje válido capturado")
    sesion = "%08x" % random.getrandbits(32)
    q = ["s=" + sesion, "c=1", "h=" + firma(clave, C.GET, "config", sesion, 1)]
    cod, txt = coap(*srv, C.GET, "config", b"", q)
    print("  (mensaje original del ESP32: GET /config -> %s)" % cod)
    cod, txt = coap(*srv, C.GET, "config", b"", q)
    informe("El mismo GET /config reenviado", cod, txt)

    print("\n4) Modificar un mensaje válido capturado")
    q = ["s=" + sesion, "c=2", "h=" + firma(clave, C.GET, "nivel/1", sesion, 2)]
    cod, txt = coap(*srv, C.GET, "nivel/3", b"", q)
    informe("GET /nivel/1 cambiado a /nivel/3", cod, txt)

    if a.esp32:
        print("\n5) Orden falsa al ESP32")
        cod, txt = coap(a.esp32, a.puerto_esp32, C.POST, "orden", b"v=hack")
        informe("POST /orden al ESP32 sin firma", cod, txt)
        q = ["s=srv", "c=99999999999999", "h=0123456789abcdef"]
        cod, txt = coap(a.esp32, a.puerto_esp32, C.POST, "orden", b"v=hack", q)
        informe("POST /orden al ESP32 con firma inventada", cod, txt)

    print("\n6) Web de control")
    informe("Cambiar el nivel sin contraseña", web(a.web, "/api/config", None, {"nivel": "3"}))
    codigos = [web(a.web, "/api/reiniciar", c) for c in ("1234", "admin1", "password", "mario", "qwerty", "000000")]
    informe("Fuerza bruta (6 contraseñas)", codigos[-1], "respuestas: " + " ".join(codigos))

    print("\n" + "=" * 76)
    print(" %d de %d ataques bloqueados" % (sum(resultados), len(resultados)))
    print("=" * 76)


if __name__ == "__main__":
    main()
