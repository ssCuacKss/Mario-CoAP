# Mario IoT - ESP32 (MicroPython)
#
# El ESP32 lleva toda la lógica del juego (física, enemigos, vidas, scroll, sonido)
# y manda al PC por BLE lo que tiene que dibujar. Los sprites, niveles, enemigos y
# músicas vienen del servidor CoAP del PC y se cambian en caliente.
#
# Archivos que hay que subir al ESP32:
#   main.py, config.py, ble_uart.py, audio.py, red.py, coap_mini.py, assets_base.py
import time
import gc
import random
from machine import ADC, Pin

import config as C
import red as R
import assets_base
from ble_uart import BLEUart
from audio import Audio

W, H = 160, 144          # pantalla del cliente
SUELO = 120              # Y donde empieza el suelo (los pies de Mario quedan aquí)
JUMP_V = -8              # impulso del salto (~36 px de altura)
GRAVEDAD = 1
CAIDA_MAX = 6
REBOTE_V = -5            # rebote al pisar a un enemigo
HURT_V = -5              # saltito al recibir daño
EMPUJON = 16             # empujón horizontal al recibir daño
MAX_VIDAS = 3
INVUL_FRAMES = 40        # ~2 s a 20 FPS
FRAME_MS = 50            # 20 FPS

COYOTE = 3               # fotogramas en los que aún se puede saltar tras salir de un borde
BUFFER_SALTO = 3         # si pulsas saltar justo antes de tocar el suelo, también salta
SALTO_CORTE = -3         # al soltar "arriba" pronto, el salto se corta (salto variable)
CAPARAZON_VEL = 4
MONEDAS_VIDA = 20        # cada 20 monedas, una vida (o 500 puntos si ya estás al máximo)

MSG_NADA, MSG_GAME_OVER, MSG_META = 0, 1, 2
VAIVEN = (0, 2, 4, 5, 6, 5, 4, 2, 0, -2, -4, -5, -6, -5, -4, -2)

# Plataforma: [x, y, ancho, velocidad, x_min, x_max, tipo, desplazamiento_este_fotograma, contador]
P_X, P_Y, P_W, P_V, P_MIN, P_MAX, P_TIPO, P_DX, P_T = range(9)
# Tipos (el mismo número va al cliente en la línea F; 2 = móvil se deduce de la velocidad)
TIPO_NORMAL, TIPO_META, TIPO_ROMPE, TIPO_MUELLE, TIPO_ROMPIENDO = 0, 1, 3, 4, 5
ROMPE_FRAMES = 12        # lo que aguanta una plataforma frágil después de pisarla (~0,6 s)
MUELLE_V = -14           # impulso del muelle (~105 px, tres veces un salto)


def rnd(a, b):
    return a + random.getrandbits(16) % (b - a + 1)


def limitar(v, a, b):
    return a if v < a else (b if v > b else v)


def plataforma(x, y, w, vel=0, xmin=0, xmax=0, tipo=TIPO_NORMAL):
    return [x, y, w, vel, xmin, xmax, tipo, 0, 0]


