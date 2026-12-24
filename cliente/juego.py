"""
Cliente pygame de Mario IoT.

El ESP32 hace todo (lógica, física, enemigos, scroll, sonido) y manda por BLE:
  K,<id>,<paleta>;<píxeles>   sprite (paleta: colores hex separados por '.')
  E,clave:valor;...           escenario del nivel (modo h/v, colores, ancho, meta)
  F,x:y:w:t/...               plataformas (t: 0 normal, 1 meta, 2 móvil, 3 frágil, 4 muelle, 5 rompiéndose)
  C,x:y/x:y...                monedas (centro)
  P,camx,camy,mx,my,spr,flip,inv,vidas,puntos,msg,monedas;spr:x:y:flip/...;i:x/...
                              estado (enemigos y posición x de las plataformas móviles)
Al conectarse, este cliente escribe "SYNC" para que el ESP32 le mande todo.

Uso:  pip install pygame bleak
      python juego.py
"""
import asyncio
import sys
import threading
import time

import pygame
from bleak import BleakClient, BleakScanner

DEVICE_NAME = "ESP32-Mario"
NUS_TX = "6E400003-B5A3-F393-E0A9-E50E24DCCA9E"   # notificaciones ESP32 -> PC
NUS_RX = "6E400002-B5A3-F393-E0A9-E50E24DCCA9E"   # escritura PC -> ESP32

RES = (160, 144)
SCALE = 4
SUELO = 120
MAX_LIVES = 3

# ---------------------------------------------------------------
# Estado compartido entre el hilo BLE y pygame
# ---------------------------------------------------------------
lock = threading.Lock()
state = {
    "conectado": False,
    "sprites": {},          # id -> (paleta[list of rgb], pixeles[256])
    "sprites_ver": 0,
    "esc": {"modo": "h"},
    "plats": [],
    "monedas": [],
    "p": None,              # último estado de la partida
    "buf": [],              # estados recibidos, para dibujarlos suavizados (ver Suavizado)
}
pedir_sync = threading.Event()
stop_event = threading.Event()
rx_buffer = bytearray()


def hex_rgb(h, defecto=(0, 0, 0)):
    try:
        return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16))
    except (ValueError, TypeError, IndexError):
        return defecto


