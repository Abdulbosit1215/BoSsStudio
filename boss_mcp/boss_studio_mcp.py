"""BoSs Studio MCP Server — Full AI Integration for QIDI Q2 Combo, QIDI Box & BoSs Power Tools.

Exposes 11 MCP tools so any AI assistant can:
  - Monitor & control your QIDI Q2 Combo and QIDI Box over local LAN (no cloud login needed)
  - Analyze .3mf / .gcode print setups against PEO Diamond / PET Carbon / Textured PEI plates
  - Inspect & auto-orient 3D STL meshes for minimal supports & maximum bed contact
  - Generate QIDI Q2 calibration tests (PA, First-Layer Plate, Temp Tower, VFA Speed)
  - Post-process G-code (QIDI Box purge reduction, Carbon/Diamond guard, Brick-Layer Z-interlock)
  - Run nonlinear / non-planar slicing (Conical 60-85deg support-free overhangs & Sine-Wave Z-interlock)
  - Batch slice folders of .stl / .3mf models automatically
"""

from __future__ import annotations

import os
import re
import sys
import zipfile
from pathlib import Path
from typing import Any

import httpx
from mcp.server.fastmcp import FastMCP

# Allow importing sibling boss_tools modules
ROOT_DIR = Path(__file__).resolve().parent.parent
TOOLS_DIR = ROOT_DIR / "boss_tools"
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

from batch_slicer import batch_slice_folder
from calibration_wizard import (
    generate_first_layer_plate_test,
    generate_pressure_advance,
    generate_retraction_tower,
    generate_temp_tower,
    generate_tolerance_test,
    generate_vfa_speed_tower,
)
from gcode_postprocessor import process_gcode
from mesh_tools import analyze_stl, auto_orient_stl
from nonplanar_slicer import conical_prewarp_stl, conical_unwarp_gcode, wave_interlock_gcode
from print_cost_tracker import estimate_gcode_cost
from tailscale_helper import discover_tailscale_printers

mcp = FastMCP("BoSs Studio")

DEFAULT_PRINTER_IP = os.environ.get("QIDI_Q2_IP", "").strip()
DEFAULT_MOONRAKER_PORT = int(os.environ.get("QIDI_MOONRAKER_PORT", "7125"))

