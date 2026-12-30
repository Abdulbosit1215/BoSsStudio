"""Job-bound layer-pause, queue readiness dispatch gate, Telegram/Discord notifier, and shutdown interlocks."""
from __future__ import annotations

import json
import time
import urllib.request
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional, Tuple

from .credentials import CredentialStore, redact_secrets
from .moonraker_client import MoonrakerClient, PrinterRuntimeState
from .storage import DeviceStorage, utc_now_iso


def _parse_iso(ts: str) -> Optional[datetime]:
    if not ts:
        return None
    try:
        dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except Exception:
        return None


class AutomationScheduler:
    """Centralized scheduler for layer pauses, queued print validation, alerts, and safe shutdown."""

    def __init__(
        self,
        storage: DeviceStorage,
        credentials: CredentialStore,
        client: MoonrakerClient,
        http_sender: Optional[Callable[[str, Dict[str, Any]], Tuple[int, str]]] = None,
    ):
        self.storage = storage
        self.credentials = credentials
        self.client = client
        self._http_sender = http_sender or self._default_post_json
        self._shutdown_countdowns: Dict[str, Dict[str, Any]] = {}

    @staticmethod
    def _default_post_json(url: str, payload: Dict[str, Any]) -> Tuple[int, str]:
        data = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(
            url,
            data=data,
            headers={"Content-Type": "application/json", "User-Agent": "BoSsStudio-DevicePlus/1.0"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=8.0) as resp:
            return resp.status, resp.read().decode("utf-8", errors="replace")

    # ---------- 1. Job-bound Layer Pause ----------
    def evaluate_layer_pauses(
        self,
        printer: Dict[str, Any],
        state: PrinterRuntimeState,
        base_url: str,
        api_key: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """Trigger armed layer pauses ONCE ONLY when job_id matches and live layer signal is reliable."""
        actions: List[Dict[str, Any]] = []
        pauses = self.storage.list_layer_pauses(printer["id"])
        for lp in pauses:
            if lp["status"] != "armed":
                continue
            # If job changed or printer no longer printing this job, mark stale instead of firing on wrong print
            if state.print_state not in ("printing", "paused") or not state.job_id or lp["job_id"] != state.job_id:
                self.storage.update_layer_pause_status(lp["id"], "stale")
                actions.append({"id": lp["id"], "action": "marked_stale"})
                continue
            if state.layer_source == "unavailable" or state.current_layer is None:
                continue
            if state.print_state == "printing" and state.current_layer >= int(lp["target_layer"]):
                # Fire once only
                self.client.validate_command(state, "pause", printer["id"], expected_job_id=lp["job_id"])
                self.client.pause_print(base_url, api_key=api_key)
                self.storage.update_layer_pause_status(lp["id"], "triggered", utc_now_iso())
                actions.append({"id": lp["id"], "action": "paused", "layer": state.current_layer})
        return actions

    # ---------- 2. Queue Validation & Dispatch Gate ----------
    def evaluate_queue_schedules(self, printer: Dict[str, Any], state: PrinterRuntimeState) -> List[Dict[str, Any]]:
        """Update schedule states (expired/offline_blocked/ready_for_confirmation). NEVER auto-starts prints."""
        now = datetime.now(timezone.utc)
        updates: List[Dict[str, Any]] = []
        for item in self.storage.list_queue(printer["id"]):
            if item["status"] in ("dispatched", "completed", "failed", "held"):
                continue
            sched_dt = _parse_iso(item.get("scheduled_at_iso") or "")
            if item["schedule_type"] == "local_scheduled" and sched_dt:
                # Expired if more than 30 minutes past scheduled window without dispatch
                if (now - sched_dt).total_seconds() > 1800:
                    if item["status"] != "expired":
                        self.storage.update_queue_item(item["id"], {"status": "expired", "last_error": "Scheduled window missed; confirmation required to retry."})
                        updates.append({"id": item["id"], "status": "expired"})
                    continue
                if now >= sched_dt:
                    if not state.connected or state.stale:
                        self.storage.update_queue_item(item["id"], {"status": "offline_blocked", "last_error": "Printer offline at scheduled time."})
                        updates.append({"id": item["id"], "status": "offline_blocked"})
                    elif item["status"] != "ready_for_confirmation":
                        self.storage.update_queue_item(item["id"], {"status": "ready_for_confirmation", "last_error": ""})
                        updates.append({"id": item["id"], "status": "ready_for_confirmation"})
        return updates

    def validate_queue_dispatch(
        self,
        item: Dict[str, Any],
        printer: Dict[str, Any],
        state: PrinterRuntimeState,
    ) -> Dict[str, Any]:
        """Validate material, nozzle, build area, printer availability, and positive bed-clear confirmation."""
        errors: List[str] = []
        warnings: List[str] = []

        if item["printer_id"] != printer["id"]:
            errors.append("Queue item belongs to a different printer.")
        if item["status"] == "dispatched" and item.get("dispatched_job_id"):
            errors.append("Job was already dispatched; duplicate start prevented.")
        if item["status"] == "held":
            errors.append("Queue item is currently held.")
        if not state.connected or state.stale:
            errors.append("Printer is offline or telemetry is stale.")
        elif state.print_state not in ("standby", "complete", "cancelled"):
            errors.append(f"Printer is not ready (current state: {state.print_state}).")

        # Build area check
        bed = (state.capabilities or {}).get("bed_size") or [270.0, 270.0]
        if item.get("bed_size_x") and float(item["bed_size_x"]) > float(bed[0]) + 0.5:
            errors.append(f"Job width ({item['bed_size_x']} mm) exceeds printer bed X ({bed[0]} mm).")
        if item.get("bed_size_y") and float(item["bed_size_y"]) > float(bed[1]) + 0.5:
            errors.append(f"Job depth ({item['bed_size_y']} mm) exceeds printer bed Y ({bed[1]} mm).")

        if not item.get("bed_clear_confirmed"):
            errors.append("Positive bed-clear confirmation is required for this specific job.")
        if not item.get("readiness_confirmed"):
            errors.append("Positive printer readiness confirmation is required before dispatch.")

        if item.get("material"):
            spools = [s for s in self.storage.list_spools() if s.get("printer_id") == printer["id"]]
            if spools and not any(s["material"].lower() == item["material"].lower() for s in spools):
                warnings.append(f"Loaded spool records do not list {item['material']}; verify filament before starting.")

        return {"ok": len(errors) == 0, "errors": errors, "warnings": warnings}

    def dispatch_queue_item(
        self,
        item_id: str,
        printer: Dict[str, Any],
        state: PrinterRuntimeState,
        base_url: str,
        api_key: Optional[str] = None,
    ) -> Dict[str, Any]:
        item = self.storage.get_queue_item(item_id)
        if not item:
            raise KeyError("Queue item not found")
        check = self.validate_queue_dispatch(item, printer, state)
        if not check["ok"]:
            raise ValueError("; ".join(check["errors"]))
        # Dispatch via Moonraker
        self.client.start_print(base_url, item["storage_path"], api_key=api_key)
        job_uid = f"{printer['id']}:{item['storage_path']}:{int(time.time())}"
        updated = self.storage.update_queue_item(
            item_id,
            {
                "status": "dispatched",
                "dispatched_job_id": job_uid,
                "last_error": "",
            },
        )
        return {"dispatched": True, "item": updated, "warnings": check["warnings"]}

    # ---------- 3. Telegram & Discord Delivery (Opt-in, Retries, Redacted) ----------
    def send_notification(
        self,
        printer_id: str,
        event_type: str,
        event_key: str,
        title: str,
        body: str,
        explicit_test: bool = False,
    ) -> List[Dict[str, Any]]:
        cfg = self.storage.get_automation_config(printer_id)
        results: List[Dict[str, Any]] = []

        if not explicit_test:
            event_flag = {
                "print_complete": "notify_print_complete",
                "print_failure": "notify_print_failure",
                "maintenance": "notify_maintenance",
                "weekly_report": "notify_weekly_report",
            }.get(event_type)
            if event_flag and not cfg.get(event_flag):
                return [{"skipped": True, "reason": f"Event '{event_type}' is disabled"}]

        msg_text = redact_secrets(f"[BoSs Studio] {title}\n{body}")

        # Telegram
        if cfg.get("telegram_enabled"):
            token = self.credentials.get_secret(f"telegram_token:{printer_id}")
            chat_id = (cfg.get("telegram_chat_id") or "").strip()
            if not token or not chat_id:
                err = "Telegram bot token or chat ID is not configured."
                self.storage.record_notification_delivery(printer_id, "telegram", event_key, "failed", 1, err)
                results.append({"channel": "telegram", "ok": False, "error": err})
            else:
                url = f"https://api.telegram.org/bot{token}/sendMessage"
                res = self._deliver_with_retry(
                    printer_id,
                    "telegram",
                    event_key,
                    url,
                    {"chat_id": chat_id, "text": msg_text},
                )
                results.append(res)

        # Discord
        if cfg.get("discord_enabled"):
            webhook = self.credentials.get_secret(f"discord_webhook:{printer_id}")
            if not webhook:
                err = "Discord webhook URL is not configured."
                self.storage.record_notification_delivery(printer_id, "discord", event_key, "failed", 1, err)
                results.append({"channel": "discord", "ok": False, "error": err})
            else:
                res = self._deliver_with_retry(
                    printer_id,
                    "discord",
                    event_key,
                    webhook,
                    {"content": msg_text},
                )
                results.append(res)

        if not results:
            results.append({"skipped": True, "reason": "No notification channels enabled for this printer."})
        return results

    def _deliver_with_retry(
        self,
        printer_id: str,
        channel: str,
        event_key: str,
        url: str,
        payload: Dict[str, Any],
        max_attempts: int = 3,
    ) -> Dict[str, Any]:
        # Dedupe check via storage
        existing = [
            d
            for d in self.storage.list_deliveries(printer_id, limit=100)
            if d["channel"] == channel and d["event_key"] == event_key and d["status"] == "sent"
        ]
        if existing:
            return {"channel": channel, "ok": True, "deduplicated": True}

        last_err = ""
        for attempt in range(1, max_attempts + 1):
            try:
                status, _ = self._http_sender(url, payload)
                if 200 <= status < 300:
                    self.storage.record_notification_delivery(printer_id, channel, event_key, "sent", attempt, "")
                    return {"channel": channel, "ok": True, "attempts": attempt}
                last_err = redact_secrets(f"HTTP {status}")
            except Exception as exc:
                last_err = redact_secrets(str(exc))
            if attempt < max_attempts:
                time.sleep(0.15 * attempt)

        self.storage.record_notification_delivery(printer_id, channel, event_key, "failed", max_attempts, last_err)
        return {"channel": channel, "ok": False, "attempts": max_attempts, "error": last_err}

    # ---------- 4. Post-Print Cooling & Conditional Shutdown Interlocks ----------
    def evaluate_shutdown_interlocks(
        self,
        printer: Dict[str, Any],
        state: PrinterRuntimeState,
        cfg: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Never cut power on a timer alone. Every safety interlock must pass."""
        cfg = cfg or self.storage.get_automation_config(printer["id"])
        reasons: List[str] = []

        if not cfg.get("post_print_shutdown_enabled"):
            reasons.append("Post-print shutdown is disabled (off by default).")
        if not state.connected or state.stale:
            reasons.append("Printer telemetry is stale or disconnected; cannot verify safe state.")
        if state.print_state != "complete":
            reasons.append(f"Verified job completion required (current state: {state.print_state}).")

        # Check fresh safe temperatures
        ext_sensor = next((s for s in state.sensors if s["id"] == "extruder"), None)
        bed_sensor = next((s for s in state.sensors if s["id"] == "heater_bed"), None)
        safe_ext = float(cfg.get("shutdown_safe_extruder_c", 50.0))
        safe_bed = float(cfg.get("shutdown_safe_bed_c", 45.0))
        if ext_sensor is None:
            reasons.append("Extruder temperature reading unavailable.")
        elif float(ext_sensor["actual"]) > safe_ext or float(ext_sensor.get("target") or 0.0) > 0.0:
            reasons.append(f"Extruder not cool/idle ({ext_sensor['actual']}°C > {safe_ext}°C or target > 0).")
        if bed_sensor is None:
            reasons.append("Bed temperature reading unavailable.")
        elif float(bed_sensor["actual"]) > safe_bed or float(bed_sensor.get("target") or 0.0) > 0.0:
            reasons.append(f"Bed not cool/idle ({bed_sensor['actual']}°C > {safe_bed}°C or target > 0).")

        # Check no active/pending queued job
        pending = [
            q
            for q in self.storage.list_queue(printer["id"])
            if q["status"] in ("queued", "ready_for_confirmation", "dispatched")
        ]
        if pending:
            reasons.append("Another queued print is active or pending dispatch.")

        # Check power control capability
        caps = state.capabilities or {}
        dev_name = (cfg.get("shutdown_power_device") or "").strip()
        power_devs = [d.get("device") for d in (caps.get("power_devices") or [])]
        if not caps.get("has_power_control") or not power_devs:
            reasons.append("Printer does not expose a supported Moonraker power control device.")
        elif dev_name and dev_name not in power_devs:
            reasons.append(f"Configured power device '{dev_name}' is not available on printer.")

        return {
            "allowed": len(reasons) == 0,
            "reasons": reasons,
            "power_device": dev_name or (power_devs[0] if power_devs else ""),
            "countdown_s": int(cfg.get("shutdown_countdown_s", 60)),
        }

    def request_shutdown_countdown(self, printer: Dict[str, Any], state: PrinterRuntimeState) -> Dict[str, Any]:
        check = self.evaluate_shutdown_interlocks(printer, state)
        if not check["allowed"]:
            return {"started": False, "interlocks": check}
        expires = time.time() + max(5, int(check["countdown_s"]))
        entry = {
            "printer_id": printer["id"],
            "job_id": state.job_id,
            "power_device": check["power_device"],
            "expires_ts": expires,
            "cancelled": False,
        }
        self._shutdown_countdowns[printer["id"]] = entry
        return {"started": True, "countdown": entry, "interlocks": check}

    def cancel_shutdown_countdown(self, printer_id: str) -> bool:
        entry = self._shutdown_countdowns.pop(printer_id, None)
        return entry is not None

    def get_shutdown_countdown(self, printer_id: str) -> Optional[Dict[str, Any]]:
        entry = self._shutdown_countdowns.get(printer_id)
        if not entry:
            return None
        rem = max(0.0, entry["expires_ts"] - time.time())
        return {**entry, "remaining_s": round(rem, 1)}

    def execute_verified_shutdown(
        self,
        printer: Dict[str, Any],
        state: PrinterRuntimeState,
        base_url: str,
        api_key: Optional[str] = None,
        confirmed: bool = False,
    ) -> Dict[str, Any]:
        cfg = self.storage.get_automation_config(printer["id"])
        if cfg.get("shutdown_require_final_confirm", True) and not confirmed:
            raise ValueError("Final confirmation is required before cutting printer power.")
        check = self.evaluate_shutdown_interlocks(printer, state, cfg)
        if not check["allowed"]:
            raise RuntimeError("Shutdown refused: " + " ".join(check["reasons"]))
        self.client.power_device_action(base_url, check["power_device"], "off", api_key=api_key)
        self._shutdown_countdowns.pop(printer["id"], None)
        return {"shutdown_executed": True, "power_device": check["power_device"]}
