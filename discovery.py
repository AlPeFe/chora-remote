"""Descubrimiento del servidor de Chora Remote en la LAN.

Dos mecanismos, en orden:
 1. mDNS/DNS-SD (`_chora-remote._tcp`) — lo que anuncia la app Android.
 2. UDP broadcast de respaldo, para redes donde el multicast está bloqueado
    (IGMP snooping en muchos routers domésticos).

La app responde a "CHORA_REMOTE_DISCOVER" en el puerto 30002 con un JSON:
  {"ip": "192.168.1.50", "port": 30001, "name": "Chora M21"}
"""
from __future__ import annotations

import json
import socket
import time

SERVICE_TYPE = "_chora-remote._tcp.local."
DISCOVERY_PORT = 30002
MAGIC = b"CHORA_REMOTE_DISCOVER"


def discover_mdns(timeout: float = 4.0) -> list[dict]:
    """Devuelve [{name, host, port, source:'mdns'}]."""
    try:
        from zeroconf import ServiceBrowser, ServiceListener, Zeroconf
    except ImportError:
        return []

    found: dict[str, dict] = {}

    class _Listener(ServiceListener):
        def add_service(self, zc, type_, name):
            info = zc.get_service_info(type_, name, timeout=2000)
            if not info:
                return
            addrs = info.parsed_addresses()
            if not addrs:
                return
            found[name] = {
                "name": (info.properties or {}).get(b"name", b"").decode() or name,
                "host": addrs[0],
                "port": info.port,
                "source": "mdns",
            }

        def update_service(self, zc, type_, name):
            self.add_service(zc, type_, name)

        def remove_service(self, zc, type_, name):
            found.pop(name, None)

    zc = Zeroconf()
    try:
        ServiceBrowser(zc, SERVICE_TYPE, _Listener())
        time.sleep(timeout)
    finally:
        zc.close()
    return list(found.values())


def discover_udp(timeout: float = 2.5) -> list[dict]:
    """Broadcast de respaldo."""
    found: list[dict] = []
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
    s.settimeout(0.4)
    try:
        s.sendto(MAGIC, ("255.255.255.255", DISCOVERY_PORT))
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
            key = (payload.get("ip") or addr[0], payload.get("port"))
            if key in seen:
                continue
            seen.add(key)
            found.append({
                "name": payload.get("name") or addr[0],
                "host": payload.get("ip") or addr[0],
                "port": payload.get("port", 30001),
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
    # dedupe por host:port
    out, seen = [], set()
    for d in devices:
        k = (d["host"], d["port"])
        if k not in seen:
            seen.add(k)
            out.append(d)
    return out


if __name__ == "__main__":
    for d in discover():
        print(f'{d["name"]}  ->  ws://{d["host"]}:{d["port"]}   ({d["source"]})')
