"""Platform credential storage (Windows DPAPI) and secret redaction utilities."""
from __future__ import annotations

import base64
import ctypes
import ctypes.wintypes
import json
import os
import re
import threading
import uuid
from pathlib import Path
from typing import Optional

_SECRET_PATTERNS = [
    # Telegram Bot API tokens: 123456789:ABCdef...
    (re.compile(r"\b\d{6,15}:[A-Za-z0-9_-]{20,}\b"), "[REDACTED_TELEGRAM_TOKEN]"),
    # Discord webhook URLs
    (re.compile(r"https?://(?:ptb\.|canary\.)?discord(?:app)?\.com/api/webhooks/[^\s\"']+"), "[REDACTED_DISCORD_WEBHOOK]"),
    # Bearer / API key query params or headers
    (re.compile(r"(?i)(authorization\s*:\s*bearer\s+)[^\s\"']+"), r"\1[REDACTED_TOKEN]"),
    (re.compile(r"(?i)(x-api-key\s*:\s*)[^\s\"']+"), r"\1[REDACTED_KEY]"),
    (re.compile(r"(?i)([?&](?:token|api_key|key|secret)=)[^&\s\"']+"), r"\1[REDACTED]"),
    # Google AI / generic long API keys
    (re.compile(r"\bAIza[0-9A-Za-z_-]{20,}\b"), "[REDACTED_API_KEY]"),
]


def redact_secrets(text: str) -> str:
    """Scrub tokens, webhook URLs, and API keys before logging or exporting."""
    if not text:
        return ""
    out = str(text)
    for pat, repl in _SECRET_PATTERNS:
        out = pat.sub(repl, out)
    return out


class _DATA_BLOB(ctypes.Structure):
    _fields_ = [
        ("cbData", ctypes.wintypes.DWORD),
        ("pbData", ctypes.POINTER(ctypes.c_char)),
    ]


def _dpapi_protect(raw: bytes) -> bytes:
    if os.name != "nt":
        return b"PLAIN:" + base64.b64encode(raw)
    crypt32 = ctypes.windll.crypt32
    kernel32 = ctypes.windll.kernel32
    buf = ctypes.create_string_buffer(raw, len(raw))
    blob_in = _DATA_BLOB(len(raw), buf)
    blob_out = _DATA_BLOB()
    # CRYPTPROTECT_UI_FORBIDDEN = 0x1
    if not crypt32.CryptProtectData(
        ctypes.byref(blob_in),
        "BoSsStudioCredential",
        None,
        None,
        None,
        0x1,
        ctypes.byref(blob_out),
    ):
        raise OSError("Windows DPAPI CryptProtectData failed")
    try:
        return b"DPAPI:" + base64.b64encode(ctypes.string_at(blob_out.pbData, blob_out.cbData))
    finally:
        kernel32.LocalFree(blob_out.pbData)


def _dpapi_unprotect(stored: bytes) -> bytes:
    if stored.startswith(b"PLAIN:"):
        return base64.b64decode(stored[6:])
    if not stored.startswith(b"DPAPI:") or os.name != "nt":
        raise ValueError("Unsupported credential envelope")
    raw = base64.b64decode(stored[6:])
    crypt32 = ctypes.windll.crypt32
    kernel32 = ctypes.windll.kernel32
    buf = ctypes.create_string_buffer(raw, len(raw))
    blob_in = _DATA_BLOB(len(raw), buf)
    blob_out = _DATA_BLOB()
    if not crypt32.CryptUnprotectData(
        ctypes.byref(blob_in),
        None,
        None,
        None,
        None,
        0x1,
        ctypes.byref(blob_out),
    ):
        raise OSError("Windows DPAPI CryptUnprotectData failed")
    try:
        return ctypes.string_at(blob_out.pbData, blob_out.cbData)
    finally:
        kernel32.LocalFree(blob_out.pbData)


class CredentialStore:
    """Per-user encrypted secret vault using Windows DPAPI."""

    def __init__(self, vault_path: Optional[Path] = None):
        if vault_path is None:
            appdata = os.environ.get("APPDATA") or str(Path.home())
            vault_path = Path(appdata) / "BoSsStudio" / "credentials.vault.json"
        self.vault_path = Path(vault_path)
        self.vault_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()

    def _load(self) -> dict:
        if not self.vault_path.exists():
            return {}
        try:
            return json.loads(self.vault_path.read_text(encoding="utf-8"))
        except Exception:
            return {}

    def _save(self, data: dict) -> None:
        tmp = self.vault_path.parent / f"{self.vault_path.name}.{uuid.uuid4().hex}.tmp"
        tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
        os.replace(tmp, self.vault_path)

    def set_secret(self, ref: str, value: str) -> None:
        with self._lock:
            data = self._load()
            if not value:
                data.pop(ref, None)
            else:
                protected = _dpapi_protect(value.encode("utf-8")).decode("ascii")
                data[ref] = protected
            self._save(data)

    def get_secret(self, ref: str) -> Optional[str]:
        with self._lock:
            data = self._load()
            blob = data.get(ref)
        if not blob:
            return None
        try:
            return _dpapi_unprotect(blob.encode("ascii")).decode("utf-8")
        except Exception:
            return None

    def has_secret(self, ref: str) -> bool:
        with self._lock:
            return bool(self._load().get(ref))

    def delete_secret(self, ref: str) -> None:
        with self._lock:
            data = self._load()
            if ref in data:
                del data[ref]
                self._save(data)