def unpack_sprite(text):
    """128 caracteres -> 256 píxeles (2 por carácter)"""
    pixels = []
    for ch in text:
        v = ord(ch) - 65
        pixels.append(v // 5)
        pixels.append(v % 5)
    return pixels


def parse_line(line):
    try:
        tipo, _, datos = line.partition(",")
        if tipo == "K":
            sid, _, resto = datos.partition(",")
            pal, _, pix = resto.partition(";")
            if len(pix) != 128:
                return
            paleta = [hex_rgb(c) for c in pal.split(".")]
            with lock:
                state["sprites"][int(sid)] = (paleta, unpack_sprite(pix))
                state["sprites_ver"] += 1
        elif tipo == "E":
            esc = {}
            for parte in datos.split(";"):
                k, _, v = parte.partition(":")
                if k:
                    esc[k] = v
            huecos = []
            for h in esc.get("huecos", "").split("|"):
                if "-" in h:
                    gx, gw = h.split("-")
                    huecos.append((int(gx), int(gw)))
            esc["_huecos"] = huecos
            with lock:
                state["esc"] = esc
        elif tipo == "F":
            plats = []
            for p in datos.split("/"):
                if p:
                    v = [int(n) for n in p.split(":")]
                    plats.append(v + [0] * (4 - len(v)))
            with lock:
                state["plats"] = plats
        elif tipo == "C":
            monedas = [tuple(int(n) for n in m.split(":")) for m in datos.split("/") if m]
            with lock:
                state["monedas"] = monedas
        elif tipo == "P":
            secciones = datos.split(";")
            v = [int(n) for n in secciones[0].split(",")]
            if len(v) == 10:
                v.append(0)
            if len(v) != 11:
                return
            enemigos = []
            if len(secciones) > 1:
                for e in secciones[1].split("/"):
                    if e:
                        enemigos.append(tuple(int(n) for n in e.split(":")))
            p = dict(zip(("camx", "camy", "mx", "my", "spr", "flip", "inv", "vidas", "puntos", "msg", "monedas"), v))
            p["enem"] = enemigos
            movs = []
            if len(secciones) > 2:
                for m in secciones[2].split("/"):
                    if m:
                        i, x = m.split(":")
                        movs.append((int(i), int(x)))
            p["movs"] = movs
            with lock:
                # Cada estado recuerda la lista de plataformas a la que se refieren sus índices
                # (en la torre la lista cambia a menudo y los índices se desplazan)
                p["plats"] = state["plats"]
                state["p"] = p
                buf = state["buf"]
                buf.append(p)
                if len(buf) > 12:
                    del buf[0]
                faltan = p["spr"] not in state["sprites"] or any(e[0] not in state["sprites"] for e in enemigos)
            if faltan:
                pedir_sync.set()      # nos hemos perdido sprites: se piden otra vez
    except ValueError:
        pass


def on_notify(_sender, data):
    global rx_buffer
    rx_buffer.extend(data)
    while b"\n" in rx_buffer:
        line, _sep, rest = bytes(rx_buffer).partition(b"\n")
        rx_buffer = bytearray(rest)
        parse_line(line.decode(errors="ignore").strip())


async def ble_main():
    while not stop_event.is_set():
        print(f"Buscando {DEVICE_NAME}...")
        device = await BleakScanner.find_device_by_name(DEVICE_NAME, timeout=10)
        if device is None:
            continue
        try:
            async with BleakClient(device) as client:
                print("Conectado por Bluetooth")
                rx_buffer.clear()
                await client.start_notify(NUS_TX, on_notify)
                with lock:
                    state["conectado"] = True
                pedir_sync.set()
                ultimo_sync = 0
                while client.is_connected and not stop_event.is_set():
                    if pedir_sync.is_set() and time.time() - ultimo_sync > 2:
                        pedir_sync.clear()
                        ultimo_sync = time.time()
                        await client.write_gatt_char(NUS_RX, b"SYNC\n", response=False)
                    await asyncio.sleep(0.1)
            print("Desconectado")
        except Exception as e:
            print(f"Error BLE: {e}")
            await asyncio.sleep(1)
        finally:
            with lock:
                state["conectado"] = False


threading.Thread(target=lambda: asyncio.run(ble_main()), daemon=True).start()

# ---------------------------------------------------------------
# Pygame
# ---------------------------------------------------------------
pygame.init()
screen = pygame.display.set_mode((RES[0] * SCALE, RES[1] * SCALE))
pygame.display.set_caption("Mario IoT - ESP32 BLE")
canvas = pygame.Surface(RES)
clock = pygame.time.Clock()

# ---------------------------------------------------------------
# Suavizado: el ESP32 manda 20 estados por segundo, pero por Bluetooth llegan
# a trompicones (a veces dos juntos, a veces ninguno en 80 ms). Se guardan en un
# búfer y se dibujan con ~2 estados de retraso, interpolando posiciones a 60 FPS.
# Si el búfer crece o se vacía, la reproducción se acelera o frena un poco.
# ---------------------------------------------------------------
PASO_MS = 50.0       # un estado del ESP32 cada 50 ms (20 FPS)
OBJETIVO = 2.0       # estados de margen en el búfer
reproduccion = 0.0   # posición dentro del búfer (0 = primer estado)


def lerp_int(a, b, f):
    return int(round(a + (b - a) * f))


def interpolar(a, b, f):
    """Mezcla dos estados. Lo que no son posiciones se toma del más cercano."""
    base = b if f >= 0.5 else a
    p = dict(base)
    salto = abs(b["mx"] - a["mx"]) > 24 or abs(b["my"] - a["my"]) > 24   # reaparece: sin mezclar
    if not salto and a["msg"] == b["msg"]:
        for k in ("camx", "camy", "mx", "my"):
            p[k] = lerp_int(a[k], b[k], f)
    if len(a["enem"]) == len(b["enem"]):
        enem = []
        for ea, eb in zip(a["enem"], b["enem"]):
            if abs(ea[1] - eb[1]) < 24 and abs(ea[2] - eb[2]) < 24:
                eb = (eb if f >= 0.5 else ea)[0], lerp_int(ea[1], eb[1], f), lerp_int(ea[2], eb[2], f), \
                     (eb if f >= 0.5 else ea)[3]
            enem.append(eb)
        p["enem"] = enem
    p["plats"] = b["plats"]
    if a["plats"] is b["plats"]:
        ma = dict(a["movs"])
        p["movs"] = [(i, lerp_int(ma[i], x, f) if i in ma and abs(ma[i] - x) < 24 else x) for i, x in b["movs"]]
    else:
        p["movs"] = b["movs"]
    return p


def estado_suave(buf, dt_ms):
    """Avanza la reproducción y devuelve el estado a dibujar (o None)."""
    global reproduccion
    if not buf:
        return None
    margen = len(buf) - 1 - reproduccion
    velocidad = 1.0
    if margen > OBJETIVO + 1.5:
        velocidad = 1.25 if margen < 6 else 3.0      # vamos con retraso: se acelera
    elif margen < OBJETIVO - 1:
        velocidad = 0.85                             # casi sin estados: se frena
    reproduccion += dt_ms / PASO_MS * velocidad
    reproduccion = min(reproduccion, len(buf) - 1.0)
    while reproduccion >= 1.0 and len(buf) > 2:      # descarta los ya reproducidos
        del buf[0]
        reproduccion -= 1.0
    i = int(reproduccion)
    if i + 1 >= len(buf):
        return buf[-1]
    return interpolar(buf[i], buf[i + 1], reproduccion - i)


cache_surf = {}      # (id, flip) -> Surface
cache_ver = -1


def surf_sprite(sprites, sid, flip):
    """Convierte el sprite en una Surface (con transparencia) y la guarda en caché."""
    key = (sid, flip)
    s = cache_surf.get(key)
    if s is None and sid in sprites:
        paleta, pixels = sprites[sid]
        s = pygame.Surface((16, 16), pygame.SRCALPHA)
        for i, c in enumerate(pixels):
            if c and c <= len(paleta):
                s.set_at((i % 16, i // 16), paleta[c - 1])
        if flip:
            s = pygame.transform.flip(s, True, False)
        cache_surf[key] = s
    return s


def col(esc, clave, defecto):
    return hex_rgb(esc.get(clave), defecto)


# --- Optimización: los ladrillos y bloques se dibujan una vez y luego solo se copian ---
_tiles = {}


def tile_ladrillo(base, brillo):
    key = ("L", base, brillo)
    t = _tiles.get(key)
    if t is None:
        t = pygame.Surface((16, 12))
        sombra = (0, 0, 0)
        t.fill(base)
        pygame.draw.line(t, brillo, (0, 0), (14, 0))
        pygame.draw.line(t, brillo, (0, 0), (0, 10))
        pygame.draw.rect(t, sombra, (0, 0, 16, 12), 1)
        pygame.draw.line(t, sombra, (8, 0), (8, 6))
        pygame.draw.line(t, sombra, (1, 6), (15, 6))
        pygame.draw.line(t, sombra, (4, 6), (4, 11))
        _tiles[key] = t
    return t


def tile_bloque(base, brillo):
    key = ("B", base, brillo)
    t = _tiles.get(key)
    if t is None:
        t = pygame.Surface((8, 8))
        t.fill(base)
        pygame.draw.line(t, brillo, (0, 0), (6, 0))
        pygame.draw.line(t, brillo, (0, 0), (0, 6))
        pygame.draw.rect(t, (0, 0, 0), (0, 0, 8, 8), 1)
        _tiles[key] = t
    return t


def draw_ladrillos(surface, x0, y0, ancho, alto, base, brillo):
    t = tile_ladrillo(base, brillo)
    for x in range(x0, x0 + ancho, 16):
        for y in range(y0, y0 + alto, 12):
            surface.blit(t, (x, y))


def draw_ground_h(surface, camx, suelo, brillo, huecos):
    """Suelo del nivel lateral; los huecos se tapan después con el color del cielo."""
    t = tile_ladrillo(suelo, brillo)
    for x in range(-(camx % 16), RES[0], 16):
        for y in range(SUELO, RES[1], 12):
            surface.blit(t, (x, y))
    for gx, gw in huecos:                               # los huecos se "pintan" de cielo
        sx = gx - camx
        if sx + gw >= 0 and sx < RES[0]:
            surface.fill(_cielo_actual[0], (sx, SUELO, gw, RES[1] - SUELO))


_cielo_actual = [(0, 0, 0)]


def draw_plataforma(surface, x, y, w, t, base, brillo):
    if t == 1:                                           # meta: dorada con bandera
        oro, oro2 = (248, 184, 0), (255, 240, 120)
        bt = tile_bloque(oro, oro2)
        for bx in range(x, x + w, 8):
            surface.blit(bt, (bx, y))
        fx = x + w // 2
        pygame.draw.rect(surface, (230, 230, 230), (fx, y - 28, 2, 28))
        pygame.draw.polygon(surface, (228, 0, 43), [(fx + 2, y - 28), (fx + 14, y - 23), (fx + 2, y - 18)])
        return
    if t == 2:                                           # móvil: más clara y con flechas
        base, brillo = brillo, (255, 255, 255)
    elif t in (3, 5):                                    # frágil: piedra gris con grietas
        base, brillo = (150, 150, 165), (215, 215, 230)
        if t == 5:                                       # rompiéndose: tiembla
            x += (pygame.time.get_ticks() // 40) % 3 - 1
    bt = tile_bloque(base, brillo)
    for bx in range(x, x + w - 7, 8):
        surface.blit(bt, (bx, y))
    resto = w % 8
    if resto:
        surface.blit(bt, (x + w - resto, y), (0, 0, resto, 8))
    if t == 2:
        pygame.draw.line(surface, (0, 0, 0), (x + 2, y + 4), (x + 4, y + 2))
        pygame.draw.line(surface, (0, 0, 0), (x + 2, y + 4), (x + 4, y + 6))
        pygame.draw.line(surface, (0, 0, 0), (x + w - 3, y + 4), (x + w - 5, y + 2))
        pygame.draw.line(surface, (0, 0, 0), (x + w - 3, y + 4), (x + w - 5, y + 6))
    elif t in (3, 5):
        oscuro = (50, 50, 60)
        for gx in range(x + 5, x + w - 3, 11):
            pygame.draw.lines(surface, oscuro, False, [(gx, y), (gx + 2, y + 3), (gx, y + 5), (gx + 2, y + 7)])
            if t == 5:
                pygame.draw.line(surface, oscuro, (gx + 2, y + 3), (gx + 6, y + 2))
    elif t == 4:                                         # muelle encima, en el centro
        mx = x + w // 2 - 4
        for i in range(3):
            pygame.draw.line(surface, (200, 200, 210), (mx + 1, y - 2 - i * 2), (mx + 6, y - 3 - i * 2))
        pygame.draw.rect(surface, (228, 0, 43), (mx, y - 8, 8, 2))


def draw_moneda(surface, cx, cy, fase):
    ancho = (6, 4, 2, 4)[fase]
    r = pygame.Rect(cx - ancho // 2, cy - 4, ancho, 8)
    pygame.draw.ellipse(surface, (252, 188, 0), r)
    pygame.draw.ellipse(surface, (120, 70, 0), r, 1)
    if ancho >= 4:
        pygame.draw.line(surface, (255, 248, 160), (cx, cy - 2), (cx, cy + 1))


def draw_escenario_h(surface, esc, camx, plats):
    """Nivel con scroll lateral y parallax"""
    cielo = col(esc, "cielo", (92, 148, 252))
    _cielo_actual[0] = cielo
    surface.fill(cielo)
    nubes = col(esc, "nubes", (255, 255, 255))
    colinas = col(esc, "colinas", (0, 168, 0))
    contorno = col(esc, "contorno", (0, 88, 0))
    arbustos = col(esc, "arbustos", (184, 248, 24))
    suelo = col(esc, "suelo", (200, 76, 12))
    brillo = col(esc, "brillo", (252, 188, 176))
    plat = col(esc, "plataforma", suelo)

    cloud_scroll = int(camx * 0.3)
    for base_x, y, width in [(20, 22, 24), (95, 14, 32), (160, 28, 20)]:
        cx = (base_x - cloud_scroll) % 220 - 40
        pygame.draw.rect(surface, nubes, (cx + 4, y, width - 8, 12))
        pygame.draw.rect(surface, nubes, (cx, y + 3, width, 7))

    hill_scroll = int(camx * 0.5)
    for base_x, w, h in [(10, 48, 26), (110, 32, 16)]:
        hx = (base_x - hill_scroll) % 200 - 40
        pts = [(hx, SUELO), (hx + w // 2, SUELO - h), (hx + w, SUELO)]
        pygame.draw.polygon(surface, colinas, pts)
        pygame.draw.polygon(surface, contorno, pts, 1)

    for base_x, w in [(55, 22), (140, 30)]:
        bx = (base_x - camx) % 200 - 30
        pygame.draw.rect(surface, arbustos, (bx + 2, SUELO - 7, w - 4, 7))
        pygame.draw.rect(surface, arbustos, (bx, SUELO - 5, w, 5))

    # Meta (bandera)
    try:
        meta = int(esc.get("meta", -1000)) - camx
    except ValueError:
        meta = -1000
    if -16 < meta < RES[0] + 16:
        pygame.draw.rect(surface, (230, 230, 230), (meta + 7, 24, 2, SUELO - 24))
        pygame.draw.circle(surface, (0, 168, 0), (meta + 8, 23), 3)
        pygame.draw.polygon(surface, (255, 255, 255), [(meta + 7, 28), (meta - 5, 34), (meta + 7, 40)])
        pygame.draw.rect(surface, (120, 60, 20), (meta + 2, SUELO - 8, 12, 8))

    for x, y, w, t in plats:
        if x - camx + w >= 0 and x - camx < RES[0]:
            draw_plataforma(surface, x - camx, y, w, t, plat, brillo)

    draw_ground_h(surface, camx, suelo, brillo, esc.get("_huecos", ()))


def draw_escenario_v(surface, esc, camy, plats):
    """Nivel vertical: la cámara sube y aparecen plataformas"""
    surface.fill(col(esc, "cielo", (32, 48, 96)))
    nubes = col(esc, "nubes", (224, 232, 255))
    colinas = col(esc, "colinas", (48, 72, 144))
    suelo = col(esc, "suelo", (140, 90, 43))
    brillo = col(esc, "brillo", (216, 160, 96))
    plat = col(esc, "plataforma", (0, 168, 0))
    hierba = col(esc, "arbustos", (128, 208, 16))

    # Estrellas y nubes lejanas con parallax vertical
    for i in range(14):
        sx = (i * 53 + 11) % RES[0]
        sy = (i * 37 - camy // 4) % (RES[1] + 20) - 10
        surface.set_at((sx, sy), nubes)
    for i, (bx, w) in enumerate([(10, 28), (100, 36), (55, 22)]):
        cy = (i * 61 - camy // 2) % (RES[1] + 40) - 20
        pygame.draw.rect(surface, colinas, (bx + 3, cy, w - 6, 8))
        pygame.draw.rect(surface, colinas, (bx, cy + 2, w, 5))

    # Paredes de la torre a los lados
    for y in range(-((-camy) % 8) - 8, RES[1], 8):
        pygame.draw.rect(surface, colinas, (0, y, 2, 7))
        pygame.draw.rect(surface, colinas, (RES[0] - 2, y, 2, 7))

    for x, y, w, t in plats:
        sy = y - camy
        if sy > RES[1] or sy < -30:
            continue
        if w >= RES[0] and t == 0:                         # suelo inicial
            draw_ladrillos(surface, 0, sy, RES[0], RES[1], suelo, brillo)
        elif t:
            draw_plataforma(surface, x, sy, w, t, plat, brillo)
        else:
            pygame.draw.rect(surface, suelo, (x, sy + 3, w, 5))
            pygame.draw.rect(surface, plat, (x, sy, w, 4))
            pygame.draw.line(surface, hierba, (x, sy), (x + w - 1, sy))
            pygame.draw.rect(surface, (0, 0, 0), (x, sy, w, 8), 1)


# --- HUD sin pygame.font: fuente pixel-art 3x5 / 5x5 ---
HEART = [".XX.XX.", "XXXXXXX", "XXXXXXX", ".XXXXX.", "..XXX..", "...X..."]
FONT = {
    "A": [".XX.", "X..X", "XXXX", "X..X", "X..X"], "B": ["XXX.", "X..X", "XXX.", "X..X", "XXX."],
    "C": [".XXX", "X...", "X...", "X...", ".XXX"], "D": ["XXX.", "X..X", "X..X", "X..X", "XXX."],
    "E": ["XXXX", "X...", "XXX.", "X...", "XXXX"], "G": ["XXXX", "X...", "X.XX", "X..X", "XXXX"],
    "I": ["XXX", ".X.", ".X.", ".X.", "XXX"], "L": ["X...", "X...", "X...", "X...", "XXXX"],
    "M": ["X...X", "XX.XX", "X.X.X", "X...X", "X...X"], "N": ["X..X", "XX.X", "X.XX", "X..X", "X..X"],
    "O": ["XXXX", "X..X", "X..X", "X..X", "XXXX"], "P": ["XXX.", "X..X", "XXX.", "X...", "X..."],
    "R": ["XXX.", "X..X", "XXX.", "X.X.", "X..X"], "S": [".XXX", "X...", ".XX.", "...X", "XXX."],
    "T": ["XXX", ".X.", ".X.", ".X.", ".X."], "U": ["X..X", "X..X", "X..X", "X..X", ".XX."],
    "V": ["X...X", "X...X", "X...X", ".X.X.", "..X.."], "3": ["XXX", "..X", "XXX", "..X", "XXX"],
    "2": ["XXX", "..X", "XXX", "X..", "XXX"], "!": ["X", "X", "X", ".", "X"], ".": [".", ".", ".", ".", "X"],
    "0": ["XXX", "X.X", "X.X", "X.X", "XXX"], "1": [".X", "XX", ".X", ".X", ".X"],
    "4": ["X.X", "X.X", "XXX", "..X", "..X"], "5": ["XXX", "X..", "XXX", "..X", "XXX"],
    "6": ["XXX", "X..", "XXX", "X.X", "XXX"], "7": ["XXX", "..X", "..X", "..X", "..X"],
    "8": ["XXX", "X.X", "XXX", "X.X", "XXX"], "9": ["XXX", "X.X", "XXX", "..X", "XXX"],
    " ": ["..", "..", "..", "..", ".."],
}


def text_width(text):
    return sum(len(FONT.get(ch, FONT[" "])[0]) + 1 for ch in text) - 1


def draw_text(surface, text, x, y, color):
    for ch in text:
        g = FONT.get(ch, FONT[" "])
        for r, row in enumerate(g):
            for c, v in enumerate(row):
                if v == "X":
                    surface.set_at((x + c, y + r), color)
        x += len(g[0]) + 1


def draw_banner(surface, text, sub=None):
    w = max(text_width(text), text_width(sub) if sub else 0)
    x = (RES[0] - w) // 2
    y = (RES[1] - 5) // 2 - (4 if sub else 0)
    h = 17 + (8 if sub else 0)
    pygame.draw.rect(surface, (0, 0, 0), (x - 6, y - 6, w + 12, h))
    pygame.draw.rect(surface, (255, 255, 255), (x - 6, y - 6, w + 12, h), 1)
    draw_text(surface, text, (RES[0] - text_width(text)) // 2, y, (255, 255, 255))
    if sub:
        draw_text(surface, sub, (RES[0] - text_width(sub)) // 2, y + 9, (255, 220, 0))


def draw_text_hud(surface, text, x, y, color):
    """Texto con sombra oscura para que se lea encima de nubes y fondos claros."""
    draw_text(surface, text, x + 1, y + 1, (20, 20, 40))
    draw_text(surface, text, x, y, color)


def draw_hud(surface, p, esc):
    for i in range(MAX_LIVES):
        color = (230, 20, 40) if i < p["vidas"] else (70, 70, 90)
        ox = 4 + i * 10
        for r, row in enumerate(HEART):
            for c, ch in enumerate(row):
                if ch == "X":
                    surface.set_at((ox + c, 4 + r), color)
    pts = str(p["puntos"])
    draw_text_hud(surface, pts, RES[0] - 4 - text_width(pts), 5, (255, 255, 255))
    # Monedas: icono + número, debajo de los corazones
    draw_moneda(surface, 7, 18, 0)
    draw_text_hud(surface, str(p.get("monedas", 0)), 12, 16, (255, 255, 255))
    nivel = "N" + esc.get("nivel", "")
    draw_text_hud(surface, nivel, (RES[0] - text_width(nivel)) // 2, 5, (255, 255, 255))


running = True
while running:
    for event in pygame.event.get():
        if event.type == pygame.QUIT:
            running = False

    with lock:
        sprites = dict(state["sprites"])
        ver = state["sprites_ver"]
        esc = dict(state["esc"])
        monedas = list(state["monedas"])
        p = estado_suave(state["buf"], clock.get_time())
        plats = [list(pl) for pl in (p["plats"] if p is not None else state["plats"])]
        conectado = state["conectado"]
    if ver != cache_ver:
        cache_surf.clear()
        cache_ver = ver

    if p is not None:
        for i, x in p["movs"]:           # plataformas móviles, ya suavizadas
            if i < len(plats):
                plats[i][0] = x

    if p is None or not conectado:
        canvas.fill((20, 20, 30))
        draw_banner(canvas, "BUSCANDO ESP32" if not conectado else "CARGANDO")
    else:
        if esc.get("modo") == "v":
            draw_escenario_v(canvas, esc, p["camy"], plats)
        else:
            draw_escenario_h(canvas, esc, p["camx"], plats)

        fase = (pygame.time.get_ticks() // 150) % 4
        for cx, cy in monedas:
            sx, sy = cx - p["camx"], cy - p["camy"]
            if -8 < sx < RES[0] + 8 and -8 < sy < RES[1] + 8:
                draw_moneda(canvas, sx, sy, fase)

        for sid, x, y, flip in p["enem"]:
            s = surf_sprite(sprites, sid, flip)
            if s:
                canvas.blit(s, (x - p["camx"], y - p["camy"]))

        blink_off = p["inv"] and (pygame.time.get_ticks() // 100) % 2 == 0
        if not blink_off:
            s = surf_sprite(sprites, p["spr"], p["flip"])
            if s:
                canvas.blit(s, (p["mx"] - p["camx"], p["my"] - p["camy"]))

        draw_hud(canvas, p, esc)
        if p["msg"] == 1:
            draw_banner(canvas, "GAME OVER")
        elif p["msg"] == 2:
            draw_banner(canvas, "NIVEL COMPLETADO!", "+1000")

    pygame.transform.scale(canvas, screen.get_size(), screen)
    pygame.display.flip()
    clock.tick(60)

stop_event.set()
pygame.quit()
sys.exit()
