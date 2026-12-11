# Chora Remote (PC)

Mando de escritorio para la app [Chora](https://github.com/CraftWorksMC/Chora) forkeada
con control LAN. Descubre el dispositivo en la red, se empareja con un PIN y lo maneja
desde el navegador: transporte, playlists, álbum y estado en vivo.

```
navegador ──HTTP──> remote.py ──WS :30001──> Chora (Android/DAP)
                        └──mDNS/UDP :30002──> descubrimiento
```

## Instalación

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
```

## Uso

```bash
# 1) busca en la LAN y abre el mando
.venv/bin/python remote.py --discover

# 2) o con IP fija y PIN directo
.venv/bin/python remote.py --device 192.168.1.50:30001 --pin 123456

# 3) olvidar este PC (borra el token local)
.venv/bin/python remote.py --unpair
```

Abre `http://127.0.0.1:8791`. Si no está emparejado, pide el PIN que muestra la app
en su notificación.

El mando funciona como un reproductor remoto al estilo Spotify Connect:

- **Ahora suena**: titulo, artista, album, barra de progreso y tiempos en vivo.
- **Cola**: las pistas cargadas en el movil, con la actual marcada; tocar una salta a ella.
- **Playlists / Albumes / Canciones**: la biblioteca del dispositivo, con filtro; tocar
  reproduce en el movil.
- Controles: shuffle, anterior, play/pausa, siguiente y "reproducir toda la biblioteca".
- Sin campos de ID: todo se elige de las listas, igual que en la app movil.

## Emparejamiento

- PIN de 6 dígitos, caduca a los 5 minutos, se regenera al emparejar.
- Token de 32 bytes, guardado en `~/.config/chora-remote/token.json` (600).
- Reconexión automática: no vuelve a pedir PIN salvo que la app te desvincule.
- La app guarda solo el SHA-256 del token.

Protocolo completo: [PROTOCOL.md](PROTOCOL.md).

## Probar sin el dispositivo

```bash
.venv/bin/python mock_device.py     # PIN 123456, mDNS + UDP + WS
.venv/bin/python remote.py --discover
```

El simulador imita el `RemoteControlServer` de la app: mismo handshake, mismo
emparejamiento y mismos comandos.

## Estado verificado

Probado contra `mock_device.py` (2026-12-11):

- descubrimiento por mDNS y por UDP ✔
- PIN incorrecto rechazado ✔
- PIN correcto → token emitido y guardado con permisos 600 ✔
- comando sin emparejar → 403 ✔
- `next`/`prev` cambian el track ✔
- reconexión con token guardado, sin PIN ✔
- `--unpair` borra el token ✔

No probado todavía contra el FiiO M21 real: falta instalar el APK del fork.
