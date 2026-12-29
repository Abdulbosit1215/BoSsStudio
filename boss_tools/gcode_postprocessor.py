"""BoSs Studio G-code Post-Processor Suite.

Works standalone or directly inside BoSs Studio -> Process -> Others -> Post-processing Scripts:
  python C:/Users/Abdulbosit/Documents/BoSsStudio/boss_tools/gcode_postprocessor.py --qidi-box-purge-scale 0.70 --carbon-diamond-plate

Features:
  1. QIDI Box Smart Purge Reducer (--qidi-box-purge-scale): Scales FLUSH_START..FLUSH_END extrusions to save filament & time.
  2. Carbon / Diamond Plate Guard (--carbon-diamond-plate): Caps bed temp <= 85C, caps layer-1 speed, disables layer-1 fan.
  3. Interlocking Brick-Layer Z-Shift (--brick-layers): Shifts alternate internal perimeters by +0.5*layer_height for stronger Z-bonding.
  4. Klipper Pressure Advance Injector (--pressure-advance): Injects SET_PRESSURE_ADVANCE right after PRINT_START.
"""

from __future__ import annotations

import argparse
import re
from pathlib import Path

RE_E = re.compile(r"(?<=E)(-?\d+(?:\.\d+)?)")
RE_F = re.compile(r"(?<=F)(\d+(?:\.\d+)?)")
RE_Z = re.compile(r"(?<=Z)(-?\d+(?:\.\d+)?)")
RE_BED = re.compile(r"^(M140|M190)\s+S(\d+(?:\.\d+)?)")


def process_gcode(
    gcode_path: str | Path,
    output_path: str | Path | None = None,
    qidi_box_purge_scale: float = 1.0,
    carbon_diamond_plate: bool = False,
    brick_layers: bool = False,
    pressure_advance: float | None = None,
) -> dict[str, object]:
    src = Path(gcode_path)
    dst = Path(output_path) if output_path else src
    lines = src.read_text(encoding="utf-8", errors="ignore").splitlines()

    in_flush = False
    layer_idx = 0
    in_inner_wall = False
    current_z = 0.0
    layer_height = 0.20
    stats = {
        "purge_lines_scaled": 0,
        "bed_temps_clamped": 0,
        "layer1_moves_capped": 0,
        "brick_z_shifts": 0,
        "pa_injected": False,
    }

    out: list[str] = [
        "; Post-processed by BoSs Studio G-code Post-Processor",
    ]

    for line in lines:
        stripped = line.strip()

        if stripped.startswith("; FLUSH_START"):
            in_flush = True
        elif stripped.startswith("; FLUSH_END"):
            in_flush = False

        if stripped.startswith(";LAYER_CHANGE") or stripped.startswith("; layer_num"):
            layer_idx += 1
        if ";TYPE:Inner wall" in stripped or "; FEATURE: Inner wall" in stripped:
            in_inner_wall = True
        elif stripped.startswith(";TYPE:") or stripped.startswith("; FEATURE:"):
            in_inner_wall = False

        # Track layer height from Z moves
        if stripped.startswith(("G0 ", "G1 ")) and "Z" in stripped:
            mz = RE_Z.search(stripped)
            if mz:
                new_z = float(mz.group(1))
                if 0.04 <= (new_z - current_z) <= 0.60:
                    layer_height = new_z - current_z
                current_z = new_z

        # 1. Inject Klipper Pressure Advance after PRINT_START
        if pressure_advance is not None and not stats["pa_injected"] and stripped.startswith("PRINT_START"):
            out.append(line)
            out.append(f"SET_PRESSURE_ADVANCE ADVANCE={pressure_advance:.4f} ; BoSs Studio PA")
            stats["pa_injected"] = True
            continue

        # 2. QIDI Box Purge / Flush Reducer
        if in_flush and qidi_box_purge_scale < 0.999 and stripped.startswith("G1 ") and "E" in stripped:
            def _scale_e(m: re.Match[str]) -> str:
                val = float(m.group(1))
                return f"{val * qidi_box_purge_scale:.4f}" if val > 0 else m.group(1)

            new_line = RE_E.sub(_scale_e, line)
            if new_line != line:
                stats["purge_lines_scaled"] += 1
                line = new_line

        # 3. Carbon / Diamond Plate Protection (<= 85C bed, <= 25mm/s layer 1, fan off layer 1)
        if carbon_diamond_plate:
            mb = RE_BED.match(stripped)
            if mb and float(mb.group(2)) > 85.0:
                line = f"{mb.group(1)} S85 ; BoSs Studio clamped for Carbon/Diamond plate"
                stats["bed_temps_clamped"] += 1
            if "PRINT_START" in stripped and "BED=" in stripped:
                line = re.sub(
                    r"BED=(\d+(?:\.\d+)?)",
                    lambda m: f"BED={min(85, int(float(m.group(1))))}",
                    line,
                )
            if layer_idx == 1:
                if stripped.startswith("M106 ") and "S0" not in stripped:
                    line = "M106 S0 ; BoSs Studio layer-1 cooling off for pattern transfer"
                elif stripped.startswith("G1 ") and "E" in stripped and "F" in stripped:
                    def _cap_f(m: re.Match[str]) -> str:
                        val = float(m.group(1))
                        if val > 1500.0:
                            stats["layer1_moves_capped"] += 1
                            return "1500"
                        return m.group(1)
                    line = RE_F.sub(_cap_f, line)

        # 4. Brick-Layer Z-Interlocking on inner walls (layers >= 3)
        if brick_layers and layer_idx >= 3 and in_inner_wall and stripped.startswith("G1 ") and "X" in stripped and "Y" in stripped and "E" in stripped and "Z" not in stripped:
            brick_z = current_z + (0.5 * layer_height)
            line = f"{line} Z{brick_z:.3f}"
            stats["brick_z_shifts"] += 1

        out.append(line)

    dst.write_text("\n".join(out) + "\n", encoding="utf-8")
    return {"output": str(dst), **stats}


def main() -> None:
    parser = argparse.ArgumentParser(description="BoSs Studio G-code Post-Processor")
    parser.add_argument("gcode", help="Input .gcode file (edited in-place unless -o is set)")
    parser.add_argument("-o", "--output", default=None)
    parser.add_argument("--qidi-box-purge-scale", type=float, default=1.0, help="Scale factor for QIDI Box flush (e.g. 0.70)")
    parser.add_argument("--carbon-diamond-plate", action="store_true", help="Protect PEO Diamond / PET Carbon plate")
    parser.add_argument("--brick-layers", action="store_true", help="Enable Z-interlocking brick-layer inner walls")
    parser.add_argument("--pressure-advance", type=float, default=None, help="Inject Klipper PA value")
    args = parser.parse_args()

    res = process_gcode(
        args.gcode,
        args.output,
        args.qidi_box_purge_scale,
        args.carbon_diamond_plate,
        args.brick_layers,
        args.pressure_advance,
    )
    print(res)


if __name__ == "__main__":
    main()
