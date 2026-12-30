"""BoSs Studio Print Cost Estimator & Filament Spool Tracker.

Parses sliced .gcode files to calculate exact filament usage, estimated print duration,
filament cost + QIDI Q2 electricity cost, and tracks remaining filament grams across
your spool inventory (including QIDI Box slots 1-4).
"""

from __future__ import annotations

import argparse
import json
import re
from pathlib import Path
from typing import Any

DEFAULT_SPOOL_DB = Path.home() / ".boss_studio_spools.json"

PRINTER_AVG_WATTS = {
    "PLA": 180.0,
    "PETG": 220.0,
    "TPU": 180.0,
    "ABS": 320.0,
    "ASA": 320.0,
    "PA": 350.0,
}


def _parse_duration_hours(text: str) -> float:
    m = re.search(r"estimated printing time.*?=\s*(.+)", text, re.IGNORECASE)
    if not m:
        return 0.0
    raw = m.group(1)
    hrs = 0.0
    for val, unit in re.findall(r"(\d+)\s*([dhms])", raw):
        v = float(val)
        if unit == "d":
            hrs += v * 24.0
        elif unit == "h":
            hrs += v
        elif unit == "m":
            hrs += v / 60.0
        elif unit == "s":
            hrs += v / 3600.0
    return hrs


def estimate_gcode_cost(
    gcode_path: str | Path,
    filament_type: str = "PLA",
    spool_price_usd_per_kg: float = 18.0,
    kwh_price_usd: float = 0.12,
    markup_multiplier: float = 1.0,
) -> dict[str, Any]:
    path = Path(gcode_path)
    if not path.exists():
        raise FileNotFoundError(f"G-code not found: {gcode_path}")

    raw = path.read_text(encoding="utf-8", errors="ignore")
    # Slic3r/QIDIStudio puts metadata in header & footer
    chunk = raw[:20000] + "\n" + raw[-30000:]

    grams = 0.0
    mg = re.search(r"total filament used \[g\]\s*=\s*([\d.,\s]+)", chunk, re.IGNORECASE)
    if not mg:
        mg = re.search(r"filament used \[g\]\s*=\s*([\d.,\s]+)", chunk, re.IGNORECASE)
    if mg:
        nums = [float(x) for x in re.findall(r"\d+(?:\.\d+)?", mg.group(1))]
        grams = sum(nums)

    hours = _parse_duration_hours(chunk)
    fil_key = filament_type.strip().upper()
    avg_watts = PRINTER_AVG_WATTS.get(fil_key, 200.0)

    filament_cost = (grams / 1000.0) * spool_price_usd_per_kg
    electricity_kwh = (avg_watts / 1000.0) * hours
    electricity_cost = electricity_kwh * kwh_price_usd
    base_cost = filament_cost + electricity_cost

    return {
        "file": str(path),
        "filament_type": fil_key,
        "filament_grams": round(grams, 2),
        "estimated_hours": round(hours, 2),
        "filament_cost_usd": round(filament_cost, 3),
        "electricity_kwh": round(electricity_kwh, 3),
        "electricity_cost_usd": round(electricity_cost, 3),
        "total_cost_usd": round(base_cost, 2),
        "suggested_quote_usd": round(base_cost * markup_multiplier, 2),
    }


def load_spools(db_path: Path = DEFAULT_SPOOL_DB) -> list[dict[str, Any]]:
    if not db_path.exists():
        return []
    return json.loads(db_path.read_text(encoding="utf-8"))


def save_spools(spools: list[dict[str, Any]], db_path: Path = DEFAULT_SPOOL_DB) -> None:
    db_path.write_text(json.dumps(spools, indent=2), encoding="utf-8")


def main() -> None:
    parser = argparse.ArgumentParser(description="BoSs Studio Print Cost Estimator")
    parser.add_argument("gcode", help="Path to sliced .gcode file")
    parser.add_argument("--filament", default="PLA")
    parser.add_argument("--price-kg", type=float, default=18.0)
    parser.add_argument("--kwh-price", type=float, default=0.12)
    parser.add_argument("--markup", type=float, default=1.0)
    args = parser.parse_args()
    print(json.dumps(estimate_gcode_cost(args.gcode, args.filament, args.price_kg, args.kwh_price, args.markup), indent=2))


if __name__ == "__main__":
    main()
