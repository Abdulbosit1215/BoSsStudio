"""Versioned SQLite persistence for BoSs Studio Device Plus."""
from __future__ import annotations

import json
import os
import sqlite3
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

SCHEMA_VERSION = 1


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def default_db_path() -> Path:
    env = os.environ.get("BOSS_DEVICE_DB_PATH")
    if env:
        return Path(env)
    appdata = os.environ.get("APPDATA") or str(Path.home())
    return Path(appdata) / "BoSsStudio" / "device_plus.db"


class DeviceStorage:
    """Thread-safe SQLite store with versioned migrations and idempotent records."""

    def __init__(self, db_path: Optional[Path] = None):
        self.db_path = Path(db_path) if db_path else default_db_path()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL;")
        self._conn.execute("PRAGMA foreign_keys=ON;")
        self._migrate()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def _migrate(self) -> None:
        with self._lock:
            cur = self._conn.cursor()
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS schema_migrations (
                    version INTEGER PRIMARY KEY,
                    applied_at TEXT NOT NULL
                )
                """
            )
            row = cur.execute("SELECT MAX(version) AS v FROM schema_migrations").fetchone()
            current = int(row["v"]) if row and row["v"] is not None else 0
            if current < 1:
                cur.executescript(
                    """
                    CREATE TABLE IF NOT EXISTS printers (
                        id TEXT PRIMARY KEY,
                        name TEXT NOT NULL,
                        host TEXT NOT NULL,
                        port INTEGER NOT NULL DEFAULT 7125,
                        access_mode TEXT NOT NULL DEFAULT 'local',
                        api_key_ref TEXT DEFAULT '',
                        camera_url TEXT DEFAULT '',
                        camera_sources_json TEXT DEFAULT '[]',
                        capabilities_json TEXT DEFAULT '{}',
                        notes TEXT DEFAULT '',
                        created_at TEXT NOT NULL,
                        updated_at TEXT NOT NULL
                    );

                    CREATE TABLE IF NOT EXISTS print_queue (
                        id TEXT PRIMARY KEY,
                        printer_id TEXT NOT NULL,
                        filename TEXT NOT NULL,
                        storage_path TEXT NOT NULL,
                        material TEXT DEFAULT '',
                        nozzle_mm REAL DEFAULT 0.4,
                        bed_size_x REAL DEFAULT 0,
                        bed_size_y REAL DEFAULT 0,
                        estimated_duration_s INTEGER DEFAULT 0,
                        estimated_filament_g REAL DEFAULT 0,
                        position INTEGER NOT NULL DEFAULT 0,
                        status TEXT NOT NULL DEFAULT 'ready_for_confirmation',
                        schedule_type TEXT NOT NULL DEFAULT 'immediate',
                        scheduled_at_iso TEXT DEFAULT '',
                        timezone TEXT DEFAULT 'UTC',
                        bed_clear_confirmed INTEGER NOT NULL DEFAULT 0,
                        readiness_confirmed INTEGER NOT NULL DEFAULT 0,
                        dispatched_job_id TEXT DEFAULT '',
                        last_error TEXT DEFAULT '',
                        created_at TEXT NOT NULL,
                        updated_at TEXT NOT NULL,
                        FOREIGN KEY(printer_id) REFERENCES printers(id) ON DELETE CASCADE
                    );

                    CREATE TABLE IF NOT EXISTS layer_pauses (
                        id TEXT PRIMARY KEY,
                        printer_id TEXT NOT NULL,
                        job_id TEXT NOT NULL,
                        filename TEXT NOT NULL,
                        target_layer INTEGER NOT NULL,
                        status TEXT NOT NULL DEFAULT 'armed',
                        triggered_at TEXT DEFAULT '',
                        created_at TEXT NOT NULL,
                        FOREIGN KEY(printer_id) REFERENCES printers(id) ON DELETE CASCADE
                    );

                    CREATE TABLE IF NOT EXISTS spools (
                        id TEXT PRIMARY KEY,
                        name TEXT NOT NULL,
                        material TEXT NOT NULL,
                        color_hex TEXT DEFAULT '#D1D5DB',
                        initial_weight_g REAL NOT NULL DEFAULT 1000.0,
                        remaining_weight_g REAL NOT NULL DEFAULT 1000.0,
                        cost_per_kg REAL NOT NULL DEFAULT 22.0,
                        currency TEXT NOT NULL DEFAULT 'USD',
                        low_threshold_g REAL NOT NULL DEFAULT 150.0,
                        printer_id TEXT DEFAULT '',
                        slot TEXT DEFAULT '',
                        updated_at TEXT NOT NULL
                    );

                    CREATE TABLE IF NOT EXISTS spool_events (
                        id TEXT PRIMARY KEY,
                        spool_id TEXT NOT NULL,
                        job_uid TEXT DEFAULT '',
                        delta_g REAL NOT NULL,
                        reason TEXT NOT NULL,
                        notes TEXT DEFAULT '',
                        created_at TEXT NOT NULL,
                        FOREIGN KEY(spool_id) REFERENCES spools(id) ON DELETE CASCADE
                    );

                    CREATE TABLE IF NOT EXISTS print_history (
                        id TEXT PRIMARY KEY,
                        printer_id TEXT NOT NULL,
                        job_uid TEXT NOT NULL,
                        filename TEXT NOT NULL,
                        result TEXT NOT NULL,
                        started_at TEXT NOT NULL,
                        ended_at TEXT DEFAULT '',
                        duration_s REAL NOT NULL DEFAULT 0,
                        material TEXT DEFAULT '',
                        filament_used_mm REAL,
                        filament_used_g REAL,
                        filament_source TEXT NOT NULL DEFAULT 'unknown',
                        energy_kwh REAL,
                        energy_source TEXT NOT NULL DEFAULT 'unavailable',
                        cost_total REAL,
                        currency TEXT NOT NULL DEFAULT 'USD',
                        settings_json TEXT DEFAULT '{}',
                        thumbnail_path TEXT DEFAULT '',
                        spool_id TEXT DEFAULT '',
                        deducted_from_spool INTEGER NOT NULL DEFAULT 0,
                        UNIQUE(printer_id, job_uid),
                        FOREIGN KEY(printer_id) REFERENCES printers(id) ON DELETE CASCADE
                    );

                    CREATE TABLE IF NOT EXISTS maintenance_components (
                        id TEXT PRIMARY KEY,
                        printer_id TEXT NOT NULL,
                        name TEXT NOT NULL,
                        category TEXT NOT NULL DEFAULT 'custom',
                        hours_used REAL NOT NULL DEFAULT 0.0,
                        lifetime_hours REAL NOT NULL DEFAULT 0.0,
                        hours_source TEXT NOT NULL DEFAULT 'inferred',
                        interval_hours REAL NOT NULL DEFAULT 250.0,
                        snoozed_until_iso TEXT DEFAULT '',
                        last_serviced_at TEXT DEFAULT '',
                        updated_at TEXT NOT NULL,
                        FOREIGN KEY(printer_id) REFERENCES printers(id) ON DELETE CASCADE
                    );

                    CREATE TABLE IF NOT EXISTS maintenance_logs (
                        id TEXT PRIMARY KEY,
                        component_id TEXT NOT NULL,
                        printer_id TEXT NOT NULL,
                        action TEXT NOT NULL,
                        hours_at_service REAL NOT NULL DEFAULT 0.0,
                        notes TEXT DEFAULT '',
                        created_at TEXT NOT NULL,
                        FOREIGN KEY(component_id) REFERENCES maintenance_components(id) ON DELETE CASCADE
                    );

                    CREATE TABLE IF NOT EXISTS ai_events (
                        id TEXT PRIMARY KEY,
                        printer_id TEXT NOT NULL,
                        job_id TEXT DEFAULT '',
                        timestamp TEXT NOT NULL,
                        confidence REAL NOT NULL DEFAULT 0.0,
                        threshold REAL NOT NULL DEFAULT 0.72,
                        label TEXT NOT NULL,
                        action_taken TEXT NOT NULL DEFAULT 'alert_only',
                        snapshot_path TEXT DEFAULT '',
                        acknowledged INTEGER NOT NULL DEFAULT 0,
                        notes TEXT DEFAULT ''
                    );

                    CREATE TABLE IF NOT EXISTS automation_config (
                        printer_id TEXT PRIMARY KEY,
                        config_json TEXT NOT NULL,
                        updated_at TEXT NOT NULL,
                        FOREIGN KEY(printer_id) REFERENCES printers(id) ON DELETE CASCADE
                    );

                    CREATE TABLE IF NOT EXISTS notification_deliveries (
                        id TEXT PRIMARY KEY,
                        printer_id TEXT NOT NULL,
                        channel TEXT NOT NULL,
                        event_key TEXT NOT NULL,
                        status TEXT NOT NULL,
                        attempts INTEGER NOT NULL DEFAULT 1,
                        last_error TEXT DEFAULT '',
                        created_at TEXT NOT NULL,
                        UNIQUE(printer_id, channel, event_key)
                    );

                    CREATE TABLE IF NOT EXISTS custom_macros (
                        id TEXT PRIMARY KEY,
                        printer_id TEXT NOT NULL,
                        name TEXT NOT NULL,
                        gcode_template TEXT NOT NULL,
                        params_json TEXT DEFAULT '[]',
                        favorite INTEGER NOT NULL DEFAULT 0,
                        requires_confirm INTEGER NOT NULL DEFAULT 1,
                        sort_order INTEGER NOT NULL DEFAULT 0,
                        FOREIGN KEY(printer_id) REFERENCES printers(id) ON DELETE CASCADE
                    );

                    CREATE TABLE IF NOT EXISTS settings (
                        key TEXT PRIMARY KEY,
                        value TEXT NOT NULL
                    );
                    """
                )
                cur.execute(
                    "INSERT INTO schema_migrations(version, applied_at) VALUES (?, ?)",
                    (1, utc_now_iso()),
                )
            self._conn.commit()

    # ---------- Settings ----------
    def get_setting(self, key: str, default: Any = None) -> Any:
        with self._lock:
            row = self._conn.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
            if not row:
                return default
            try:
                return json.loads(row["value"])
            except Exception:
                return row["value"]

    def set_setting(self, key: str, value: Any) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT INTO settings(key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, json.dumps(value)),
            )
            self._conn.commit()

    def get_all_settings(self) -> Dict[str, Any]:
        defaults = {
            "currency": "USD",
            "kwh_rate": 0.15,
            "estimated_printer_watts": 180.0,
            "timelapse_enabled": False,
            "timelapse_dir": str(self.db_path.parent / "timelapses"),
            "timelapse_mode": "layer",
            "timelapse_interval_s": 15,
            "timelapse_retention_days": 30,
            "timelapse_min_free_mb": 500,
            "device_plus_enabled": True,
            "theme": "dark",
            "ai_enabled": False,
            "ai_auto_pause": False,
            "ai_confirm_before_pause": True,
            "ai_cloud_opt_in": False,
            "ai_sensitivity": 0.65,
            "ai_confidence_threshold": 0.72,
            "ai_persistence_frames": 3,
            "ai_cooldown_s": 180,
        }
        with self._lock:
            rows = self._conn.execute("SELECT key, value FROM settings").fetchall()
            for r in rows:
                try:
                    defaults[r["key"]] = json.loads(r["value"])
                except Exception:
                    defaults[r["key"]] = r["value"]
        return defaults

    # ---------- Printers ----------
    def list_printers(self) -> List[Dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute("SELECT * FROM printers ORDER BY created_at ASC").fetchall()
            return [self._row_printer(r) for r in rows]

    def get_printer(self, printer_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            row = self._conn.execute("SELECT * FROM printers WHERE id=?", (printer_id,)).fetchone()
            return self._row_printer(row) if row else None

    def _row_printer(self, row: sqlite3.Row) -> Dict[str, Any]:
        d = dict(row)
        d["camera_sources"] = json.loads(d.pop("camera_sources_json") or "[]")
        d["capabilities"] = json.loads(d.pop("capabilities_json") or "{}")
        return d

    def upsert_printer(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        now = utc_now_iso()
        pid = payload.get("id") or f"prn_{uuid.uuid4().hex[:10]}"
        existing = self.get_printer(pid)
        name = (payload.get("name") or "").strip()
        host = (payload.get("host") or "").strip()
        if not name or not host:
            raise ValueError("Printer name and host are required")
        port = int(payload.get("port") or 7125)
        access_mode = payload.get("access_mode") or "local"
        if access_mode not in ("local", "link", "tailscale"):
            access_mode = "local"
        camera_url = (payload.get("camera_url") or "").strip()
        api_key_ref = payload.get("api_key_ref") if payload.get("api_key_ref") is not None else (existing["api_key_ref"] if existing else "")
        cam_sources = json.dumps(payload.get("camera_sources") if payload.get("camera_sources") is not None else (existing["camera_sources"] if existing else []))
        caps = json.dumps(payload.get("capabilities") if payload.get("capabilities") is not None else (existing["capabilities"] if existing else {}))
        notes = payload.get("notes") if payload.get("notes") is not None else (existing["notes"] if existing else "")
        with self._lock:
            if existing:
                self._conn.execute(
                    """
                    UPDATE printers SET name=?, host=?, port=?, access_mode=?, api_key_ref=?,
                        camera_url=?, camera_sources_json=?, capabilities_json=?, notes=?, updated_at=?
                    WHERE id=?
                    """,
                    (name, host, port, access_mode, api_key_ref, camera_url, cam_sources, caps, notes, now, pid),
                )
            else:
                self._conn.execute(
                    """
                    INSERT INTO printers(id, name, host, port, access_mode, api_key_ref, camera_url,
                        camera_sources_json, capabilities_json, notes, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (pid, name, host, port, access_mode, api_key_ref, camera_url, cam_sources, caps, notes, now, now),
                )
            self._conn.commit()
        return self.get_printer(pid)  # type: ignore

    def update_printer_capabilities(self, printer_id: str, capabilities: Dict[str, Any], camera_sources: Optional[List[Dict[str, Any]]] = None) -> None:
        now = utc_now_iso()
        with self._lock:
            if camera_sources is not None:
                self._conn.execute(
                    "UPDATE printers SET capabilities_json=?, camera_sources_json=?, updated_at=? WHERE id=?",
                    (json.dumps(capabilities), json.dumps(camera_sources), now, printer_id),
                )
            else:
                self._conn.execute(
                    "UPDATE printers SET capabilities_json=?, updated_at=? WHERE id=?",
                    (json.dumps(capabilities), now, printer_id),
                )
            self._conn.commit()

    def delete_printer(self, printer_id: str) -> bool:
        with self._lock:
            cur = self._conn.execute("DELETE FROM printers WHERE id=?", (printer_id,))
            self._conn.commit()
            return cur.rowcount > 0

    # ---------- Queue ----------
    def list_queue(self, printer_id: Optional[str] = None) -> List[Dict[str, Any]]:
        with self._lock:
            if printer_id:
                rows = self._conn.execute(
                    "SELECT * FROM print_queue WHERE printer_id=? ORDER BY position ASC, created_at ASC",
                    (printer_id,),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT * FROM print_queue ORDER BY position ASC, created_at ASC"
                ).fetchall()
            return [dict(r) for r in rows]

    def get_queue_item(self, item_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            row = self._conn.execute("SELECT * FROM print_queue WHERE id=?", (item_id,)).fetchone()
            return dict(row) if row else None

    def add_queue_item(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        now = utc_now_iso()
        qid = f"q_{uuid.uuid4().hex[:10]}"
        pid = payload["printer_id"]
        with self._lock:
            row = self._conn.execute(
                "SELECT COALESCE(MAX(position), -1) AS m FROM print_queue WHERE printer_id=?",
                (pid,),
            ).fetchone()
            next_pos = int(row["m"]) + 1 if row else 0
            self._conn.execute(
                """
                INSERT INTO print_queue(
                    id, printer_id, filename, storage_path, material, nozzle_mm,
                    bed_size_x, bed_size_y, estimated_duration_s, estimated_filament_g,
                    position, status, schedule_type, scheduled_at_iso, timezone,
                    bed_clear_confirmed, readiness_confirmed, dispatched_job_id, last_error,
                    created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, 0, '', '', ?, ?)
                """,
                (
                    qid,
                    pid,
                    payload["filename"],
                    payload.get("storage_path") or payload["filename"],
                    payload.get("material") or "",
                    float(payload.get("nozzle_mm") or 0.4),
                    float(payload.get("bed_size_x") or 0),
                    float(payload.get("bed_size_y") or 0),
                    int(payload.get("estimated_duration_s") or 0),
                    float(payload.get("estimated_filament_g") or 0),
                    next_pos,
                    payload.get("status") or "ready_for_confirmation",
                    payload.get("schedule_type") or "immediate",
                    payload.get("scheduled_at_iso") or "",
                    payload.get("timezone") or "UTC",
                    now,
                    now,
                ),
            )
            self._conn.commit()
        return self.get_queue_item(qid)  # type: ignore

    def update_queue_item(self, item_id: str, fields: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        allowed = {
            "status", "schedule_type", "scheduled_at_iso", "timezone", "position",
            "bed_clear_confirmed", "readiness_confirmed", "dispatched_job_id", "last_error",
            "material", "nozzle_mm", "estimated_duration_s", "estimated_filament_g",
        }
        updates = {k: v for k, v in fields.items() if k in allowed}
        if not updates:
            return self.get_queue_item(item_id)
        updates["updated_at"] = utc_now_iso()
        cols = ", ".join(f"{k}=?" for k in updates.keys())
        vals = list(updates.values()) + [item_id]
        with self._lock:
            self._conn.execute(f"UPDATE print_queue SET {cols} WHERE id=?", vals)
            self._conn.commit()
        return self.get_queue_item(item_id)

    def reorder_queue(self, printer_id: str, ordered_ids: List[str]) -> List[Dict[str, Any]]:
        now = utc_now_iso()
        with self._lock:
            for idx, qid in enumerate(ordered_ids):
                self._conn.execute(
                    "UPDATE print_queue SET position=?, updated_at=? WHERE id=? AND printer_id=?",
                    (idx, now, qid, printer_id),
                )
            self._conn.commit()
        return self.list_queue(printer_id)

    def delete_queue_item(self, item_id: str) -> bool:
        with self._lock:
            cur = self._conn.execute("DELETE FROM print_queue WHERE id=?", (item_id,))
            self._conn.commit()
            return cur.rowcount > 0

    # ---------- Layer Pauses ----------
    def list_layer_pauses(self, printer_id: str) -> List[Dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM layer_pauses WHERE printer_id=? ORDER BY target_layer ASC",
                (printer_id,),
            ).fetchall()
            return [dict(r) for r in rows]

    def set_layer_pause(self, printer_id: str, job_id: str, filename: str, target_layer: int, pause_id: Optional[str] = None) -> Dict[str, Any]:
        if target_layer < 1:
            raise ValueError("Target layer must be >= 1")
        now = utc_now_iso()
        pid = pause_id or f"lp_{uuid.uuid4().hex[:10]}"
        with self._lock:
            existing = self._conn.execute("SELECT id FROM layer_pauses WHERE id=?", (pid,)).fetchone()
            if existing:
                self._conn.execute(
                    "UPDATE layer_pauses SET target_layer=?, job_id=?, filename=?, status='armed', triggered_at='' WHERE id=?",
                    (int(target_layer), job_id, filename, pid),
                )
            else:
                self._conn.execute(
                    """
                    INSERT INTO layer_pauses(id, printer_id, job_id, filename, target_layer, status, triggered_at, created_at)
                    VALUES (?, ?, ?, ?, ?, 'armed', '', ?)
                    """,
                    (pid, printer_id, job_id, filename, int(target_layer), now),
                )
            self._conn.commit()
            row = self._conn.execute("SELECT * FROM layer_pauses WHERE id=?", (pid,)).fetchone()
            return dict(row)

    def update_layer_pause_status(self, pause_id: str, status: str, triggered_at: str = "") -> None:
        with self._lock:
            self._conn.execute(
                "UPDATE layer_pauses SET status=?, triggered_at=? WHERE id=?",
                (status, triggered_at, pause_id),
            )
            self._conn.commit()

    def delete_layer_pause(self, pause_id: str) -> bool:
        with self._lock:
            cur = self._conn.execute("DELETE FROM layer_pauses WHERE id=?", (pause_id,))
            self._conn.commit()
            return cur.rowcount > 0

    # ---------- Spools & Print History ----------
    def list_spools(self) -> List[Dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute("SELECT * FROM spools ORDER BY updated_at DESC").fetchall()
            out = []
            for r in rows:
                d = dict(r)
                d["low_warning"] = d["remaining_weight_g"] <= d["low_threshold_g"]
                out.append(d)
            return out

    def upsert_spool(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        now = utc_now_iso()
        sid = payload.get("id") or f"spl_{uuid.uuid4().hex[:10]}"
        name = (payload.get("name") or "").strip()
        material = (payload.get("material") or "").strip()
        if not name or not material:
            raise ValueError("Spool name and material are required")
        with self._lock:
            existing = self._conn.execute("SELECT * FROM spools WHERE id=?", (sid,)).fetchone()
            if existing:
                old_rem = float(existing["remaining_weight_g"])
                new_rem = float(payload.get("remaining_weight_g", old_rem))
                self._conn.execute(
                    """
                    UPDATE spools SET name=?, material=?, color_hex=?, initial_weight_g=?, remaining_weight_g=?,
                        cost_per_kg=?, currency=?, low_threshold_g=?, printer_id=?, slot=?, updated_at=?
                    WHERE id=?
                    """,
                    (
                        name,
                        material,
                        payload.get("color_hex") or existing["color_hex"],
                        float(payload.get("initial_weight_g", existing["initial_weight_g"])),
                        max(0.0, new_rem),
                        float(payload.get("cost_per_kg", existing["cost_per_kg"])),
                        payload.get("currency") or existing["currency"],
                        float(payload.get("low_threshold_g", existing["low_threshold_g"])),
                        payload.get("printer_id", existing["printer_id"]),
                        payload.get("slot", existing["slot"]),
                        now,
                        sid,
                    ),
                )
                if abs(new_rem - old_rem) > 0.01:
                    self._conn.execute(
                        "INSERT INTO spool_events(id, spool_id, job_uid, delta_g, reason, notes, created_at) VALUES (?, ?, '', ?, ?, ?, ?)",
                        (f"se_{uuid.uuid4().hex[:10]}", sid, new_rem - old_rem, payload.get("reason") or "manual_correction", payload.get("notes") or "", now),
                    )
            else:
                init_w = float(payload.get("initial_weight_g", 1000.0))
                rem_w = float(payload.get("remaining_weight_g", init_w))
                self._conn.execute(
                    """
                    INSERT INTO spools(id, name, material, color_hex, initial_weight_g, remaining_weight_g,
                        cost_per_kg, currency, low_threshold_g, printer_id, slot, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        sid,
                        name,
                        material,
                        payload.get("color_hex") or "#D1D5DB",
                        init_w,
                        max(0.0, rem_w),
                        float(payload.get("cost_per_kg", 22.0)),
                        payload.get("currency") or "USD",
                        float(payload.get("low_threshold_g", 150.0)),
                        payload.get("printer_id") or "",
                        payload.get("slot") or "",
                        now,
                    ),
                )
            self._conn.commit()
            row = self._conn.execute("SELECT * FROM spools WHERE id=?", (sid,)).fetchone()
            d = dict(row)
            d["low_warning"] = d["remaining_weight_g"] <= d["low_threshold_g"]
            return d

    def delete_spool(self, spool_id: str) -> bool:
        with self._lock:
            cur = self._conn.execute("DELETE FROM spools WHERE id=?", (spool_id,))
            self._conn.commit()
            return cur.rowcount > 0

    def upsert_history_job(self, record: Dict[str, Any]) -> Dict[str, Any]:
        """Idempotently store/reconcile a job by (printer_id, job_uid); deduct spool at most once."""
        pid = record["printer_id"]
        job_uid = record["job_uid"]
        with self._lock:
            existing = self._conn.execute(
                "SELECT * FROM print_history WHERE printer_id=? AND job_uid=?",
                (pid, job_uid),
            ).fetchone()
            hid = existing["id"] if existing else f"hist_{uuid.uuid4().hex[:10]}"
            settings_json = json.dumps(record.get("settings") or {})
            deducted = int(existing["deducted_from_spool"]) if existing else 0
            spool_id = record.get("spool_id") or (existing["spool_id"] if existing else "")
            fil_g = record.get("filament_used_g")
            result = record.get("result") or "completed"

            if existing:
                self._conn.execute(
                    """
                    UPDATE print_history SET filename=?, result=?, ended_at=?, duration_s=?, material=?,
                        filament_used_mm=?, filament_used_g=?, filament_source=?, energy_kwh=?, energy_source=?,
                        cost_total=?, currency=?, settings_json=?, thumbnail_path=?, spool_id=?
                    WHERE id=?
                    """,
                    (
                        record["filename"],
                        result,
                        record.get("ended_at") or existing["ended_at"],
                        float(record.get("duration_s", existing["duration_s"])),
                        record.get("material") or existing["material"],
                        record.get("filament_used_mm", existing["filament_used_mm"]),
                        fil_g if fil_g is not None else existing["filament_used_g"],
                        record.get("filament_source") or existing["filament_source"],
                        record.get("energy_kwh", existing["energy_kwh"]),
                        record.get("energy_source") or existing["energy_source"],
                        record.get("cost_total", existing["cost_total"]),
                        record.get("currency") or existing["currency"],
                        settings_json,
                        record.get("thumbnail_path") or existing["thumbnail_path"],
                        spool_id,
                        hid,
                    ),
                )
            else:
                self._conn.execute(
                    """
                    INSERT INTO print_history(
                        id, printer_id, job_uid, filename, result, started_at, ended_at, duration_s,
                        material, filament_used_mm, filament_used_g, filament_source, energy_kwh,
                        energy_source, cost_total, currency, settings_json, thumbnail_path, spool_id, deducted_from_spool
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0)
                    """,
                    (
                        hid,
                        pid,
                        job_uid,
                        record["filename"],
                        result,
                        record.get("started_at") or utc_now_iso(),
                        record.get("ended_at") or "",
                        float(record.get("duration_s") or 0),
                        record.get("material") or "",
                        record.get("filament_used_mm"),
                        fil_g,
                        record.get("filament_source") or "unknown",
                        record.get("energy_kwh"),
                        record.get("energy_source") or "unavailable",
                        record.get("cost_total"),
                        record.get("currency") or "USD",
                        settings_json,
                        record.get("thumbnail_path") or "",
                        spool_id,
                    ),
                )

            # Single-deduction spool guard: only deduct once when job ends and real positive grams exist
            if not deducted and spool_id and fil_g is not None and float(fil_g) > 0 and result in ("completed", "failed", "cancelled"):
                sp = self._conn.execute("SELECT * FROM spools WHERE id=?", (spool_id,)).fetchone()
                if sp:
                    new_rem = max(0.0, float(sp["remaining_weight_g"]) - float(fil_g))
                    now = utc_now_iso()
                    self._conn.execute("UPDATE spools SET remaining_weight_g=?, updated_at=? WHERE id=?", (new_rem, now, spool_id))
                    self._conn.execute(
                        "INSERT INTO spool_events(id, spool_id, job_uid, delta_g, reason, notes, created_at) VALUES (?, ?, ?, ?, 'print_deduction', ?, ?)",
                        (f"se_{uuid.uuid4().hex[:10]}", spool_id, job_uid, -float(fil_g), record["filename"], now),
                    )
                    self._conn.execute("UPDATE print_history SET deducted_from_spool=1 WHERE id=?", (hid,))

            self._conn.commit()
            row = self._conn.execute("SELECT * FROM print_history WHERE id=?", (hid,)).fetchone()
            d = dict(row)
            d["settings"] = json.loads(d.pop("settings_json") or "{}")
            return d

    def list_history(self, printer_id: Optional[str] = None, since_iso: Optional[str] = None, until_iso: Optional[str] = None) -> List[Dict[str, Any]]:
        clauses = []
        params: List[Any] = []
        if printer_id:
            clauses.append("printer_id=?")
            params.append(printer_id)
        if since_iso:
            clauses.append("started_at>=?")
            params.append(since_iso)
        if until_iso:
            clauses.append("started_at<=?")
            params.append(until_iso)
        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        with self._lock:
            rows = self._conn.execute(
                f"SELECT * FROM print_history {where} ORDER BY started_at DESC",
                params,
            ).fetchall()
            out = []
            for r in rows:
                d = dict(r)
                d["settings"] = json.loads(d.pop("settings_json") or "{}")
                out.append(d)
            return out

    # ---------- Maintenance ----------
    def list_maintenance(self, printer_id: str) -> Dict[str, Any]:
        with self._lock:
            comps = [
                dict(r)
                for r in self._conn.execute(
                    "SELECT * FROM maintenance_components WHERE printer_id=? ORDER BY category ASC, name ASC",
                    (printer_id,),
                ).fetchall()
            ]
            logs = [
                dict(r)
                for r in self._conn.execute(
                    "SELECT * FROM maintenance_logs WHERE printer_id=? ORDER BY created_at DESC LIMIT 100",
                    (printer_id,),
                ).fetchall()
            ]
            now = utc_now_iso()
            for c in comps:
                interval = max(1.0, float(c["interval_hours"]))
                c["usage_pct"] = round(min(999.0, (float(c["hours_used"]) / interval) * 100.0), 1)
                snoozed = bool(c["snoozed_until_iso"] and c["snoozed_until_iso"] > now)
                c["snoozed"] = snoozed
                c["due"] = (float(c["hours_used"]) >= interval) and not snoozed
            return {"components": comps, "logs": logs}

    def upsert_maintenance_component(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        now = utc_now_iso()
        cid = payload.get("id") or f"mnt_{uuid.uuid4().hex[:10]}"
        pid = payload["printer_id"]
        name = (payload.get("name") or "").strip()
        if not name:
            raise ValueError("Component name is required")
        with self._lock:
            existing = self._conn.execute("SELECT * FROM maintenance_components WHERE id=?", (cid,)).fetchone()
            if existing:
                self._conn.execute(
                    """
                    UPDATE maintenance_components SET name=?, category=?, hours_used=?, lifetime_hours=?,
                        hours_source=?, interval_hours=?, snoozed_until_iso=?, updated_at=?
                    WHERE id=?
                    """,
                    (
                        name,
                        payload.get("category") or existing["category"],
                        float(payload.get("hours_used", existing["hours_used"])),
                        float(payload.get("lifetime_hours", existing["lifetime_hours"])),
                        payload.get("hours_source") or existing["hours_source"],
                        max(1.0, float(payload.get("interval_hours", existing["interval_hours"]))),
                        payload.get("snoozed_until_iso", existing["snoozed_until_iso"]),
                        now,
                        cid,
                    ),
                )
            else:
                h_used = float(payload.get("hours_used", 0.0))
                life = float(payload.get("lifetime_hours", h_used))
                self._conn.execute(
                    """
                    INSERT INTO maintenance_components(id, printer_id, name, category, hours_used, lifetime_hours,
                        hours_source, interval_hours, snoozed_until_iso, last_serviced_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, '', '', ?)
                    """,
                    (
                        cid,
                        pid,
                        name,
                        payload.get("category") or "custom",
                        h_used,
                        max(life, h_used),
                        payload.get("hours_source") or "inferred",
                        max(1.0, float(payload.get("interval_hours", 250.0))),
                        now,
                    ),
                )
            self._conn.commit()
            return dict(self._conn.execute("SELECT * FROM maintenance_components WHERE id=?", (cid,)).fetchone())

    def log_maintenance_action(self, component_id: str, action: str, notes: str = "", reset_counter: bool = False, confirmed: bool = False) -> Dict[str, Any]:
        if reset_counter and not confirmed:
            raise ValueError("Explicit confirmation is required before resetting a component counter")
        now = utc_now_iso()
        with self._lock:
            comp = self._conn.execute("SELECT * FROM maintenance_components WHERE id=?", (component_id,)).fetchone()
            if not comp:
                raise KeyError("Maintenance component not found")
            hours_at = float(comp["hours_used"])
            lid = f"mlog_{uuid.uuid4().hex[:10]}"
            self._conn.execute(
                "INSERT INTO maintenance_logs(id, component_id, printer_id, action, hours_at_service, notes, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (lid, component_id, comp["printer_id"], action, hours_at, notes, now),
            )
            if reset_counter:
                # Preserve lifetime_hours! Only reset hours_used since last service.
                self._conn.execute(
                    "UPDATE maintenance_components SET hours_used=0.0, last_serviced_at=?, snoozed_until_iso='', updated_at=? WHERE id=?",
                    (now, now, component_id),
                )
            self._conn.commit()
            return dict(self._conn.execute("SELECT * FROM maintenance_components WHERE id=?", (component_id,)).fetchone())

    def add_maintenance_hours(self, printer_id: str, delta_hours: float, source: str = "inferred") -> None:
        if delta_hours <= 0:
            return
        now = utc_now_iso()
        with self._lock:
            self._conn.execute(
                "UPDATE maintenance_components SET hours_used=hours_used+?, lifetime_hours=lifetime_hours+?, hours_source=?, updated_at=? WHERE printer_id=?",
                (delta_hours, delta_hours, source, now, printer_id),
            )
            self._conn.commit()

    # ---------- AI Events ----------
    def add_ai_event(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        eid = f"ai_{uuid.uuid4().hex[:10]}"
        now = payload.get("timestamp") or utc_now_iso()
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO ai_events(id, printer_id, job_id, timestamp, confidence, threshold, label, action_taken, snapshot_path, acknowledged, notes)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?)
                """,
                (
                    eid,
                    payload["printer_id"],
                    payload.get("job_id") or "",
                    now,
                    float(payload.get("confidence") or 0.0),
                    float(payload.get("threshold") or 0.72),
                    payload.get("label") or "unknown",
                    payload.get("action_taken") or "alert_only",
                    payload.get("snapshot_path") or "",
                    payload.get("notes") or "",
                ),
            )
            self._conn.commit()
            return dict(self._conn.execute("SELECT * FROM ai_events WHERE id=?", (eid,)).fetchone())

    def list_ai_events(self, printer_id: Optional[str] = None, limit: int = 50) -> List[Dict[str, Any]]:
        with self._lock:
            if printer_id:
                rows = self._conn.execute(
                    "SELECT * FROM ai_events WHERE printer_id=? ORDER BY timestamp DESC LIMIT ?",
                    (printer_id, limit),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT * FROM ai_events ORDER BY timestamp DESC LIMIT ?",
                    (limit,),
                ).fetchall()
            return [dict(r) for r in rows]

    def acknowledge_ai_event(self, event_id: str, action_taken: Optional[str] = None) -> Optional[Dict[str, Any]]:
        with self._lock:
            if action_taken:
                self._conn.execute("UPDATE ai_events SET acknowledged=1, action_taken=? WHERE id=?", (action_taken, event_id))
            else:
                self._conn.execute("UPDATE ai_events SET acknowledged=1 WHERE id=?", (event_id,))
            self._conn.commit()
            row = self._conn.execute("SELECT * FROM ai_events WHERE id=?", (event_id,)).fetchone()
            return dict(row) if row else None

    # ---------- Automation & Delivery History ----------
    def get_automation_config(self, printer_id: str) -> Dict[str, Any]:
        default_cfg = {
            "telegram_enabled": False,
            "telegram_chat_id": "",
            "discord_enabled": False,
            "notify_print_complete": False,
            "notify_print_failure": False,
            "notify_include_snapshot": False,
            "notify_maintenance": False,
            "notify_weekly_report": False,
            "post_print_cooling_enabled": False,
            "post_print_shutdown_enabled": False,
            "shutdown_power_device": "",
            "shutdown_safe_extruder_c": 50.0,
            "shutdown_safe_bed_c": 45.0,
            "shutdown_countdown_s": 60,
            "shutdown_require_final_confirm": True,
        }
        with self._lock:
            row = self._conn.execute("SELECT config_json FROM automation_config WHERE printer_id=?", (printer_id,)).fetchone()
            if row:
                try:
                    default_cfg.update(json.loads(row["config_json"]))
                except Exception:
                    pass
        return default_cfg

    def set_automation_config(self, printer_id: str, cfg: Dict[str, Any]) -> Dict[str, Any]:
        merged = self.get_automation_config(printer_id)
        for k in list(merged.keys()):
            if k in cfg:
                merged[k] = cfg[k]
        now = utc_now_iso()
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO automation_config(printer_id, config_json, updated_at) VALUES (?, ?, ?)
                ON CONFLICT(printer_id) DO UPDATE SET config_json=excluded.config_json, updated_at=excluded.updated_at
                """,
                (printer_id, json.dumps(merged), now),
            )
            self._conn.commit()
        return merged

    def record_notification_delivery(self, printer_id: str, channel: str, event_key: str, status: str, attempts: int, last_error: str = "") -> bool:
        """Returns False if already delivered for (printer_id, channel, event_key)."""
        now = utc_now_iso()
        with self._lock:
            existing = self._conn.execute(
                "SELECT id, status FROM notification_deliveries WHERE printer_id=? AND channel=? AND event_key=?",
                (printer_id, channel, event_key),
            ).fetchone()
            if existing and existing["status"] == "sent":
                return False
            if existing:
                self._conn.execute(
                    "UPDATE notification_deliveries SET status=?, attempts=?, last_error=?, created_at=? WHERE id=?",
                    (status, attempts, last_error, now, existing["id"]),
                )
            else:
                self._conn.execute(
                    """
                    INSERT INTO notification_deliveries(id, printer_id, channel, event_key, status, attempts, last_error, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (f"ntf_{uuid.uuid4().hex[:10]}", printer_id, channel, event_key, status, attempts, last_error, now),
                )
            self._conn.commit()
            return True

    def list_deliveries(self, printer_id: Optional[str] = None, limit: int = 50) -> List[Dict[str, Any]]:
        with self._lock:
            if printer_id:
                rows = self._conn.execute(
                    "SELECT * FROM notification_deliveries WHERE printer_id=? ORDER BY created_at DESC LIMIT ?",
                    (printer_id, limit),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT * FROM notification_deliveries ORDER BY created_at DESC LIMIT ?",
                    (limit,),
                ).fetchall()
            return [dict(r) for r in rows]

    # ---------- Custom Macros ----------
    def list_custom_macros(self, printer_id: str) -> List[Dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM custom_macros WHERE printer_id=? ORDER BY favorite DESC, sort_order ASC, name ASC",
                (printer_id,),
            ).fetchall()
            out = []
            for r in rows:
                d = dict(r)
                d["params"] = json.loads(d.pop("params_json") or "[]")
                out.append(d)
            return out

    def upsert_custom_macro(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        mid = payload.get("id") or f"mac_{uuid.uuid4().hex[:10]}"
        pid = payload["printer_id"]
        name = (payload.get("name") or "").strip()
        gcode = (payload.get("gcode_template") or "").strip()
        if not name or not gcode:
            raise ValueError("Macro name and G-code template are required")
        params_json = json.dumps(payload.get("params") or [])
        with self._lock:
            existing = self._conn.execute("SELECT id FROM custom_macros WHERE id=?", (mid,)).fetchone()
            if existing:
                self._conn.execute(
                    """
                    UPDATE custom_macros SET name=?, gcode_template=?, params_json=?, favorite=?, requires_confirm=?, sort_order=?
                    WHERE id=?
                    """,
                    (
                        name,
                        gcode,
                        params_json,
                        1 if payload.get("favorite") else 0,
                        1 if payload.get("requires_confirm", True) else 0,
                        int(payload.get("sort_order") or 0),
                        mid,
                    ),
                )
            else:
                self._conn.execute(
                    """
                    INSERT INTO custom_macros(id, printer_id, name, gcode_template, params_json, favorite, requires_confirm, sort_order)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        mid,
                        pid,
                        name,
                        gcode,
                        params_json,
                        1 if payload.get("favorite") else 0,
                        1 if payload.get("requires_confirm", True) else 0,
                        int(payload.get("sort_order") or 0),
                    ),
                )
            self._conn.commit()
            row = self._conn.execute("SELECT * FROM custom_macros WHERE id=?", (mid,)).fetchone()
            d = dict(row)
            d["params"] = json.loads(d.pop("params_json") or "[]")
            return d

    def delete_custom_macro(self, macro_id: str) -> bool:
        with self._lock:
            cur = self._conn.execute("DELETE FROM custom_macros WHERE id=?", (macro_id,))
            self._conn.commit()
            return cur.rowcount > 0
