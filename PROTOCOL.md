# kiku — protocolo v1.1

Contrato entre la app Android (`kiku`) y el mando de PC (`kiku-remote`). Totalmente retrocompatible con v1.

- Transporte: **WebSocket** en el puerto **30001**.
- Descubrimiento: **mDNS `_kiku._tcp`** (+ `_chora-remote._tcp` legacy) + **broadcast UDP :30002** (`KIKU_DISCOVER`).
- Todos los mensajes son JSON con un campo `data` que es **una cadena JSON** (doble codificación).
- Correlación opcional: el cliente puede incluir `"reqId": "<id>"` en cualquier mensaje; el servidor lo devuelve en la respuesta o error correspondiente.

## Mensajes del dispositivo

```json
{"type":"hello","status":"ok","data":"{\"name\":\"kiku M21\",\"pairing\":true,\"paired\":0,\"protocol\":\"1.1\",\"supportsPlaylists\":true}"}
{"type":"notification","status":"ok","data":"{\"currentTrack\":{\"id\":\"...\",\"title\":\"Ditto\",\"artist\":\"NewJeans\",\"album\":\"OMG\",\"playing\":true,\"positionMs\":0,\"durationMs\":185000,\"index\":0,\"items\":3,\"shuffle\":false,\"repeat\":\"off\",\"volume\":65,\"supportsPlaylists\":true}}"}
{"type":"pair","status":"ok","data":"{\"token\":\"<64 hex>\",\"name\":\"kiku M21\"}"}
{"type":"auth","status":"ok"}
{"type":"message","status":"error","data":"PIN incorrecto o caducado"}
```

## Mensajes del PC

```json
{"type":"pair","data":"{\"pin\":\"123456\",\"name\":\"PC-Alex\"}"}
{"type":"auth","data":"{\"token\":\"<64 hex>\"}"}
{"type":"command","token":"<64 hex>","reqId":"1","data":"{\"command\":\"next\",\"data\":\"\"}"}
{"type":"unpair","token":"<64 hex>"}
```

## Emparejamiento

1. La app muestra un **PIN de 6 dígitos** en una notificación persistente. El PIN permanece activo mientras el servicio corre y se regenera al usarse o al desvincular.
2. El PC envía `pair` con ese PIN y su nombre.
3. La app emite un **token de 32 bytes**; guarda solo su **SHA-256**.
4. El PC guarda el token en `~/.config/kiku/token.json` (modo `600`).
5. En cada conexión, el PC manda `auth` con el token.
6. Desvincular: desde la notificación de la app (borra todos los tokens y expulsa de inmediato a las sesiones abiertas con código `1008`) o con `unpair` (borra ese PC).

Sin `auth` o `pair` correctos, el servidor cierra la conexión con código **1008** y no entrega estado.

## Comandos

### Reproducción y estado

| Comando | `data` | Efecto / Respuesta |
|---|---|---|
| `play` / `pause` | — | reproducción |
| `next` / `prev` | — | pista siguiente/anterior |
| `seek` | segundos | salto en la pista |
| `skipTo` | índice | salto en la cola |
| `shufflePlaylist` | — | alterna modo aleatorio |
| `repeatMode` | `off` \| `all` \| `one` \| vacío | fija o alterna modo de repetición |
| `volume` | `0..100` \| `+` \| `-` | ajusta el volumen multimedia del dispositivo |
| `state` | — | devuelve `currentTrack` |

### Playlists

| Comando | `data` | Efecto / Respuesta |
|---|---|---|
| `getPlaylists` | — | devuelve `{playlists: [{id, name}], supportsPlaylists}` |
| `getPlaylistSongs` | `playlistId` | devuelve `{playlistId, songs: [{id, title, artist, album}]}` |
| `playPlaylist` | `id\|track` | carga y reproduce la playlist desde `track` |
| `createPlaylist` | `{"name":"...","songIds":[...],"public":false}` o nombre | crea playlist (requiere proveedor con playlists) y devuelve `{created, playlists}` |
| `addToPlaylist` | `{"playlistId":"...","songIds":[...]}` o `playlistId\|id1,id2` | añade canciones a una playlist |
| `removeFromPlaylist` | `{"playlistId":"...","songIds":[...]}` o `playlistId\|id1,id2` | quita canciones de una playlist |
| `deletePlaylist` | `playlistId` | elimina la playlist |

### Biblioteca y cola

| Comando | `data` | Efecto / Respuesta |
|---|---|---|
| `getAlbums` | — | hasta 500 álbumes: `{id, name, artist}` |
| `getAlbumSongs` | `albumId` | devuelve `{albumId, songs: [...]}` |
| `playAlbum` | `id\|track` | reproduce las pistas del álbum |
| `getSongs` | — | hasta 500 canciones: `{id, title, artist, album}` |
| `search` | texto | búsqueda en el proveedor: `{query, songs, albums}` |
| `playSong` | `id` | reproduce desde esa canción |
| `playAll` / `playLibrary` | — | reproduce toda la biblioteca (aleatorio / por nombre) |
| `getQueue` | — | devuelve `{queue: [{index, id, title, artist, album}], index}` |
| `addToQueue` | `songId` | añade la canción al final de la cola y devuelve `queue` |
| `playNext` | `songId` | inserta la canción justo después de la actual y devuelve `queue` |
| `removeFromQueue` | `index` | elimina un elemento de la cola y devuelve `queue` |
| `moveQueueItem` | `from\|to` | reordena la cola y devuelve `queue` |
| `clearQueue` | — | vacía la cola y devuelve `queue` |

## Descubrimiento

- **mDNS**: servicio `_kiku._tcp`, puerto `30001` (con `MulticastLock` activo en Android).
- **UDP**: el PC envía `KIKU_DISCOVER` a `255.255.255.255:30002`; el dispositivo responde `{"ip":"...","port":30001,"name":"kiku M21"}`.
- **Escaneo TCP** (respaldo en Rust): prueba `:30001` en el `/24` local si mDNS y UDP no responden.

## Requisito Android 17

La app es `targetSdk 37`, así que necesita el permiso runtime `android.permission.ACCESS_LOCAL_NETWORK` para abrir sockets en la LAN (declarado en el manifest y solicitado en `MainActivity`). En Android 13 (FiiO M21) no aplica.
