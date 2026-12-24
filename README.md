# Mario IoT con servidor CoAP

```
 Navegador ──HTTP──► servidor_coap.py (PC) ──CoAP/UDP──► ESP32 ──BLE──► juego.py (PC, pygame)
 (elige nivel,        guarda sprites, niveles,          lógica del juego,   solo dibuja
  enemigos, música)   enemigos y músicas                 buzzers y joystick
```

* **servidor/**: servidor CoAP (aiocoap) con una web en `http://localhost:8080` para elegir el nivel, los enemigos, la música y el volumen, y para reiniciar la partida. Los datos están en `servidor/datos/*.json`.
* **esp32/**: el juego en MicroPython. Se conecta al WiFi, descarga por CoAP lo que elijas en la web y lo aplica en caliente, sin reiniciar. Después manda al PC por BLE los sprites, el escenario y las posiciones.
* **cliente/juego.py**: la pantalla pygame. Recibe todo por BLE y lo dibuja.

## 1. Cambio de cableado (importante)

Con el WiFi encendido, el ESP32 **no puede leer los pines ADC2**, y el joystick estaba en GPIO 15 y 2, que son ADC2. Hay que moverlo a pines ADC1:

| Joystick | Antes  | Ahora       |
|----------|--------|-------------|
| VRx      | GPIO15 | **GPIO34**  |
| VRy      | GPIO2  | **GPIO35**  |
| SW       | GPIO4  | GPIO4 (igual) |

Los buzzers siguen en GPIO13 (música) y GPIO33 (efectos). Los pines se pueden cambiar en `esp32/config.py`.

## 2. Servidor (PC)

```bash
pip install aiocoap
cd servidor
python servidor_coap.py
```

Al arrancar muestra la IP que tienes que poner en el ESP32, por ejemplo `SERVIDOR_IP = "192.168.1.35"`. Abre `http://localhost:8080`.

En Windows, la primera vez acepta el aviso del cortafuegos (red privada), porque CoAP usa UDP 5683.

## 3. ESP32

El juego es demasiado grande para que el ESP32 lo compile con el Bluetooth y el WiFi encendidos (da `MemoryError` u `OSError: EIO`). Por eso va **ya compilado** en la carpeta `esp32/placa/`:

1. Si en la placa hay un `boot.py` o un `main.py` antiguo que arranca solo, mantén pulsado el botón del joystick al encender: el `main.py` nuevo se detiene y Thonny recupera el control.
2. En Thonny abre `esp32/placa/instalar_juego.py` y pulsa ▶ (Ejecutar). Escribe `mario_juego.mpy` en la placa y termina con `mario_juego.mpy instalado: N bytes OK`. No hace falta guardarlo en la placa.
3. Abre `esp32/placa/main.py`, pon tu WiFi (2,4 GHz) y `SERVIDOR_IP`, y guárdalo en la placa con *Guardar como… > Dispositivo MicroPython* con el nombre `main.py`.
4. Pulsa EN/RST. En la consola saldrán los pasos `[1/5]`… `[5/5]`, `WiFi OK` y `Servidor CoAP encontrado`.

Para actualizar el juego más adelante basta con repetir el paso 2 (el `main.py` con tu WiFi no cambia).

`mario_juego.mpy` está compilado para MicroPython 1.29. Si cambias de versión de MicroPython o editas el código, vuelve a generarlo con `pip install mpy-cross==<tu versión>` y `python generar_esp32_unico.py` desde la carpeta `servidor`. `esp32/mario_esp32.py` es ese mismo código en un único archivo de texto, para leerlo, y los demás archivos de `esp32/` son el código separado por módulos.

Si el servidor está apagado, el ESP32 juega igual con los datos de serie (`assets_base.py`: nivel 1, goomba, tortuga y la música Aventura) y se conecta en cuanto el servidor aparezca.

## 4. Pantalla (PC)

```bash
pip install pygame bleak
cd cliente
python juego.py
```

Al conectarse pide al ESP32 todos los sprites y el escenario (`SYNC`). Si se corta el Bluetooth, al volver se sincroniza solo.

## Qué se puede hacer desde la web

* **En directo**: mapa del nivel con la posición de Mario y lo que se ve en pantalla (en la torre, la altura que lleva), gráfica de puntos, mensajes CoAP por segundo y una tabla con los últimos mensajes (método, ruta, código de respuesta, bytes y si van firmados).
* **Nivel**: 1 Pradera (scroll lateral con huecos, monedas y meta), 2 Torre (subir por plataformas) y 3 Cueva (scroll lateral a oscuras). Al elegir un nivel se cargan sus enemigos y su música por defecto.
* **Enemigos**: Goomba, Tortuga (al pisarla sale disparado su caparazón, que se lleva por delante a los demás enemigos), Pincho (no se puede pisar, hay que esquivarlo) y Volador (va por el aire con vaivén). También se elige el máximo de enemigos a la vez (de 0 a 4).
* **Música y sonido**: por defecto sin música; se puede elegir Aventura, Torre, Cueva o Calma. Mientras esté en «Sin música», cambiar de nivel no la enciende. Una casilla activa o quita los efectos de sonido. Se puede escuchar en el navegador antes de enviarla. También hay un control de volumen del buzzer.
* **Reiniciar partida** y **pasar al siguiente nivel al llegar a la meta**: cuando el ESP32 llega a la meta del nivel 1, el servidor cambia solo al nivel 2.
* El panel muestra si el ESP32 está conectado, su IP, el nivel, las vidas, los puntos, si la pantalla BLE está conectada y qué versión de la configuración ha aplicado.

Si editas un JSON de `servidor/datos/` con el servidor en marcha, se recarga solo y el ESP32 recibe el cambio en un par de segundos. Así puedes dibujar sprites, mover plataformas o escribir canciones nuevas. Cada archivo explica su formato en la clave `_ayuda`. Para que esos cambios pasen también a los datos de serie, ejecuta `python generar_assets_base.py` y después `python generar_esp32_unico.py`, y vuelve a subir `mario_juego.mpy`.

## Fluidez

* **Pantalla a 60 FPS suave.** El ESP32 manda 20 estados por segundo, pero por Bluetooth llegan a trompicones (a veces dos juntos, a veces ninguno en 80 ms), y antes Mario avanzaba a saltos de 0, 2 o 4 píxeles. Ahora `juego.py` guarda los estados en un pequeño búfer, los dibuja con unos 2 estados de retraso (~100 ms) e interpola las posiciones de Mario, la cámara, los enemigos y las plataformas móviles. Si el búfer crece o se vacía, acelera o frena un poco para no acumular retraso. En una prueba con llegadas irregulares, todos los pasos pasan a ser de 0 o 1 píxel.
* **El ESP32 va a 240 MHz** (MicroPython arranca a 160 MHz).
* **El aviso al servidor ya no para el juego.** `POST /estado` se manda sin esperar y la respuesta se recoge en los fotogramas siguientes. Antes cada aviso congelaba el juego lo que tardara la WiFi (y hasta 0,3 s si el servidor no contestaba). Así puede avisar cada segundo en vez de cada 2.
* **Cambiar de nivel ya no congela el juego.** La descarga de una configuración nueva (nivel, enemigos, sprites, música) va petición a petición sin bloquear, aprovechando el tiempo libre de cada fotograma, y los enemigos también se guardan en caché. Los sprites se mandan a la pantalla poco a poco (unos 1200 bytes por fotograma) y solo si han cambiado; si el nivel nuevo usa los mismos, solo se manda el escenario. En la simulación ningún fotograma pasa de 61 ms durante un cambio de nivel.
* **Respuesta rápida.** El ESP32 desactiva el ahorro de energía del WiFi (con él solo escucha la radio cada 100-300 ms y todas las respuestas llegan tarde), avisa al servidor en cuanto cambian las vidas, los puntos o el nivel (y si no, cada 0,5 s), y un paquete perdido se reintenta enseguida en vez de dar el servidor por caído. La web se refresca cada 0,5 s. En la simulación, con un 10 % de paquetes perdidos, las vidas llegan al servidor en unos 0,05 s (antes 0,5-1 s) y un cambio de nivel se aplica en 0,15-0,4 s (antes 1-1,3 s).
* **Plataformas quietas que temblaban en la torre.** La pantalla aplicaba la posición de una plataforma móvil a otra plataforma cuando la lista cambiaba (en la torre aparecen y desaparecen plataformas todo el rato). Ahora cada estado recuerda su lista de plataformas.
* **Recolector de memoria en los ratos libres.** Si al fotograma le sobran más de 20 ms, se limpia la memoria entonces, en vez de que el recolector automático salte en mitad de un fotograma.

## Seguridad

Sin protección, cualquiera conectado a la misma WiFi podría hacerse pasar por el ESP32 (puntos falsos, "nivel superado"), mandarle órdenes al ESP32 o cambiar la configuración desde la web. Ahora:

* **CoAP firmado con HMAC-SHA256.** El servidor y el ESP32 comparten una clave (`clave_coap` en `servidor/seguridad.json` y `CLAVE` en el `main.py` del ESP32; tienen que ser iguales). Cada petición lleva en la Uri-Query `s=<sesión>&c=<contador>&h=<firma>`, con `firma = HMAC-SHA256(clave, "método|ruta|s|c|" + payload)` (8 primeros bytes). Sin la clave no se puede firmar (**autenticidad**), y si se cambia un byte la firma deja de valer (**integridad**). Lo que llega mal se responde con **4.01 Unauthorized**.
* **Anti-repetición.** El contador de cada sesión solo puede subir, así que un mensaje capturado y reenviado se rechaza. El ESP32 empieza una sesión nueva cada vez que arranca. Las órdenes del servidor al ESP32 (`POST /orden`) también van firmadas, con un contador basado en la hora.
* **Web con contraseña** (`clave_web`, por defecto `admin`). La API pide la cabecera `X-Clave`. Tras 5 fallos seguidos, esa IP queda bloqueada 30 s (contra la fuerza bruta).
* **Validación.** `/estado` solo acepta los campos conocidos, con números y un tamaño máximo, y la web rechaza JSON raro o demasiado grande.
* La web tiene un panel **Seguridad** con los ataques bloqueados por el servidor y por el ESP32, y los últimos intentos.

**Demo de ataques:** `servidor/atacante.py` intenta 6 ataques: suplantar al ESP32, firmar con una clave inventada, repetir un mensaje capturado, modificarlo, mandar órdenes falsas al ESP32 y entrar en la web sin contraseña o por fuerza bruta.

```bash
python servidor_coap.py --sin-seguridad     # 1) sin protección: los ataques funcionan
python atacante.py --esp32 <IP del ESP32>   #    (en otra consola)
python servidor_coap.py                     # 2) con protección: "8 de 8 ataques bloqueados"
python atacante.py --esp32 <IP del ESP32>
```

`--sin-seguridad` solo quita las comprobaciones del servidor. El ESP32 sigue rechazando órdenes sin firmar, porque tiene la clave puesta. Si el atacante se ejecuta en el mismo PC que el navegador, la fuerza bruta bloquea también la web durante 30 s; es lo esperado.

**Limitaciones (para la memoria):** HMAC da autenticidad, integridad y protección contra la repetición, pero **no cifra**: con Wireshark se siguen viendo los datos. Para cifrar, el estándar es **DTLS** (CoAPS, puerto 5684) u **OSCORE** (RFC 8613, seguridad a nivel de mensaje CoAP, que es lo más parecido a lo que se ha hecho aquí). No se usan porque en el ESP32, con Bluetooth y WiFi, no queda memoria y aiocoap no los soporta bien en Windows. Además, la clave va escrita en el código (en un producto real iría en una zona protegida de la flash), y el Bluetooth no lleva emparejamiento con PIN.

## Mecánicas

* **Salto más cómodo**: si pulsas saltar un poco antes de tocar el suelo, salta igual; durante 3 fotogramas después de salir de un borde aún se puede saltar; y si sueltas arriba pronto, el salto es más corto.
* **Huecos** en los niveles 1 y 3. Si caes, pierdes una vida y reapareces justo antes del hueco. Si llegas al otro lado por muy poco, Mario se sube al borde.
* **Monedas**: cada 20 monedas, una vida extra (o 500 puntos si ya tienes todas).
* **Enemigos**: se dan la vuelta al chocar entre ellos, en los bordes de las plataformas y ante los huecos; el volador persigue un poco la altura de Mario. Nunca aparecen encima de un hueco ni junto a la meta.

## Nivel 2: la Torre

* La cámara sube sola despacio (empieza a los 2 s), acelera un poco cada cierta altura y te sigue si subes más rápido.
* Hay plataformas que se mueven a los lados (te llevan encima), monedas, y una meta dorada con bandera arriba del todo: al alcanzarla pasas de nivel.
* **Plataformas frágiles** (gris con grietas): al pisarlas tiemblan y se rompen a los 0,6 s, así que hay que saltar enseguida. Nunca salen dos seguidas.
* **Muelles** (rojo, encima de algunas plataformas): al caer encima te lanzan unos 105 px hacia arriba, tres veces un salto normal. Solo funcionan una vez.
* **Si caes por debajo del borde de la pantalla, pierdes la partida** (Game over), aunque te queden vidas. Los enemigos siguen quitando una vida.
* Las plataformas se generan por arriba y siempre se pueden alcanzar: la separación vertical es de 30 px como mucho y el salto llega a 36 px.
* Los enemigos que andan aparecen patrullando algunas plataformas y los voladores cruzan la pantalla.
* La puntuación es la altura alcanzada más 100 puntos por cada enemigo pisado.
* Los parámetros (velocidad, aceleración, separación, ancho de las plataformas, probabilidad de enemigo, de plataforma móvil, frágil, con muelle y de moneda, altura de la meta y colores) están en `niveles.json`.

## Fallos arreglados del código anterior

* **"out of PWM timers:8" / "max pwm count 8".** Es un fallo del driver PWM de MicroPython 1.29 para ESP32 (`ports/esp32/machine_pwm.c`): cuando un buzzer cambia a una frecuencia que ya está usando el otro buzzer, el driver le pasa el temporizador del otro y el suyo se queda ocupado para siempre. Como la melodía y el bajo coinciden a menudo en la misma nota, tras unas cuantas coincidencias se acaban los 8 temporizadores. Ahora los dos buzzers nunca piden la misma frecuencia a la vez (si coinciden, uno sube 1 Hz, que no se oye) y se crean con frecuencias distintas, así que cada uno conserva siempre su temporizador. Además los PWM se crean una sola vez, nunca se hace `deinit()`, el silencio es `duty 0` y todo el audio lo toca un único temporizador de 5 ms. Se ha comprobado con un modelo del driver: sin el arreglo falla al cambio 124, con él no falla en 12 minutos de música con efectos.
* **Música retocada.** Antes cada nota llevaba 20 ms de silencio añadidos, lo que desplazaba el ritmo. Ahora el tempo es exacto, con una pequeña separación entre notas dentro de su duración. Las músicas Torre, Cueva y Calma tienen bajo en el segundo buzzer; cuando suena un efecto, el bajo calla un momento y sigue a tempo. Victoria y Game over callan también la melodía.
* **Los efectos ya no paran el juego.** Antes `play_sequence` bloqueaba el bucle. Ahora el bucle solo pide el efecto y el temporizador de audio lo toca.
* **Sprites desalineados.** La fila 5 de Mario (quieto, saltando y los tres frames de andar) tenía 17 píxeles en vez de 16.
* **Mario flotaba 4 px.** Ahora el suelo está en Y=120 y Mario de pie en Y=104, igual en el ESP32 y en el PC.
* **La línea `P` del BLE.** El ESP32 mandaba 8 campos, el PC esperaba 9 y la descartaba, y además no había scroll. Ahora el protocolo es nuevo y el scroll lo calcula el ESP32.
* **El juego ya no se para por la red.** La red no bloquea: cada fotograma atiende las órdenes pendientes y, cada 0,5 s (o al momento si cambian vidas, puntos o nivel), avisa al servidor con tiempos de espera cortos. El bucle mantiene 20 FPS compensando lo que tarda cada fotograma. (No se usan hilos: en el ESP32 con BLE y WiFi no queda memoria para su pila.)

## Detalles técnicos

**Recursos CoAP del servidor (UDP 5683)**

| Recurso | Método | Contenido |
|---|---|---|
| `/config` | GET | `v=7;d=1;nivel=2;enem=goomba,volador;max=2;mus=torre;vol=50;rst=0` |
| `/estado` | POST | El ESP32 manda `nivel=..;vidas=..;punt=..;ble=..;fin=..;ver=..` y recibe `v=<versión>` |
| `/nivel/<n>` | GET | Modo, ancho, meta, plataformas, huecos, monedas (o parámetros de la torre) y la línea de escenario para el cliente |
| `/enemigo/<nombre>` | GET | Sprites, velocidad, si se puede pisar, si vuela y si deja caparazón |
| `/sprite/<nombre>` | GET | `paleta;píxeles`, con 2 píxeles por carácter (128 caracteres) |
| `/musica/<nombre>` | GET | `L=<inicio del bucle>` y la melodía como `frecuencia:ms`; si tiene bajo, `BL=` y `B=` (más de 1 KB, va por bloques, Block2) |
| `/efectos` | GET | Todos los efectos de sonido |
| `/.well-known/core` | GET | Lista de recursos |

El ESP32 escucha en UDP 5683 la orden `POST /orden`, que el servidor envía cuando cambias algo en la web. Además avisa en `/estado` cada segundo, así que, aunque una orden se pierda, el cambio llega igualmente. CoAP está implementado a mano en `coap_mini.py`: mensajes confirmables con reintentos, descarga por bloques y respuestas separadas. No hace falta instalar ninguna librería en el ESP32.

**Protocolo BLE ESP32 → PC** (líneas de texto)

* `K,<id>,<paleta>;<píxeles>`: un sprite. Solo se manda al sincronizar o cuando cambian los datos.
* `E,modo:h;nivel:1;ancho:1280;meta:1216;huecos:328-24|...;cielo:5c94fc;...`: el escenario.
* `F,x:y:w:t/...`: las plataformas (`t` 0 normal, 1 meta, 2 móvil, 3 frágil, 4 con muelle, 5 rompiéndose). Se manda solo cuando cambian.
* `C,x:y/...`: las monedas que quedan. Se manda solo cuando cambian.
* `P,camx,camy,mx,my,sprite,flip,inv,vidas,puntos,msg,monedas;spr:x:y:flip/...;i:x/...`: el estado de cada fotograma (la última parte es la x de las plataformas móviles). Ocupa unos 50 bytes y solo se manda si cambia.

**PC → ESP32**: `SYNC` pide que se reenvíe todo.