class Enemigo:
    __slots__ = ("tipo", "x", "y", "dir", "estado", "timer", "frame", "vy", "base_y", "fase")

    def __init__(self, tipo, x, y, d):
        self.tipo = tipo
        self.x = x
        self.y = y
        self.dir = d
        self.estado = 1      # 1 vivo, 2 eliminado (se ve un momento), 3 caparazón disparado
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
        self.sprites = []          # índice -> "paleta;pixeles" (se reenvía por BLE)
        self.sprites_nuevos = True
        self.idx = {}              # nombre -> índice
        self.tipos = {}            # enemigos permitidos
        self.max_enem = 2
        self.enem = []
        self.plats = []
        self.monedas = []
        self.huecos = []
        self.plat_ver = 0
        self.mon_ver = 0
        self.sync = True
        self.cola = []             # líneas BLE pendientes de mandar (sprites y escenario)
        self.fin = 0               # niveles completados (el servidor lo usa para avanzar)
        self.ultimo_p = ""
        self.ultimo_f = -1
        self.ultimo_c = -1
        self.vidas = MAX_VIDAS
        self.suelo = plataforma(-1000, SUELO, 100000)    # el suelo del nivel lateral
        self.reiniciar()

    # ------------------------------------------------------------------
    # Cambios en caliente desde el servidor
    # ------------------------------------------------------------------
    def aplicar(self, p, arranque=False):
        cfg = p["cfg"]
        nombres = list(R.SPRITES_MARIO) + [n for n in p["sprites"] if n not in R.SPRITES_MARIO]
        sprites = [p["sprites"][n] for n in nombres]
        self.sprites_nuevos = sprites != self.sprites      # si no cambian, no se reenvían por BLE
        self.sprites = sprites
        self.idx = dict((n, i) for i, n in enumerate(nombres))
        tipos = {}
        for nombre, e in p["enemigos"].items():
            if not e["spr"]:
                continue
            e["spr_i"] = [self.idx[s] for s in e["spr"]]
            e["muerto_i"] = self.idx.get(e["muerto"], e["spr_i"][0])
            tipos[nombre] = e
        self.tipos = tipos
        self.max_enem = int(cfg.get("max", 2))
        cambia_nivel = p["nivel"] != self.nivel
        reinicio = cfg.get("rst") != self.cfg.get("rst")
        self.nivel = p["nivel"]
        if p["efectos"]:
            self.audio.efectos = p["efectos"]
        if p["musica"] is not None:
            self.audio.musica(*p["musica"])
        self.audio.set_volumen(int(cfg.get("vol", 50)))
        self.audio.sfx = cfg.get("sfx", "1") != "0"      # efectos de sonido activados o no
        self.enem = [e for e in self.enem if e.tipo in self.tipos]
        self.cfg = cfg
        if cambia_nivel or reinicio or arranque:
            self.reiniciar(completo=True)
        if not arranque:
            self.audio.efecto("cambio")
        self.sync = True

    # ------------------------------------------------------------------
    # Partida
    # ------------------------------------------------------------------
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
        self.sobre = None          # plataforma en la que está de pie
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
        if n and n["modo"] == "v":
            self.mx = 72
            self.plats = [plataforma(0, SUELO, W)]      # suelo inicial
            self.monedas = []
            self.huecos = []
            self.plat_top = SUELO
            self.plat_cx = W // 2
            self.generar_plataformas()
        elif n:
            self.plats = [plataforma(x, y, w) for x, y, w in n["plat"]]
            self.monedas = [list(m) for m in n["mon"]]
            self.huecos = n["huecos"]
        else:
            self.plats = []
            self.monedas = []
            self.huecos = []
        self.plat_ver += 1
        self.mon_ver += 1

    # --- Suelo, huecos y plataformas -----------------------------------
    def en_hueco(self, x):
        """¿Los pies (x+4 .. x+12) están enteros sobre un hueco del suelo?"""
        for gx, gw in self.huecos:
            if x + 4 >= gx and x + 12 <= gx + gw:
                return True
        return False

    def soporte(self, x, y):
        """Plataforma (o suelo) sobre la que está apoyado algo de 16x16 en (x, y), o None."""
        pies = y + 16
        if self.nivel["modo"] == "h" and pies == SUELO and not self.en_hueco(x):
            return self.suelo
        for p in self.plats:
            if p[P_Y] == pies and x + 12 > p[P_X] and x + 4 < p[P_X] + p[P_W]:
                return p
        return None

    def aterrizar(self, x, pies_antes, pies):
        """Si al caer de pies_antes a pies se cruza una superficie, la devuelve."""
        if self.nivel["modo"] == "h" and pies_antes <= SUELO <= pies and not self.en_hueco(x):
            return self.suelo
        for p in self.plats:
            if pies_antes <= p[P_Y] <= pies and x + 12 > p[P_X] and x + 4 < p[P_X] + p[P_W]:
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
        """Nivel vertical: crea plataformas por arriba y borra las que quedan por debajo."""
        n = self.nivel
        dif = self.altura // n["acel"] if n["acel"] else 0          # dificultad según la altura
        while self.meta_y is None and self.plat_top > self.cam_y - 24:
            y = self.plat_top - rnd(n["sep"][0], n["sep"][1])
            if n["meta"] and y <= SUELO - n["meta"] * 8:
                # Meta: una plataforma dorada de lado a lado
                y = SUELO - n["meta"] * 8
                self.plats.append(plataforma(0, y, W, tipo=TIPO_META))
                self.meta_y = y
                self.plat_top = y
                self.plat_ver += 1
                break
            wmax = max(n["anch"][0], n["anch"][1] - dif * 4)
            w = rnd(n["anch"][0], wmax)
            x = limitar(self.plat_cx + rnd(-44, 44) - w // 2, 0, W - w)
            tipo = TIPO_NORMAL
            dado = rnd(1, 100)
            if len(self.plats) <= 3:
                p = plataforma(x, y, w)
            elif dado <= n["movil"]:
                p = plataforma(x, y, w, 1 if rnd(0, 1) else -1, max(0, x - 28), min(W - w, x + 28))
            elif dado <= n["movil"] + n["rompe"] and self.plats[-1][P_TIPO] != TIPO_ROMPE:
                tipo = TIPO_ROMPE                      # nunca dos frágiles seguidas
                p = plataforma(x, y, w, tipo=tipo)
            elif dado <= n["movil"] + n["rompe"] + n["muelle"] and self.altura > 8:
                tipo = TIPO_MUELLE
                p = plataforma(x, y, w, tipo=tipo)
            else:
                p = plataforma(x, y, w)
            self.plats.append(p)
            self.plat_top = y
            self.plat_cx = x + w // 2
            self.plat_ver += 1
            if n["monp"] and rnd(1, 100) <= n["monp"]:
                self.monedas.append([x + w // 2, y - 10])
                self.mon_ver += 1
            # A veces aparece un enemigo andando por la plataforma
            andantes = [k for k in self.tipos if not self.tipos[k]["vuela"]]
            if andantes and tipo == TIPO_NORMAL and not p[P_V] and self.vivos() < self.max_enem \
                    and rnd(1, 100) <= n["prob"] and self.t_juego > 20:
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
        return sum(1 for e in self.enem if e.estado == 1)

    # --- Vidas ---------------------------------------------------------
    def perder_vida(self, dx=0, caida=False):
        self.vidas -= 1
        self.invul = INVUL_FRAMES
        if self.vidas <= 0:
            self.vidas = 0
            self.msg = MSG_GAME_OVER
            self.msg_t = 0
            self.vy = 0
            self.audio.efecto("game_over")
            return
        self.audio.efecto("dano")
        if caida:
            self.reaparecer()
        else:
            self.vy = HURT_V
            self.mx += EMPUJON if dx >= 0 else -EMPUJON

    def reaparecer(self):
        self.vy = 0
        self.saltando = False
        if self.nivel["modo"] == "h":
            # Vuelve al suelo justo antes del hueco en el que se cayó
            x = self.mx
            for gx, gw in self.huecos:
                if gx - 16 <= x <= gx + gw:
                    x = gx - 24
            self.mx = limitar(x, 0, self.nivel["ancho"] - 16)
            self.my = SUELO - 16
            return
        mejor = None
        for p in self.plats:
            sy = p[P_Y] - self.cam_y
            if 50 <= sy <= 120 and p[P_TIPO] == TIPO_NORMAL and (mejor is None or (not p[P_V] and mejor[P_V]) or
                                    abs(sy - 90) < abs(mejor[P_Y] - self.cam_y - 90)):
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
                    self.audio.efecto("power_up")
                else:
                    self.audio.efecto("moneda")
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
        self.audio.efecto("victoria")
        self.red.avisar_ya = True              # el servidor puede pasar al nivel siguiente

    # --- Un fotograma ----------------------------------------------------
    def paso(self, jx, jy):
        """jx/jy: -1, 0, 1"""
        if self.nivel is None:
            return
        vertical = self.nivel["modo"] == "v"

        if self.msg != MSG_NADA:
            self.msg_t += 1
            if self.msg_t >= 60:                       # 3 s de cartel
                self.reiniciar(completo=True)
            return

        self.t_juego += 1
        self.mover_plataformas()

        # Si está encima de una plataforma móvil, se mueve con ella
        if self.sobre is not None and self.sobre[P_DX]:
            self.mx += self.sobre[P_DX]

        # --- Horizontal ---
        self.moviendo = jx != 0
        if jx:
            self.derecha = jx > 0
            nx = self.mx + 2 * jx
            # dentro de un hueco no se puede atravesar la pared de tierra
            if not vertical and self.my + 16 > SUELO and not self.en_hueco(nx):
                if self.my + 16 <= SUELO + 8 and self.vy >= 0:
                    self.my = SUELO - 16           # por poco: se sube al borde
                    self.vy = 0
                else:
                    nx = self.mx
            self.mx = nx
        ancho = W if vertical else self.nivel["ancho"]
        self.mx = limitar(self.mx, 0, ancho - 16)

        # --- Salto: buffer, coyote time y salto variable ---
        self.buffer = BUFFER_SALTO if jy < 0 else max(0, self.buffer - 1)
        if self.buffer and (self.en_suelo or self.coyote > 0):
            self.vy = JUMP_V
            self.buffer = 0
            self.coyote = 0
            self.saltando = True
            self.en_suelo = False
            self.sobre = None
            self.audio.efecto("salto")
        if self.saltando and jy >= 0 and self.vy < SALTO_CORTE:
            self.vy = SALTO_CORTE
        if self.vy >= 0:
            self.saltando = False

        # --- Vertical: gravedad y plataformas (solo se chocan desde arriba) ---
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
                if p[P_TIPO] == TIPO_MUELLE:           # muelle de un solo uso: lanza muy alto
                    self.vy = MUELLE_V
                    self.en_suelo = False
                    self.sobre = None
                    self.saltando = False
                    p[P_TIPO] = TIPO_NORMAL
                    self.plat_ver += 1
                    self.audio.efecto("muelle")
                elif p[P_TIPO] == TIPO_ROMPE:          # empieza a resquebrajarse
                    p[P_TIPO] = TIPO_ROMPIENDO
                    p[P_T] = ROMPE_FRAMES
                    self.plat_ver += 1
                    self.audio.efecto("crujido")
        if self.en_suelo:
            self.coyote = COYOTE
        elif estaba or self.coyote:
            self.coyote = max(0, self.coyote - 1)

        if self.invul > 0:
            self.invul -= 1

        self.coger_monedas()

        # --- Cámara y fin de nivel ---
        if vertical:
            n = self.nivel
            if self.t_juego > 40:                      # 2 s de margen antes de que suba
                dif = self.altura // n["acel"] if n["acel"] else 0
                self.cam_acc += min(n["vel"] + dif, n["vel"] * 2 + 2)
                while self.cam_acc >= 8:
                    self.cam_acc -= 8
                    self.cam_y -= 1
            if self.my - self.cam_y < 40:              # si sube rápido, la cámara le sigue
                self.cam_y = self.my - 40
            if self.meta_y is not None and self.cam_y < self.meta_y - 40:
                self.cam_y = self.meta_y - 40          # la cámara se para en la meta
            self.generar_plataformas()
            self.altura = max(self.altura, (SUELO - 16 - self.my) // 8)
            self.puntos = self.altura * 10 + self.bonus
            if self.my - self.cam_y > H:              # se ha caído por abajo: fin de la partida
                self.vidas = 1
                self.perder_vida()
        else:
            self.cam_x = limitar(self.mx - 64, 0, self.nivel["ancho"] - W)
            self.puntos = self.bonus
            if self.my > H:                            # se ha caído por un hueco
                self.perder_vida(caida=True)
            elif self.mx >= self.nivel["meta"]:
                self.ganar()
                self.puntos = self.bonus

        self.mover_enemigos(vertical)

        # --- Animación de Mario ---
        if self.moviendo:
            self.anim_t += 1
            if self.anim_t >= 2:
                self.anim = (self.anim + 1) % 3
                self.anim_t = 0
        else:
            self.anim = 0

    # --- Enemigos --------------------------------------------------------
    def crear_enemigos(self, vertical):
        self.spawn_t -= 1
        if self.spawn_t > 0 or not self.tipos or self.vivos() >= self.max_enem:
            return
        self.spawn_t = rnd(30, 70)
        nombres = list(self.tipos)
        if vertical:
            nombres = [k for k in nombres if self.tipos[k]["vuela"]]   # los andantes salen en plataformas
        if not nombres:
            return
        t = nombres[rnd(0, len(nombres) - 1)]
        vuela = self.tipos[t]["vuela"]
        if vertical:
            izq = rnd(0, 1) == 1
            self.enem.append(Enemigo(t, -16 if izq else W, self.cam_y + rnd(16, 70), 1 if izq else -1))
            return
        # Nivel lateral: casi siempre por delante; a veces por detrás o sobre una plataforma
        atras = self.cam_x > 48 and rnd(1, 100) <= 20
        x = self.cam_x - 16 if atras else self.cam_x + W + rnd(0, 24)
        d = 1 if atras else -1
        y = rnd(36, 84) if vuela else SUELO - 16
        if not vuela and not atras and rnd(1, 100) <= 40:
            for p in self.plats:
                if self.cam_x + W - 8 <= p[P_X] <= self.cam_x + W + 64:
                    x = p[P_X] + p[P_W] - 16
                    y = p[P_Y] - 16
                    break
        if x >= self.nivel["meta"] - 48 or x < 0:
            return
        if not vuela and y == SUELO - 16 and self.en_hueco(x):
            return
        self.enem.append(Enemigo(t, x, y, d))

    def mover_enemigos(self, vertical):
        self.crear_enemigos(vertical)
        ancho = W if vertical else self.nivel["ancho"]
        quedan = []
        for e in self.enem:
            tipo = self.tipos.get(e.tipo)
            if tipo is None:
                continue
            if e.estado == 2:                         # eliminado: se ve un momento
                e.timer += 1
                if tipo["vuela"]:
                    e.y += 3
                if e.timer < 10:
                    quedan.append(e)
                continue

            if e.estado == 1 and tipo["vuela"]:
                e.x += e.dir * tipo["vel"]
                e.fase += 1
                # Se acerca poco a poco a la altura de Mario
                if e.fase & 3 == 0 and abs(self.mx - e.x) < 96:
                    e.base_y += 1 if self.my > e.base_y else (-1 if self.my < e.base_y else 0)
                    if not vertical:
                        e.base_y = limitar(e.base_y, 20, SUELO - 30)
                e.y = e.base_y + VAIVEN[(e.fase >> 1) & 15]
            else:
                self.mover_andante(e, tipo, ancho)

            e.timer += 1
            if e.estado == 1 and e.timer & 3 == 0:
                e.frame ^= 1
            # ¿Sigue en juego?
            if vertical:
                if e.y > self.cam_y + H + 16 or e.x < -24 or e.x > W + 8:
                    continue
            elif e.x < self.cam_x - 40 or e.x > self.cam_x + W + 48 or e.y > H:
                continue
            quedan.append(e)
        self.enem = quedan
        self.choques()

    def mover_andante(self, e, tipo, ancho):
        vel = CAPARAZON_VEL if e.estado == 3 else tipo["vel"]
        sop = self.soporte(e.x, e.y)
        if sop is not None:
            e.vy = 0
            e.x += sop[P_DX]
            nx = e.x + e.dir * vel
            if e.estado == 1 and self.soporte(nx, e.y) is None:
                e.dir = -e.dir                         # no se tira por los bordes
            else:
                e.x = nx
        else:                                          # cayendo
            y0 = e.y
            e.vy = min(e.vy + 1, CAIDA_MAX)
            e.y += e.vy
            e.x += e.dir * vel
            p = self.aterrizar(e.x, y0 + 16, e.y + 16)
            if p is not None:
                e.y = p[P_Y] - 16
                e.vy = 0
        if e.x <= 0 or e.x >= ancho - 16:              # paredes
            e.x = limitar(e.x, 0, ancho - 16)
            e.dir = -e.dir

    def choques(self):
        enem = self.enem
        n = len(enem)
        # Entre enemigos: los andantes se dan la vuelta; el caparazón los elimina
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
                        self.audio.efecto("pisoton")
                elif not self.tipos[a.tipo]["vuela"] and not self.tipos[b.tipo]["vuela"]:
                    if (b.x - a.x) * a.dir > 0:
                        a.dir = -a.dir
                    if (a.x - b.x) * b.dir > 0:
                        b.dir = -b.dir
        if self.msg != MSG_NADA:
            return
        # Con Mario
        for e in enem:
            if e.estado == 2:
                continue
            dx = self.mx - e.x
            if abs(dx) >= 12 or abs(self.my - e.y) >= 14:
                continue
            tipo = self.tipos[e.tipo]
            pisa = self.vy > 0 and (self.my + 16) - e.y < 10
            if e.estado == 3:
                if pisa:                               # pisar el caparazón lo detiene del todo
                    e.estado = 2
                    e.timer = 0
                    self.vy = REBOTE_V
                    self.bonus += 100
                    self.audio.efecto("pisoton")
                elif e.timer > 8 and self.invul == 0:
                    self.perder_vida(dx)
            elif pisa and tipo["pisable"]:
                self.vy = REBOTE_V
                self.saltando = False
                self.bonus += 100
                self.audio.efecto("pisoton")
                e.timer = 0
                if tipo.get("caparazon") and not tipo["vuela"]:
                    e.estado = 3                       # sale disparado hacia donde no está Mario
                    e.dir = -1 if dx > 0 else 1
                else:
                    e.estado = 2
            elif self.invul == 0:
                self.perder_vida(dx)
            if self.msg != MSG_NADA:
                return

    # ------------------------------------------------------------------
    # Envío al cliente pygame por BLE
    # ------------------------------------------------------------------
    def sprite_mario(self):
        i = self.idx
        if not self.en_suelo:
            return i["mario_salto"]
        if self.moviendo:
            return i[R.SPRITES_MARIO[1 + self.anim]]
        return i["mario_quieto"]

    def enviar(self):
        ble = self.ble
        if not ble.conectado():
            self.sync = True                      # al conectarse se mandará todo
            self.sprites_nuevos = True
            return
        if self.sync:
            # Sprites y escenario (solo cuando cambian o lo pide el cliente). Se ponen en
            # cola y se mandan poco a poco para no parar el juego varios fotogramas seguidos
            self.cola = ["K,%d,%s\n" % (n, s) for n, s in enumerate(self.sprites)] if self.sprites_nuevos else []
            self.cola.append("E," + self.nivel["esc"] + "\n")
            self.sprites_nuevos = False
            self.ultimo_f = self.ultimo_c = -1
            self.ultimo_p = ""
            self.sync = False
        if self.cola:
            enviados = 0
            while self.cola and enviados < 1200:
                linea = self.cola.pop(0)
                ble.send(linea)
                enviados += len(linea)
            if self.cola:
                return                                # el estado, cuando el cliente tenga todo
        if self.plat_ver != self.ultimo_f:
            ble.send("F," + "/".join("%d:%d:%d:%d" % (p[P_X], p[P_Y], p[P_W], p[P_TIPO] or (2 if p[P_V] else 0))
                                     for p in self.plats) + "\n")
            self.ultimo_f = self.plat_ver
        if self.mon_ver != self.ultimo_c:
            ble.send("C," + "/".join("%d:%d" % (m[0], m[1]) for m in self.monedas) + "\n")
            self.ultimo_c = self.mon_ver
        partes = []
        for e in self.enem:
            t = self.tipos.get(e.tipo)
            if t:
                spr = t["muerto_i"] if e.estado != 1 else t["spr_i"][e.frame % len(t["spr_i"])]
                partes.append("%d:%d:%d:%d" % (spr, e.x, e.y, 1 if e.dir < 0 else 0))
        moviles = ["%d:%d" % (i, p[P_X]) for i, p in enumerate(self.plats) if p[P_V]]
        linea = "P,%d,%d,%d,%d,%d,%d,%d,%d,%d,%d,%d;%s;%s\n" % (
            self.cam_x, self.cam_y, self.mx, self.my, self.sprite_mario(), 0 if self.derecha else 1,
            1 if self.invul > 0 else 0, self.vidas, self.puntos, self.msg, self.monedas_n,
            "/".join(partes), "/".join(moviles))
        if linea != self.ultimo_p:
            ble.send(linea)
            self.ultimo_p = linea



# ----------------------------------------------------------------------
# Hardware
# ----------------------------------------------------------------------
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
    # El Bluetooth va PRIMERO: necesita un bloque grande de memoria del sistema y,
    # si antes se reserva memoria para otras cosas, falla con "OSError: EIO".
    gc.collect()
    try:
        import machine
        machine.freq(240000000)        # MicroPython arranca a 160 MHz: 240 MHz = 50 % más de CPU
    except Exception:
        pass
    print("[1/5] Bluetooth")
    ble = BLEUart(C.NOMBRE_BLE)

    print("[2/5] Joystick")
    joy_x = crear_adc(C.PIN_JOY_X)
    joy_y = crear_adc(C.PIN_JOY_Y)
    boton = Pin(C.PIN_BOTON, Pin.IN, Pin.PULL_UP)

    print("[3/5] Buzzers (PWM)")
    audio = Audio(C.PIN_BUZZER_MUSICA, C.PIN_BUZZER_EFECTOS)
    red = R.Red(C)
    juego = Juego(ble, audio, red)

    # Datos de serie: así se puede jugar aunque el servidor no esté encendido
    base = R.construir_paquete(R.parse_kv(assets_base.CONFIG), assets_base.NIVEL, assets_base.ENEMIGOS,
                               assets_base.SPRITES, assets_base.MUSICA, assets_base.EFECTOS)
    juego.aplicar(base, arranque=True)
    base = None
    gc.collect()

    print("[4/5] Audio (temporizador)")
    audio.iniciar()
    print("[5/5] WiFi y CoAP")
    red.iniciar()
    print("Mario IoT en marcha. Memoria libre:", gc.mem_free())

    boton_antes = 1
    aviso_adc = False
    frame = 0
    importante = None
    t_aviso = time.ticks_ms()
    try:
        while True:
            t0 = time.ticks_ms()

            # Red (WiFi/CoAP) sin hilos: un poco de trabajo en cada fotograma
            red.paso()
            # ¿Ha llegado algo nuevo del servidor?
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

            # Joystick
            try:
                xv = leer_adc(joy_x)
                yv = leer_adc(joy_y)
            except OSError:
                xv = yv = 2048
                if not aviso_adc:
                    aviso_adc = True
                    print("¡No se puede leer el joystick! Con WiFi usa pines ADC1 (32-39), mira config.py")
            jx = 1 if xv > 3000 else (-1 if xv < 1000 else 0)
            jy = -1 if yv < 1000 else (1 if yv > 3000 else 0)
            if C.INVERTIR_X:
                jx = -jx
            if C.INVERTIR_Y:
                jy = -jy

            # Botón: sonido de power-up (o reinicia si es game over)
            b = boton.value()
            if b == 0 and boton_antes == 1:
                if juego.msg == MSG_GAME_OVER:
                    juego.reiniciar(completo=True)
                else:
                    audio.efecto("power_up")
            boton_antes = b

            juego.paso(jx, jy)
            juego.enviar()

            red.paso()          # segunda vuelta a la red: recoge respuestas aunque no sobre tiempo

            frame += 1
            clave = (juego.vidas, juego.puntos, juego.fin, juego.cfg.get("nivel"), juego.monedas_n)
            if frame % 4 == 0 or clave != importante:
                red.info = {"nivel": juego.cfg.get("nivel", "?"), "vidas": juego.vidas, "punt": juego.puntos,
                            "ble": 1 if ble.conectado() else 0, "fin": juego.fin, "mon": juego.monedas_n, "ver": juego.cfg.get("v", "0"),
                            "mem": gc.mem_free(), "x": juego.mx, "alt": juego.altura}
                if clave != importante:
                    # Vidas, puntos o nivel han cambiado: se avisa al servidor ya (como
                    # mucho cada 150 ms para no saturar la WiFi)
                    if time.ticks_diff(t0, t_aviso) > 150:
                        red.avisar_ya = True
                        t_aviso = t0
                        importante = clave

            espera = FRAME_MS - time.ticks_diff(time.ticks_ms(), t0)
            # Limpieza de memoria en el tiempo que sobra del fotograma: así el recolector
            # automático no salta en mitad de uno y no hay tirones
            if espera > 20 and (frame % 20 == 0 or gc.mem_free() < 40000):
                gc.collect()
                espera = FRAME_MS - time.ticks_diff(time.ticks_ms(), t0)
            # El tiempo que sobra se aprovecha para la red: una descarga avanza varias
            # peticiones por fotograma en vez de una sola
            while espera > 4:
                red.paso()
                time.sleep_ms(3)
                espera = FRAME_MS - time.ticks_diff(time.ticks_ms(), t0)
            if espera > 0:
                time.sleep_ms(espera)
    finally:
        audio.parar()


if __name__ == "__main__":     # main.py se ejecuta solo al encender el ESP32 o desde Thonny
    arrancar()
