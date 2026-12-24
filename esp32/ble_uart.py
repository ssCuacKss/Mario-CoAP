# Bluetooth BLE con el servicio Nordic UART (NUS).
# TX (notify): ESP32 -> PC.  RX (write): PC -> ESP32 (el cliente pide "SYNC").
import gc
import time
import bluetooth
from micropython import const

_IRQ_CENTRAL_CONNECT = const(1)
_IRQ_CENTRAL_DISCONNECT = const(2)
_IRQ_GATTS_WRITE = const(3)
_IRQ_MTU_EXCHANGED = const(21)

_NUS_SERVICE = (
    bluetooth.UUID("6E400001-B5A3-F393-E0A9-E50E24DCCA9E"),
    (
        (bluetooth.UUID("6E400003-B5A3-F393-E0A9-E50E24DCCA9E"), bluetooth.FLAG_NOTIFY),  # TX
        (bluetooth.UUID("6E400002-B5A3-F393-E0A9-E50E24DCCA9E"), bluetooth.FLAG_WRITE),   # RX
    ),
)


class BLEUart:
    def __init__(self, name="ESP32-Mario"):
        self._name = name
        self._ble = bluetooth.BLE()
        # Tras un soft reboot (Stop/Run en Thonny) el controlador BLE puede quedar
        # a medias y active(True) da "OSError: EIO". Se apaga y se reintenta.
        for intento in range(5):
            try:
                self._ble.active(True)
                break
            except OSError as e:
                print("[ble] No arranca (%s), reintentando..." % e)
                try:
                    self._ble.active(False)
                except OSError:
                    pass
                gc.collect()
                time.sleep_ms(500)
        else:
            try:
                import esp32
                libre = max(h[2] for h in esp32.idf_heap_info(esp32.HEAP_DATA))
                print("[ble] Bloque libre más grande del sistema: %d bytes" % libre)
            except Exception:
                pass
            raise OSError("El Bluetooth no arranca: pulsa el botón EN/RST de la placa y vuelve a ejecutar")
        try:
            self._ble.config(mtu=247)
        except Exception:
            pass
        self._ble.irq(self._irq)
        ((self._tx, self._rx),) = self._ble.gatts_register_services((_NUS_SERVICE,))
        self._ble.gatts_set_buffer(self._rx, 64, True)
        self._conns = set()
        self._chunk = 20
        self.sync_pedido = False     # el cliente pide que se le reenvíe todo
        self._advertise()

    def _irq(self, event, data):
        if event == _IRQ_CENTRAL_CONNECT:
            self._conns.add(data[0])
        elif event == _IRQ_CENTRAL_DISCONNECT:
            self._conns.discard(data[0])
            self._chunk = 20
            self._advertise()
        elif event == _IRQ_GATTS_WRITE:
            if data[1] == self._rx and b"SYNC" in self._ble.gatts_read(self._rx):
                self.sync_pedido = True
        elif event == _IRQ_MTU_EXCHANGED:
            self._chunk = max(20, data[1] - 3)

    def _advertise(self):
        n = self._name.encode()
        adv = b"\x02\x01\x06" + bytes((len(n) + 1, 0x09)) + n
        self._ble.gap_advertise(100000, adv_data=adv)

    def conectado(self):
        return bool(self._conns)

    def send(self, text):
        if not self._conns:
            return False
        data = text.encode()
        for conn in list(self._conns):
            for i in range(0, len(data), self._chunk):
                part = data[i:i + self._chunk]
                for _ in range(40):  # si el buffer BLE está lleno, espera y reintenta
                    try:
                        self._ble.gatts_notify(conn, self._tx, part)
                        break
                    except OSError:
                        time.sleep_ms(5)
                else:
                    return False
        return True
