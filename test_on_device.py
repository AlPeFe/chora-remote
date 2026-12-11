#!/usr/bin/env python3
"""Prueba en dispositivo real: instala el APK, arranca Chora, lee el PIN y empareja.

Uso:
    .venv/bin/python test_on_device.py [ruta-al-apk]

Requiere: adb en PATH (~/Android/Sdk/platform-tools) y el móvil autorizado.
"""
from __future__ import annotations

import json
import pathlib
import re
import subprocess
import sys
import time
import urllib.request

ADB = str(pathlib.Path.home() / "Android/Sdk/platform-tools/adb")
APK = sys.argv[1] if len(sys.argv) > 1 else str(
    pathlib.Path.home() / "apps/chora/Chora-Remote-1.31.2.apk"
)
PKG = "me.alpefe.chora"
ACTIVITY = f"{PKG}/com.craftworks.music.MainActivity"


def sh(*args, timeout=60):
    return subprocess.run([ADB, *args], capture_output=True, text=True, timeout=timeout)


def step(title):
    print(f"\n=== {title}")


def main():
    step("dispositivo")
    out = sh("devices", "-l").stdout.strip()
    print(out)
    if "device " not in out:
        raise SystemExit("sin dispositivo autorizado: revisa udev o la depuración inalámbrica")

    step("instalación")
    r = sh("install", "-r", APK, timeout=300)
    print((r.stdout + r.stderr).strip()[-800:])
    if r.returncode != 0:
        raise SystemExit("falló la instalación")

    step("arranque")
    r = sh("shell", "am", "start", "-n", ACTIVITY)
    print((r.stdout + r.stderr).strip()[:300])
    time.sleep(6)

    step("proceso y actividad")
    print(sh("shell", "pidof", PKG).stdout.strip() or "(sin proceso)")
    print(sh("shell", "dumpsys", "activity", "activities").stdout.count(PKG), "referencias en activities")

    step("socket 30001 en el móvil")
    ss = sh("shell", "ss", "-ltn").stdout
    lines = [l for l in ss.splitlines() if ":30001" in l or ":30002" in l]
    print("\n".join(lines) if lines else "(no aparece todavía: el servicio arranca al reproducir)")

    step("log del control remoto")
    log = sh("shell", "logcat", "-d", "-s", "RemoteControl:*").stdout
    print(log[-1500:] if log.strip() else "(sin líneas)")

    step("PIN en la notificación")
    notif = sh("shell", "dumpsys", "notification", "--noredact").stdout
    pins = re.findall(r"PIN\s*(\d{6})", notif)
    pin = pins[0] if pins else None
    print(pin or "(no se pudo leer; míralo a ojo en el móvil)")

    step("IP del móvil")
    route = sh("shell", "ip", "route").stdout
    m = re.search(r"src\s+(\d+\.\d+\.\d+\.\d+)", route)
    ip = m.group(1) if m else None
    print(ip or "(sin IP: ¿Wi-Fi apagado?)")

    if not (pin and ip):
        print("\nSin PIN o sin IP: no puedo emparejar automáticamente.")
        return

    step(f"emparejando con {ip}:30001")
    proc = subprocess.Popen(
        [".venv/bin/python", "remote.py", "--device", f"{ip}:30001", "--pin", pin,
         "--web-port", "8795"],
        cwd=str(pathlib.Path(__file__).parent),
        stdout=open("device-test.log", "w"), stderr=subprocess.STDOUT,
    )
    time.sleep(10)

    def get(path):
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:8795{path}", timeout=8) as r:
                return json.loads(r.read())
        except Exception as e:
            return {"error": str(e)}

    print("estado:", json.dumps(get("/api/state"))[:400])
    print("next  :", get("/api/cmd?c=next"))
    time.sleep(2)
    print("state :", json.dumps(get("/api/state"))[:400])
    proc.terminate()


if __name__ == "__main__":
    main()
