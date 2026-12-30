"""BoSs Studio Power Suite — Local Zero-Dependency Backend Server (127.0.0.1:17420).

Serves the Stealth Titanium 7-tab BoSs Studio Power Suite UI and provides local REST APIs for:
  - Tailscale auto-discovery + CORS-free Moonraker LAN/Tailscale proxy + remote .gcode upload & print
  - AI Print Doctor (.gcode / .3mf / .stl audit + optional Gemini API deep diagnosis)
  - 3D Mesh Tools (STL analysis, auto-orient, scale)
  - 6 QIDI Q2 Calibration Wizards (generate & optionally send straight to Q2)
  - Nonlinear / Non-Planar Slicer (Conical pre-warp, Conical un-warp, 3D Sine-Wave interlock)
  - G-code Post-Processor (QIDI Box purge scaler, Carbon/Diamond guard, Brick-Layer Z-shift, PA)
  - Batch Slicer + Print Cost & Filament Spool Manager
"""

from __future__ import annotations

import argparse
import http.server
import json
import mimetypes
import os
import re
import socketserver
import sys
import urllib.error
import urllib.request
import uuid
import webbrowser
import zipfile
from pathlib import Path
from typing import Any

TOOLS_DIR = Path(__file__).resolve().parent
ROOT_DIR = TOOLS_DIR.parent
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

from batch_slicer import batch_slice_folder, find_slicer_cli
from calibration_wizard import (
    generate_first_layer_plate_test,
    generate_pressure_advance,
    generate_retraction_tower,
    generate_temp_tower,
    generate_tolerance_test,
    generate_vfa_speed_tower,
)
from gcode_postprocessor import process_gcode
from mesh_tools import _transform_tris, analyze_stl, auto_orient_stl, load_stl, save_binary_stl
from nonplanar_slicer import conical_prewarp_stl, conical_unwarp_gcode, wave_interlock_gcode
from print_cost_tracker import estimate_gcode_cost, load_spools, save_spools
from tailscale_helper import discover_tailscale_printers, find_tailscale_exe

WEB_SUITE_DIR = ROOT_DIR / "resources" / "web" / "boss_suite"
DEFAULT_OUTPUT_DIR = Path.home() / "Documents" / "BoSsStudio_Output"

BED_PLATE_RULES: dict[str, dict[str, Any]] = {
    "peo_diamond": {
        "name": "PEO Diamond Effect Plate",
        "max_safe_bed_temp_c": 85,
        "recommended_filaments": ["PLA", "PLA+", "SILK PLA", "PETG", "TPU"],
        "first_layer_speed_mm_s": 25,
        "notes": [
            "Keep bed <= 85C to protect the PEO diamond transfer film.",
            "Clean with warm water + mild dish soap (avoid acetone).",
            "Use 20-30 mm/s first-layer speed and cooling OFF on layer 1 for crisp diamond pattern transfer.",
        ],
    },
    "pet_carbon": {
        "name": "PET Carbon Fiber Plate",
        "max_safe_bed_temp_c": 85,
        "recommended_filaments": ["PLA", "PLA+", "PETG", "TPU"],
        "first_layer_speed_mm_s": 25,
        "notes": [
            "Keep bed <= 85C to prevent PET carbon film delamination.",
            "PLA ~60C, PETG ~75-80C gives clean carbon weave transfer.",
            "Avoid ABS/ASA (>95C bed) on PET carbon film; switch to Textured PEI.",
        ],
    },
    "textured_pei": {
        "name": "Textured PEI Plate",
        "max_safe_bed_temp_c": 120,
        "recommended_filaments": ["PLA", "PETG", "ABS", "ASA", "PA", "PC", "TPU"],
        "first_layer_speed_mm_s": 40,
        "notes": ["All-purpose high-temp plate suitable for chamber-heated engineering filaments."],
    },
}


def _normalize_moonraker(ip: str) -> str:
    s = ip.strip()
    if not s:
        raise ValueError("Printer IP is required.")
    if not s.startswith(("http://", "https://")):
        s = "http://" + s
    if not re.search(r":\d+$", s):
        s += ":7125"
    return s.rstrip("/")


def _moonraker_request(ip: str, path: str, method: str = "GET", payload: dict[str, Any] | None = None, timeout: float = 6.0) -> Any:
    url = _normalize_moonraker(ip) + path
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Content-Type": "application/json"} if data is not None else {}
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8", errors="ignore"))


