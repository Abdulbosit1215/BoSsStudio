"""Real Moonraker/Klipper HTTP client, capability map, typed state, and command safety validator."""
from __future__ import annotations

import json
import mimetypes
import re
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Deque, Dict, List, Optional, Tuple

from .credentials import redact_secrets

# Macros/commands that require deliberate confirmation in UI/API
CONSEQUENTIAL_GCODE_RE = re.compile(
    r"(?i)\b(FIRMWARE_RESTART|RESTART|SAVE_CONFIG|M112|M104|M109|M140|M190|CANCEL_PRINT|SDCARD_RESET_FILE|"
    r"EXCLUDE_OBJECT\s+NAME=|PID_CALIBRATE|SHAPER_CALIBRATE|BED_MESH_CALIBRATE|SET_GCODE_OFFSET|G28)\b"
)

# Strictly forbid host shell execution syntax or unsafe control chars
UNSAFE_GCODE_CHARS_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")


def build_base_url(host: str, port: int = 7125) -> str:
    h = (host or "").strip().rstrip("/")
    if not h:
        raise ValueError("Printer host is required")
    if h.startswith("http://") or h.startswith("https://"):
        parsed = urllib.parse.urlparse(h)
        if parsed.port is None and port:
            return f"{parsed.scheme}://{parsed.hostname}:{port}{parsed.path}".rstrip("/")
        return h
    if ":" in h and not h.startswith("["):
        return f"http://{h}"
    return f"http://{h}:{port}"


def _http_json(
    url: str,
    method: str = "GET",
    body: Optional[Dict[str, Any]] = None,
    api_key: Optional[str] = None,
    timeout: float = 4.0,
) -> Tuple[int, Any, float]:
    t0 = time.perf_counter()
    headers = {"Accept": "application/json"}
    if api_key:
        headers["X-Api-Key"] = api_key
    data = None
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
            latency_ms = round((time.perf_counter() - t0) * 1000.0, 1)
            if not raw:
                return resp.status, {}, latency_ms
            return resp.status, json.loads(raw.decode("utf-8", errors="replace")), latency_ms
    except urllib.error.HTTPError as exc:
        latency_ms = round((time.perf_counter() - t0) * 1000.0, 1)
        try:
            err_body = exc.read().decode("utf-8", errors="replace")
        except Exception:
            err_body = str(exc)
        raise RuntimeError(f"HTTP {exc.code}: {redact_secrets(err_body[:240])}") from exc
    except Exception as exc:
        raise RuntimeError(redact_secrets(str(exc))) from exc


def _http_bytes(url: str, api_key: Optional[str] = None, timeout: float = 6.0) -> Tuple[bytes, str, float]:
    t0 = time.perf_counter()
    headers = {}
    if api_key:
        headers["X-Api-Key"] = api_key
    req = urllib.request.Request(url, headers=headers, method="GET")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = resp.read()
        ctype = resp.headers.get("Content-Type", "application/octet-stream")
        latency_ms = round((time.perf_counter() - t0) * 1000.0, 1)
        return data, ctype, latency_ms


