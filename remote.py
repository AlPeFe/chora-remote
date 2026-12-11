#!/usr/bin/env python3
"""Chora Remote — mando de PC para la app Chora con control LAN.

Flujo:
  1. Descubre la app en la LAN (mDNS, o broadcast UDP de respaldo).
  2. Empareja una vez con el PIN de 6 dígitos que muestra la app.
  3. Guarda el token en ~/.config/chora-remote/token.json y reconecta solo.

Uso:
  .venv/bin/python remote.py --discover          # busca y conecta
  .venv/bin/python remote.py --device 192.168.1.50:30001 --pin 123456
  .venv/bin/python remote.py --unpair            # olvida el token
"""
from __future__ import annotations

import argparse
import asyncio
import json
import pathlib
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs

import websockets

from discovery import discover

CONFIG_DIR = pathlib.Path.home() / ".config" / "chora-remote"
TOKEN_FILE = CONFIG_DIR / "token.json"

STATE = {
    "connected": False,
    "authorized": False,
    "needs_pairing": False,
    "device": "",
    "device_name": "",
    "last_event": None,
    "last_error": None,
    "sent": [],
    "track": None,
}
CONFIG = {"device": "127.0.0.1:30001", "pin": ""}
LOOP = None
WS = None
PAIR_FUTURE = None
LIB_FUTURE = None


def load_tokens() -> dict:
    try:
        return json.loads(TOKEN_FILE.read_text())
    except Exception:
        return {}


def save_token(device: str, token: str) -> None:
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    tokens = load_tokens()
    tokens[device] = token
    TOKEN_FILE.write_text(json.dumps(tokens, indent=1))
    TOKEN_FILE.chmod(0o600)


def get_token(device: str) -> str | None:
    return load_tokens().get(device)


def drop_token(device: str) -> None:
    tokens = load_tokens()
    if tokens.pop(device, None) is not None:
        TOKEN_FILE.write_text(json.dumps(tokens, indent=1))


def track_of(raw: str):
    try:
        msg = json.loads(raw)
    except Exception:
        return None
    if msg.get("type") != "notification":
        return None
    try:
        body = json.loads(msg.get("data", "{}"))
    except Exception:
        return None
    if "currentTrack" in body:
        return body["currentTrack"]
    return None


async def send_raw(payload: dict):
    ws = WS
    if ws is None:
        return False, "sin conexión"
    await ws.send(json.dumps(payload))
    return True, "ok"


async def handshake(ws):
    """Espera hello y autentica con el token guardado, si existe."""
    try:
        raw = await asyncio.wait_for(ws.recv(), timeout=5)
    except Exception:
        return
    STATE["last_event"] = raw[:2000]
    try:
        msg = json.loads(raw)
    except Exception:
        return
    if msg.get("type") == "hello":
        try:
            info = json.loads(msg.get("data", "{}"))
        except Exception:
            info = {}
        STATE["device_name"] = info.get("name", "")
    token = get_token(CONFIG["device"])
    if token:
        await ws.send(json.dumps({"type": "auth", "data": json.dumps({"token": token})}))
    else:
        STATE["needs_pairing"] = True


async def pair_with_pin(pin: str):
    global PAIR_FUTURE
    if not pin:
        return False, "falta el PIN (míralo en la notificación del móvil)"
    ws = WS
    if ws is None:
        return False, "sin conexión"
    fut = asyncio.get_running_loop().create_future()
    PAIR_FUTURE = fut
    await ws.send(json.dumps({
        "type": "pair",
        "data": json.dumps({"pin": pin, "name": socket.gethostname()}),
    }))
    try:
        ok, msg = await asyncio.wait_for(fut, timeout=8)
    except asyncio.TimeoutError:
        return False, "el dispositivo no respondió al emparejamiento"
    finally:
        PAIR_FUTURE = None
    return ok, msg


async def fetch_library(command: str):
    """Pide playlists/albumes/canciones y espera la notificacion con la lista."""
    global LIB_FUTURE
    ws = WS
    if ws is None or not STATE["authorized"]:
        return None
    fut = asyncio.get_running_loop().create_future()
    LIB_FUTURE = fut
    try:
        await ws.send(json.dumps({
            "type": "command",
            "token": get_token(CONFIG["device"]) or "",
            "data": json.dumps({"command": command, "data": ""}),
        }))
        return await asyncio.wait_for(fut, timeout=12)
    except asyncio.TimeoutError:
        return None
    finally:
        LIB_FUTURE = None