def _moonraker_upload_file(ip: str, file_path: Path, start_print: bool = False, qidi_box_slot: int | None = None) -> dict[str, Any]:
    if not file_path.exists():
        raise FileNotFoundError(f"File not found: {file_path}")
    if qidi_box_slot is not None:
        if qidi_box_slot < 0:
            script = "SAVE_VARIABLE VARIABLE=enable_box VALUE=0"
        else:
            script = (
                "SAVE_VARIABLE VARIABLE=enable_box VALUE=1\n"
                f"SAVE_VARIABLE VARIABLE=value_t0 VALUE=\"'slot{qidi_box_slot}'\""
            )
        _moonraker_request(ip, "/printer/gcode/script", method="POST", payload={"script": script}, timeout=10.0)

    boundary = f"----BoSsBoundary{uuid.uuid4().hex}"
    file_bytes = file_path.read_bytes()
    parts = [
        f"--{boundary}\r\nContent-Disposition: form-data; name=\"root\"\r\n\r\ngcodes\r\n".encode("utf-8"),
        f"--{boundary}\r\nContent-Disposition: form-data; name=\"print\"\r\n\r\n{'true' if start_print else 'false'}\r\n".encode("utf-8"),
        (
            f"--{boundary}\r\n"
            f"Content-Disposition: form-data; name=\"file\"; filename=\"{file_path.name}\"\r\n"
            "Content-Type: application/octet-stream\r\n\r\n"
        ).encode("utf-8"),
        file_bytes,
        f"\r\n--{boundary}--\r\n".encode("utf-8"),
    ]
    body = b"".join(parts)
    url = _normalize_moonraker(ip) + "/server/files/upload"
    req = urllib.request.Request(
        url,
        data=body,
        headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=120.0) as resp:
        return json.loads(resp.read().decode("utf-8", errors="ignore"))


def _audit_print_file(file_path: str, bed_plate: str = "pet_carbon", filament: str = "PLA") -> dict[str, Any]:
    path = Path(file_path)
    if not path.exists():
        raise FileNotFoundError(f"File not found: {file_path}")

    if path.suffix.lower() == ".stl":
        mesh = analyze_stl(path, filament=filament)
        plate = BED_PLATE_RULES.get(bed_plate, BED_PLATE_RULES["textured_pei"])
        return {
            "kind": "stl",
            "file": str(path),
            "bed_plate": plate["name"],
            "filament": filament.upper(),
            "mesh_analysis": mesh,
            "warnings": mesh.get("advice", []),
            "recommendations": plate["notes"],
        }

    plate = BED_PLATE_RULES.get(bed_plate, BED_PLATE_RULES["textured_pei"])
    fil = filament.strip().upper()
    text_to_scan = ""
    if path.suffix.lower() == ".gcode":
        raw = path.read_text(encoding="utf-8", errors="ignore")
        text_to_scan = raw[:25000] + "\n" + raw[-25000:]
    elif path.suffix.lower() == ".3mf":
        with zipfile.ZipFile(path, "r") as zf:
            for cand in ("Metadata/project_settings.config", "Metadata/slice_info.config"):
                if cand in zf.namelist():
                    text_to_scan += "\n" + zf.read(cand).decode("utf-8", errors="ignore")

    def _find_num(pattern: str) -> float | None:
        m = re.search(pattern, text_to_scan)
        return float(m.group(1)) if m else None

    bed_temp = _find_num(r"(?:bed_temperature_initial_layer|effect_plate_temp_initial_layer|M140 S|M190 S)\s*[:=\"]*\s*(\d+(?:\.\d+)?)")
    nozzle_temp = _find_num(r"(?:nozzle_temperature_initial_layer|M104 S|M109 S)\s*[:=\"]*\s*(\d+(?:\.\d+)?)")
    first_spd = _find_num(r"initial_layer_speed\s*[:=\"]*\s*(\d+(?:\.\d+)?)")
    layer_h = _find_num(r"layer_height\s*[:=\"]*\s*(\d+(?:\.\d+)?)")

    warnings: list[str] = []
    if fil not in plate["recommended_filaments"]:
        warnings.append(f"{fil} is not recommended on {plate['name']} (best for {', '.join(plate['recommended_filaments'])}).")
    if bed_temp is not None and bed_temp > plate["max_safe_bed_temp_c"]:
        warnings.append(f"Bed temp ({bed_temp}C) exceeds safe limit ({plate['max_safe_bed_temp_c']}C) for {plate['name']}.")
    if first_spd is not None and first_spd > plate["first_layer_speed_mm_s"] + 15:
        warnings.append(f"First-layer speed ({first_spd} mm/s) is fast for {plate['name']}; try {plate['first_layer_speed_mm_s']} mm/s.")

    return {
        "kind": path.suffix.lower().lstrip("."),
        "file": str(path),
        "bed_plate": plate["name"],
        "filament": fil,
        "extracted_settings": {
            "bed_temp_c": bed_temp,
            "nozzle_temp_c": nozzle_temp,
            "first_layer_speed_mm_s": first_spd,
            "layer_height_mm": layer_h,
        },
        "warnings": warnings,
        "recommendations": plate["notes"],
    }


