"""BoSs Studio Device Plus — multi-threaded local HTTP API & background printer supervisor."""
from __future__ import annotations

import base64
import hashlib
import json
import mimetypes
import os
import re
import socket
import threading
import time
import urllib.parse
import urllib.request
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from .ai_monitor import LocalFailureDetector, TimelapseManager
from .credentials import CredentialStore, redact_secrets
from .gcode_toolpath import parse_gcode_bytes
from .moonraker_client import (
    CONSEQUENTIAL_GCODE_RE,
    MoonrakerClient,
    PrinterRuntimeState,
    build_base_url,
)
from .scheduler_automation import AutomationScheduler
from .storage import DeviceStorage, utc_now_iso

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 17425


def _default_web_root() -> Path:
    here = Path(__file__).resolve()
    candidates = [
        here.parents[2] / "resources" / "web" / "boss_device",
        Path(os.environ.get("LOCALAPPDATA") or "") / "BoSsStudio" / "resources" / "web" / "boss_device",
    ]
    for c in candidates:
        if c.exists():
            return c
    return candidates[0]


def _render_macro_template(template: str, params: Dict[str, Any]) -> str:
    """Safely substitute {PARAM} placeholders in Klipper G-code macro templates."""
    out = template
    for k, v in (params or {}).items():
        if not re.match(r"^[A-Za-z0-9_]+$", str(k)):
            raise ValueError(f"Invalid macro parameter name: {k}")
        sval = str(v).strip()
        if "\n" in sval or "\r" in sval or ";" in sval:
            raise ValueError(f"Invalid characters in parameter '{k}'")
        out = out.replace("{" + str(k) + "}", sval)
    if re.search(r"\{[A-Za-z0-9_]+\}", out):
        raise ValueError("Missing required macro parameter values")
    return out


