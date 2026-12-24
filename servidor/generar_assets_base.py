"""
Genera esp32/assets_base.py: los datos "de serie" del ESP32 (nivel 1, goomba y
tortuga, música Aventura y efectos), en el mismo formato que manda el servidor.
Así el ESP32 puede jugar aunque el servidor CoAP esté apagado.

Vuelve a ejecutarlo si cambias los JSON y quieres que también cambien los datos de serie:
    python generar_assets_base.py
"""
import os
import servidor_coap as S

NIVEL, ENEMIGOS, MUSICA = "1", ["goomba", "tortuga"], "ninguna"

a = S.Almacen()
enemigos = {n: a.enemigo(n) for n in ENEMIGOS}
nombres = list(S.SPRITES_MARIO)
for n in ENEMIGOS:
    e = a.datos["enemigos"][n]
    nombres += e["sprites"] + [e["aplastado"]]
sprites = {}
for n in nombres:
    sprites.setdefault(n, a.sprite(n))

salida = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "esp32", "assets_base.py")
with open(salida, "w", encoding="utf-8") as f:
    f.write("# Generado por servidor/generar_assets_base.py. Datos de serie para jugar sin servidor.\n")
    f.write("CONFIG = %r\n" % ("v=0;d=0;nivel=%s;enem=%s;max=2;mus=%s;vol=50;sfx=1;rst=0" % (NIVEL, ",".join(ENEMIGOS), MUSICA)))
    f.write("NIVEL = %r\n" % a.nivel(NIVEL))
    f.write("ENEMIGOS = {\n" + "".join("    %r: %r,\n" % kv for kv in enemigos.items()) + "}\n")
    f.write("SPRITES = {\n" + "".join("    %r: %r,\n" % kv for kv in sprites.items()) + "}\n")
    f.write("MUSICA = %r\n" % a.musica(MUSICA))
    f.write("EFECTOS = %r\n" % a.efectos())
print("Escrito", os.path.normpath(salida))
