"""Descubrimiento del servidor de kiku en la LAN.

Dos mecanismos, en orden:
 1. mDNS/DNS-SD (`_kiku._tcp`, con respaldo legacy `_chora-remote._tcp`).
 2. UDP broadcast de respaldo, para redes donde el multicast está bloqueado
    (IGMP snooping en muchos routers domésticos).

La app responde a "KIKU_DISCOVER" en el puerto 30002 con un JSON:
  {"ip": "192.168.1.50", "port": 30001, "name": "kiku M21"}
"""
from __future__ import annotations

import json
import socket
import time

SERVICE_TYPES = ("_kiku._tcp.local.", "_chora-remote._tcp.local.")
DISCOVERY_PORT = 30002
MAGICS = (b"KIKU_DISCOVER", b"CHORA_REMOTE_DISCOVER")


def discover_mdns(timeout: float = 4.0) -> list[dict]:
    """Devuelve [{name, ip, host, port, source:'mdns'}]."""
    try:
        from zeroconf import ServiceBrowser, ServiceListener, Zeroconf
    except ImportError:
        return []

    found: dict[tuple[str, int], dict] = {}

    class _Listener(ServiceListener):
        def add_service(self, zc, type_, name):
            info = zc.get_service_info(type_, name, timeout=2000)
            if not info:
                return
            addrs = info.parsed_addresses()
            if not addrs:
                return
            ip = addrs[0]
            port = info.port
            found[(ip, port)] = {
                "name": (info.properties or {}).get(b"name", b"").decode() or name.split(".")[0],
                "ip": ip,
                "host": ip,
                "port": port,
                "source": "mdns",
            }

        def update_service(self, zc, type_, name):
            self.add_service(zc, type_, name)

        def remove_service(self, zc, type_, name):
            pass

    zc = Zeroconf()
    try:
        listener = _Listener()
        for svc in SERVICE_TYPES:
            ServiceBrowser(zc, svc, listener)
        time.sleep(timeout)
    finally:
        zc.close()
    return list(found.values())


def discover_udp(timeout: float = 2.5) -> list[dict]:
    """Broadcast de respaldo, deduplicado por (ip, port)."""
    found: list[dict] = []
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
    s.settimeout(0.4)
    try:
        for magic in MAGICS:
            s.sendto(magic, ("255.255.255.255", DISCOVERY_PORT))
        end = time.time() + timeout
        seen = set()
        while time.time() < end:
            try:
                data, addr = s.recvfrom(2048)
            except socket.timeout:
                continue
            try:
                payload = json.loads(data.decode())
            except Exception:
                continue
            ip = payload.get("ip") or addr[0]
            port = int(payload.get("port", 30001))
            key = (ip, port)
            if key in seen:
                continue
            seen.add(key)
            found.append({
                "name": payload.get("name") or addr[0],
                "ip": ip,
                "host": ip,
                "port": port,
                "source": "udp",
            })
    finally:
        s.close()
    return found


def discover(timeout: float = 4.0, allow_udp: bool = True) -> list[dict]:
    """mDNS primero; si no hay nada, broadcast."""
    devices = discover_mdns(timeout)
    if not devices and allow_udp:
        devices = discover_udp()
    out, seen = [], set()
    for d in devices:
        k = (d["ip"], d["port"])
        if k not in seen:
            seen.add(k)
            out.append(d)
    return out


if __name__ == "__main__":
    for d in discover():
        print(f'{d["name"]}  ->  ws://{d["ip"]}:{d["port"]}   ({d["source"]})')