class DevicePlusController:
    """Holds all runtime printer states, background pollers, caches, and services."""

    def __init__(
        self,
        db_path: Optional[Path] = None,
        vault_path: Optional[Path] = None,
        web_root: Optional[Path] = None,
        poll_interval_s: float = 2.5,
        http_sender: Optional[Callable[[str, Dict[str, Any]], Tuple[int, str]]] = None,
        start_poller: bool = True,
    ):
        self.storage = DeviceStorage(db_path=db_path)
        self.credentials = CredentialStore(vault_path=vault_path)
        self.client = MoonrakerClient()
        self.detector = LocalFailureDetector()
        self.scheduler = AutomationScheduler(
            self.storage,
            self.credentials,
            self.client,
            http_sender=http_sender,
        )
        self.web_root = Path(web_root) if web_root else _default_web_root()
        self.poll_interval_s = poll_interval_s

        settings = self.storage.get_all_settings()
        self.timelapse = TimelapseManager(
            Path(settings["timelapse_dir"]),
            min_free_mb=int(settings.get("timelapse_min_free_mb", 500)),
            retention_days=int(settings.get("timelapse_retention_days", 30)),
        )

        self._lock = threading.RLock()
        self._states: Dict[str, PrinterRuntimeState] = {}
        self._toolpath_cache: "OrderedDict[str, Dict[str, Any]]" = OrderedDict()  # bounded LRU (max 3)
        self._last_frame_cache: Dict[str, Tuple[bytes, str, float]] = {}  # printer_id -> (bytes, ctype, ts)
        self._last_tl_layer: Dict[str, int] = {}
        self._last_tl_ts: Dict[str, float] = {}
        self._tl_frame_counts: Dict[str, int] = {}
        self._last_active_job: Dict[str, Dict[str, Any]] = {}
        self._last_ai_check_ts: Dict[str, float] = {}
        self._poll_fail_counts: Dict[str, int] = {}
        self._next_poll_after: Dict[str, float] = {}
        self._last_retention_ts: float = time.time()
        try:
            self.timelapse.enforce_retention()
        except Exception:
            pass

        self._stop_event = threading.Event()
        self._poller_thread: Optional[threading.Thread] = None
        if start_poller:
            self._poller_thread = threading.Thread(target=self._poll_loop, name="DevicePlusPoller", daemon=True)
            self._poller_thread.start()

    def shutdown(self) -> None:
        self._stop_event.set()
        if self._poller_thread and self._poller_thread.is_alive():
            self._poller_thread.join(timeout=3.0)
        self.storage.close()

    def _get_state(self, printer_id: str) -> PrinterRuntimeState:
        with self._lock:
            st = self._states.get(printer_id)
            if st is None:
                p = self.storage.get_printer(printer_id)
                st = PrinterRuntimeState(
                    printer_id=printer_id,
                    capabilities=(p or {}).get("capabilities") or {},
                    camera_sources=(p or {}).get("camera_sources") or [],
                )
                self._states[printer_id] = st
            return st

    def _append_console(self, printer_id: str, direction: str, text: str) -> None:
        st = self._get_state(printer_id)
        st.console_log.append(
            {
                "ts": utc_now_iso(),
                "dir": direction,  # tx | rx | sys | err
                "text": redact_secrets(text),
            }
        )

    def _printer_conn(self, printer_id: str) -> Tuple[Dict[str, Any], PrinterRuntimeState, str, Optional[str]]:
        printer = self.storage.get_printer(printer_id)
        if not printer:
            raise KeyError(f"Printer '{printer_id}' not found")
        state = self._get_state(printer_id)
        base_url = build_base_url(printer["host"], int(printer["port"]))
        api_key = self.credentials.get_secret(printer["api_key_ref"]) if printer.get("api_key_ref") else None
        return printer, state, base_url, api_key

    def poll_printer_once(self, printer_id: str, rediscover: bool = False) -> Dict[str, Any]:
        printer, state, base_url, api_key = self._printer_conn(printer_id)
        prev_state = state.print_state
        prev_elapsed = state.elapsed_s
        try:
            if rediscover or not state.capabilities.get("has_moonraker"):
                caps, cams = self.client.discover_capabilities(base_url, api_key=api_key)
                if printer.get("camera_url"):
                    resolved_cfg = self.client._resolve_cam_url(base_url, printer["camera_url"])
                    cfg_stream = resolved_cfg.replace("action=snapshot", "action=stream") if "action=snapshot" in resolved_cfg else resolved_cfg
                    cfg_snap = resolved_cfg.replace("action=stream", "action=snapshot") if "action=stream" in resolved_cfg else resolved_cfg
                    if resolved_cfg and not any(
                        c.get("snapshot_url") in (resolved_cfg, cfg_snap) or c.get("stream_url") in (resolved_cfg, cfg_stream)
                        for c in cams
                    ):
                        cams.insert(
                            0,
                            {
                                "uid": "configured",
                                "name": "Configured Camera",
                                "stream_url": cfg_stream,
                                "snapshot_url": cfg_snap,
                                "service": "custom",
                            },
                        )
                    caps["has_camera"] = len(cams) > 0
                state.capabilities = caps
                state.camera_sources = cams
                self.storage.update_printer_capabilities(printer_id, caps, cams)
                self._append_console(printer_id, "sys", f"Connected to Moonraker {caps.get('moonraker_version','')} / Klipper {caps.get('klipper_version','')}")

            self.client.poll_telemetry(base_url, state, api_key=api_key)
            self._poll_fail_counts[printer_id] = 0
            self._next_poll_after.pop(printer_id, None)

            # Accumulate inferred maintenance hours while actively printing
            if state.print_state == "printing" and prev_state == "printing" and state.elapsed_s > prev_elapsed:
                delta_h = min(0.25, (state.elapsed_s - prev_elapsed) / 3600.0)
                if delta_h > 0:
                    self.storage.add_maintenance_hours(printer_id, delta_h, source="inferred")

            # Track active job transitions -> persist history idempotently
            if state.print_state == "printing" and state.job_id:
                self._last_active_job[printer_id] = {
                    "job_uid": state.job_id,
                    "filename": state.filename,
                    "elapsed_s": state.elapsed_s,
                    "filament_used_mm": state.filament_used_mm,
                }
            elif prev_state in ("printing", "paused") and state.print_state in ("complete", "cancelled", "error"):
                last_j = self._last_active_job.pop(printer_id, None)
                if last_j:
                    self._record_finished_job(printer, state, last_j)
                    juid = last_j.get("job_uid", "")
                    if juid:
                        self._last_tl_layer.pop(juid, None)
                        self._last_tl_ts.pop(juid, None)
                        self.detector.reset_job(juid)

            # Evaluate job-bound layer pauses & queue schedules
            lp_actions = self.scheduler.evaluate_layer_pauses(printer, state, base_url, api_key=api_key)
            for act in lp_actions:
                if act.get("action") == "paused":
                    self._append_console(printer_id, "sys", f"Scheduled layer pause triggered at layer {act.get('layer')}")
            self.scheduler.evaluate_queue_schedules(printer, state)

            # Optional layer-based timelapse capture (no motion/G-code injection)
            self._maybe_capture_timelapse(printer, state, api_key)

            # Optional automatic local AI monitoring while printing (throttled every 10s; alert-only by default)
            settings = self.storage.get_all_settings()
            if settings.get("ai_enabled") and state.print_state == "printing":
                now_ts = time.time()
                if (now_ts - self._last_ai_check_ts.get(printer_id, 0.0)) >= 10.0:
                    self._last_ai_check_ts[printer_id] = now_ts
                    try:
                        self.run_ai_check_on_printer(printer_id)
                    except Exception as ai_exc:
                        self._append_console(printer_id, "err", f"AI check skipped: {ai_exc}")

        except Exception as exc:
            state.connected = False
            state.stale = True
            state.last_error = redact_secrets(str(exc))
            fails = self._poll_fail_counts.get(printer_id, 0) + 1
            self._poll_fail_counts[printer_id] = fails
            backoff = min(30.0, 5.0 * (2 ** min(3, fails - 1)))
            self._next_poll_after[printer_id] = time.time() + backoff
            if prev_state != "offline":
                self._append_console(printer_id, "err", f"Poll failed: {state.last_error}")

        return state.to_dict()

    def _record_finished_job(self, printer: Dict[str, Any], state: PrinterRuntimeState, last_j: Dict[str, Any]) -> None:
        settings = self.storage.get_all_settings()
        dur_s = float(state.elapsed_s or last_j.get("elapsed_s") or 0.0)
        fil_mm = state.filament_used_mm if state.filament_used_mm is not None else last_j.get("filament_used_mm")
        fil_g = None
        fil_src = "unknown"
        if fil_mm is not None and fil_mm > 0:
            # 1.75mm PLA/PETG approx density 1.24 g/cm^3 -> 2.9825 g/m
            fil_g = round((fil_mm / 1000.0) * 2.9825, 2)
            fil_src = "estimated"

        est_watts = float(settings.get("estimated_printer_watts") or 180.0)
        kwh_rate = float(settings.get("kwh_rate") or 0.15)
        currency = str(settings.get("currency") or "USD")
        energy_kwh = round((est_watts * (dur_s / 3600.0)) / 1000.0, 4) if dur_s > 0 else None
        energy_src = "estimated" if energy_kwh is not None else "unavailable"

        # Find active spool mapped to printer if any
        spools = [s for s in self.storage.list_spools() if s.get("printer_id") == printer["id"]]
        spool = spools[0] if spools else None
        fil_cost = ((fil_g / 1000.0) * float(spool["cost_per_kg"])) if (fil_g and spool) else 0.0
        elec_cost = (energy_kwh * kwh_rate) if energy_kwh else 0.0
        cost_total = round(fil_cost + elec_cost, 4) if (fil_g or energy_kwh) else None

        result = "completed" if state.print_state == "complete" else ("cancelled" if state.print_state == "cancelled" else "failed")
        self.storage.upsert_history_job(
            {
                "printer_id": printer["id"],
                "job_uid": last_j["job_uid"],
                "filename": last_j["filename"],
                "result": result,
                "ended_at": utc_now_iso(),
                "duration_s": dur_s,
                "material": spool["material"] if spool else "",
                "filament_used_mm": fil_mm,
                "filament_used_g": fil_g,
                "filament_source": fil_src,
                "energy_kwh": energy_kwh,
                "energy_source": energy_src,
                "cost_total": cost_total,
                "currency": currency,
                "spool_id": spool["id"] if spool else "",
                "settings": {
                    "speed_factor_pct": state.speed_factor_pct,
                    "flow_factor_pct": state.flow_factor_pct,
                    "max_accel": state.max_accel,
                },
            }
        )
        # Opt-in completion notification
        if result == "completed":
            self.scheduler.send_notification(
                printer["id"],
                "print_complete",
                f"complete:{last_j['job_uid']}",
                f"Print completed on {printer['name']}",
                f"File: {last_j['filename']} | Duration: {int(dur_s//60)}m",
            )

    def _maybe_capture_timelapse(self, printer: Dict[str, Any], state: PrinterRuntimeState, api_key: Optional[str]) -> None:
        settings = self.storage.get_all_settings()
        if not settings.get("timelapse_enabled"):
            return
        if state.print_state != "printing" or not state.job_id:
            return
        cam_url = self._resolve_active_snapshot_url(printer, state)
        if not cam_url:
            return
        mode = settings.get("timelapse_mode", "layer")
        should_capture = False
        if mode == "layer" and state.current_layer is not None:
            if self._last_tl_layer.get(state.job_id) != state.current_layer:
                self._last_tl_layer[state.job_id] = state.current_layer
                should_capture = True
        elif mode == "time":
            interval = max(2, int(settings.get("timelapse_interval_s", 15)))
            if (time.time() - self._last_tl_ts.get(state.job_id, 0.0)) >= interval:
                self._last_tl_ts[state.job_id] = time.time()
                should_capture = True
        if should_capture:
            try:
                raw, ctype, _ = self.client.fetch_camera_frame(cam_url, api_key=api_key)
                self._last_frame_cache[printer["id"]] = (raw, ctype, time.time())
                slug = re.sub(r"[^A-Za-z0-9_.-]+", "_", f"{printer['id']}_{state.filename}")[:60]
                idx = self._tl_frame_counts.get(slug, 0) + 1
                self._tl_frame_counts[slug] = idx
                self.timelapse.capture_timelapse_frame(slug, raw, idx)
            except Exception as exc:
                self._append_console(printer["id"], "err", f"Timelapse capture skipped: {exc}")

    def _resolve_camera_candidates(self, printer: Dict[str, Any], state: PrinterRuntimeState, source_uid: Optional[str] = None, prefer_stream: bool = False) -> List[str]:
        base_url = build_base_url(printer["host"], int(printer["port"]))
        sources = list(state.camera_sources or printer.get("camera_sources") or [])
        ordered: List[Dict[str, Any]] = []
        if source_uid:
            for c in sources:
                if c.get("uid") == source_uid:
                    ordered.append(c)
            for c in sources:
                if c.get("uid") != source_uid:
                    ordered.append(c)
        else:
            ordered = sources
        urls: List[str] = []
        primary_key = "stream_url" if prefer_stream else "snapshot_url"
        fallback_key = "snapshot_url" if prefer_stream else "stream_url"
        for c in ordered:
            for k in (primary_key, fallback_key):
                u = self.client._resolve_cam_url(base_url, str(c.get(k) or ""))
                if u and u not in urls:
                    urls.append(u)
        if printer.get("camera_url"):
            u = self.client._resolve_cam_url(base_url, str(printer["camera_url"]))
            if u and u not in urls:
                urls.append(u)
        return urls

    def _resolve_active_snapshot_url(self, printer: Dict[str, Any], state: PrinterRuntimeState, source_uid: Optional[str] = None) -> str:
        cands = self._resolve_camera_candidates(printer, state, source_uid=source_uid, prefer_stream=False)
        return cands[0] if cands else ""

    def _resolve_active_stream_url(self, printer: Dict[str, Any], state: PrinterRuntimeState, source_uid: Optional[str] = None) -> str:
        cands = self._resolve_camera_candidates(printer, state, source_uid=source_uid, prefer_stream=True)
        for u in cands:
            if "action=stream" in u:
                return u
        return cands[0] if cands else ""

    def _poll_loop(self) -> None:
        while not self._stop_event.is_set():
            now_ts = time.time()
            if (now_ts - self._last_retention_ts) >= 21600.0:
                self._last_retention_ts = now_ts
                try:
                    self.timelapse.enforce_retention()
                except Exception:
                    pass
            printers = self.storage.list_printers()
            due = [p for p in printers if now_ts >= self._next_poll_after.get(p["id"], 0.0)]
            if len(due) == 1:
                self.poll_printer_once(due[0]["id"], rediscover=False)
            elif len(due) > 1:
                with ThreadPoolExecutor(max_workers=min(6, len(due))) as pool:
                    futs = [pool.submit(self.poll_printer_once, p["id"], False) for p in due]
                    for f in futs:
                        try:
                            f.result()
                        except Exception:
                            pass
            self._stop_event.wait(self.poll_interval_s)

    # ---------- High-Level Actions ----------
    def get_snapshot_bytes(self, printer_id: str, source_uid: Optional[str] = None) -> Tuple[bytes, str, float]:
        printer, state, _, api_key = self._printer_conn(printer_id)
        candidates = self._resolve_camera_candidates(printer, state, source_uid=source_uid, prefer_stream=False)
        if not candidates:
            raise RuntimeError("No camera configured or discovered for this printer.")
        last_err: Optional[Exception] = None
        for url in candidates:
            try:
                raw, ctype, latency = self.client.fetch_camera_frame(url, api_key=api_key)
                self._last_frame_cache[printer_id] = (raw, ctype, time.time())
                return raw, ctype, latency
            except Exception as exc:
                last_err = exc
        raise RuntimeError(str(last_err or "Camera snapshot failed"))

    def get_live_toolpath(self, printer_id: str, requested_filename: Optional[str] = None, expected_sha256: Optional[str] = None) -> Dict[str, Any]:
        printer, state, base_url, api_key = self._printer_conn(printer_id)
        active_file = requested_filename or state.filename
        if not active_file:
            return {
                "available": False,
                "reason": "No active print job on this printer.",
                "sync_precision": "unavailable",
                "stream_latency_ms": state.stream_latency_ms,
            }
        meta = {}
        try:
            meta = self.client.file_metadata(base_url, active_file, api_key=api_key)
        except Exception:
            meta = {}

        meta_size = int(meta.get("size") or state.file_size or 0)
        cache_key = f"{printer_id}:{active_file}:{meta_size}"
        with self._lock:
            parsed = self._toolpath_cache.get(cache_key)
            if parsed is not None:
                self._toolpath_cache.move_to_end(cache_key)
        if parsed is None:
            raw = self.client.download_gcode(base_url, active_file, api_key=api_key)
            # Never substitute a mismatched file if caller or metadata expects a specific size/hash
            if meta_size > 0 and len(raw) != meta_size:
                return {
                    "available": False,
                    "reason": f"Downloaded file size ({len(raw)} B) does not match active job metadata ({meta_size} B); refusing mismatched toolpath.",
                    "sync_precision": "unavailable",
                }
            parsed = parse_gcode_bytes(raw, active_file)
            with self._lock:
                self._toolpath_cache[cache_key] = parsed
                while len(self._toolpath_cache) > 3:
                    self._toolpath_cache.popitem(last=False)

        if expected_sha256 and parsed["sha256"] != expected_sha256:
            return {
                "available": False,
                "reason": "Toolpath SHA-256 identity mismatch; refusing to display unrelated G-code.",
                "sync_precision": "unavailable",
            }

        sync_precision = "unavailable"
        active_layer_idx = 0
        if state.file_position > 0 and parsed["layers"]:
            sync_precision = "exact_file_position"
            for i, ly in enumerate(parsed["layers"]):
                if ly["byte_start"] <= state.file_position:
                    active_layer_idx = i
        elif state.current_layer is not None and parsed["layers"]:
            sync_precision = "layer_level"
            active_layer_idx = max(0, min(len(parsed["layers"]) - 1, state.current_layer - 1))

        return {
            "available": True,
            "sync_precision": sync_precision,
            "stream_latency_ms": state.stream_latency_ms,
            "active_layer_idx": active_layer_idx,
            "file_position": state.file_position,
            "progress": state.progress,
            "progress_source": state.progress_source,
            "nozzle_xyz": state.xyz,
            "excluded_objects": state.excluded_objects,
            "toolpath": parsed,
        }

    def run_ai_check_on_printer(self, printer_id: str, frame_override: Optional[bytes] = None) -> Dict[str, Any]:
        printer, state, base_url, api_key = self._printer_conn(printer_id)
        settings = self.storage.get_all_settings()
        job_key = state.job_id or f"{printer_id}:idle"

        frame_bytes = frame_override
        frame_age = 0.0
        if frame_bytes is None:
            try:
                frame_bytes, _, _ = self.get_snapshot_bytes(printer_id)
            except Exception:
                frame_bytes = None

        res = self.detector.analyze_frame_bytes(
            frame_bytes,
            job_key=job_key,
            sensitivity=float(settings.get("ai_sensitivity", 0.65)),
            confidence_threshold=float(settings.get("ai_confidence_threshold", 0.72)),
            persistence_frames=int(settings.get("ai_persistence_frames", 3)),
            cooldown_s=float(settings.get("ai_cooldown_s", 180)),
            frame_age_s=frame_age,
        )

        action_taken = "none"
        snap_path = ""
        if res.get("triggered"):
            if frame_bytes:
                try:
                    snap_path = str(self.timelapse.save_snapshot(frame_bytes, None, prefix=f"ai_evidence_{printer_id}"))
                except Exception:
                    snap_path = ""
            auto_pause = bool(settings.get("ai_auto_pause", False))
            confirm_before = bool(settings.get("ai_confirm_before_pause", True))
            if auto_pause and not confirm_before and state.print_state == "printing" and state.connected and not state.stale and self.detector.can_auto_pause_job(job_key):
                self.client.validate_command(state, "pause", printer_id, expected_job_id=state.job_id)
                self.client.pause_print(base_url, api_key=api_key)
                self.detector.record_auto_pause(job_key)
                action_taken = "auto_paused"
            elif auto_pause and confirm_before:
                action_taken = "confirm_requested"
            else:
                action_taken = "alert_only"

            evt = self.storage.add_ai_event(
                {
                    "printer_id": printer_id,
                    "job_id": state.job_id,
                    "confidence": res["confidence"],
                    "threshold": res["threshold"],
                    "label": res["label"],
                    "action_taken": action_taken,
                    "snapshot_path": snap_path,
                    "notes": f"Hits: {res['consecutive_hits']}/{res['persistence_required']}",
                }
            )
            res["event"] = evt
            res["action_taken"] = action_taken
            # Optional alert notification
            self.scheduler.send_notification(
                printer_id,
                "print_failure",
                f"ai:{job_key}:{evt['id']}",
                f"Possible print defect on {printer['name']}",
                f"Confidence: {int(res['confidence']*100)}% | Action: {action_taken}",
            )
        return res

    def sync_moonraker_history(self, printer_id: str) -> Dict[str, Any]:
        printer, state, base_url, api_key = self._printer_conn(printer_id)
        if not (state.capabilities or {}).get("has_history_api"):
            return {"synced": 0, "reason": "Moonraker history component not advertised by printer."}
        jobs = self.client.fetch_history(base_url, limit=50, api_key=api_key)
        settings = self.storage.get_all_settings()
        est_watts = float(settings.get("estimated_printer_watts") or 180.0)
        kwh_rate = float(settings.get("kwh_rate") or 0.15)
        currency = str(settings.get("currency") or "USD")

        all_spools = self.storage.list_spools()
        spools = [s for s in all_spools if s.get("printer_id") == printer_id]
        if not spools:
            # Only fall back to unassigned spools; never deduct from another printer's spool
            spools = [s for s in all_spools if not s.get("printer_id")]
        active_spool = spools[0] if spools else None
        existing_history = self.storage.list_history(printer_id=printer_id)
        existing_uids = {h["job_uid"] for h in existing_history}
        # Track locally recorded non-mr jobs by (filename, started_epoch) to prevent duplicate entries
        local_recorded = []
        for h in existing_history:
            if not str(h.get("job_uid") or "").startswith("mr:"):
                try:
                    ts_val = datetime.fromisoformat(str(h.get("started_at") or "").replace("Z", "+00:00")).timestamp()
                except Exception:
                    ts_val = 0.0
                local_recorded.append((h.get("filename") or "", ts_val, h.get("job_uid")))

        count = 0
        imported = 0
        for j in jobs:
            uid = str(j.get("job_id") or "")
            if not uid:
                continue
            full_uid = f"mr:{uid}"
            st_ts = j.get("start_time")
            fname_str = str(j.get("filename") or "unknown.gcode")
            # Reconcile against already-recorded local completion of the same job so we never double-deduct
            if full_uid not in existing_uids and st_ts:
                st_epoch = float(st_ts)
                matched_local = next(
                    (l_uid for l_fn, l_ts, l_uid in local_recorded if l_fn == fname_str and abs(l_ts - st_epoch) <= 120.0),
                    None,
                )
                if matched_local:
                    full_uid = matched_local
            is_new = full_uid not in existing_uids
            status = str(j.get("status") or "completed").lower()
            mapped = "completed" if status == "completed" else ("cancelled" if status == "cancelled" else ("in_progress" if status == "in_progress" else "failed"))
            dur = float(j.get("print_duration") or j.get("total_duration") or 0.0)
            fil_mm = j.get("filament_used")
            meta = j.get("metadata") or {}
            meta_wt = meta.get("filament_weight_total")
            if meta_wt is not None and float(meta_wt) > 0:
                fil_g = round(float(meta_wt), 2)
                fil_src = "measured"
            elif fil_mm is not None and float(fil_mm) > 0:
                fil_g = round((float(fil_mm) / 1000.0) * 2.9825, 2)
                fil_src = "estimated"
            else:
                fil_g = None
                fil_src = "unknown"
            energy_kwh = round((est_watts * (dur / 3600.0)) / 1000.0, 4) if dur > 0 else None
            st_ts = j.get("start_time")
            started_iso = datetime.fromtimestamp(float(st_ts), tz=timezone.utc).replace(microsecond=0).isoformat() if st_ts else utc_now_iso()
            en_ts = j.get("end_time")
            ended_iso = datetime.fromtimestamp(float(en_ts), tz=timezone.utc).replace(microsecond=0).isoformat() if en_ts else ""
            fil_cost = ((fil_g / 1000.0) * float(active_spool["cost_per_kg"])) if (fil_g and active_spool) else 0.0
            elec_cost = (energy_kwh * kwh_rate) if energy_kwh else 0.0
            cost_total = round(fil_cost + elec_cost, 4) if (fil_g is not None or energy_kwh is not None) else None
            self.storage.upsert_history_job(
                {
                    "printer_id": printer_id,
                    "job_uid": full_uid,
                    "filename": str(j.get("filename") or "unknown.gcode"),
                    "result": mapped,
                    "started_at": started_iso,
                    "ended_at": ended_iso,
                    "duration_s": dur,
                    "material": active_spool["material"] if active_spool else "",
                    "filament_used_mm": float(fil_mm) if fil_mm is not None else None,
                    "filament_used_g": fil_g,
                    "filament_source": fil_src,
                    "energy_kwh": energy_kwh,
                    "energy_source": "estimated" if energy_kwh is not None else "unavailable",
                    "cost_total": cost_total,
                    "currency": currency,
                    "spool_id": active_spool["id"] if active_spool else "",
                    "settings": meta,
                }
            )
            count += 1
            if is_new:
                imported += 1
                existing_uids.add(full_uid)
        return {"synced": count, "imported": imported}

    def analytics_summary(self, printer_id: Optional[str] = None, days: int = 30) -> Dict[str, Any]:
        since = (datetime.now(timezone.utc) - timedelta(days=max(1, int(days)))).replace(microsecond=0).isoformat()
        jobs = self.storage.list_history(printer_id=printer_id, since_iso=since)
        completed = sum(1 for j in jobs if j["result"] == "completed")
        failed = sum(1 for j in jobs if j["result"] == "failed")
        cancelled = sum(1 for j in jobs if j["result"] == "cancelled")
        denom = completed + failed
        success_rate = round((completed / denom) * 100.0, 1) if denom > 0 else None

        total_dur_s = sum(float(j.get("duration_s") or 0.0) for j in jobs)
        known_fil_g = [float(j["filament_used_g"]) for j in jobs if j.get("filament_used_g") is not None]
        known_kwh = [float(j["energy_kwh"]) for j in jobs if j.get("energy_kwh") is not None]
        known_cost = [float(j["cost_total"]) for j in jobs if j.get("cost_total") is not None]

        # Daily energy buckets (last 7 days)
        daily: Dict[str, float] = {}
        for d_off in range(6, -1, -1):
            day_str = (datetime.now(timezone.utc) - timedelta(days=d_off)).strftime("%Y-%m-%d")
            daily[day_str] = 0.0
        for j in jobs:
            day_key = (j.get("started_at") or "")[:10]
            if day_key in daily and j.get("energy_kwh") is not None:
                daily[day_key] = round(daily[day_key] + float(j["energy_kwh"]), 3)

        settings = self.storage.get_all_settings()
        return {
            "days": days,
            "job_count": len(jobs),
            "completed": completed,
            "failed": failed,
            "cancelled": cancelled,
            "success_rate_pct": success_rate,
            "success_rate_denominator": "completed / (completed + failed)",
            "total_duration_s": round(total_dur_s, 1),
            "total_filament_g": round(sum(known_fil_g), 1) if known_fil_g else None,
            "total_energy_kwh": round(sum(known_kwh), 3) if known_kwh else None,
            "total_cost": round(sum(known_cost), 2) if known_cost else None,
            "currency": settings.get("currency", "USD"),
            "kwh_rate": settings.get("kwh_rate", 0.15),
            "estimated_printer_watts": settings.get("estimated_printer_watts", 180.0),
            "daily_energy": [{"date": k, "kwh": v} for k, v in daily.items()],
            "jobs": jobs,
            "spools": self.storage.list_spools(),
        }