async def ws_worker():
    global WS
    while True:
        url = f"ws://{CONFIG['device']}"
        STATE["device"] = CONFIG["device"]
        try:
            async with websockets.connect(url, open_timeout=5, ping_interval=20) as ws:
                WS = ws
                STATE["connected"] = True
                STATE["last_error"] = None
                await handshake(ws)
                async for raw in ws:
                    STATE["last_event"] = raw[:2000]
                    try:
                        msg = json.loads(raw)
                    except Exception:
                        continue
                    mtype = msg.get("type")
                    if mtype == "auth" and msg.get("status") == "ok":
                        STATE["authorized"] = True
                        STATE["needs_pairing"] = False
                    elif mtype == "pair" and msg.get("status") == "ok":
                        try:
                            data = json.loads(msg.get("data", "{}"))
                        except Exception:
                            data = {}
                        token = data.get("token")
                        if token:
                            save_token(CONFIG["device"], token)
                            STATE["authorized"] = True
                            STATE["needs_pairing"] = False
                            STATE["device_name"] = data.get("name", STATE["device_name"])
                        if PAIR_FUTURE and not PAIR_FUTURE.done():
                            PAIR_FUTURE.set_result((True, "ok"))
                    elif msg.get("status") == "error":
                        STATE["last_error"] = msg.get("data")
                        if PAIR_FUTURE and not PAIR_FUTURE.done():
                            PAIR_FUTURE.set_result((False, STATE["last_error"]))
                        if "token" in (msg.get("data") or ""):
                            drop_token(CONFIG["device"])
                            STATE["authorized"] = False
                            STATE["needs_pairing"] = True
                    else:
                        track = track_of(raw)
                        if track:
                            STATE["track"] = track
                        if LIB_FUTURE and not LIB_FUTURE.done():
                            try:
                                body = json.loads(msg.get("data", "{}"))
                            except Exception:
                                body = {}
                            if any(k in body for k in ("albums", "songs", "playlists", "queue")):
                                LIB_FUTURE.set_result(body)
        except Exception as e:
            STATE["last_error"] = f"{type(e).__name__}: {e}"
        finally:
            WS = None
            STATE["connected"] = False
            STATE["authorized"] = False
        await asyncio.sleep(3)


def submit(coro_factory, timeout=6):
    fut = asyncio.run_coroutine_threadsafe(coro_factory(), LOOP)
    try:
        return fut.result(timeout=timeout)
    except Exception as e:
        return False, str(e)


