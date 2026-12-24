"""
Junta todos los módulos de esp32/ en un único archivo: esp32/mario_esp32.py,
para copiarlo en Thonny como main.py. La configuración (WiFi, IP, pines) queda arriba del todo.
Se quitan comentarios y docstrings para que ocupe menos RAM al compilarlo en el ESP32.

    python generar_esp32_unico.py
"""
import ast
import os
import re
import sys

ESP = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "esp32")
ORDEN = ["coap_mini", "ble_uart", "audio", "red", "assets_base", "main"]


def leer(nombre):
    with open(os.path.join(ESP, nombre + ".py"), encoding="utf-8") as f:
        return f.read()


def limpiar(src):
    # quitar imports entre nuestros módulos
    src = re.sub(r"^import (coap_mini|assets_base)\n", "", src, flags=re.M)
    src = re.sub(r"^import (config as C|red as R)\n", "", src, flags=re.M)
    src = re.sub(r"^from (ble_uart|audio) import \w+\n", "", src, flags=re.M)
    # referencias con prefijo de módulo -> nombre directo
    src = re.sub(r"\b(coap_mini|assets_base|R|C)\.", "", src)
    src = src.replace("self.c.", "")
    src = src.replace("Red(C)", "Red(None)")
    tree = ast.parse(src)
    for nodo in ast.walk(tree):     # quitar docstrings
        if isinstance(nodo, (ast.Module, ast.FunctionDef, ast.ClassDef)) and nodo.body:
            primero = nodo.body[0]
            if isinstance(primero, ast.Expr) and isinstance(getattr(primero, "value", None), ast.Constant) \
                    and isinstance(primero.value.value, str):
                nodo.body = nodo.body[1:] or [ast.Pass()]
    return ast.unparse(tree)


partes = ["# =====================================================================",
          "# Mario IoT - ESP32 (MicroPython) - TODO EN UN SOLO ARCHIVO",
          "# Generado con servidor/generar_esp32_unico.py a partir de la carpeta esp32/.",
          "# En Thonny: ábrelo, edita la configuración de abajo y guárdalo en el ESP32",
          "# como main.py (File > Save as... > MicroPython device).",
          "# =====================================================================",
          "",
          leer("config").strip(), ""]
for m in ORDEN:
    partes += ["", "# ---------------- %s ----------------" % m, limpiar(leer(m))]
salida = os.path.join(ESP, "mario_esp32.py")
codigo = "\n".join(partes) + "\n"
ast.parse(codigo)
with open(salida, "w", encoding="utf-8") as f:
    f.write(codigo)
print("Escrito", os.path.normpath(salida), "(%d bytes)" % len(codigo.encode()))

# ---------------------------------------------------------------------------
# Versión precompilada para la placa (esp32/placa/): el ESP32 no tiene memoria
# para compilar 40 KB de código con el Bluetooth y el WiFi encendidos, así que se
# compila aquí con mpy-cross (pip install mpy-cross==<versión de tu MicroPython>).
#   placa/mario_juego.mpy  -> todo el juego, ya compilado
#   placa/main.py          -> configuración + enciende BLE/WiFi + importa el juego
# ---------------------------------------------------------------------------
PLACA = os.path.join(ESP, "placa")
os.makedirs(PLACA, exist_ok=True)
modulo = ["# Juego completo (sin configuración). Generado por generar_esp32_unico.py",
          "# Valores por defecto; main.py los cambia con configurar(...)",
          limpiar(leer("config")), ""]
for m in ORDEN:
    modulo.append(limpiar(leer(m)).replace("if __name__ == '__main__':\n    arrancar()", ""))
modulo.append("""
def configurar(**valores):
    globals().update(valores)
""")
codigo_mod = "\n".join(modulo) + "\n"
ast.parse(codigo_mod)
ruta_py = os.path.join(PLACA, "mario_juego.py")
with open(ruta_py, "w", encoding="utf-8") as f:
    f.write(codigo_mod)
if os.environ.get("COPIA_MODULO"):
    with open(os.environ["COPIA_MODULO"], "w", encoding="utf-8") as f:
        f.write(codigo_mod)
try:
    import subprocess
    import mpy_cross
    subprocess.run([sys.executable, "-m", "mpy_cross", "-march=xtensawin", ruta_py], check=True)
    os.remove(ruta_py)
    print("Escrito", os.path.normpath(ruta_py[:-3] + ".mpy"))
    # Instalador en texto (para Thonny sin "Subir a /"): escribe el .mpy en la placa
    import base64
    datos = open(ruta_py[:-3] + ".mpy", "rb").read()
    b64 = base64.b64encode(datos).decode()
    lineas = ["# INSTALADOR de mario_juego.mpy",
              "# Pégalo en un archivo nuevo de Thonny y pulsa Run. Escribe el juego compilado",
              "# en la placa sin tener que usar 'Subir a /'. Solo hace falta ejecutarlo una vez.",
              "import gc, ubinascii", "gc.collect()", "D = ("]
    lineas += ['b"%s",' % b64[i:i + 76] for i in range(0, len(b64), 76)]
    lineas += [")", 'with open("mario_juego.mpy", "wb") as f:',
               "    for i in range(0, len(D), 40):",
               '        f.write(ubinascii.a2b_base64(b"".join(D[i:i + 40])))',
               "import os", 'n = os.stat("mario_juego.mpy")[6]',
               'print("mario_juego.mpy instalado:", n, "bytes", "OK" if n == %d else "TAMANO INCORRECTO, vuelve a ejecutarlo")' % len(datos), ""]
    with open(os.path.join(PLACA, "instalar_juego.py"), "w", encoding="utf-8") as f:
        f.write("\n".join(lineas))
    print("Escrito", os.path.normpath(os.path.join(PLACA, "instalar_juego.py")))
except ImportError:
    print("Falta mpy-cross: pip install mpy-cross  (se deja mario_juego.py sin compilar)")

