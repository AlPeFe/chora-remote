#!/usr/bin/env python3
"""kiku — mando de PC para la app kiku con control LAN.

Flujo:
  1. Descubre la app en la LAN (mDNS, o broadcast UDP de respaldo).
  2. Empareja una vez con el PIN de 6 dígitos que muestra la app.
  3. Guarda el token en ~/.config/kiku/token.json y reconecta solo.

Uso:
  .venv/bin/python remote.py --discover          # busca y conecta
  .venv/bin/python remote.py --device 192.168.1.50:30001 --pin 123456
  .venv/bin/python remote.py --unpair            # olvida el token
"""
from __future__ import annotations

import argparse
import asyncio
import itertools
import json
import pathlib
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

import websockets

from discovery import discover

CONFIG_DIR = pathlib.Path.home() / ".config" / "kiku"
LEGACY_CONFIG_DIR = pathlib.Path.home() / ".config" / "kiku-remote"
TOKEN_FILE = CONFIG_DIR / "token.json"
LEGACY_TOKEN_FILE = LEGACY_CONFIG_DIR / "token.json"

STATE = {
    "connected": False,
    "authorized": False,
    "needs_pairing": False,
    "supports_playlists": True,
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
PENDING: dict[str, asyncio.Future] = {}
REQ_COUNTER = itertools.count(1)


def next_req_id() -> str:
    return str(next(REQ_COUNTER))


def load_tokens() -> dict:
    for path in (TOKEN_FILE, LEGACY_TOKEN_FILE):
        try:
            return json.loads(path.read_text())
        except Exception:
            continue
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
        CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        TOKEN_FILE.write_text(json.dumps(tokens, indent=1))


def track_of(msg: dict):
    if msg.get("type") != "notification":
        return None
    try:
        body = json.loads(msg.get("data", "{}"))
    except Exception:
        return None
    return body.get("currentTrack")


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
        if "supportsPlaylists" in info:
            STATE["supports_playlists"] = bool(info["supportsPlaylists"])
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


async def send_command_wait(command: str, data: str = "", timeout: float = 12.0):
    """Envía un comando con reqId y espera su respuesta correlacionada."""
    ws = WS
    if ws is None or not STATE["authorized"]:
        return None
    req_id = next_req_id()
    fut = asyncio.get_running_loop().create_future()
    PENDING[req_id] = fut
    try:
        await ws.send(json.dumps({
            "type": "command",
            "reqId": req_id,
            "token": get_token(CONFIG["device"]) or "",
            "data": json.dumps({"command": command, "data": data}),
        }))
        return await asyncio.wait_for(fut, timeout=timeout)
    except asyncio.TimeoutError:
        return None
    finally:
        PENDING.pop(req_id, None)


async def switch_device(addr: str):
    CONFIG["device"] = addr
    ws = WS
    if ws is not None:
        try:
            await ws.close()
        except Exception:
            pass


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
                    req_id = msg.get("reqId") or ""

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
                        err_text = msg.get("data") or "error"
                        STATE["last_error"] = err_text
                        if req_id and req_id in PENDING and not PENDING[req_id].done():
                            PENDING[req_id].set_result({"error": err_text})
                        if PAIR_FUTURE and not PAIR_FUTURE.done():
                            PAIR_FUTURE.set_result((False, err_text))
                        if "token" in err_text or "no autorizado" in err_text:
                            drop_token(CONFIG["device"])
                            STATE["authorized"] = False
                            STATE["needs_pairing"] = True
                    else:
                        try:
                            body = json.loads(msg.get("data", "{}"))
                        except Exception:
                            body = {}
                        if "currentTrack" in body:
                            STATE["track"] = body["currentTrack"]
                            if "supportsPlaylists" in body["currentTrack"]:
                                STATE["supports_playlists"] = bool(
                                    body["currentTrack"]["supportsPlaylists"]
                                )
                        if req_id and req_id in PENDING and not PENDING[req_id].done():
                            PENDING[req_id].set_result(body)
                        elif any(k in body for k in ("albums", "songs", "playlists", "queue", "created", "updated", "deleted")):
                            for fut in list(PENDING.values()):
                                if not fut.done():
                                    fut.set_result(body)
                                    break
        except Exception as e:
            STATE["last_error"] = f"{type(e).__name__}: {e}"
        finally:
            WS = None
            STATE["connected"] = False
            STATE["authorized"] = False
        await asyncio.sleep(2)


def submit(coro_factory, timeout=15):
    fut = asyncio.run_coroutine_threadsafe(coro_factory(), LOOP)
    try:
        return fut.result(timeout=timeout)
    except Exception as e:
        return False, str(e)


ALLOWED_CMDS = {
    "play", "pause", "next", "prev", "seek", "skipTo",
    "shufflePlaylist", "repeatMode", "volume",
    "playAlbum", "playPlaylist", "playSong", "playAll", "playLibrary",
    "getQueue", "addToQueue", "playNext", "removeFromQueue", "moveQueueItem", "clearQueue",
    "getPlaylists", "getPlaylistSongs", "createPlaylist", "addToPlaylist", "removeFromPlaylist", "deletePlaylist",
    "getAlbums", "getAlbumSongs", "getSongs", "search", "state",
}

REPLY_CMDS = {
    "createPlaylist", "addToPlaylist", "removeFromPlaylist", "deletePlaylist",
    "addToQueue", "playNext", "removeFromQueue", "moveQueueItem", "clearQueue",
    "volume",
}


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
            page = pathlib.Path(__file__).with_name("ui.html").read_text()
            return self._send(200, page, "text/html; charset=utf-8")
        if u.path.startswith("/fonts/"):
            fname = pathlib.Path(u.path).name
            fpath = pathlib.Path(__file__).with_name("fonts") / fname
            if fpath.is_file() and fpath.suffix == ".woff2":
                return self._send(200, fpath.read_bytes(), "font/woff2")
            return self._send(404, json.dumps({"error": "font not found"}))
        if u.path == "/api/state":
            return self._send(200, json.dumps(STATE))
        if u.path == "/api/pair":
            ok, err = submit(lambda: pair_with_pin((q.get("pin") or [""])[0]))
            return self._send(200 if ok else 400, json.dumps({"ok": ok, "error": err}))
        if u.path == "/api/unpair":
            tok = get_token(CONFIG["device"])
            if tok:
                submit(lambda: send_raw({"type": "unpair", "token": tok}))
            drop_token(CONFIG["device"])
            STATE["authorized"] = False
            STATE["needs_pairing"] = True
            return self._send(200, json.dumps({"ok": True}))
        if u.path == "/api/device":
            addr = (q.get("addr") or [""])[0].strip()
            if addr:
                submit(lambda: switch_device(addr))
            return self._send(200, json.dumps({"ok": bool(addr), "device": addr}))
        if u.path == "/api/library":
            kind = (q.get("kind") or ["getSongs"])[0]
            data_arg = (q.get("data") or [""])[0]
            if kind not in ("getPlaylists", "getPlaylistSongs", "getAlbums", "getAlbumSongs", "getSongs", "getQueue", "search"):
                return self._send(400, json.dumps({"error": "kind inválido"}))
            data = submit(lambda: send_command_wait(kind, data_arg), timeout=18)
            return self._send(200, json.dumps(data or {"error": "sin respuesta"}))
        if u.path == "/api/discover":
            devices = discover(4)
            return self._send(200, json.dumps({"devices": devices}))
        if u.path == "/api/cmd":
            c = (q.get("c") or [""])[0]
            d = (q.get("data") or [""])[0]
            if c not in ALLOWED_CMDS:
                return self._send(400, json.dumps({"ok": False, "error": "comando no permitido"}))
            if not STATE["authorized"]:
                return self._send(403, json.dumps({"ok": False, "error": "empareja primero"}))
            if c in REPLY_CMDS:
                res = submit(lambda: send_command_wait(c, d, timeout=10), timeout=12)
                if isinstance(res, dict) and "error" in res:
                    return self._send(400, json.dumps({"ok": False, "error": res["error"]}))
                return self._send(200, json.dumps({"ok": True, "data": res}))

            async def _cmd():
                return await send_raw({
                    "type": "command",
                    "reqId": next_req_id(),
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
        print("buscando kiku en la LAN...")
        devices = discover(5)
        if not devices:
            raise SystemExit("no encontré ningún dispositivo. Usa --device ip:puerto")
        for d in devices:
            print(f'  {d["name"]} -> ws://{d["ip"]}:{d["port"]}  ({d["source"]})')
        chosen = devices[0]
        CONFIG["device"] = f'{chosen["ip"]}:{chosen["port"]}'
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