HTML = """<!doctype html>
<html lang="es"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Chora Remote</title>
<style>
:root{color-scheme:dark}
*{box-sizing:border-box}
body{margin:0;font:15px/1.5 system-ui,sans-serif;background:#0d1017;color:#e7ecf3;
     display:flex;justify-content:center;padding:24px}
.card{width:100%;max-width:560px;background:#151a24;border:1px solid #232b3a;border-radius:18px;padding:22px}
h1{font-size:17px;margin:0 0 4px}
.sub{font-size:12px;color:#8b97ab;margin-bottom:18px}
.pill{display:inline-block;font-size:11px;padding:2px 9px;border-radius:99px;margin-left:8px}
.on{background:#123a24;color:#4ade80;border:1px solid #1e6b40}
.warn{background:#3a3116;color:#fbbf24;border:1px solid #6b551e}
.off{background:#3a1620;color:#f87171;border:1px solid #6b1e2c}
.now{background:#0d1119;border:1px solid #232b3a;border-radius:12px;padding:14px;margin-bottom:16px;min-height:64px}
.now b{display:block;font-size:15px;color:#fff}
.now span{color:#8b97ab;font-size:13px}
.grid{display:grid;grid-template-columns:repeat(4,1fr);gap:10px;margin-bottom:16px}
button{font:inherit;font-weight:600;padding:12px 8px;border-radius:12px;cursor:pointer;
       border:1px solid #2b3548;background:#1c2433;color:#e7ecf3}
button:hover{background:#243047}
button.primary{background:#2f6df6;border-color:#2f6df6;color:#fff}
.row{display:flex;gap:8px;margin-bottom:12px}
input{flex:1;font:inherit;padding:10px 12px;border-radius:10px;border:1px solid #2b3548;
      background:#0d1119;color:#e7ecf3;min-width:0}
label{font-size:11px;color:#8b97ab;text-transform:uppercase;letter-spacing:.6px}
pre{background:#0d1119;border:1px solid #232b3a;border-radius:10px;padding:10px;font-size:11px;
    max-height:120px;overflow:auto;white-space:pre-wrap;margin:0}
.pair{background:#1a1508;border:1px solid #6b551e;border-radius:12px;padding:14px;margin-bottom:16px}
.pair h2{font-size:13px;margin:0 0 8px;color:#fbbf24}
.hint{font-size:11px;color:#6b7688;margin-top:12px}
.list{max-height:320px;overflow:auto;border:1px solid #232b3a;border-radius:10px;background:#0d1119}
.item{padding:9px 12px;border-bottom:1px solid #1c2433;cursor:pointer;font-size:13px}
.item:last-child{border-bottom:0}
.item:hover{background:#1a2231}
.item b{color:#fff;font-weight:600}
.item span{color:#8b97ab;font-size:11px;display:block}
</style></head><body>
<div class="card">
  <h1>Chora Remote <span id="dot" class="pill off">...</span></h1>
  <div class="sub" id="dev"></div>

  <div class="pair" id="pairbox" style="display:none">
    <h2>Emparejar este PC</h2>
    <div class="row" style="margin:0">
      <input id="pin" placeholder="PIN de 6 dígitos" maxlength="6">
      <button class="primary" onclick="pair()">Emparejar</button>
    </div>
    <div class="hint">El PIN aparece en la notificación de Chora, en el móvil.</div>
  </div>

  <div class="now">
    <b id="t-title">Sin datos del reproductor</b>
    <span id="t-artist">—</span>
  </div>

  <div class="grid">
    <button onclick="cmd('prev')">⏮</button>
    <button class="primary" onclick="cmd('play')">▶</button>
    <button onclick="cmd('pause')">⏸</button>
    <button onclick="cmd('next')">⏭</button>
  </div>

  <label>Playlist</label>
  <div class="row" style="margin-top:6px">
    <input id="pid" placeholder="ID de playlist">
    <button onclick="playPlaylist()">Play</button>
  </div>
  <div class="row">
    <input id="seek" placeholder="Segundos" type="number">
    <button onclick="seek()">Seek</button>
    <button onclick="cmd('shufflePlaylist')">Shuffle</button>
  </div>

  <div class="row">
    <button onclick="cmd('playAll')" style="flex:1">Reproducir toda la biblioteca</button>
  </div>

  <label>Biblioteca</label>
  <div class="row" style="margin-top:6px">
    <button onclick="lib('getPlaylists')">Playlists</button>
    <button onclick="lib('getAlbums')">Álbumes</button>
    <button onclick="lib('getSongs')">Canciones</button>
  </div>
  <div id="list" class="list"><div class="item">Pulsa una pestaña para cargar la biblioteca</div></div>

  <label>Último evento</label>
  <pre id="ev">—</pre>
  <div class="hint" id="err"></div>
</div>
<script>
async function api(p){ try{ return await (await fetch(p)).json(); }catch(e){ return {}; } }
function cmd(c){ api('/api/cmd?c='+c); }
function playPlaylist(){
  const id=document.getElementById('pid').value.trim();
  if(id) api('/api/cmd?c=playPlaylist&data='+encodeURIComponent(id+'|0'));
}
function seek(){
  const s=document.getElementById('seek').value.trim();
  if(s) api('/api/cmd?c=seek&data='+encodeURIComponent(s));
}
async function pair(){
  const pin=document.getElementById('pin').value.trim();
  const r = await api('/api/pair?pin='+encodeURIComponent(pin));
  if(!r.ok) alert(r.error || 'no se pudo emparejar');
}
let libKind = 'getSongs';
async function lib(kind){
  libKind = kind;
  const box = document.getElementById('list');
  box.innerHTML = '<div class="item">Cargando...</div>';
  const r = await api('/api/library?kind=' + kind);
  const items = r.playlists || r.albums || r.songs || [];
  if(!items.length){ box.innerHTML = '<div class="item">Vacío o sin respuesta</div>'; return; }
  box.innerHTML = items.map(it => {
    const cmd = kind === 'getPlaylists' ? 'playPlaylist' : (kind === 'getAlbums' ? 'playAlbum' : 'playSong');
    const title = it.name || it.title || '(sin título)';
    const sub = it.artist || it.album || '';
    const safe = String(it.id).replace(/'/g, "");
    return `<div class="item" onclick="cmd('${cmd}&data=${encodeURIComponent(safe)}')"><b>${title}</b><span>${sub}</span></div>`;
  }).join('');
}
async function tick(){
  const s = await api('/api/state');
  const dot=document.getElementById('dot');
  if(!s.connected){ dot.textContent='desconectado'; dot.className='pill off'; }
  else if(s.authorized){ dot.textContent='conectado'; dot.className='pill on'; }
  else { dot.textContent='sin emparejar'; dot.className='pill warn'; }
  document.getElementById('pairbox').style.display = (s.connected && s.needs_pairing) ? 'block' : 'none';
  document.getElementById('dev').textContent = (s.device_name? s.device_name+' · ':'') + (s.device||'');
  if(s.track){
    document.getElementById('t-title').textContent = s.track.title || '—';
    document.getElementById('t-artist').textContent =
      [s.track.artist, s.track.album, s.track.playing?'▶':'⏸'].filter(Boolean).join(' · ');
  }
  if(s.last_event) document.getElementById('ev').textContent = s.last_event;
  document.getElementById('err').textContent = s.last_error ? ('⚠ '+s.last_error) : '';
}
setInterval(tick, 1000); tick();
</script></body></html>
"""


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, code, body, ctype="application/json"):
        data = body.encode() if isinstance(body, str) else body
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        u = urlparse(self.path)
        q = parse_qs(u.query)
        if u.path == "/":
            try:
                page = pathlib.Path(__file__).with_name("ui.html").read_text()
            except Exception:
                page = HTML
            return self._send(200, page, "text/html; charset=utf-8")
        if u.path == "/api/state":
            return self._send(200, json.dumps(STATE))
        if u.path == "/api/pair":
            ok, err = submit(lambda: pair_with_pin((q.get("pin") or [""])[0]))
            return self._send(200 if ok else 400, json.dumps({"ok": ok, "error": err}))
        if u.path == "/api/library":
            kind = (q.get("kind") or ["getSongs"])[0]
            if kind not in ("getPlaylists", "getAlbums", "getSongs", "getQueue"):
                return self._send(400, json.dumps({"error": "kind inválido"}))
            data = submit(lambda: fetch_library(kind), timeout=20)
            return self._send(200, json.dumps(data or {"error": "sin respuesta"}))
        if u.path == "/api/discover":
            devices = discover(4)
            return self._send(200, json.dumps({"devices": devices}))
        if u.path == "/api/cmd":
            c = (q.get("c") or [""])[0]
            d = (q.get("data") or [""])[0]
            allowed = {"play", "pause", "next", "prev", "seek", "skipTo", "playAlbum",
                       "playPlaylist", "playSong", "playAll", "playLibrary", "shufflePlaylist", "getQueue",
                       "state", "getPlaylists"}
            if c not in allowed:
                return self._send(400, json.dumps({"ok": False, "error": "comando no permitido"}))
            if not STATE["authorized"]:
                return self._send(403, json.dumps({"ok": False, "error": "empareja primero"}))

            async def _cmd():
                return await send_raw({
                    "type": "command",
                    "token": get_token(CONFIG["device"]) or "",
                    "data": json.dumps({"command": c, "data": d}),
                })

            ok, err = submit(_cmd)
            return self._send(200 if ok else 503, json.dumps({"ok": ok, "error": err}))
        return self._send(404, json.dumps({"error": "not found"}))


