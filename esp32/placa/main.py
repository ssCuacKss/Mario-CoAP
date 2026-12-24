# =====================================================================
# Mario IoT - main.py para la placa (Thonny)
# El juego va ya compilado en mario_juego.mpy (súbelo también a la placa).
# Aquí solo se pone la configuración.
# =====================================================================

WIFI_SSID = "TU_WIFI"            # red de 2,4 GHz
WIFI_PASS = "TU_CLAVE"
SERVIDOR_IP = "192.168.1.100"    # la IP que muestra servidor_coap.py al arrancar
CLAVE = "mario-iot-2026"         # la misma que "clave_coap" en servidor/seguridad.json

# Pines (con WiFi el joystick tiene que ir en pines ADC1: 32-39)
PIN_JOY_X = 34
PIN_JOY_Y = 35
PIN_BOTON = 4
PIN_BUZZER_MUSICA = 13
PIN_BUZZER_EFECTOS = 33

# ---------------------------------------------------------------------
# 0) Arranque seguro: si al encender (o pulsar EN) mantienes pulsado el botón
#    del joystick, el juego NO arranca y Thonny puede editar los archivos.
from machine import Pin
if Pin(PIN_BOTON, Pin.IN, Pin.PULL_UP).value() == 0:
    raise SystemExit("Botón pulsado: juego NO arrancado (modo edición)")

# 1) Bluetooth y WiFi primero, mientras hay memoria libre de sobra
import gc
import bluetooth
import network
gc.collect()
bluetooth.BLE().active(True)
network.WLAN(network.STA_IF).active(True)

# 2) Cargar el juego ya compilado y arrancarlo
import mario_juego
mario_juego.configurar(WIFI_SSID=WIFI_SSID, WIFI_PASS=WIFI_PASS, SERVIDOR_IP=SERVIDOR_IP, CLAVE=CLAVE,
                       PIN_JOY_X=PIN_JOY_X, PIN_JOY_Y=PIN_JOY_Y, PIN_BOTON=PIN_BOTON,
                       PIN_BUZZER_MUSICA=PIN_BUZZER_MUSICA, PIN_BUZZER_EFECTOS=PIN_BUZZER_EFECTOS)
gc.collect()
mario_juego.arrancar()
