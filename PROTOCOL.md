# Chora Remote — protocolo v1

Contrato entre la app Android (fork de Chora) y el mando de PC.

- Transporte: **WebSocket** en el puerto **30001**.
- Descubrimiento: **mDNS `_chora-remote._tcp`** + **broadcast UDP :30002**.
- Todos los mensajes son JSON con un campo `data` que es **una cadena JSON** (doble codificación).

## Mensajes del dispositivo

```json
{"type":"hello","status":"ok","data":"{\"name\":\"Chora M21\",\"pairing\":true,\"paired\":0}"}
{"type":"notification","status":"ok","data":"{\"currentTrack\":{\"title\":\"Ditto\",\"artist\":\"NewJeans\",\"album\":\"OMG\",\"playing\":true,\"positionMs\":0,\"index\":0,\"items\":3}}"}
{"type":"pair","status":"ok","data":"{\"token\":\"<64 hex>\",\"name\":\"Chora M21\"}"}
{"type":"auth","status":"ok"}
{"type":"message","status":"error","data":"PIN incorrecto o caducado"}
```

## Mensajes del PC

```json
{"type":"pair","data":"{\"pin\":\"123456\",\"name\":\"PC-Alex\"}"}
{"type":"auth","data":"{\"token\":\"<64 hex>\"}"}
{"type":"command","token":"<64 hex>","data":"{\"command\":\"next\",\"data\":\"\"}"}
{"type":"unpair","token":"<64 hex>"}
```

## Emparejamiento

1. La app muestra un **PIN de 6 dígitos**, válido 5 minutos, en una notificación.
2. El PC envía `pair` con ese PIN y su nombre.
3. La app emite un **token de 32 bytes**; guarda solo su **SHA-256**.
4. El PC guarda el token en `~/.config/chora-remote/token.json` (modo 600).
5. En cada conexión, el PC manda `auth` con el token.
6. Desvincular: desde la notificación de la app (borra todos) o con `unpair` (borra ese PC).

Sin `auth` o `pair` correctos, el servidor cierra la conexión con código **1008** y no
entrega ni el track actual.

## Comandos

| Comando | `data` | Efecto |
|---|---|---|
| `play` / `pause` | — | reproducción |
| `next` / `prev` | — | pista siguiente/anterior |
| `seek` | segundos | salto en la pista |
| `skipTo` | índice | salto en la cola |
| `shufflePlaylist` | — | alterna aleatorio |
| `playPlaylist` | `id\|track` | carga playlist del servidor |
| `playAlbum` | `id\|track` | carga las pistas del álbum |
| `getSongs` | — | hasta 500 canciones: `{id,title,artist,album}` |
| `getAlbums` | — | hasta 500 álbumes: `{id,name,artist}` |
| `playSong` | id | reproduce la biblioteca desde esa canción |
| `playAll` | — | reproduce toda la biblioteca en orden aleatorio |
| `playLibrary` | — | reproduce toda la biblioteca ordenada por nombre |
| `getPlaylists` | — | devuelve `playlists` por notificación |
| `state` | — | devuelve el track actual |

## Descubrimiento

- **mDNS**: servicio `_chora-remote._tcp`, TXT `name=Chora M21`, puerto 30001.
- **UDP**: el PC envía `CHORA_REMOTE_DISCOVER` a `255.255.255.255:30002`; el
  dispositivo responde `{"ip":"...","port":30001,"name":"Chora M21"}`.

## Requisito Android 17

La app es `targetSdk 37`, así que necesita el permiso runtime
`android.permission.ACCESS_LOCAL_NETWORK` para abrir sockets en la LAN. Está
declarado en el manifest y se solicita en `MainActivity`. En Android 13 (FiiO M21)
no aplica.
