# Motor de audio no bloqueante para dos buzzers pasivos.
#
# Buzzer 1: melodía.  Buzzer 2: bajo de la canción, y los efectos por encima
# (mientras suena un efecto el bajo sigue avanzando en silencio, así no se
# desincroniza; los efectos largos como "victoria" también callan la melodía).
#
# Por qué salía "out of PWM timers:8" en MicroPython 1.29:
#   en ports/esp32/machine_pwm.c, cuando un PWM cambia a una frecuencia que ya
#   tiene el OTRO buzzer, se pasa al timer del otro y el suyo se queda ocupado
#   para siempre (no se libera). Tras varias notas coincidentes se acaban los 8
#   timers. Solución: los dos buzzers nunca piden la misma frecuencia a la vez
#   (si coinciden, uno sube 1 Hz, inaudible). Así cada buzzer conserva su timer.
#   Además: los PWM se crean una sola vez, nunca se hace deinit(), el silencio
#   es duty 0 y todo el audio se toca desde un único temporizador.
import time
from machine import PWM, Pin, Timer

EFECTOS_LARGOS = ("victoria", "game_over")     # callan también la melodía


def _set_duty(pwm, vol):
    """vol 0-100 -> duty (50% es lo más fuerte en un buzzer pasivo)"""
    try:
        pwm.duty_u16(vol * 32767 // 100)
    except AttributeError:
        pwm.duty(vol * 512 // 100)


class _Salida:
    """Un buzzer. Recuerda su frecuencia y su volumen para no tocar el driver sin necesidad."""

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
        if f == self.otra.f:          # nunca la misma frecuencia que el otro buzzer
            f += 1
        if f != self.f:
            try:
                self.pwm.freq(f)
                self.f = f
            except Exception as e:
                print("[audio] freq(%d) ha fallado: %s" % (f, e))
                _set_duty(self.pwm, 0)
                self.vol = 0
                return
        if vol != self.vol:
            _set_duty(self.pwm, vol)
            self.vol = vol


class _Voz:
    """Reproduce una secuencia [(frecuencia, ms), ...] con bucle opcional."""

    def __init__(self):
        self.notas = None
        self.bucle = None
        self.i = 0
        self.t_sig = 0
        self.t_off = 0
        self.f = 0          # lo que debería sonar ahora mismo (0 = silencio)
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
            self.f = 0                                  # separación entre notas
        if time.ticks_diff(now, self.t_sig) < 0:
            return
        if self.i >= len(self.notas):
            if self.bucle is None or self.bucle >= len(self.notas):
                self.notas = None                       # fin (efecto o pista vacía)
                self.f = 0
                return
            self.i = self.bucle
        f, ms = self.notas[self.i]
        self.i += 1
        self.f = f
        # articulación: la nota suena casi toda su duración y deja un hueco corto
        self.t_off = time.ticks_add(now, ms - min(25, max(6, ms >> 3)))
        self.t_sig = time.ticks_add(self.t_sig, ms)     # sin deriva de tempo
        if time.ticks_diff(now, self.t_sig) > 200:      # si vamos muy tarde, resincroniza
            self.t_sig = time.ticks_add(now, ms)


class Audio:
    def __init__(self, pin_musica, pin_efectos):
        self.volumen = 50
        self.efectos = {}
        self.sfx = True                 # efectos de sonido activados (se elige en la web)
        self._s1 = _Salida(pin_musica, 440)
        self._s2 = _Salida(pin_efectos, 523)       # frecuencias distintas desde el principio
        self._s1.otra = self._s2
        self._s2.otra = self._s1
        self._melodia = _Voz()
        self._bajo = _Voz()
        self._sfx = _Voz()
        self._sfx_largo = False
        self._activo = True
        self._tim = None

    def iniciar(self):
        # Sin hilos: un temporizador llama a _tick cada 5 ms (en el hilo principal).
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
                self._s2.poner(self._bajo.f, v * 3 // 4)     # el bajo, un poco más suave
                self._s1.poner(self._melodia.f, v)
        except Exception as e:
            print("[audio] error:", e)

    # --- API para el resto del programa ---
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
