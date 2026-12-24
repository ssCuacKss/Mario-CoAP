# ---------------------------------------------------------------
# Configuración del ESP32 (edítala antes de subir los archivos)
# ---------------------------------------------------------------

# WiFi (2,4 GHz; el ESP32 no se conecta a redes de 5 GHz)
WIFI_SSID = "TU_WIFI"
WIFI_PASS = "TU_CLAVE"

# IP del PC donde corre servidor_coap.py (el servidor la muestra al arrancar)
SERVIDOR_IP = "192.168.1.100"
SERVIDOR_PUERTO = 5683

# Puerto en el que el ESP32 escucha las órdenes CoAP del servidor
PUERTO_ORDENES = 5683

# Clave compartida con el servidor (la misma que "clave_coap" en servidor/seguridad.json).
# Con ella se firman todos los mensajes CoAP (HMAC-SHA256). Vacía = sin seguridad.
CLAVE = "mario-iot-2026"

# Nombre Bluetooth (tiene que coincidir con DEVICE_NAME del cliente pygame)
NOMBRE_BLE = "ESP32-Mario"

# ---------------------------------------------------------------
# Pines
# ---------------------------------------------------------------
# ¡OJO! Con el WiFi encendido el ESP32 NO puede leer los pines ADC2
# (GPIO 0, 2, 4, 12-15, 25-27). El joystick estaba en GPIO 15 y 2, que son ADC2,
# así que hay que moverlo a pines ADC1: GPIO 32-39. Recomendado: X -> 34, Y -> 35.
PIN_JOY_X = 34
PIN_JOY_Y = 35
PIN_BOTON = 4          # el botón es digital, puede seguir en el 4

PIN_BUZZER_MUSICA = 13
PIN_BUZZER_EFECTOS = 33

# Si el joystick está girado, cambia estos valores
INVERTIR_X = False
INVERTIR_Y = False