def main():
    global LOOP
    ap = argparse.ArgumentParser()
    ap.add_argument("--device", default="", help="ip:puerto (si se omite, --discover)")
    ap.add_argument("--discover", action="store_true", help="buscar en la LAN")
    ap.add_argument("--pin", default="", help="PIN de emparejamiento")
    ap.add_argument("--unpair", action="store_true", help="olvidar el token de este PC")
    ap.add_argument("--web-port", type=int, default=8791)
    args = ap.parse_args()

    if args.unpair:
        device = args.device or next(iter(load_tokens()), "")
        drop_token(device)
        print(f"token borrado para {device or '(ninguno)'}")
        return

    if args.discover or not args.device:
        print("buscando Chora en la LAN...")
        devices = discover(5)
        if not devices:
            raise SystemExit("no encontré ningún dispositivo. Usa --device ip:puerto")
        for d in devices:
            print(f'  {d["name"]} -> ws://{d["host"]}:{d["port"]}  ({d["source"]})')
        chosen = devices[0]
        CONFIG["device"] = f'{chosen["host"]}:{chosen["port"]}'
        print(f'usando {chosen["name"]}')
    else:
        CONFIG["device"] = args.device

    loop = asyncio.new_event_loop()
    LOOP = loop
    asyncio.set_event_loop(loop)
    threading.Thread(target=loop.run_forever, daemon=True).start()
    asyncio.run_coroutine_threadsafe(ws_worker(), loop)

    if args.pin:
        async def _pair():
            await asyncio.sleep(1.5)
            return await pair_with_pin(args.pin)
        print(submit(_pair))

    srv = None
    for port in range(args.web_port, args.web_port + 20):
        try:
            srv = ThreadingHTTPServer(("127.0.0.1", port), Handler)
            break
        except OSError:
            continue
    if srv is None:
        raise SystemExit("sin puerto libre")
    port = srv.server_address[1]
    print(f"mando en http://127.0.0.1:{port}  (dispositivo {CONFIG['device']})")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