def _call_gemini_ai(prompt: str, api_key: str, model: str = "gemini-2.5-flash") -> str:
    key = (api_key or os.environ.get("GEMINI_API_KEY", "")).strip()
    if not key:
        return ""
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={key}"
    payload = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {"temperature": 0.3, "maxOutputTokens": 900},
    }
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=25.0) as resp:
        data = json.loads(resp.read().decode("utf-8", errors="ignore"))
    cands = data.get("candidates") or []
    if not cands:
        return ""
    parts = cands[0].get("content", {}).get("parts", [])
    return "\n".join(p.get("text", "") for p in parts if p.get("text"))


class BoSsHubHandler(http.server.BaseHTTPRequestHandler):
    def log_message(self, format: str, *args: Any) -> None:
        return  # keep console clean

    def _cors_origin(self) -> str | None:
        origin = (self.headers.get("Origin") or "").strip()
        if not origin:
            return None
        if origin == "null" or origin.startswith("file://") or re.match(r"^https?://(127\.0\.0\.1|localhost)(:\d+)?$", origin):
            return origin
        return None

    def _send_json(self, obj: Any, status: int = 200) -> None:
        body = json.dumps(obj, indent=2).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        cors = self._cors_origin()
        if cors:
            self.send_header("Access-Control-Allow-Origin", cors)
            self.send_header("Vary", "Origin")
        self.end_headers()
        self.wfile.write(body)

    def _read_json(self) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length", "0"))
        if length > 64 * 1024 * 1024:
            raise ValueError("Request body too large")
        raw = self.rfile.read(length) if length > 0 else b"{}"
        return json.loads(raw.decode("utf-8", errors="ignore") or "{}")

    def do_OPTIONS(self) -> None:
        self.send_response(204)
        cors = self._cors_origin()
        if cors:
            self.send_header("Access-Control-Allow-Origin", cors)
            self.send_header("Vary", "Origin")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.end_headers()

    def do_GET(self) -> None:
        path = self.path.split("?", 1)[0]
        if path == "/api/health":
            self._send_json({
                "ok": True,
                "app": "BoSs Studio Power Suite",
                "slicer_cli": find_slicer_cli(),
                "tailscale_cli": find_tailscale_exe(),
                "default_output_dir": str(DEFAULT_OUTPUT_DIR),
                "mcp_script": str(ROOT_DIR / "boss_mcp" / "boss_studio_mcp.py"),
            })
            return
        if path == "/api/tailscale/discover":
            self._send_json(discover_tailscale_printers())
            return
        if path == "/api/spools":
            self._send_json({"spools": load_spools()})
            return

        # Serve static UI files from resources/web/boss_suite/
        rel = "index.html" if path in ("/", "") else path.lstrip("/")
        suite_root = WEB_SUITE_DIR.resolve()
        target = (suite_root / rel).resolve()
        if not target.is_relative_to(suite_root) or not target.is_file():
            # Fallback for shared icon
            if rel == "boss_icon.png":
                alt = ROOT_DIR / "resources" / "web" / "boss_fleet" / "boss_icon.png"
                if alt.is_file():
                    target = alt
                else:
                    self.send_error(404)
                    return
            else:
                self.send_error(404)
                return
        ctype = mimetypes.guess_type(str(target))[0] or "application/octet-stream"
        data = target.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self) -> None:
        path = self.path.split("?", 1)[0]
        try:
            body = self._read_json()

            if path == "/api/printer/proxy":
                ip = body.get("ip", "")
                endpoint = body.get("endpoint", "/printer/info")
                method = body.get("method", "GET").upper()
                payload = body.get("payload")
                res = _moonraker_request(ip, endpoint, method=method, payload=payload)
                self._send_json({"ok": True, "data": res})
                return

            if path == "/api/printer/upload":
                ip = body.get("ip", "")
                fpath = Path(body.get("file_path", ""))
                start_print = bool(body.get("start_print", True))
                slot = body.get("qidi_box_slot", None)
                res = _moonraker_upload_file(ip, fpath, start_print=start_print, qidi_box_slot=slot)
                self._send_json({"ok": True, "file": str(fpath), "moonraker": res})
                return

            if path == "/api/mesh/analyze":
                res = analyze_stl(body["stl_path"], filament=body.get("filament", "PLA"), infill_ratio=float(body.get("infill_ratio", 0.2)))
                self._send_json({"ok": True, **res})
                return

            if path == "/api/mesh/orient":
                src = Path(body["stl_path"])
                DEFAULT_OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
                mode = body.get("mode", "auto_orient")
                if mode == "scale":
                    factor = float(body.get("scale_factor", 1.0))
                    out = Path(body.get("output_path") or (DEFAULT_OUTPUT_DIR / f"{src.stem}_scaled_{factor:.2f}x.stl"))
                    tris = _transform_tris(load_stl(src), 0, 0, factor, center_q2=True)
                    save_binary_stl(out, tris)
                    res = {"output": str(out), "scale_factor": factor}
                else:
                    out = Path(body.get("output_path") or (DEFAULT_OUTPUT_DIR / f"{src.stem}_oriented.stl"))
                    res = auto_orient_stl(src, out)
                self._send_json({"ok": True, **res})
                return

            if path == "/api/calibration/generate":
                test_type = body.get("test_type", "first_layer")
                nozzle = int(body.get("nozzle_temp", 215))
                bed = int(body.get("bed_temp", 60))
                plate = body.get("plate", "pet_carbon")
                slot = body.get("box_slot", None)
                if slot is not None and str(slot).strip() != "":
                    slot = int(slot)
                else:
                    slot = None
                DEFAULT_OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
                out_file = Path(body.get("output_path") or (DEFAULT_OUTPUT_DIR / f"Q2_calib_{test_type}_{plate}.gcode"))
                if test_type == "pressure_advance":
                    p = generate_pressure_advance(str(out_file), nozzle, bed, box_slot=slot)
                elif test_type == "first_layer":
                    p = generate_first_layer_plate_test(str(out_file), plate, nozzle_temp=nozzle, bed_temp=bed, box_slot=slot)
                elif test_type == "temp_tower":
                    p = generate_temp_tower(str(out_file), bed_temp=bed, box_slot=slot)
                elif test_type == "vfa_speed":
                    p = generate_vfa_speed_tower(str(out_file), nozzle, bed, box_slot=slot)
                elif test_type == "retraction":
                    p = generate_retraction_tower(str(out_file), nozzle, bed, box_slot=slot)
                elif test_type == "tolerance":
                    p = generate_tolerance_test(str(out_file), nozzle, bed, box_slot=slot)
                else:
                    raise ValueError(f"Unknown test_type: {test_type}")
                resp_obj: dict[str, Any] = {"ok": True, "output_gcode": str(p), "test_type": test_type}
                if body.get("send_to_ip"):
                    resp_obj["upload"] = _moonraker_upload_file(
                        body["send_to_ip"], p, start_print=bool(body.get("start_print", False)), qidi_box_slot=slot
                    )
                self._send_json(resp_obj)
                return

            if path == "/api/postprocess":
                src = Path(body["gcode_path"])
                DEFAULT_OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
                out = Path(body.get("output_path") or (DEFAULT_OUTPUT_DIR / f"{src.stem}_boss_pp.gcode"))
                pa_raw = body.get("pressure_advance")
                pa_val = float(pa_raw) if (pa_raw is not None and str(pa_raw).strip() != "") else None
                res = process_gcode(
                    src,
                    out,
                    qidi_box_purge_scale=float(body.get("qidi_box_purge_scale", 1.0)),
                    carbon_diamond_plate=bool(body.get("carbon_diamond_plate", False)),
                    brick_layers=bool(body.get("brick_layers", False)),
                    pressure_advance=pa_val,
                )
                self._send_json({"ok": True, **res})
                return

            if path == "/api/nonlinear":
                mode = body.get("mode", "wave_interlock")
                src = Path(body["input_path"])
                DEFAULT_OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
                if mode == "conical_prewarp":
                    out = Path(body.get("output_path") or (DEFAULT_OUTPUT_DIR / f"{src.stem}_conical_prewarp.stl"))
                    res = conical_prewarp_stl(src, out, cone_angle_deg=float(body.get("angle", 16.0)))
                elif mode == "conical_unwarp":
                    out = Path(body.get("output_path") or (DEFAULT_OUTPUT_DIR / f"{src.stem}_conical_nonlinear.gcode"))
                    res = conical_unwarp_gcode(src, out, cone_angle_deg=float(body.get("angle", 16.0)))
                else:
                    out = Path(body.get("output_path") or (DEFAULT_OUTPUT_DIR / f"{src.stem}_wave_interlock.gcode"))
                    res = wave_interlock_gcode(
                        src,
                        out,
                        amplitude_mm=float(body.get("amplitude", 0.25)),
                        wavelength_mm=float(body.get("wavelength", 12.0)),
                    )
                self._send_json({"ok": True, **res})
                return

            if path == "/api/batch/slice":
                in_dir = body["input_dir"]
                out_dir = body.get("output_dir") or str(DEFAULT_OUTPUT_DIR / "batch_out")
                res = batch_slice_folder(
                    in_dir,
                    out_dir,
                    slicer_bin=body.get("slicer_bin", ""),
                    filament=body.get("filament", "PLA"),
                    dry_run=bool(body.get("dry_run", False)),
                )
                self._send_json({"ok": True, **res})
                return

            if path == "/api/analyze/print":
                audit = _audit_print_file(body["file_path"], body.get("bed_plate", "pet_carbon"), body.get("filament", "PLA"))
                api_key = body.get("gemini_api_key", "")
                user_q = body.get("question", "").strip()
                ai_advice = ""
                if api_key or os.environ.get("GEMINI_API_KEY"):
                    prompt = (
                        "You are BoSs Studio's 3D Printing AI Engineer for a QIDI Q2 Combo + QIDI Box.\n"
                        f"Audit Data:\n{json.dumps(audit, indent=2)}\n"
                        f"User Question / Goal: {user_q or 'Analyze settings and suggest concrete print-quality, adhesion, and QIDI Box optimizations.'}\n"
                        "Give concise, actionable bullet points with exact slicer values."
                    )
                    try:
                        ai_advice = _call_gemini_ai(prompt, api_key)
                    except Exception as ai_err:
                        ai_advice = f"[Gemini API error: {ai_err}]"
                self._send_json({"ok": True, "audit": audit, "ai_advice": ai_advice})
                return

            if path == "/api/cost/estimate":
                res = estimate_gcode_cost(
                    body["gcode_path"],
                    filament_type=body.get("filament", "PLA"),
                    spool_price_usd_per_kg=float(body.get("price_kg", 18.0)),
                    kwh_price_usd=float(body.get("kwh_price", 0.12)),
                    markup_multiplier=float(body.get("markup", 1.0)),
                )
                self._send_json({"ok": True, **res})
                return

            if path == "/api/spools":
                spools = body.get("spools", [])
                save_spools(spools)
                self._send_json({"ok": True, "spools": spools})
                return

            self._send_json({"ok": False, "error": f"Unknown endpoint: {path}"}, status=404)
        except Exception as exc:
            self._send_json({"ok": False, "error": str(exc)}, status=400)


class ReusableTCPServer(socketserver.ThreadingMixIn, socketserver.TCPServer):
    allow_reuse_address = True
    daemon_threads = True


def main() -> None:
    parser = argparse.ArgumentParser(description="BoSs Studio Power Suite Local Server")
    parser.add_argument("--port", type=int, default=17420)
    parser.add_argument("--no-browser", action="store_true")
    args = parser.parse_args()

    url = f"http://127.0.0.1:{args.port}/"
    try:
        with ReusableTCPServer(("127.0.0.1", args.port), BoSsHubHandler) as httpd:
            print(f"[BoSs Power Suite] Running at {url}")
            if not args.no_browser:
                webbrowser.open(url)
            httpd.serve_forever()
    except OSError:
        # Already running on this port — just open the browser tab!
        if not args.no_browser:
            webbrowser.open(url)


if __name__ == "__main__":
    main()
