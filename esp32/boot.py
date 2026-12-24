# boot.py: se ejecuta ANTES que main.py (también al pulsar Run/Stop en Thonny).
# Enciende el Bluetooth y el WiFi lo primero de todo, cuando todavía hay memoria
# libre de sobra. Si se encienden después de compilar el juego (que es grande),
# no queda un bloque de memoria suficiente y el Bluetooth falla con "OSError: EIO".
import gc
import bluetooth
import network

gc.collect()
try:
    bluetooth.BLE().active(True)
    network.WLAN(network.STA_IF).active(True)
    print("boot.py: Bluetooth y WiFi listos")
except OSError as e:
    print("boot.py: error al encender Bluetooth/WiFi:", e)