BED_PLATE_RULES: dict[str, dict[str, Any]] = {
    "peo_diamond": {
        "name": "PEO Diamond Effect Plate",
        "max_safe_bed_temp_c": 85,
        "recommended_filaments": ["PLA", "PLA+", "SILK PLA", "PETG", "TPU"],
        "first_layer_speed_mm_s": 25,
        "notes": [
            "Keep bed <= 85C to protect the PEO diamond transfer film.",
            "Clean with warm water + mild dish soap (avoid acetone; wipe IPA lightly).",
            "Use 20-30 mm/s first-layer speed for crisp diamond pattern transfer.",
        ],
    },
    "pet_carbon": {
        "name": "PET Carbon Fiber Plate",
        "max_safe_bed_temp_c": 85,
        "recommended_filaments": ["PLA", "PLA+", "PETG", "TPU"],
        "first_layer_speed_mm_s": 25,
        "notes": [
            "Keep bed <= 85C to prevent PET carbon film delamination.",
            "PLA ~60C, PETG ~75-80C works best for clean carbon weave transfer.",
            "Avoid ABS/ASA (>95C bed) on PET carbon film; switch to Textured PEI or High Temp Plate.",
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


def _moonraker_url(printer_ip: str, path: str) -> str:
    ip = (printer_ip or DEFAULT_PRINTER_IP).strip()
    if not ip:
        raise ValueError("printer_ip is required (or set QIDI_Q2_IP environment variable).")
    if ip.startswith("http://") or ip.startswith("https://"):
        base = ip.rstrip("/")
    elif ":" in ip:
        base = f"http://{ip}"
    else:
        base = f"http://{ip}:{DEFAULT_MOONRAKER_PORT}"
    return f"{base}{path}"


@mcp.tool()
async def qidi_q2_status(printer_ip: str = "") -> dict[str, Any]:
    """Read live QIDI Q2 Combo status, temperatures, print progress, and QIDI Box variables directly over LAN."""
    query = (
        "/printer/objects/query?"
        "extruder&heater_bed&heater_generic%20chamber&print_stats&virtual_sdcard&save_variables&toolhead"
    )
    async with httpx.AsyncClient(timeout=6.0) as client:
        resp = await client.get(_moonraker_url(printer_ip, query))
        resp.raise_for_status()
        data = resp.json().get("result", {}).get("status", {})

    variables = data.get("save_variables", {}).get("variables", {})
    box_vars = {k: v for k, v in variables.items() if "box" in k.lower() or k.startswith("value_t")}
    return {
        "printer_state": data.get("print_stats", {}).get("state"),
        "filename": data.get("print_stats", {}).get("filename"),
        "progress_pct": round((data.get("virtual_sdcard", {}).get("progress") or 0.0) * 100, 1),
        "extruder": {
            "temp": data.get("extruder", {}).get("temperature"),
            "target": data.get("extruder", {}).get("target"),
        },
        "heater_bed": {
            "temp": data.get("heater_bed", {}).get("temperature"),
            "target": data.get("heater_bed", {}).get("target"),
        },
        "chamber": {
            "temp": data.get("heater_generic chamber", {}).get("temperature"),
            "target": data.get("heater_generic chamber", {}).get("target"),
        },
        "qidi_box_variables": box_vars,
    }


@mcp.tool()
async def qidi_box_control(
    action: str,
    slot: int = 0,
    printer_ip: str = "",
    tool_index: int = 0,
    dry_temp_c: int = 55,
    dry_hours: int = 4,
    dry_rotate: bool = True,
) -> dict[str, Any]:
    """Control your QIDI Box directly over LAN without QIDI cloud login.

    Actions: enable_box, disable_box, map_slot, load, unload, eject, read_rfid, start_drying, stop_drying.
    """
    act = action.strip().lower()
    if act == "enable_box":
        gcode = "SAVE_VARIABLE VARIABLE=enable_box VALUE=1"
    elif act == "disable_box":
        gcode = "SAVE_VARIABLE VARIABLE=enable_box VALUE=0"
    elif act == "map_slot":
        gcode = f"SAVE_VARIABLE VARIABLE=value_t{tool_index} VALUE=\"'slot{slot}'\""
    elif act == "load":
        gcode = f"LOAD_FILAMENT_CONTROL SLOT={slot}"
    elif act == "unload":
        gcode = f"UNLOAD_FILAMENT_CONTROL SLOT={slot}"
    elif act == "eject":
        gcode = f"EJECT_FILAMENT_CONTROL SLOT={slot}"
    elif act == "read_rfid":
        gcode = f"READ_RFID SLOT={slot}"
    elif act == "start_drying":
        rot = 1 if dry_rotate else 0
        gcode = (
            f"SAVE_VARIABLE VARIABLE=BOX_DRYING_ROLL_ENABLE VALUE={rot}\n"
            f"BOX_START_DRYING BOX={slot} TIME={dry_hours} TEMP={dry_temp_c}"
        )
    elif act == "stop_drying":
        gcode = f"BOX_STOP_DRYING BOX={slot}"
    else:
        raise ValueError(f"Unsupported action '{action}'.")

    async with httpx.AsyncClient(timeout=10.0) as client:
        resp = await client.post(
            _moonraker_url(printer_ip, "/printer/gcode/script"),
            json={"script": gcode},
        )
        resp.raise_for_status()
        return {"ok": True, "action": act, "gcode_sent": gcode, "response": resp.json()}


@mcp.tool()
def analyze_print_setup(
    file_path: str,
    bed_plate: str = "pet_carbon",
    filament_type: str = "PLA",
) -> dict[str, Any]:
    """Analyze a sliced .gcode or .3mf project file for QIDI Q2 Combo + QIDI Box + custom bed plate issues."""
    path = Path(file_path)
    if not path.exists():
        raise FileNotFoundError(f"File not found: {file_path}")

    plate_key = bed_plate.strip().lower()
    plate = BED_PLATE_RULES.get(plate_key, BED_PLATE_RULES["textured_pei"])
    fil = filament_type.strip().upper()

    warnings: list[str] = []
    recommendations: list[str] = list(plate["notes"])
    extracted: dict[str, Any] = {}

    text_to_scan = ""
    if path.suffix.lower() == ".gcode":
        raw = path.read_text(encoding="utf-8", errors="ignore")
        text_to_scan = raw[:25000] + "\n" + raw[-25000:]
    elif path.suffix.lower() == ".3mf":
        with zipfile.ZipFile(path, "r") as zf:
            names = zf.namelist()
            extracted["archive_entries"] = len(names)
            for candidate in ("Metadata/project_settings.config", "Metadata/slice_info.config"):
                if candidate in names:
                    text_to_scan += "\n" + zf.read(candidate).decode("utf-8", errors="ignore")

    def _find_num(pattern: str) -> float | None:
        m = re.search(pattern, text_to_scan)
        return float(m.group(1)) if m else None

    bed_temp = _find_num(r"(?:bed_temperature_initial_layer|effect_plate_temp_initial_layer|M140 S|M190 S)\s*[:=\"]*\s*(\d+(?:\.\d+)?)")
    nozzle_temp = _find_num(r"(?:nozzle_temperature_initial_layer|M104 S|M109 S)\s*[:=\"]*\s*(\d+(?:\.\d+)?)")
    first_layer_speed = _find_num(r"initial_layer_speed\s*[:=\"]*\s*(\d+(?:\.\d+)?)")
    layer_height = _find_num(r"layer_height\s*[:=\"]*\s*(\d+(?:\.\d+)?)")

    extracted.update({
        "detected_bed_temp_c": bed_temp,
        "detected_nozzle_temp_c": nozzle_temp,
        "detected_first_layer_speed": first_layer_speed,
        "detected_layer_height_mm": layer_height,
    })

    if fil not in plate["recommended_filaments"]:
        warnings.append(
            f"{fil} is not recommended on {plate['name']} (best for {', '.join(plate['recommended_filaments'])})."
        )
    if bed_temp is not None and bed_temp > plate["max_safe_bed_temp_c"]:
        warnings.append(
            f"Bed temperature ({bed_temp}C) exceeds safe limit ({plate['max_safe_bed_temp_c']}C) for {plate['name']}."
        )
    if first_layer_speed is not None and first_layer_speed > plate["first_layer_speed_mm_s"] + 15:
        warnings.append(
            f"First layer speed ({first_layer_speed} mm/s) is fast for {plate['name']}; "
            f"slowing to ~{plate['first_layer_speed_mm_s']} mm/s improves adhesion & pattern transfer."
        )

    return {
        "file": str(path),
        "bed_plate": plate["name"],
        "filament": fil,
        "extracted_settings": extracted,
        "warnings": warnings,
        "recommendations": recommendations,
    }


@mcp.tool()
def analyze_stl_mesh(stl_path: str, filament: str = "PLA", infill_ratio: float = 0.20) -> dict[str, Any]:
    """Inspect a 3D STL file for QIDI Q2 fit, volume/weight, bed contact area, overhangs, and degenerate geometry."""
    return analyze_stl(stl_path, filament=filament, infill_ratio=infill_ratio)


@mcp.tool()
def auto_orient_model(stl_path: str, output_stl_path: str) -> dict[str, Any]:
    """Automatically orient an STL to minimize overhangs and maximize flat bed adhesion, centered on QIDI Q2."""
    return auto_orient_stl(stl_path, output_stl_path)


@mcp.tool()
def generate_calibration_test(
    test_type: str,
    output_gcode_path: str,
    nozzle_temp: int = 215,
    bed_temp: int = 60,
    plate: str = "pet_carbon",
    box_slot: int | None = None,
) -> dict[str, str]:
    """Generate ready-to-print QIDI Q2 calibration G-code (pressure_advance, first_layer, temp_tower, vfa_speed, retraction, tolerance)."""
    t = test_type.strip().lower()
    if t == "pressure_advance":
        out = generate_pressure_advance(output_gcode_path, nozzle_temp, bed_temp, box_slot=box_slot)
    elif t == "first_layer":
        out = generate_first_layer_plate_test(output_gcode_path, plate=plate, nozzle_temp=nozzle_temp, bed_temp=bed_temp, box_slot=box_slot)
    elif t == "temp_tower":
        out = generate_temp_tower(output_gcode_path, bed_temp=bed_temp, box_slot=box_slot)
    elif t == "vfa_speed":
        out = generate_vfa_speed_tower(output_gcode_path, nozzle_temp, bed_temp, box_slot=box_slot)
    elif t == "retraction":
        out = generate_retraction_tower(output_gcode_path, nozzle_temp, bed_temp, box_slot=box_slot)
    elif t == "tolerance":
        out = generate_tolerance_test(output_gcode_path, nozzle_temp, bed_temp, box_slot=box_slot)
    else:
        raise ValueError("test_type must be one of: pressure_advance, first_layer, temp_tower, vfa_speed, retraction, tolerance")
    return {"test_type": t, "output_gcode": str(out)}


@mcp.tool()
def postprocess_gcode(
    gcode_path: str,
    output_path: str = "",
    qidi_box_purge_scale: float = 1.0,
    carbon_diamond_plate: bool = False,
    brick_layers: bool = False,
    pressure_advance: float | None = None,
) -> dict[str, Any]:
    """Apply BoSs Studio G-code optimizations (QIDI Box purge reduction, Carbon/Diamond guard, Brick-Layers, PA)."""
    return process_gcode(
        gcode_path,
        output_path or None,
        qidi_box_purge_scale=qidi_box_purge_scale,
        carbon_diamond_plate=carbon_diamond_plate,
        brick_layers=brick_layers,
        pressure_advance=pressure_advance,
    )


@mcp.tool()
def nonlinear_conical_prewarp(stl_path: str, output_stl_path: str, cone_angle_deg: float = 16.0) -> dict[str, Any]:
    """Pre-warp an STL conically for support-free nonlinear overhang slicing (nozzle-safe <= 18 deg)."""
    return conical_prewarp_stl(stl_path, output_stl_path, cone_angle_deg=cone_angle_deg)


@mcp.tool()
def nonlinear_conical_unwarp(gcode_path: str, output_gcode_path: str, cone_angle_deg: float = 16.0) -> dict[str, Any]:
    """Inverse un-warp sliced conical G-code into smooth 3D nonlinear toolpaths with 3D extrusion compensation."""
    return conical_unwarp_gcode(gcode_path, output_gcode_path, cone_angle_deg=cone_angle_deg)


@mcp.tool()
def nonlinear_wave_interlock(
    gcode_path: str,
    output_gcode_path: str,
    amplitude_mm: float = 0.25,
    wavelength_mm: float = 12.0,
) -> dict[str, Any]:
    """Modulate G-code layers along a nozzle-safe 3D sine wave to eliminate flat shear planes & boost Z strength."""
    return wave_interlock_gcode(gcode_path, output_gcode_path, amplitude_mm=amplitude_mm, wavelength_mm=wavelength_mm)


@mcp.tool()
def batch_slice_models(input_dir: str, output_dir: str, filament: str = "PLA", dry_run: bool = False) -> dict[str, Any]:
    """Batch-analyze and slice an entire folder of .stl / .3mf models using BoSs Studio CLI."""
    return batch_slice_folder(input_dir, output_dir, filament=filament, dry_run=dry_run)


@mcp.tool()
def tailscale_find_printers(moonraker_port: int = 7125) -> dict[str, Any]:
    """Auto-discover your QIDI Q2 Combo and other Klipper printers across your Tailscale Tailnet."""
    return discover_tailscale_printers(moonraker_port=moonraker_port)


@mcp.tool()
async def remote_upload_and_print(
    gcode_path: str,
    printer_ip: str = "",
    start_print: bool = True,
    qidi_box_slot: int | None = None,
) -> dict[str, Any]:
    """Upload a sliced .gcode directly to your QIDI Q2 over Tailscale or LAN and optionally start printing."""
    path = Path(gcode_path)
    if not path.exists():
        raise FileNotFoundError(f"G-code not found: {gcode_path}")

    async with httpx.AsyncClient(timeout=120.0) as client:
        if qidi_box_slot is not None:
            script = (
                f"SAVE_VARIABLE VARIABLE=enable_box VALUE=1\n"
                f"SAVE_VARIABLE VARIABLE=value_t0 VALUE=\"'slot{qidi_box_slot}'\""
            )
            r_box = await client.post(
                _moonraker_url(printer_ip, "/printer/gcode/script"),
                json={"script": script},
            )
            r_box.raise_for_status()

        with path.open("rb") as fh:
            files = {"file": (path.name, fh, "application/octet-stream")}
            data = {"root": "gcodes", "print": "true" if start_print else "false"}
            resp = await client.post(_moonraker_url(printer_ip, "/server/files/upload"), files=files, data=data)
            resp.raise_for_status()
            return {
                "ok": True,
                "uploaded_file": path.name,
                "started_print": start_print,
                "qidi_box_slot": qidi_box_slot,
                "moonraker_response": resp.json(),
            }


@mcp.tool()
def estimate_print_cost(
    gcode_path: str,
    filament_type: str = "PLA",
    spool_price_usd_per_kg: float = 18.0,
    kwh_price_usd: float = 0.12,
    markup_multiplier: float = 1.0,
) -> dict[str, Any]:
    """Calculate exact filament grams, print duration, filament + QIDI Q2 electricity cost, and quote price."""
    return estimate_gcode_cost(gcode_path, filament_type, spool_price_usd_per_kg, kwh_price_usd, markup_multiplier)


if __name__ == "__main__":
    mcp.run()
