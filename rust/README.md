# Chora Remote (Rust + Tauri)

Mando de escritorio **ligero** para Chora: misma UI que la versión web, pero en un
binario único con ventana nativa. Sin Python, sin Electron, sin Node.

- **Tauri v2** (ventana con el webview del sistema) + backend en **Rust**
- Servidor local en `127.0.0.1:8791` que sirve la UI embebida
- Cliente WebSocket contra la app Android (`ws://<ip>:30001`)
- Descubrimiento por broadcast UDP (`:30002`), emparejamiento por PIN y token
- Token y dispositivo recordados en `~/.config/chora-remote/`

## Compilar

Tauri en Linux necesita las cabeceras de WebKit (no solo el runtime):

```bash
sudo apt install libwebkit2gtk-4.1-dev libssl-dev libayatana-appindicator3-dev \
                 librsvg2-dev pkg-config build-essential
cargo build --release
```

Sin root, se puede compilar en un contenedor con la misma base que el host:

```bash
docker run --rm -v "$PWD":/app -w /app rust:1.99-bookworm bash -c \
  "apt-get update -qq && apt-get install -y -qq libwebkit2gtk-4.1-dev libssl-dev \
   libayatana-appindicator3-dev librsvg2-dev pkg-config build-essential >/dev/null && \
   cargo build --release"
```

## Ejecutar

```bash
./target/release/chora-remote
```

La ventana carga `http://127.0.0.1:8791`. La primera vez pide el PIN que muestra la app
Android en su notificación; después reconecta sola.

Variables de entorno:

- `CHORA_DEVICE=192.168.1.40:30001` — fuerza el dispositivo

## Bandeja del sistema

- Al cerrar la ventana **no se cierra la app**: se oculta y queda el icono en el panel.
- Clic en el icono → menú con **Abrir / Anterior / Reproducir / Pausar / Siguiente / Salir**.
- "Abrir" restaura la ventana; "Salir" termina el proceso.
- Requiere `libayatana-appindicator3-1` (y en GNOME, la extensión AppIndicator).

## Qué incluye

- Ahora suena: título, artista, álbum, progreso y tiempos
- Cola real del reproductor, con salto a cualquier pista
- Playlists / Álbumes / Canciones con filtro
- Shuffle, anterior, play/pausa, siguiente, toda la biblioteca

Mismo protocolo que `../chora-remote/PROTOCOL.md` (v1).

## Estado

Compilado en contenedor con Rust 1.99 y Tauri v2. Requiere en tiempo de ejecución
`libwebkit2gtk-4.1-0`, `libsoup-3.0-0` y `libgtk-3-0` (presentes en Ubuntu 26.04).