def make_handler(ctrl: DevicePlusController):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args: Any) -> None:
            return

        def _cors_origin(self) -> Optional[str]:
            origin = (self.headers.get("Origin") or "").strip()
            if not origin:
                return None
            if origin == "null" or origin.startswith("file://") or re.match(r"^https?://(127\.0\.0\.1|localhost)(:\d+)?$", origin):
                return origin
            return None

        def _send_json(self, code: int, payload: Any) -> None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            cors = self._cors_origin()
            if cors:
                self.send_header("Access-Control-Allow-Origin", cors)
                self.send_header("Vary", "Origin")
            self.end_headers()
            self.wfile.write(body)

        def _send_bytes(self, code: int, data: bytes, ctype: str, extra_headers: Optional[Dict[str, str]] = None) -> None:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            cors = self._cors_origin()
            if cors:
                self.send_header("Access-Control-Allow-Origin", cors)
                self.send_header("Vary", "Origin")
            for k, v in (extra_headers or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(data)

        def do_OPTIONS(self) -> None:
            self.send_response(204)
            cors = self._cors_origin()
            if cors:
                self.send_header("Access-Control-Allow-Origin", cors)
                self.send_header("Vary", "Origin")
            self.send_header("Access-Control-Allow-Methods", "GET, POST, DELETE, OPTIONS")
            self.send_header("Access-Control-Allow-Headers", "Content-Type")
            self.end_headers()

        def _read_json(self) -> Dict[str, Any]:
            length = int(self.headers.get("Content-Length") or 0)
            if length <= 0:
                return {}
            if length > 64 * 1024 * 1024:
                raise ValueError("Request payload exceeds 64 MB limit")
            raw = self.rfile.read(length)
            try:
                data = json.loads(raw.decode("utf-8"))
            except json.JSONDecodeError as exc:
                raise ValueError(f"Malformed JSON payload: {exc.msg}") from exc
            if not isinstance(data, dict):
                raise ValueError("JSON request body must be an object")
            return data

        def _serve_static(self, rel_path: str) -> None:
            rel = rel_path.lstrip("/") or "index.html"
            if ".." in rel.split("/"):
                self._send_json(403, {"error": "Forbidden path"})
                return
            root = ctrl.web_root.resolve()
            target = (root / rel).resolve()
            if not target.is_relative_to(root) or not target.is_file():
                self._send_json(404, {"error": "Not found"})
                return
            ctype = mimetypes.guess_type(str(target))[0] or "application/octet-stream"
            if target.suffix == ".svg":
                ctype = "image/svg+xml"
            self._send_bytes(200, target.read_bytes(), ctype)

        def do_GET(self) -> None:
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path
            qs = urllib.parse.parse_qs(parsed.query)
            try:
                if not path.startswith("/api/"):
                    self._serve_static(path)
                    return

                if path == "/api/health":
                    self._send_json(200, {"ok": True, "service": "boss_device_plus", "ts": utc_now_iso()})
                    return

                if path == "/api/settings":
                    self._send_json(200, ctrl.storage.get_all_settings())
                    return

                if path == "/api/printers":
                    printers = ctrl.storage.list_printers()
                    out = []
                    for p in printers:
                        st = ctrl._get_state(p["id"]).to_dict()
                        out.append({**p, "runtime": st})
                    self._send_json(200, {"printers": out})
                    return

                if path == "/api/queue":
                    pid = (qs.get("printer_id") or [None])[0]
                    self._send_json(200, {"items": ctrl.storage.list_queue(pid)})
                    return

                if path == "/api/history/summary":
                    pid = (qs.get("printer_id") or [None])[0]
                    days = int((qs.get("days") or ["30"])[0])
                    self._send_json(200, ctrl.analytics_summary(printer_id=pid, days=days))
                    return

                if path == "/api/spools":
                    self._send_json(200, {"spools": ctrl.storage.list_spools()})
                    return

                if path == "/api/timelapses":
                    self._send_json(
                        200,
                        {
                            "items": ctrl.timelapse.list_timelapses(),
                            "disk": ctrl.timelapse.check_disk_space(),
                        },
                    )
                    return

                # Printer-scoped GET routes: /api/printers/<id>/...
                m = re.match(r"^/api/printers/([^/]+)(/.*)?$", path)
                if m:
                    pid = urllib.parse.unquote(m.group(1))
                    sub = m.group(2) or ""
                    if sub == "/state":
                        self._send_json(200, ctrl._get_state(pid).to_dict())
                        return
                    if sub == "/camera/snapshot":
                        src = (qs.get("source") or [None])[0]
                        try:
                            raw, ctype, lat = ctrl.get_snapshot_bytes(pid, source_uid=src)
                            self._send_bytes(200, raw, ctype, {"X-Latency-Ms": str(lat)})
                        except Exception as exc:
                            self._send_json(503, {"error": redact_secrets(str(exc)), "camera_available": False})
                        return
                    if sub == "/camera/stream":
                        src = (qs.get("source") or [None])[0]
                        try:
                            printer, state, _, api_key = ctrl._printer_conn(pid)
                            stream_url = ctrl._resolve_active_stream_url(printer, state, source_uid=src)
                            if not stream_url:
                                self._send_json(503, {"error": "No camera stream URL configured"})
                                return
                            # Normalize legacy :7125/webcam URLs to port 80
                            p_url = urllib.parse.urlparse(stream_url)
                            if p_url.hostname and p_url.port == 7125 and "/webcam" in (p_url.path or ""):
                                stream_url = urllib.parse.urlunparse((p_url.scheme, p_url.hostname, p_url.path, p_url.params, p_url.query, p_url.fragment))
                            headers = {"User-Agent": "BoSs-Studio-DevicePlus/1.0"}
                            if api_key:
                                headers["X-Api-Key"] = api_key
                            req = urllib.request.Request(stream_url, headers=headers, method="GET")
                            with urllib.request.urlopen(req, timeout=4.0) as upstream:
                                ctype = upstream.headers.get("Content-Type", "")
                                if "multipart/" not in ctype.lower():
                                    self._send_json(502, {"error": "Upstream is not an MJPEG stream"})
                                    return
                                self.send_response(200)
                                cors = self._cors_origin()
                                if cors:
                                    self.send_header("Access-Control-Allow-Origin", cors)
                                    self.send_header("Vary", "Origin")
                                self.send_header("Content-Type", ctype)
                                self.send_header("Cache-Control", "no-store, no-cache, must-revalidate")
                                self.send_header("Connection", "close")
                                self.end_headers()
                                while not ctrl._stop_event.is_set():
                                    chunk = upstream.read(16384)
                                    if not chunk:
                                        break
                                    self.wfile.write(chunk)
                                    self.wfile.flush()
                        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                            pass
                        except Exception as exc:
                            try:
                                self._send_json(503, {"error": redact_secrets(str(exc)), "camera_available": False})
                            except Exception:
                                pass
                        return
                    if sub == "/toolpath":
                        fn = (qs.get("filename") or [None])[0]
                        sha = (qs.get("sha256") or [None])[0]
                        self._send_json(200, ctrl.get_live_toolpath(pid, requested_filename=fn, expected_sha256=sha))
                        return
                    if sub == "/layer-pauses":
                        self._send_json(200, {"items": ctrl.storage.list_layer_pauses(pid)})
                        return
                    if sub == "/files":
                        _, _, base_url, api_key = ctrl._printer_conn(pid)
                        self._send_json(200, {"files": ctrl.client.list_files(base_url, api_key=api_key)})
                        return
                    if sub == "/files/download":
                        fn = (qs.get("filename") or [""])[0]
                        if not fn:
                            self._send_json(400, {"error": "filename query param required"})
                            return
                        _, _, base_url, api_key = ctrl._printer_conn(pid)
                        raw = ctrl.client.download_gcode(base_url, fn, api_key=api_key)
                        safe_fn = Path(fn).name
                        self._send_bytes(200, raw, "application/octet-stream", {"Content-Disposition": f'attachment; filename="{safe_fn}"'})
                        return
                    if sub == "/ai/events":
                        self._send_json(200, {"events": ctrl.storage.list_ai_events(pid)})
                        return
                    if sub == "/maintenance":
                        self._send_json(200, ctrl.storage.list_maintenance(pid))
                        return
                    if sub == "/automation":
                        cfg = ctrl.storage.get_automation_config(pid)
                        _, state, _, _ = ctrl._printer_conn(pid)
                        self._send_json(
                            200,
                            {
                                "config": cfg,
                                "credentials": {
                                    "has_telegram_token": ctrl.credentials.has_secret(f"telegram_token:{pid}"),
                                    "has_discord_webhook": ctrl.credentials.has_secret(f"discord_webhook:{pid}"),
                                },
                                "deliveries": ctrl.storage.list_deliveries(pid),
                                "shutdown_interlocks": ctrl.scheduler.evaluate_shutdown_interlocks(
                                    ctrl.storage.get_printer(pid), state, cfg  # type: ignore
                                ),
                                "shutdown_countdown": ctrl.scheduler.get_shutdown_countdown(pid),
                            },
                        )
                        return
                    if sub == "/macros":
                        _, state, _, _ = ctrl._printer_conn(pid)
                        self._send_json(
                            200,
                            {
                                "discovered": (state.capabilities or {}).get("macros") or [],
                                "custom": ctrl.storage.list_custom_macros(pid),
                            },
                        )
                        return
                    if sub == "/console":
                        st = ctrl._get_state(pid)
                        filt = ((qs.get("filter") or [""])[0]).lower()
                        lines = list(st.console_log)
                        if filt:
                            lines = [ln for ln in lines if filt in ln["text"].lower() or filt in ln["dir"].lower()]
                        if (qs.get("export") or ["0"])[0] == "1":
                            txt = "\n".join(f"[{ln['ts']}] [{ln['dir'].upper()}] {redact_secrets(ln['text'])}" for ln in lines)
                            self._send_bytes(200, txt.encode("utf-8"), "text/plain; charset=utf-8", {"Content-Disposition": f'attachment; filename="{pid}_console_redacted.log"'})
                            return
                        self._send_json(200, {"lines": lines})
                        return

                self._send_json(404, {"error": f"Unknown endpoint: {path}"})
            except KeyError as exc:
                self._send_json(404, {"error": str(exc)})
            except ValueError as exc:
                self._send_json(400, {"error": str(exc)})
            except Exception as exc:
                self._send_json(500, {"error": redact_secrets(str(exc))})

        def do_POST(self) -> None:
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path
            try:
                body = self._read_json()

                if path == "/api/settings":
                    for k, v in body.items():
                        ctrl.storage.set_setting(k, v)
                    # Update timelapse manager bounds if changed
                    all_s = ctrl.storage.get_all_settings()
                    ctrl.timelapse = TimelapseManager(
                        Path(all_s["timelapse_dir"]),
                        min_free_mb=int(all_s.get("timelapse_min_free_mb", 500)),
                        retention_days=int(all_s.get("timelapse_retention_days", 30)),
                    )
                    self._send_json(200, all_s)
                    return

                if path == "/api/printers":
                    api_key = body.pop("api_key", None)
                    pr = ctrl.storage.upsert_printer(body)
                    if api_key is not None:
                        ref = f"printer_api_key:{pr['id']}"
                        ctrl.credentials.set_secret(ref, str(api_key))
                        pr = ctrl.storage.upsert_printer({**pr, "api_key_ref": ref if api_key else ""})
                    self._send_json(200, {"printer": pr})
                    return

                if path == "/api/printers/discover-tailscale":
                    # Reuse existing tailscale_helper without touching hardware
                    try:
                        from boss_tools.tailscale_helper import discover_tailscale_printers
                        ts_res = discover_tailscale_printers()
                        found = ts_res.get("printers") or []
                        ts_err = ts_res.get("error") or ""
                    except Exception as ts_exc:
                        found = []
                        ts_err = redact_secrets(str(ts_exc))
                    self._send_json(200, {"discovered": found, "error": ts_err})
                    return

                if path == "/api/queue":
                    item = ctrl.storage.add_queue_item(body)
                    self._send_json(200, {"item": item})
                    return

                if path == "/api/queue/reorder":
                    items = ctrl.storage.reorder_queue(body["printer_id"], list(body.get("ordered_ids") or []))
                    self._send_json(200, {"items": items})
                    return

                if path == "/api/spools":
                    sp = ctrl.storage.upsert_spool(body)
                    self._send_json(200, {"spool": sp})
                    return

                if path == "/api/ai/offline-test":
                    s = ctrl.storage.get_all_settings()
                    res = ctrl.detector.run_offline_self_test(
                        sensitivity=float(body.get("sensitivity", s.get("ai_sensitivity", 0.65))),
                        threshold=float(body.get("threshold", s.get("ai_confidence_threshold", 0.72))),
                    )
                    self._send_json(200, res)
                    return

                if path == "/api/timelapses/encode":
                    res = ctrl.timelapse.encode_session(body["job_slug"], fps=int(body.get("fps") or 12))
                    self._send_json(200, res)
                    return

                # Queue item actions: /api/queue/<id>/...
                qm = re.match(r"^/api/queue/([^/]+)/(update|validate|dispatch)$", path)
                if qm:
                    qid, action = qm.group(1), qm.group(2)
                    item = ctrl.storage.get_queue_item(qid)
                    if not item:
                        raise KeyError("Queue item not found")
                    if action == "update":
                        updated = ctrl.storage.update_queue_item(qid, body)
                        self._send_json(200, {"item": updated})
                        return
                    printer, state, base_url, api_key = ctrl._printer_conn(item["printer_id"])
                    if action == "validate":
                        self._send_json(200, ctrl.scheduler.validate_queue_dispatch(item, printer, state))
                        return
                    if action == "dispatch":
                        res = ctrl.scheduler.dispatch_queue_item(qid, printer, state, base_url, api_key=api_key)
                        ctrl._append_console(printer["id"], "tx", f"START_PRINT {item['storage_path']}")
                        self._send_json(200, res)
                        return

                # AI event ack: /api/ai/events/<id>/ack
                am = re.match(r"^/api/ai/events/([^/]+)/ack$", path)
                if am:
                    ev = ctrl.storage.acknowledge_ai_event(am.group(1), body.get("action_taken"))
                    self._send_json(200, {"event": ev})
                    return

                # Maintenance component log/reset: /api/maintenance/<id>/log
                mm = re.match(r"^/api/maintenance/([^/]+)/log$", path)
                if mm:
                    comp = ctrl.storage.log_maintenance_action(
                        mm.group(1),
                        action=str(body.get("action") or "inspection"),
                        notes=str(body.get("notes") or ""),
                        reset_counter=bool(body.get("reset_counter", False)),
                        confirmed=bool(body.get("confirmed", False)),
                    )
                    self._send_json(200, {"component": comp})
                    return

                # Printer-scoped POST routes: /api/printers/<id>/...
                m = re.match(r"^/api/printers/([^/]+)(/.*)$", path)
                if m:
                    pid = urllib.parse.unquote(m.group(1))
                    sub = m.group(2)
                    printer, state, base_url, api_key = ctrl._printer_conn(pid)

                    if sub == "/refresh":
                        st = ctrl.poll_printer_once(pid, rediscover=True)
                        self._send_json(200, st)
                        return

                    if sub == "/emergency-stop":
                        # Dedicated fast path — bypasses analytics, AI, queue, and stale locks
                        res = ctrl.client.emergency_stop(base_url, api_key=api_key)
                        ctrl._append_console(pid, "tx", "EMERGENCY STOP (M112)")
                        self._send_json(200, {"ok": True, "result": res})
                        return

                    if sub == "/control":
                        action = str(body.get("action") or "")
                        confirmed = bool(body.get("confirmed", False))
                        exp_job = body.get("expected_job_id")
                        ctrl.client.validate_command(state, action, pid, expected_job_id=exp_job, confirmed=confirmed)
                        if action == "pause":
                            res = ctrl.client.pause_print(base_url, api_key=api_key)
                            ctrl._append_console(pid, "tx", "PAUSE")
                        elif action == "resume":
                            res = ctrl.client.resume_print(base_url, api_key=api_key)
                            ctrl._append_console(pid, "tx", "RESUME")
                        elif action == "cancel":
                            res = ctrl.client.cancel_print(base_url, api_key=api_key)
                            ctrl._append_console(pid, "tx", "CANCEL_PRINT")
                        elif action == "home":
                            axes = "".join(c for c in str(body.get("axes") or "XYZ").upper() if c in "XYZ")
                            script = "G28" if axes == "XYZ" or not axes else "G28 " + " ".join(axes)
                            res = ctrl.client.send_gcode(base_url, script, api_key=api_key)
                            ctrl._append_console(pid, "tx", script)
                        elif action == "jog":
                            axis = str(body.get("axis") or "").upper()
                            if axis not in ("X", "Y", "Z"):
                                raise ValueError("Axis must be X, Y, or Z")
                            dist = max(-100.0, min(100.0, float(body.get("distance_mm") or 0.0)))
                            feed = 600 if axis == "Z" else 6000
                            script = f"G91\nG1 {axis}{dist:.3f} F{feed}\nG90"
                            res = ctrl.client.send_gcode(base_url, script, api_key=api_key)
                            ctrl._append_console(pid, "tx", script.replace("\n", " ; "))
                        elif action == "extrude":
                            dist = max(-50.0, min(50.0, float(body.get("distance_mm") or 5.0)))
                            feed = max(60, min(600, int(body.get("feedrate") or 300)))
                            script = f"M83\nG1 E{dist:.2f} F{feed}"
                            res = ctrl.client.send_gcode(base_url, script, api_key=api_key)
                            ctrl._append_console(pid, "tx", script.replace("\n", " ; "))
                        elif action == "set_temp":
                            raw_heater = str(body.get("heater") or "extruder").strip()
                            heater = raw_heater[len("heater_generic "):].strip() if raw_heater.startswith("heater_generic ") else raw_heater
                            if not re.match(r"^[A-Za-z0-9_]+$", heater):
                                raise ValueError(f"Invalid heater name: {raw_heater}")
                            target = float(body.get("target") or 0.0)
                            caps = state.capabilities or {}
                            max_t = float(caps.get("extruder_max_temp", 300.0) if heater == "extruder" else (caps.get("bed_max_temp", 120.0) if heater == "heater_bed" else caps.get("chamber_max_temp", 65.0)))
                            if target < 0.0 or target > max_t:
                                raise ValueError(f"Target temperature {target}°C outside safe range [0, {max_t}]")
                            script = f"SET_HEATER_TEMPERATURE HEATER={heater} TARGET={target:.1f}"
                            res = ctrl.client.send_gcode(base_url, script, api_key=api_key)
                            ctrl._append_console(pid, "tx", script)
                        elif action == "set_fan":
                            fan_id = str(body.get("fan") or "fan").strip()
                            pct = max(0.0, min(100.0, float(body.get("speed_pct") or 0.0)))
                            if fan_id == "fan":
                                script = f"M106 S{int(round(pct * 2.55))}"
                            else:
                                fname = fan_id[len("fan_generic "):].strip() if fan_id.startswith("fan_generic ") else fan_id
                                if not re.match(r"^[A-Za-z0-9_]+$", fname):
                                    raise ValueError(f"Invalid fan name: {fan_id}")
                                script = f"SET_FAN_SPEED FAN={fname} SPEED={pct/100.0:.2f}"
                            res = ctrl.client.send_gcode(base_url, script, api_key=api_key)
                            ctrl._append_console(pid, "tx", script)
                        elif action == "z_offset":
                            delta = max(-0.5, min(0.5, float(body.get("delta_mm") or 0.0)))
                            move_flag = 1 if state.print_state in ("printing", "paused") else 0
                            script = f"SET_GCODE_OFFSET Z_ADJUST={delta:+.3f} MOVE={move_flag}"
                            res = ctrl.client.send_gcode(base_url, script, api_key=api_key)
                            ctrl._append_console(pid, "tx", script)
                        elif action == "pressure_advance":
                            if not (state.capabilities or {}).get("has_pressure_advance"):
                                raise RuntimeError("Pressure advance control not supported by this printer.")
                            pa = max(0.0, min(1.5, float(body.get("advance") or 0.0)))
                            st_val = max(0.005, min(0.2, float(body.get("smooth_time") or 0.04)))
                            script = f"SET_PRESSURE_ADVANCE ADVANCE={pa:.4f} SMOOTH_TIME={st_val:.4f}"
                            res = ctrl.client.send_gcode(base_url, script, api_key=api_key)
                            ctrl._append_console(pid, "tx", script)
                        elif action == "exclude_object":
                            if not (state.capabilities or {}).get("has_exclude_object"):
                                raise RuntimeError("EXCLUDE_OBJECT is not enabled in printer firmware.")
                            obj_name = str(body.get("object_name") or "").strip()
                            if not obj_name or not any(o["name"] == obj_name for o in state.objects):
                                raise ValueError(f"Object '{obj_name}' is not in the active job's object list.")
                            script = f"EXCLUDE_OBJECT NAME={obj_name}"
                            res = ctrl.client.send_gcode(base_url, script, api_key=api_key)
                            ctrl._append_console(pid, "tx", script)
                        else:
                            raise ValueError(f"Unsupported control action: {action}")
                        self._send_json(200, {"ok": True, "action": action, "result": res})
                        return

                    if sub == "/profile":
                        mode = str(body.get("mode") or "preview")  # preview | apply | restore
                        if mode == "restore":
                            if not state.prior_profile:
                                raise ValueError("No prior profile snapshot recorded to restore.")
                            ctrl.client.validate_command(state, "profile", pid)
                            cmds, clamped = ctrl.client.build_profile_commands(
                                state,
                                state.prior_profile.get("speed_factor_pct"),
                                state.prior_profile.get("flow_factor_pct"),
                                state.prior_profile.get("max_accel"),
                            )
                            script = "\n".join(cmds)
                            ctrl.client.send_gcode(base_url, script, api_key=api_key)
                            state.active_profile_name = "Restored"
                            ctrl._append_console(pid, "tx", script.replace("\n", " ; "))
                            self._send_json(200, {"ok": True, "commands": cmds, "clamped": clamped})
                            return
                        cmds, clamped = ctrl.client.build_profile_commands(
                            state,
                            body.get("speed_factor_pct"),
                            body.get("flow_factor_pct"),
                            body.get("max_accel"),
                        )
                        if mode == "preview":
                            self._send_json(200, {"preview": True, "commands": cmds, "clamped": clamped, "current": {"speed_factor_pct": state.speed_factor_pct, "flow_factor_pct": state.flow_factor_pct, "max_accel": state.max_accel}})
                            return
                        ctrl.client.validate_command(state, "profile", pid)
                        if state.prior_profile is None:
                            state.prior_profile = {
                                "speed_factor_pct": state.speed_factor_pct,
                                "flow_factor_pct": state.flow_factor_pct,
                                "max_accel": state.max_accel,
                            }
                        script = "\n".join(cmds)
                        ctrl.client.send_gcode(base_url, script, api_key=api_key)
                        state.active_profile_name = str(body.get("name") or "Custom")
                        ctrl._append_console(pid, "tx", script.replace("\n", " ; "))
                        self._send_json(200, {"ok": True, "commands": cmds, "clamped": clamped, "prior_profile": state.prior_profile})
                        return

                    if sub == "/layer-pauses":
                        if state.layer_source == "unavailable" or state.current_layer is None:
                            raise RuntimeError("Reliable live layer signal is unavailable; cannot schedule a layer pause.")
                        if not state.job_id:
                            raise RuntimeError("No active print job to bind layer pause to.")
                        target = int(body.get("target_layer") or 0)
                        if target <= state.current_layer:
                            raise ValueError(f"Target layer ({target}) must be greater than current layer ({state.current_layer}).")
                        lp = ctrl.storage.set_layer_pause(pid, state.job_id, state.filename, target, pause_id=body.get("id"))
                        self._send_json(200, {"item": lp})
                        return

                    if sub == "/camera/snapshot/save":
                        raw, _, _ = ctrl.get_snapshot_bytes(pid, source_uid=body.get("source"))
                        dest = Path(body["dest_dir"]) if body.get("dest_dir") else None
                        saved = ctrl.timelapse.save_snapshot(raw, dest, prefix=f"{pid}_snap")
                        self._send_json(200, {"saved_path": str(saved)})
                        return

                    if sub == "/files/upload":
                        fn = str(body.get("filename") or "").strip()
                        b64 = str(body.get("content_base64") or "")
                        if not fn or not b64:
                            raise ValueError("filename and content_base64 are required")
                        data = base64.b64decode(b64)
                        res = ctrl.client.upload_gcode(base_url, fn, data, api_key=api_key)
                        ctrl._append_console(pid, "sys", f"Uploaded {fn} ({len(data)} bytes)")
                        self._send_json(200, {"ok": True, "result": res})
                        return

                    if sub == "/ai/check":
                        frame_override = base64.b64decode(body["frame_base64"]) if body.get("frame_base64") else None
                        res = ctrl.run_ai_check_on_printer(pid, frame_override=frame_override)
                        self._send_json(200, res)
                        return

                    if sub == "/history/sync":
                        self._send_json(200, ctrl.sync_moonraker_history(pid))
                        return

                    if sub == "/maintenance":
                        comp = ctrl.storage.upsert_maintenance_component({**body, "printer_id": pid})
                        self._send_json(200, {"component": comp})
                        return

                    if sub == "/automation":
                        if "telegram_token" in body:
                            ctrl.credentials.set_secret(f"telegram_token:{pid}", str(body.pop("telegram_token") or ""))
                        if "discord_webhook" in body:
                            ctrl.credentials.set_secret(f"discord_webhook:{pid}", str(body.pop("discord_webhook") or ""))
                        cfg = ctrl.storage.set_automation_config(pid, body)
                        self._send_json(200, {"config": cfg})
                        return

                    if sub == "/automation/test-notification":
                        if not body.get("explicit_consent"):
                            raise ValueError("Explicit user consent is required before sending a test notification.")
                        res = ctrl.scheduler.send_notification(
                            pid,
                            "test",
                            f"test:{int(time.time()*1000)}",
                            f"Test alert for {printer['name']}",
                            "Opt-in delivery check from BoSs Studio Device Plus.",
                            explicit_test=True,
                        )
                        self._send_json(200, {"results": res})
                        return

                    if sub == "/automation/shutdown/countdown":
                        res = ctrl.scheduler.request_shutdown_countdown(printer, state)
                        self._send_json(200, res)
                        return

                    if sub == "/automation/shutdown/cancel":
                        cancelled = ctrl.scheduler.cancel_shutdown_countdown(pid)
                        self._send_json(200, {"cancelled": cancelled})
                        return

                    if sub == "/automation/shutdown/execute":
                        res = ctrl.scheduler.execute_verified_shutdown(
                            printer, state, base_url, api_key=api_key, confirmed=bool(body.get("confirmed", False))
                        )
                        ctrl._append_console(pid, "tx", f"POWER_OFF {res['power_device']}")
                        self._send_json(200, res)
                        return

                    if sub == "/macros":
                        mac = ctrl.storage.upsert_custom_macro({**body, "printer_id": pid})
                        self._send_json(200, {"macro": mac})
                        return

                    if sub == "/macros/execute":
                        template = str(body.get("gcode_template") or "")
                        rendered = _render_macro_template(template, body.get("params") or {})
                        is_conseq = bool(CONSEQUENTIAL_GCODE_RE.search(rendered)) or bool(body.get("requires_confirm", False))
                        if body.get("preview_only"):
                            self._send_json(200, {"preview": rendered, "requires_confirm": is_conseq, "printer_name": printer["name"]})
                            return
                        ctrl.client.validate_command(
                            state,
                            "consequential_macro" if is_conseq else "macro",
                            pid,
                            confirmed=bool(body.get("confirmed", False)),
                        )
                        res = ctrl.client.send_gcode(base_url, rendered, api_key=api_key)
                        ctrl._append_console(pid, "tx", rendered)
                        ctrl._append_console(pid, "rx", "ok")
                        self._send_json(200, {"ok": True, "executed": rendered, "result": res})
                        return

                    if sub == "/console/send":
                        cmd = str(body.get("command") or "").strip()
                        is_conseq = bool(CONSEQUENTIAL_GCODE_RE.search(cmd))
                        ctrl.client.validate_command(
                            state,
                            "consequential_macro" if is_conseq else "console",
                            pid,
                            confirmed=bool(body.get("confirmed", False)),
                        )
                        res = ctrl.client.send_gcode(base_url, cmd, api_key=api_key)
                        ctrl._append_console(pid, "tx", cmd)
                        ctrl._append_console(pid, "rx", "ok")
                        self._send_json(200, {"ok": True, "command": cmd, "result": res})
                        return

                    if sub == "/console/clear":
                        state.console_log.clear()
                        self._send_json(200, {"ok": True})
                        return

                self._send_json(404, {"error": f"Unknown POST endpoint: {path}"})
            except KeyError as exc:
                self._send_json(404, {"error": str(exc)})
            except ValueError as exc:
                self._send_json(400, {"error": str(exc)})
            except Exception as exc:
                self._send_json(500, {"error": redact_secrets(str(exc))})

        def do_DELETE(self) -> None:
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path
            qs = urllib.parse.parse_qs(parsed.query)
            try:
                m = re.match(r"^/api/printers/([^/]+)$", path)
                if m:
                    pid = urllib.parse.unquote(m.group(1))
                    ctrl.credentials.delete_secret(f"printer_api_key:{pid}")
                    ctrl.credentials.delete_secret(f"telegram_token:{pid}")
                    ctrl.credentials.delete_secret(f"discord_webhook:{pid}")
                    ok = ctrl.storage.delete_printer(pid)
                    with ctrl._lock:
                        ctrl._states.pop(pid, None)
                        ctrl._last_frame_cache.pop(pid, None)
                        ctrl._last_ai_check_ts.pop(pid, None)
                        ctrl._poll_fail_counts.pop(pid, None)
                        ctrl._next_poll_after.pop(pid, None)
                        ctrl._last_active_job.pop(pid, None)
                        for ck in [k for k in list(ctrl._toolpath_cache.keys()) if k.startswith(f"{pid}:")]:
                            ctrl._toolpath_cache.pop(ck, None)
                    self._send_json(200, {"deleted": ok})
                    return

                m = re.match(r"^/api/printers/([^/]+)/files$", path)
                if m:
                    pid = urllib.parse.unquote(m.group(1))
                    fn = (qs.get("filename") or [""])[0]
                    confirmed = (qs.get("confirmed") or ["0"])[0] == "1"
                    if not confirmed:
                        raise ValueError("Confirmed deletion (?confirmed=1) is required")
                    _, _, base_url, api_key = ctrl._printer_conn(pid)
                    res = ctrl.client.delete_file(base_url, fn, api_key=api_key)
                    ctrl._append_console(pid, "sys", f"Deleted printer file: {fn}")
                    self._send_json(200, {"deleted": True, "result": res})
                    return

                m = re.match(r"^/api/queue/([^/]+)$", path)
                if m:
                    self._send_json(200, {"deleted": ctrl.storage.delete_queue_item(m.group(1))})
                    return

                m = re.match(r"^/api/layer-pauses/([^/]+)$", path)
                if m:
                    self._send_json(200, {"deleted": ctrl.storage.delete_layer_pause(m.group(1))})
                    return

                m = re.match(r"^/api/spools/([^/]+)$", path)
                if m:
                    self._send_json(200, {"deleted": ctrl.storage.delete_spool(m.group(1))})
                    return

                m = re.match(r"^/api/macros/([^/]+)$", path)
                if m:
                    self._send_json(200, {"deleted": ctrl.storage.delete_custom_macro(m.group(1))})
                    return

                self._send_json(404, {"error": f"Unknown DELETE endpoint: {path}"})
            except KeyError as exc:
                self._send_json(404, {"error": str(exc)})
            except ValueError as exc:
                self._send_json(400, {"error": str(exc)})
            except Exception as exc:
                self._send_json(500, {"error": redact_secrets(str(exc))})

    return Handler


class ReusableThreadingHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True


def start_server(
    host: str = DEFAULT_HOST,
    port: int = DEFAULT_PORT,
    db_path: Optional[Path] = None,
    vault_path: Optional[Path] = None,
    web_root: Optional[Path] = None,
    poll_interval_s: float = 2.5,
    http_sender: Optional[Callable[[str, Dict[str, Any]], Tuple[int, str]]] = None,
    start_poller: bool = True,
) -> Tuple[ThreadingHTTPServer, DevicePlusController]:
    ctrl = DevicePlusController(
        db_path=db_path,
        vault_path=vault_path,
        web_root=web_root,
        poll_interval_s=poll_interval_s,
        http_sender=http_sender,
        start_poller=start_poller,
    )
    httpd = ReusableThreadingHTTPServer((host, port), make_handler(ctrl))
    return httpd, ctrl


def _port_in_use(host: str, port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.4)
        return s.connect_ex((host, port)) == 0


def main() -> None:
    port = int(os.environ.get("BOSS_DEVICE_PORT") or DEFAULT_PORT)
    if _port_in_use(DEFAULT_HOST, port):
        print(f"[BoSs Device Plus] Already running on http://{DEFAULT_HOST}:{port}/")
        return
    httpd, ctrl = start_server(host=DEFAULT_HOST, port=port)
    print(f"[BoSs Device Plus] Serving http://{DEFAULT_HOST}:{port}/ (web={ctrl.web_root})")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
        ctrl.shutdown()


if __name__ == "__main__":
    main()
