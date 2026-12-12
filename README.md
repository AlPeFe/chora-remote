# kiku

![licencia](https://img.shields.io/badge/licencia-MIT-blue)
![plataformas](https://img.shields.io/badge/plataformas-Linux%20%7C%20Windows-2ea043)
![linux](https://img.shields.io/badge/linux-5,3%20MB-555)
![windows](https://img.shields.io/badge/windows-3,8%20MB-555)

Mando de escritorio para **kiku**, la app Android de música autoalojada (Subsonic /
Navidrome / OpenSubsonic). El móvil reproduce; el PC controla.

```
┌──────────────┐   HTTP 127.0.0.1:8791   ┌──────────────┐   WS :30001   ┌───────────────┐
│  ventana     │ ──────────────────────> │   backend    │ ────────────> │  kiku        │
│  (webview)   │                         │  (Rust/Py)   │               │  Android/DAP  │
└──────────────┘                         └──────────────┘               └───────────────┘
                                                 │
                                                 └── mDNS · UDP :30002 · escaneo /24
```

No usa la nube, ni cuentas, ni un servidor intermedio: habla directo con la app por la LAN.

---

## Dos implementaciones

| | **Rust + Tauri** (recomendada) | Python |
|---|---|---|
| Ruta | `rust/` | `remote.py` |
| Ejecutable | binario único, ventana nativa + bandeja | script + navegador |
| Tamaño | **5,3 MB** (Linux) · **3,8 MB** (Windows) | venv de ~10 MB |
| Dependencias | webview del sistema | Python 3.11+ |
| Uso | día a día | pruebas, hacking, referencia |

Comparten el mismo [protocolo](PROTOCOL.md) y el mismo `~/.config/kiku/`.

---

## Estado

Verificado contra un dispositivo real (Xiaomi Mi Note 10 Lite, Android 12) y contra
redes reales:

| Función | Estado |
|---|---|
| Descubrimiento (mDNS / UDP deduplicado / escaneo) | ✔ encuentra el móvil en 5,3 s |
| Emparejamiento por PIN + token persistente + desvinculación | ✔ |
| Estado en vivo (título, artista, posición, duración, volumen, repetición) | ✔ |
| Cola real (saltar, añadir, reproducir siguiente, quitar, vaciar) | ✔ |
| `next` / `prev` / `pause` / `play` / `seek` interactivo / volumen | ✔ |
| Playlists: detalle, crear, añadir/quitar canciones y eliminar (Navidrome/Subsonic) | ✔ |
| Biblioteca: álbumes (con vista de pistas), canciones y búsqueda en servidor | ✔ |
| Bandeja: cerrar oculta, menú de control | ✔ Linux (probado con Xvfb) |
| Doze / App Standby con música sonando | ✔ la conexión no se pierde |

No verificado todavía: ejecución en un Windows real (compila en CI con `PE32+ GUI`);
playlists con Navidrome; FiiO M21 (Android 13).

---

## Instalación

### Windows 10/11 x64

1. Descarga `kiku-remote-windows-x86_64.exe` del [último release](../../releases/latest).
2. Ejecútalo. Requiere **WebView2** (incluido en Windows 11; en Windows 10, el
   *Evergreen Runtime* de Microsoft).
3. La primera vez, escribe el PIN que muestra la app en el móvil.

No hay instalador: es un ejecutable portable.

### Linux — Arch, CachyOS, Manjaro

```bash
sudo pacman -S webkit2gtk-4.1 gtk3 libayatana-appindicator
chmod +x kiku-remote-linux-x86_64
./kiku-remote-linux-x86_64
```

### Linux — Ubuntu 24.04+ / Debian 13+

```bash
sudo apt install libwebkit2gtk-4.1-0 libgtk-3-0 libayatana-appindicator3-1
chmod +x kiku-remote-linux-x86_64
./kiku-remote-linux-x86_64
```

En **KDE Plasma** el icono de la bandeja funciona sin extensiones (StatusNotifier).
En **GNOME** necesitas la extensión *AppIndicator and KStatusNotifierItem*.

### Desde el código

```bash
cd rust
cargo build --release
./target/release/kiku-remote
```

Sin las cabeceras de WebKit en el sistema (caso habitual en servidores), se compila en
contenedor con la imagen incluida:

```bash
docker build -t kiku-tauri-builder -f rust/Dockerfile.build rust
docker run --rm -v "$PWD/rust":/app -w /app kiku-tauri-builder cargo build --release
```

### Versión Python (desarrollo)

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python remote.py --discover
```

---

## Uso

1. **En el móvil**: abre kiku y pon algo a sonar (así arranca el servicio, que es donde
   vive el servidor de control).
2. **En el PC**: lanza `kiku-remote`.
3. Pulsa **Buscar dispositivo**. Si la red filtra multicast, escribe `ip:puerto` a mano.
4. Escribe el **PIN de 6 dígitos** de la notificación de kiku. Solo hace falta una vez.

![Panel de emparejamiento](docs/pairing.png)

A partir de ahí, el mando se abre directo:

![Mando](docs/ui.png)

### Qué puedes hacer

| Zona | Acción |
|---|---|
| **Ahora suena** | título, artista, álbum, barra de progreso interactiva (`seek`) y tiempos |
| **Controles** | aleatorio, anterior, play/pausa, siguiente, repetición (`off`/`all`/`one`) y slider de volumen |
| **Cola** | pistas cargadas en el móvil; saltar, quitar pistas o vaciar la cola |
| **Playlists** | ver pistas de cada playlist, crear/eliminar playlists y añadir o quitar canciones (Navidrome/Subsonic) |
| **Álbumes / Canciones / Buscar** | explorar pistas de un álbum, buscar en todo el servidor, añadir a cola (`+`), reproducir siguiente (`⏭`) o añadir a playlist (`☰`) |
| **Bandeja** | Abrir · Anterior · Reproducir · Pausar · Siguiente · Salir |

Cerrar la ventana **no cierra la app**: se oculta en la bandeja y sigue controlando.

---

## Descubrimiento

Se intenta en cascada, porque en la práctica ninguna red es fiable:

| Nivel | Mecanismo | Cuándo funciona |
|---|---|---|
| 1 | **mDNS** `_kiku._tcp` | redes con multicast bien configurado (instantáneo) |
| 2 | **broadcast UDP** `:30002` | redes sin IGMP snooping |
| 3 | **escaneo TCP del /24** al puerto 30001 | siempre; ~2,5 s extra |

Cada IP abierta se valida con el handshake WebSocket, así que no aparecen falsos
positivos. En la red de pruebas, mDNS y broadcast **no cruzaban** (multicast filtrado
entre Wi-Fi y cable) y el escaneo encontró el móvil igualmente.

También puedes fijar el dispositivo:

```bash
KIKU_DEVICE=192.168.1.40:30001 kiku-remote
```

o elegirlo una vez en la UI (se recuerda en `~/.config/kiku/device`).

---

## Seguridad

- **Emparejamiento obligatorio**: sin `auth` o `pair` válidos, el servidor cierra la
  conexión (código 1008) y no entrega ni el estado.
- **PIN de 6 dígitos**, de un solo uso, visible solo en la notificación del dispositivo.
  Se regenera al emparejar o al reiniciar el servicio.
- **Token de 32 bytes**; la app guarda únicamente su **SHA-256**. El PC lo guarda en
  `~/.config/kiku/token.json` con permisos `600`.
- **Solo LAN**. El puerto 30001 no debe exponerse a Internet (no hay TLS ni rate limit).
- Desvincular: desde la notificación de kiku ("Desvincular PCs") o con
  `.venv/bin/python remote.py --unpair`.

---

## API local

El backend sirve la UI y una API mínima en `127.0.0.1:8791` (útil para scripts):

| Endpoint | Devuelve |
|---|---|
| `GET /api/state` | conexión, autorización, `supports_playlists` y `currentTrack` |
| `GET /api/library?kind=getQueue\|getPlaylists\|getPlaylistSongs\|getAlbums\|getAlbumSongs\|getSongs\|search&data=<arg>` | listas, detalle y resultados de búsqueda |
| `GET /api/cmd?c=<comando>&data=<dato>` | ejecuta un comando (con correlación `reqId`) |
| `GET /api/pair?pin=123456` | empareja y guarda el token |
| `GET /api/unpair` | desvincula este PC y borra el token |
| `GET /api/discover` | dispositivos encontrados |
| `GET /api/device?addr=ip:puerto` | fija el dispositivo |

Comandos:
- **Reproducción**: `play`, `pause`, `next`, `prev`, `seek`, `skipTo`, `shufflePlaylist`, `repeatMode`, `volume`, `state`.
- **Playlists**: `getPlaylists`, `getPlaylistSongs`, `playPlaylist`, `createPlaylist`, `addToPlaylist`, `removeFromPlaylist`, `deletePlaylist`.
- **Biblioteca y cola**: `getAlbums`, `getAlbumSongs`, `playAlbum`, `getSongs`, `search`, `playSong`, `playAll`, `playLibrary`, `getQueue`, `addToQueue`, `playNext`, `removeFromQueue`, `moveQueueItem`, `clearQueue`.

---

## Estructura

```
.
├── rust/                  # implementación recomendada
│   ├── src/main.rs        # backend: WS, HTTP, descubrimiento, bandeja
│   ├── ui/index.html      # interfaz (embebida en el binario)
│   ├── icons/
│   └── Dockerfile.build   # compilación sin cabeceras en el host
├── remote.py              # implementación Python
├── discovery.py           # mDNS + UDP para Python
├── mock_device.py         # simulador del dispositivo (sin móvil)
├── ui.html                # UI servida por la versión Python
├── PROTOCOL.md            # contrato entre app y mando
└── .github/workflows/     # CI: Linux + Windows y release al etiquetar
```

---

## Problemas conocidos

| Síntoma | Causa | Solución |
|---|---|---|
| "No encontré nada" | multicast y broadcast filtrados | usa `ip:puerto` manual |
| "PIN incorrecto" | PIN viejo en una versión anterior a 1.31.10 | actualiza la app Android |
| Conecta y cae al rato | el sistema mató el proceso de kiku | exclúyela del ahorro de batería |
| `Address already in use` | reinicio rápido del servicio | corregido con `SO_REUSEADDR` (≥1.31.4) |
| El icono no aparece en GNOME | falta la extensión AppIndicator | instálala o usa KDE |
| `Player is accessed on the wrong thread` | acceso a Media3 fuera del hilo principal | corregido en 1.31.4 |

---

## Desarrollo

Sin dispositivo real:

```bash
.venv/bin/python mock_device.py     # PIN 123456 · WS + mDNS + UDP
.venv/bin/python remote.py --discover
```

El simulador imita el `RemoteControlServer` de la app: mismo handshake, mismo
emparejamiento y mismos comandos.

Tests manuales que se usaron para validar (repetibles):

```bash
# ¿responde el estado?
curl -s http://127.0.0.1:8791/api/state
# ¿ve el móvil?
curl -s http://127.0.0.1:8791/api/discover
# ¿suena y avanza?
curl -s http://127.0.0.1:8791/api/cmd?c=playAll && sleep 5 \
  && curl -s http://127.0.0.1:8791/api/state
```

---

## Licencia

MIT. La app Android de la que depende es un fork de
[CraftWorksMC/Chora](https://github.com/CraftWorksMC/Chora) (Apache-2.0) con el
servidor de control añadido: [AlPeFe/kiku](https://github.com/AlPeFe/kiku).