def _http_multipart_upload(
    url: str,
    field_name: str,
    filename: str,
    file_bytes: bytes,
    extra_fields: Optional[Dict[str, str]] = None,
    api_key: Optional[str] = None,
    timeout: float = 30.0,
) -> Tuple[int, Any]:
    boundary = f"----BoSsBoundary{uuid.uuid4().hex}"
    parts: List[bytes] = []
    for k, v in (extra_fields or {}).items():
        parts.append(
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"{k}\"\r\n\r\n{v}\r\n".encode("utf-8")
        )
    ctype = mimetypes.guess_type(filename)[0] or "application/octet-stream"
    parts.append(
        f"--{boundary}\r\nContent-Disposition: form-data; name=\"{field_name}\"; filename=\"{filename}\"\r\n"
        f"Content-Type: {ctype}\r\n\r\n".encode("utf-8")
    )
    parts.append(file_bytes)
    parts.append(f"\r\n--{boundary}--\r\n".encode("utf-8"))
    payload = b"".join(parts)

    headers = {"Content-Type": f"multipart/form-data; boundary={boundary}"}
    if api_key:
        headers["X-Api-Key"] = api_key
    req = urllib.request.Request(url, data=payload, headers=headers, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read()
        return resp.status, json.loads(raw.decode("utf-8", errors="replace")) if raw else {}


@dataclass
class PrinterRuntimeState:
    printer_id: str
    connected: bool = False
    stale: bool = True
    last_poll_ts: float = 0.0
    last_ok_ts: float = 0.0
    stream_latency_ms: Optional[float] = None
    last_error: str = ""
    klipper_state: str = "disconnected"
    klipper_message: str = ""

    # Active job
    job_id: str = ""
    filename: str = ""
    print_state: str = "offline"  # standby | printing | paused | complete | cancelled | error | offline
    progress: float = 0.0
    progress_source: str = "unavailable"  # measured | estimated | unavailable
    file_position: int = 0
    file_size: int = 0
    elapsed_s: float = 0.0
    remaining_s: Optional[float] = None
    remaining_is_estimate: bool = True
    eta_iso: str = ""
    current_layer: Optional[int] = None
    total_layers: Optional[int] = None
    layer_source: str = "unavailable"  # reported | metadata_z | unavailable
    xyz: List[Optional[float]] = field(default_factory=lambda: [None, None, None])
    homed_axes: str = ""
    speed_mm_s: Optional[float] = None
    speed_factor_pct: Optional[float] = None
    flow_factor_pct: Optional[float] = None
    max_velocity: Optional[float] = None
    max_accel: Optional[float] = None
    volumetric_flow_mm3_s: Optional[float] = None
    filament_used_mm: Optional[float] = None
    z_offset_mm: Optional[float] = None
    pressure_advance: Optional[float] = None
    smooth_time: Optional[float] = None

    # Sensors, fans, objects
    sensors: List[Dict[str, Any]] = field(default_factory=list)
    fans: List[Dict[str, Any]] = field(default_factory=list)
    objects: List[Dict[str, Any]] = field(default_factory=list)
    excluded_objects: List[str] = field(default_factory=list)
    current_object: str = ""
    active_power_watts: Optional[float] = None

    # History & console buffers (bounded per printer)
    temp_history: Deque[Dict[str, Any]] = field(default_factory=lambda: deque(maxlen=180))
    console_log: Deque[Dict[str, Any]] = field(default_factory=lambda: deque(maxlen=400))

    # Prior profile snapshot for Restore
    prior_profile: Optional[Dict[str, Any]] = None
    active_profile_name: str = "Standard"

    # Capabilities discovered from Moonraker/Klipper
    capabilities: Dict[str, Any] = field(default_factory=dict)
    camera_sources: List[Dict[str, Any]] = field(default_factory=list)

    def to_dict(self, stale_after_s: float = 12.0) -> Dict[str, Any]:
        now = time.time()
        is_stale = (not self.connected) or (self.last_ok_ts <= 0) or ((now - self.last_ok_ts) > stale_after_s)
        self.stale = is_stale
        return {
            "printer_id": self.printer_id,
            "connected": self.connected and not is_stale,
            "stale": is_stale,
            "last_ok_ts": self.last_ok_ts,
            "telemetry_age_s": round(now - self.last_ok_ts, 1) if self.last_ok_ts > 0 else None,
            "stream_latency_ms": self.stream_latency_ms,
            "last_error": self.last_error,
            "klipper_state": self.klipper_state,
            "klipper_message": self.klipper_message,
            "job_id": self.job_id,
            "filename": self.filename,
            "print_state": self.print_state if not is_stale else "offline",
            "progress": round(self.progress, 4),
            "progress_source": self.progress_source,
            "file_position": self.file_position,
            "file_size": self.file_size,
            "elapsed_s": round(self.elapsed_s, 1),
            "remaining_s": round(self.remaining_s, 1) if self.remaining_s is not None else None,
            "remaining_is_estimate": self.remaining_is_estimate,
            "eta_iso": self.eta_iso,
            "current_layer": self.current_layer,
            "total_layers": self.total_layers,
            "layer_source": self.layer_source,
            "xyz": self.xyz,
            "homed_axes": self.homed_axes,
            "speed_mm_s": self.speed_mm_s,
            "speed_factor_pct": self.speed_factor_pct,
            "flow_factor_pct": self.flow_factor_pct,
            "max_velocity": self.max_velocity,
            "max_accel": self.max_accel,
            "volumetric_flow_mm3_s": self.volumetric_flow_mm3_s,
            "filament_used_mm": self.filament_used_mm,
            "z_offset_mm": self.z_offset_mm,
            "pressure_advance": self.pressure_advance,
            "smooth_time": self.smooth_time,
            "sensors": self.sensors,
            "fans": self.fans,
            "objects": self.objects,
            "excluded_objects": self.excluded_objects,
            "current_object": self.current_object,
            "active_power_watts": self.active_power_watts,
            "temp_history": list(self.temp_history),
            "prior_profile": self.prior_profile,
            "active_profile_name": self.active_profile_name,
            "capabilities": self.capabilities,
            "camera_sources": self.camera_sources,
        }


class MoonrakerClient:
    """Stateless Moonraker adapter with strict capability discovery and command validation."""

    def discover_capabilities(self, base_url: str, api_key: Optional[str] = None) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
        caps: Dict[str, Any] = {
            "has_moonraker": False,
            "moonraker_version": "",
            "klipper_version": "",
            "has_camera": False,
            "has_exclude_object": False,
            "has_pressure_advance": False,
            "has_chamber_sensor": False,
            "chamber_object": "",
            "has_power_control": False,
            "power_devices": [],
            "has_energy_meter": False,
            "energy_sensor": "",
            "has_history_api": False,
            "has_timelapse_service": False,
            "macros": [],
            "fan_objects": [],
            "max_velocity_limit": 600.0,
            "max_accel_limit": 20000.0,
            "extruder_max_temp": 300.0,
            "bed_max_temp": 120.0,
            "chamber_max_temp": 65.0,
            "bed_size": [270.0, 270.0],
        }
        cams: List[Dict[str, Any]] = []

        _, sinfo, _ = _http_json(f"{base_url}/server/info", api_key=api_key, timeout=4.0)
        res = sinfo.get("result") or {}
        caps["has_moonraker"] = True
        caps["moonraker_version"] = str(res.get("moonraker_version") or "")
        comps = set(res.get("components") or [])
        caps["has_history_api"] = "history" in comps
        caps["has_timelapse_service"] = "timelapse" in comps
        caps["has_power_control"] = "power" in comps

        try:
            _, pinfo, _ = _http_json(f"{base_url}/printer/info", api_key=api_key, timeout=4.0)
            caps["klipper_version"] = str((pinfo.get("result") or {}).get("software_version") or "")
        except Exception:
            pass

        try:
            _, olist, _ = _http_json(f"{base_url}/printer/objects/list", api_key=api_key, timeout=4.0)
            objs = (olist.get("result") or {}).get("objects") or []
            obj_set = set(objs)
            caps["has_exclude_object"] = "exclude_object" in obj_set
            caps["has_pressure_advance"] = "extruder" in obj_set
            for o in objs:
                if o.startswith("gcode_macro "):
                    caps["macros"].append(o[len("gcode_macro "):])
                elif o in ("fan", "fan_generic auxiliary_cooling_fan", "fan_generic chamber_circulation_fan") or o.startswith("fan_generic "):
                    caps["fan_objects"].append(o)
                elif o in ("heater_generic chamber", "temperature_sensor chamber", "temperature_fan chamber"):
                    caps["has_chamber_sensor"] = True
                    caps["chamber_object"] = o
            caps["macros"].sort()
        except Exception:
            pass

        # Config limits (never invent limits if printer reports actual max_velocity/max_accel/max_temp)
        try:
            _, cfg, _ = _http_json(f"{base_url}/printer/objects/query?configfile", api_key=api_key, timeout=4.0)
            settings = (((cfg.get("result") or {}).get("status") or {}).get("configfile") or {}).get("settings") or {}
            pr = settings.get("printer") or {}
            if pr.get("max_velocity"):
                caps["max_velocity_limit"] = float(pr["max_velocity"])
            if pr.get("max_accel"):
                caps["max_accel_limit"] = float(pr["max_accel"])
            ext = settings.get("extruder") or {}
            if ext.get("max_temp"):
                caps["extruder_max_temp"] = float(ext["max_temp"])
            if ext:
                caps["has_pressure_advance"] = ("pressure_advance" in ext)
            hb = settings.get("heater_bed") or {}
            if hb.get("max_temp"):
                caps["bed_max_temp"] = float(hb["max_temp"])
            sx = settings.get("stepper_x") or {}
            sy = settings.get("stepper_y") or {}
            if sx.get("position_max") and sy.get("position_max"):
                caps["bed_size"] = [float(sx["position_max"]), float(sy["position_max"])]
        except Exception:
            pass

        # Webcams
        try:
            _, wlist, _ = _http_json(f"{base_url}/server/webcams/list", api_key=api_key, timeout=3.5)
            for cam in (wlist.get("result") or {}).get("webcams") or []:
                if cam.get("enabled", True):
                    cams.append(
                        {
                            "uid": str(cam.get("uid") or cam.get("name") or len(cams)),
                            "name": str(cam.get("name") or "Camera"),
                            "stream_url": self._resolve_cam_url(base_url, str(cam.get("stream_url") or "")),
                            "snapshot_url": self._resolve_cam_url(base_url, str(cam.get("snapshot_url") or "")),
                            "service": str(cam.get("service") or "mjpegstreamer"),
                        }
                    )
            caps["has_camera"] = len(cams) > 0
        except Exception:
            pass

        # Power devices & energy sensors
        if caps["has_power_control"]:
            try:
                _, pdev, _ = _http_json(f"{base_url}/machine/device_power/devices", api_key=api_key, timeout=3.5)
                devs = (pdev.get("result") or {}).get("devices") or []
                caps["power_devices"] = [
                    {"device": d.get("device"), "status": d.get("status"), "type": d.get("type")}
                    for d in devs
                ]
            except Exception:
                caps["power_devices"] = []

        try:
            _, slist, _ = _http_json(f"{base_url}/server/sensors/list", api_key=api_key, timeout=3.0)
            for s in (slist.get("result") or {}).get("sensors") or []:
                if "power" in str(s.get("parameter_info") or "").lower() or "energy" in str(s.get("id") or "").lower():
                    caps["has_energy_meter"] = True
                    caps["energy_sensor"] = str(s.get("id") or "")
                    break
        except Exception:
            pass

        return caps, cams

    @staticmethod
    def _resolve_cam_url(base_url: str, raw_url: str) -> str:
        raw = (raw_url or "").strip()
        if not raw:
            return ""
        parsed_base = urllib.parse.urlparse(base_url)
        base_host = parsed_base.hostname or ""
        if raw.startswith("http://") or raw.startswith("https://"):
            p = urllib.parse.urlparse(raw)
            # Replace accidental placeholder hostname ("host") with the printer's real host
            if (p.hostname or "").lower() == "host" and base_host:
                netloc = base_host if not p.port else f"{base_host}:{p.port}"
                norm_path = re.sub(r"/{2,}", "/", p.path or "/")
                return urllib.parse.urlunparse((p.scheme, netloc, norm_path, p.params, p.query, p.fragment))
            norm_path = re.sub(r"/{2,}", "/", p.path or "/")
            if norm_path != p.path:
                return urllib.parse.urlunparse((p.scheme, p.netloc, norm_path, p.params, p.query, p.fragment))
            return raw
        # Relative Moonraker webcam URL (e.g. "/webcam/?action=snapshot"):
        # Standard Moonraker listens on :7125 while nginx/crowsnest serves /webcam on port 80.
        if parsed_base.port == 7125 and base_host:
            origin = f"{parsed_base.scheme}://{base_host}"
        else:
            origin = f"{parsed_base.scheme}://{parsed_base.netloc}"
        norm_rel = re.sub(r"/{2,}", "/", raw if raw.startswith("/") else "/" + raw)
        return origin + norm_rel

    def poll_telemetry(self, base_url: str, state: PrinterRuntimeState, api_key: Optional[str] = None) -> PrinterRuntimeState:
        state.last_poll_ts = time.time()
        caps = state.capabilities or {}
        query_objs = [
            "extruder",
            "heater_bed",
            "print_stats",
            "virtual_sdcard",
            "gcode_move",
            "motion_report",
            "toolhead",
            "fan",
            "display_status",
            "webhooks",
        ]
        if caps.get("has_exclude_object"):
            query_objs.append("exclude_object")
        if caps.get("chamber_object"):
            query_objs.append(urllib.parse.quote(caps["chamber_object"]))
        for fobj in caps.get("fan_objects") or []:
            if fobj != "fan":
                query_objs.append(urllib.parse.quote(fobj))

        q = "&".join(query_objs)
        _, data, latency_ms = _http_json(f"{base_url}/printer/objects/query?{q}", api_key=api_key, timeout=4.0)
        status = (data.get("result") or {}).get("status") or {}

        now = time.time()
        state.connected = True
        state.stale = False
        state.last_ok_ts = now
        state.stream_latency_ms = latency_ms
        state.last_error = ""

        wh = status.get("webhooks") or {}
        state.klipper_state = str(wh.get("state") or "ready")
        state.klipper_message = str(wh.get("state_message") or "")

        ps = status.get("print_stats") or {}
        vsd = status.get("virtual_sdcard") or {}
        gm = status.get("gcode_move") or {}
        mr = status.get("motion_report") or {}
        th = status.get("toolhead") or {}

        prev_filename = state.filename
        pstate = str(ps.get("state") or "standby").lower()
        state.print_state = pstate
        state.filename = str(ps.get("filename") or "")
        state.elapsed_s = float(ps.get("print_duration") or 0.0)
        state.filament_used_mm = float(ps["filament_used"]) if ps.get("filament_used") is not None else None

        # Stable job identity (bound to filename + start epoch or reset on file/state change)
        if pstate in ("printing", "paused"):
            if not state.job_id or state.filename != prev_filename:
                start_epoch = int(now - state.elapsed_s)
                state.job_id = f"{state.printer_id}:{state.filename}:{start_epoch}"
        elif pstate in ("standby", "complete", "cancelled", "error"):
            if not state.filename:
                state.job_id = ""

        prog = vsd.get("progress")
        if prog is not None:
            state.progress = max(0.0, min(1.0, float(prog)))
            state.progress_source = "measured"
        else:
            state.progress = 0.0
            state.progress_source = "unavailable"
        state.file_position = int(vsd.get("file_position") or 0)
        state.file_size = int(vsd.get("file_size") or 0)

        if state.progress > 0.005 and state.elapsed_s > 5.0 and pstate in ("printing", "paused"):
            total_est = state.elapsed_s / state.progress
            rem = max(0.0, total_est - state.elapsed_s)
            state.remaining_s = rem
            state.remaining_is_estimate = True
            eta_ts = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now + rem))
            state.eta_iso = eta_ts
        else:
            state.remaining_s = None
            state.eta_iso = ""

        info = ps.get("info") or {}
        if info.get("current_layer") is not None:
            state.current_layer = int(info["current_layer"])
            state.total_layers = int(info["total_layer"]) if info.get("total_layer") is not None else state.total_layers
            state.layer_source = "reported"
        else:
            state.current_layer = None
            state.total_layers = None
            state.layer_source = "unavailable"

        pos = mr.get("live_position") or gm.get("gcode_position") or th.get("position")
        if isinstance(pos, list) and len(pos) >= 3:
            state.xyz = [round(float(pos[0]), 2), round(float(pos[1]), 2), round(float(pos[2]), 2)]
        state.homed_axes = str(th.get("homed_axes") or "")

        live_vel = mr.get("live_velocity")
        state.speed_mm_s = round(float(live_vel), 1) if live_vel is not None else None
        if gm.get("speed_factor") is not None:
            state.speed_factor_pct = round(float(gm["speed_factor"]) * 100.0, 1)
        if gm.get("extrude_factor") is not None:
            state.flow_factor_pct = round(float(gm["extrude_factor"]) * 100.0, 1)
        if th.get("max_velocity") is not None:
            state.max_velocity = round(float(th["max_velocity"]), 1)
        if th.get("max_accel") is not None:
            state.max_accel = round(float(th["max_accel"]), 1)

        live_ev = mr.get("live_extruder_velocity")
        if live_ev is not None:
            # 1.75mm filament cross-section = pi * (1.75/2)^2 = 2.4053 mm^2
            state.volumetric_flow_mm3_s = round(max(0.0, float(live_ev)) * 2.40528, 2)
        else:
            state.volumetric_flow_mm3_s = None

        ho = gm.get("homing_origin")
        if isinstance(ho, list) and len(ho) >= 3:
            state.z_offset_mm = round(float(ho[2]), 4)

        ext = status.get("extruder") or {}
        if ext.get("pressure_advance") is not None:
            state.pressure_advance = round(float(ext["pressure_advance"]), 4)
        if ext.get("smooth_time") is not None:
            state.smooth_time = round(float(ext["smooth_time"]), 4)

        # Sensors
        sensors: List[Dict[str, Any]] = []
        if ext:
            sensors.append(
                {
                    "id": "extruder",
                    "label": "Extruder",
                    "actual": round(float(ext.get("temperature", 0.0)), 1),
                    "target": round(float(ext.get("target", 0.0)), 1),
                    "power_pct": round(float(ext.get("power", 0.0)) * 100.0, 0) if ext.get("power") is not None else None,
                    "controllable": True,
                    "max_temp": float(caps.get("extruder_max_temp", 300.0)),
                }
            )
        bed = status.get("heater_bed") or {}
        if bed:
            sensors.append(
                {
                    "id": "heater_bed",
                    "label": "Heater bed",
                    "actual": round(float(bed.get("temperature", 0.0)), 1),
                    "target": round(float(bed.get("target", 0.0)), 1),
                    "power_pct": round(float(bed.get("power", 0.0)) * 100.0, 0) if bed.get("power") is not None else None,
                    "controllable": True,
                    "max_temp": float(caps.get("bed_max_temp", 120.0)),
                }
            )
        ch_obj = caps.get("chamber_object") or ""
        if ch_obj and status.get(ch_obj):
            ch = status[ch_obj]
            sensors.append(
                {
                    "id": ch_obj,
                    "label": "Chamber",
                    "actual": round(float(ch.get("temperature", 0.0)), 1),
                    "target": round(float(ch.get("target", 0.0)), 1) if ch.get("target") is not None else None,
                    "power_pct": round(float(ch.get("power", 0.0)) * 100.0, 0) if ch.get("power") is not None else None,
                    "controllable": ch_obj.startswith("heater_generic"),
                    "max_temp": float(caps.get("chamber_max_temp", 65.0)),
                }
            )
        state.sensors = sensors

        # Record temperature history point
        hist_pt = {
            "ts": int(now),
            "extruder": sensors[0]["actual"] if len(sensors) > 0 else None,
            "bed": sensors[1]["actual"] if len(sensors) > 1 else None,
            "chamber": sensors[2]["actual"] if len(sensors) > 2 else None,
        }
        state.temp_history.append(hist_pt)

        # Fans
        fans: List[Dict[str, Any]] = []
        if status.get("fan"):
            fans.append({"id": "fan", "label": "Part cooling", "speed_pct": round(float(status["fan"].get("speed", 0.0)) * 100.0, 0)})
        for fobj in caps.get("fan_objects") or []:
            if fobj != "fan" and status.get(fobj):
                fans.append({"id": fobj, "label": fobj.replace("fan_generic ", "").replace("_", " ").title(), "speed_pct": round(float(status[fobj].get("speed", 0.0)) * 100.0, 0)})
        state.fans = fans

        # Exclude objects
        eo = status.get("exclude_object") or {}
        if eo:
            state.objects = [
                {"name": str(o.get("name") or ""), "center": o.get("center"), "polygon": o.get("polygon")}
                for o in (eo.get("objects") or [])
                if o.get("name")
            ]
            state.excluded_objects = [str(x) for x in (eo.get("excluded_objects") or [])]
            state.current_object = str(eo.get("current_object") or "")
        else:
            state.objects = []
            state.excluded_objects = []
            state.current_object = ""

        return state

    # ---------- Safe Command Validation & Execution ----------
    def validate_command(
        self,
        state: PrinterRuntimeState,
        command_kind: str,
        target_printer_id: str,
        expected_job_id: Optional[str] = None,
        confirmed: bool = False,
    ) -> None:
        if target_printer_id != state.printer_id:
            raise ValueError("Target printer identity mismatch; command blocked")
        if command_kind == "emergency_stop":
            # Emergency stop is always allowed immediately if host is known
            return
        if not state.connected or state.stale:
            raise RuntimeError("Printer telemetry is stale or disconnected; hazardous command refused (not queued)")
        if expected_job_id is not None and expected_job_id != state.job_id:
            raise RuntimeError("Active job identity changed; command refused to prevent cross-job action")
        if command_kind in ("cancel", "exclude_object", "shutdown", "consequential_macro") and not confirmed:
            raise ValueError(f"Deliberate confirmation is required for '{command_kind}'")
        if command_kind in ("jog", "home", "extrude") and state.print_state == "printing":
            raise RuntimeError(f"Cannot execute '{command_kind}' while printer is actively printing")

    def emergency_stop(self, base_url: str, api_key: Optional[str] = None) -> Dict[str, Any]:
        _, res, _ = _http_json(f"{base_url}/printer/emergency_stop", method="POST", body={}, api_key=api_key, timeout=4.0)
        return res

    def send_gcode(self, base_url: str, script: str, api_key: Optional[str] = None) -> Dict[str, Any]:
        if UNSAFE_GCODE_CHARS_RE.search(script or ""):
            raise ValueError("Invalid control characters in G-code script")
        clean = (script or "").strip()
        if not clean:
            raise ValueError("Empty G-code script")
        _, res, _ = _http_json(
            f"{base_url}/printer/gcode/script",
            method="POST",
            body={"script": clean},
            api_key=api_key,
            timeout=10.0,
        )
        return res

    def pause_print(self, base_url: str, api_key: Optional[str] = None) -> Dict[str, Any]:
        _, res, _ = _http_json(f"{base_url}/printer/print/pause", method="POST", body={}, api_key=api_key, timeout=5.0)
        return res

    def resume_print(self, base_url: str, api_key: Optional[str] = None) -> Dict[str, Any]:
        _, res, _ = _http_json(f"{base_url}/printer/print/resume", method="POST", body={}, api_key=api_key, timeout=5.0)
        return res

    def cancel_print(self, base_url: str, api_key: Optional[str] = None) -> Dict[str, Any]:
        _, res, _ = _http_json(f"{base_url}/printer/print/cancel", method="POST", body={}, api_key=api_key, timeout=5.0)
        return res

    def start_print(self, base_url: str, filename: str, api_key: Optional[str] = None) -> Dict[str, Any]:
        _, res, _ = _http_json(
            f"{base_url}/printer/print/start",
            method="POST",
            body={"filename": filename},
            api_key=api_key,
            timeout=8.0,
        )
        return res

    def list_files(self, base_url: str, api_key: Optional[str] = None) -> List[Dict[str, Any]]:
        _, data, _ = _http_json(f"{base_url}/server/files/list?root=gcodes", api_key=api_key, timeout=6.0)
        return list(data.get("result") or [])

    def file_metadata(self, base_url: str, filename: str, api_key: Optional[str] = None) -> Dict[str, Any]:
        q = urllib.parse.quote(filename)
        _, data, _ = _http_json(f"{base_url}/server/files/metadata?filename={q}", api_key=api_key, timeout=6.0)
        return dict(data.get("result") or {})

    def download_gcode(self, base_url: str, filename: str, api_key: Optional[str] = None) -> bytes:
        q = urllib.parse.quote(filename)
        raw, _, _ = _http_bytes(f"{base_url}/server/files/gcodes/{q}", api_key=api_key, timeout=15.0)
        return raw

    def upload_gcode(self, base_url: str, filename: str, data: bytes, api_key: Optional[str] = None) -> Dict[str, Any]:
        _, res = _http_multipart_upload(
            f"{base_url}/server/files/upload",
            "file",
            filename,
            data,
            extra_fields={"root": "gcodes"},
            api_key=api_key,
        )
        return res

    def delete_file(self, base_url: str, filename: str, api_key: Optional[str] = None) -> Dict[str, Any]:
        q = urllib.parse.quote(filename)
        _, res, _ = _http_json(f"{base_url}/server/files/gcodes/{q}", method="DELETE", api_key=api_key, timeout=6.0)
        return res

    def fetch_history(self, base_url: str, limit: int = 50, api_key: Optional[str] = None) -> List[Dict[str, Any]]:
        _, data, _ = _http_json(f"{base_url}/server/history/list?limit={limit}", api_key=api_key, timeout=6.0)
        return list((data.get("result") or {}).get("jobs") or [])

    def power_device_action(self, base_url: str, device: str, action: str, api_key: Optional[str] = None) -> Dict[str, Any]:
        if action not in ("on", "off", "toggle"):
            raise ValueError("Invalid power action")
        q_dev = urllib.parse.quote(device)
        _, res, _ = _http_json(
            f"{base_url}/machine/device_power/device?device={q_dev}&action={action}",
            method="POST",
            body={},
            api_key=api_key,
            timeout=6.0,
        )
        return res

    @staticmethod
    def _read_single_frame(url: str, api_key: Optional[str] = None, timeout: float = 4.0) -> Tuple[bytes, str, float]:
        headers = {"User-Agent": "BoSs-Studio-DevicePlus/1.0"}
        if api_key:
            headers["X-Api-Key"] = api_key
        req = urllib.request.Request(url, headers=headers, method="GET")
        t0 = time.perf_counter()
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            ctype = resp.headers.get("Content-Type", "image/jpeg")
            if "multipart/" in ctype.lower():
                # Extract the first complete JPEG frame from an MJPEG stream instead of hanging forever
                buf = bytearray()
                while len(buf) < 4 * 1024 * 1024:
                    chunk = resp.read(16384)
                    if not chunk:
                        break
                    buf.extend(chunk)
                    soi = buf.find(b"\xff\xd8")
                    if soi != -1:
                        eoi = buf.find(b"\xff\xd9", soi + 2)
                        if eoi != -1:
                            frame = bytes(buf[soi : eoi + 2])
                            return frame, "image/jpeg", round((time.perf_counter() - t0) * 1000.0, 1)
                raise RuntimeError("MJPEG stream returned no complete JPEG frame")
            data = resp.read(8 * 1024 * 1024)
            return data, ctype, round((time.perf_counter() - t0) * 1000.0, 1)

    def fetch_camera_frame(self, snapshot_url: str, api_key: Optional[str] = None) -> Tuple[bytes, str, float]:
        if not snapshot_url:
            raise RuntimeError("No camera snapshot URL configured")
        candidates: List[str] = []
        # If configured as an MJPEG stream URL, prefer its snapshot twin first for fast single-frame fetch
        if "action=stream" in snapshot_url:
            candidates.append(snapshot_url.replace("action=stream", "action=snapshot"))
        candidates.append(snapshot_url)
        p = urllib.parse.urlparse(snapshot_url)
        if p.hostname and p.port == 7125:
            q_snap = (p.query or "action=snapshot").replace("action=stream", "action=snapshot")
            path = p.path or "/webcam/"
            candidates.append(f"{p.scheme}://{p.hostname}{path}?{q_snap}")
            candidates.append(f"{p.scheme}://{p.hostname}:10088{path}?{q_snap}")
            candidates.append(f"{p.scheme}://{p.hostname}:8080/?action=snapshot")
        seen = set()
        last_err: Optional[Exception] = None
        for u in candidates:
            if u in seen:
                continue
            seen.add(u)
            try:
                return self._read_single_frame(u, api_key=api_key, timeout=4.0)
            except Exception as exc:
                last_err = exc
        raise RuntimeError(str(last_err or "Camera fetch failed"))

    def build_profile_commands(
        self,
        state: PrinterRuntimeState,
        speed_pct: Optional[float],
        flow_pct: Optional[float],
        accel_mm_s2: Optional[float],
    ) -> Tuple[List[str], Dict[str, Any]]:
        caps = state.capabilities or {}
        max_accel_lim = float(caps.get("max_accel_limit") or 10000.0)
        cmds: List[str] = []
        clamped: Dict[str, Any] = {}
        if speed_pct is not None:
            sp = max(25.0, min(200.0, float(speed_pct)))
            cmds.append(f"M220 S{int(round(sp))}")
            clamped["speed_factor_pct"] = sp
        if flow_pct is not None:
            fl = max(50.0, min(150.0, float(flow_pct)))
            cmds.append(f"M221 S{int(round(fl))}")
            clamped["flow_factor_pct"] = fl
        if accel_mm_s2 is not None:
            ac = max(200.0, min(max_accel_lim, float(accel_mm_s2)))
            cmds.append(f"SET_VELOCITY_LIMIT ACCEL={int(round(ac))}")
            clamped["max_accel"] = ac
            clamped["max_accel_limit"] = max_accel_lim
        return cmds, clamped
