#!/usr/bin/env python3
"""Simulador completo de Chora Remote (para probar sin el DAP).

Imita las tres cosas que hace la app Android:
  - WebSocket de control en :30001 con emparejamiento por PIN y token
  - anuncio mDNS `_chora-remote._tcp`
  - respuesta al broadcast UDP de descubrimiento en :30002

PIN por defecto: 123456 (cámbialo con CHORA_PIN=...)
"""
from __future__ import annotations

import asyncio
import json
import os
import socket
import threading
import time

import websockets
from zeroconf import ServiceInfo, Zeroconf

PORT_WS = 30001
PORT_DISCOVERY = 30002
NAME = "Chora M21"
PIN = os.environ.get("CHORA_PIN", "123456")
TRACKS = [
    {"title": "Ditto", "artist": "NewJeans", "album": "OMG"},
    {"title": "Super Shy", "artist": "NewJeans", "album": "Get Up"},
    {"title": "Hype Boy", "artist": "NewJeans", "album": "New Jeans"},
]
state = {"idx": 0, "playing": True}
clients: set = set()
authorized: set = set()
tokens: dict = {}


def track():
    return dict(TRACKS[state["idx"]])


async def notify(ws=None):
    payload = json.dumps({"type": "notification", "status": "ok",
                          "data": json.dumps({"currentTrack": track()})})
    if ws is not None:
        if ws in authorized:
            await ws.send(payload)
        return
    for c in list(authorized):
        await c.send(payload)


def err(msg):
    return json.dumps({"type": "message", "status": "error", "data": msg})


async def handler(ws):
    clients.add(ws)
    await ws.send(json.dumps({
        "type": "hello", "status": "ok",
        "data": json.dumps({"name": NAME, "pairing": True, "paired": len(tokens)}),
    }))
    try:
        async for raw in ws:
            try:
                msg = json.loads(raw)
            except Exception:
                continue
            t = msg.get("type")
            if t == "pair":
                data = json.loads(msg.get("data", "{}"))
                if data.get("pin") != PIN:
                    await ws.send(err("PIN incorrecto o caducado"))
                    continue
                import secrets
                token = secrets.token_hex(32)
                tokens[token] = data.get("name", "PC")
                authorized.add(ws)
                print(f"[mock] PC emparejado: {tokens[token]}", flush=True)
                await ws.send(json.dumps({
                    "type": "pair", "status": "ok",
                    "data": json.dumps({"token": token, "name": NAME}),
                }))
                await notify()
            elif t == "auth":
                data = json.loads(msg.get("data", "{}"))
                if data.get("token") in tokens:
                    authorized.add(ws)
                    await ws.send(json.dumps({"type": "auth", "status": "ok"}))
                    await notify(ws)
                else:
                    await ws.send(err("token no válido"))
                    await ws.close(1008, "unauthorized")
            elif t == "unpair":
                tok = msg.get("token")
                if tok in tokens:
                    tokens.pop(tok)
                    authorized.discard(ws)
                    await ws.send(json.dumps({"type": "unpair", "status": "ok"}))
                else:
                    await ws.send(err("token no válido"))
            elif t == "command":
                if ws not in authorized:
                    await ws.send(err("no autorizado: empareja primero"))
                    await ws.close(1008, "unauthorized")
                    continue
                try:
                    cmd = json.loads(msg.get("data", "{}"))
                except Exception:
                    continue
                name = cmd.get("command")
                print(f"[mock] {name} :: {cmd.get('data')}", flush=True)
                if name == "next":
                    state["idx"] = (state["idx"] + 1) % len(TRACKS)
                    await notify()
                elif name == "prev":
                    state["idx"] = (state["idx"] - 1) % len(TRACKS)
                    await notify()
                elif name == "pause":
                    state["playing"] = False
                    await notify()
                elif name in ("play", "playPlaylist", "playAlbum"):
                    state["playing"] = True
                    await notify()
    finally:
        clients.discard(ws)
        authorized.discard(ws)


def udp_responder():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    s.bind(("0.0.0.0", PORT_DISCOVERY))
    print(f"[mock] UDP descubrimiento en :{PORT_DISCOVERY}", flush=True)
    while True:
        data, addr = s.recvfrom(512)
        if data.strip().startswith(b"CHORA_REMOTE_DISCOVER"):
            ip = socket.gethostbyname(socket.gethostname())
            s.sendto(json.dumps({"ip": ip, "port": PORT_WS, "name": NAME}).encode(), addr)


def mdns_advertiser():
    ip = socket.gethostbyname(socket.gethostname())
    info = ServiceInfo(
        "_chora-remote._tcp.local.",
        f"{NAME}._chora-remote._tcp.local.",
        addresses=[socket.inet_aton(ip)],
        port=PORT_WS,
        properties={"name": NAME},
        server="chora-m21.local.",
    )
    zc = Zeroconf()
    zc.register_service(info)
    print(f"[mock] mDNS {NAME} -> {ip}:{PORT_WS}", flush=True)
    threading.Event().wait()


async def main():
    threading.Thread(target=udp_responder, daemon=True).start()
    threading.Thread(target=mdns_advertiser, daemon=True).start()
    async with websockets.serve(handler, "0.0.0.0", PORT_WS):
        print(f"[mock] WS en :{PORT_WS} · PIN {PIN}", flush=True)
        await asyncio.Future()


if __name__ == "__main__":
    asyncio.run(main())
