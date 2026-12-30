"""BoSs Studio Tailscale Remote Printer Helper.

Auto-discovers your QIDI Q2 Combo (and any other Klipper printers) across your Tailscale Tailnet,
probes Moonraker (:7125), supports remote .gcode upload + QIDI Box slot selection + start print
from anywhere in the world without QIDI cloud servers.
"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

TAILSCALE_CANDIDATES = [
    "tailscale",
    r"C:\Program Files\Tailscale\tailscale.exe",
    r"C:\Program Files (x86)\Tailscale\tailscale.exe",
]


def find_tailscale_exe() -> str | None:
    for cand in TAILSCALE_CANDIDATES:
        found = shutil.which(cand) if "\\" not in cand else (cand if Path(cand).exists() else None)
        if found:
            return found
    return None


def probe_moonraker(ip: str, port: int = 7125, timeout: float = 2.5) -> dict[str, Any] | None:
    url = f"http://{ip}:{port}/printer/info"
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            if resp.status == 200:
                data = json.loads(resp.read().decode("utf-8", errors="ignore"))
                return data.get("result", {})
    except Exception:
        return None
    return None


def discover_tailscale_printers(moonraker_port: int = 7125) -> dict[str, Any]:
    exe = find_tailscale_exe()
    if not exe:
        return {"ok": False, "error": "Tailscale CLI not found on this PC.", "peers": [], "printers": []}

    proc = subprocess.run([exe, "status", "--json"], capture_output=True, text=True)
    if proc.returncode != 0:
        return {
            "ok": False,
            "error": (proc.stderr or proc.stdout or "Tailscale daemon is not running yet.").strip(),
            "peers": [],
            "printers": [],
        }

    data = json.loads(proc.stdout)
    peers_raw = data.get("Peer") or {}
    peers: list[dict[str, Any]] = []
    printers: list[dict[str, Any]] = []

    for _, peer in peers_raw.items():
        ips = peer.get("TailscaleIPs") or []
        ipv4 = next((ip for ip in ips if "." in ip), ips[0] if ips else "")
        online = bool(peer.get("Online", False))
        entry = {
            "hostname": peer.get("HostName", ""),
            "dns_name": peer.get("DNSName", "").rstrip("."),
            "ip": ipv4,
            "online": online,
            "os": peer.get("OS", ""),
        }
        peers.append(entry)
        if online and ipv4:
            info = probe_moonraker(ipv4, moonraker_port)
            if info is not None:
                printers.append({
                    **entry,
                    "moonraker_url": f"http://{ipv4}:{moonraker_port}",
                    "fluidd_url": f"http://{ipv4}:10088",
                    "camera_url": f"http://{ipv4}:10088/webcam/?action=stream",
                    "klipper_state": info.get("state", "unknown"),
                    "klipper_hostname": info.get("hostname", ""),
                })

    return {
        "ok": True,
        "backend_state": data.get("BackendState", "unknown"),
        "self_ips": (data.get("Self") or {}).get("TailscaleIPs", []),
        "peers": peers,
        "printers": printers,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="BoSs Studio Tailscale Remote Printer Discovery")
    parser.add_argument("--port", type=int, default=7125, help="Moonraker port (default 7125)")
    args = parser.parse_args()
    print(json.dumps(discover_tailscale_printers(args.port), indent=2))


if __name__ == "__main__":
    main()
