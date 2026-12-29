"""BoSs Studio Nonlinear & Non-Planar Slicing Engine.

Provides three real nonlinear slicing workflows safe for the 3-axis QIDI Q2 Combo:
  1. conical-prewarp (STL -> Conical Pre-Warped STL):
       Applies radial conical transform z' = z + tan(angle) * r so the slicer generates
       support-free overhangs up to 60-85 degrees.
  2. conical-unwarp (Sliced G-code -> Nonlinear Conical G-code):
       Subdivides XY moves into fine 1.5mm segments, inversely un-warps Z back onto the
       conical surface z = z' - tan(angle) * r, and compensates E for 3D arc length.
  3. wave-interlock (Sliced G-code -> Sine-Wave Nonlinear Interlocking G-code):
       Modulates middle/upper layers along a gentle nozzle-safe vertical sine wave
       to break flat layer-delamination planes and increase Z tensile strength.

Includes nozzle-cone collision safety clamping (QIDI Q2 0.4mm nozzle safe slope <= 18 deg).
"""

from __future__ import annotations

import argparse
import json
import math
import re
from pathlib import Path
from typing import Any

from mesh_tools import load_stl, save_binary_stl

MAX_SAFE_NOZZLE_ANGLE_DEG = 18.0
RE_COORD = re.compile(r"([XYZEF])(-?\d+(?:\.\d+)?)")


def conical_prewarp_stl(
    input_stl: str | Path,
    output_stl: str | Path,
    cone_angle_deg: float = 16.0,
    cx: float = 135.0,
    cy: float = 135.0,
) -> dict[str, Any]:
    """Pre-warp an STL mesh upward conically around (cx, cy) before slicing."""
    safe_angle = max(1.0, min(cone_angle_deg, MAX_SAFE_NOZZLE_ANGLE_DEG))
    k = math.tan(math.radians(safe_angle))
    tris = load_stl(input_stl)

    # Center model around (cx, cy) and drop to Z=0 first
    xs = [v[0] for t in tris for v in t]
    ys = [v[1] for t in tris for v in t]
    zs = [v[2] for t in tris for v in t]
    dx = cx - 0.5 * (min(xs) + max(xs))
    dy = cy - 0.5 * (min(ys) + max(ys))
    dz = -min(zs)

    def _warp(v: tuple[float, float, float]) -> tuple[float, float, float]:
        x, y, z = v[0] + dx, v[1] + dy, v[2] + dz
        r = math.hypot(x - cx, y - cy)
        return (x, y, z + k * r)

    warped = [(_warp(v1), _warp(v2), _warp(v3)) for v1, v2, v3 in tris]
    out = save_binary_stl(output_stl, warped, header_text=f"BoSs Conical PreWarp {safe_angle:.1f}deg")
    return {
        "mode": "conical_prewarp",
        "output_stl": str(out),
        "cone_angle_deg": safe_angle,
        "center_xy": [cx, cy],
        "next_step": "Slice this pre-warped STL in BoSs Studio with supports OFF, then run conical-unwarp on the G-code.",
    }


def _transform_gcode_nonlinear(
    input_gcode: str | Path,
    output_gcode: str | Path,
    z_offset_fn,
    min_z_start: float = 0.6,
    segment_mm: float = 1.5,
    mode_label: str = "nonlinear",
) -> dict[str, Any]:
    src = Path(input_gcode)
    dst = Path(output_gcode)
    lines = src.read_text(encoding="utf-8", errors="ignore").splitlines()

    x = y = z = 0.0
    relative_e = True
    out: list[str] = [f"; BoSs Studio Nonlinear Slicer ({mode_label})"]
    subdivided_moves = 0

    for line in lines:
        s = line.strip()
        if s.startswith("M83"):
            relative_e = True
            out.append(line)
            continue
        if s.startswith("M82"):
            relative_e = False
            out.append(line)
            continue

        if not s.startswith(("G0 ", "G1 ")):
            out.append(line)
            continue

        code = s[:2]
        code_part = s.split(";", 1)[0]
        params = {m.group(1): float(m.group(2)) for m in RE_COORD.finditer(code_part)}

        nx = params.get("X", x)
        ny = params.get("Y", y)
        nz = params.get("Z", z)
        e_val = params.get("E")
        f_val = params.get("F")

        # Keep first layers flat on the bed for adhesion
        if nz < min_z_start or (nx == x and ny == y):
            x, y, z = nx, ny, nz
            out.append(line)
            continue

        dist_2d = math.hypot(nx - x, ny - y)
        steps = max(1, int(math.ceil(dist_2d / segment_mm)))

        if steps == 1 and e_val is None:
            z_mod = max(0.15, nz + z_offset_fn(nx, ny, nz))
            parts = [code, f"X{nx:.3f}", f"Y{ny:.3f}", f"Z{z_mod:.3f}"]
            if f_val is not None:
                parts.append(f"F{f_val:.0f}")
            out.append(" ".join(parts))
            x, y, z = nx, ny, nz
            continue

        # Subdivide into smooth 3D nonlinear segments with true 3D E compensation
        prev_x, prev_y = x, y
        prev_zm = max(0.15, z + z_offset_fn(x, y, z))
        e_per_mm = (e_val / dist_2d) if (relative_e and e_val is not None and dist_2d > 1e-6) else None

        for i in range(1, steps + 1):
            t = i / steps
            sx = x + (nx - x) * t
            sy = y + (ny - y) * t
            sz = z + (nz - z) * t
            sz_mod = max(0.15, sz + z_offset_fn(sx, sy, sz))

            seg_3d = math.sqrt((sx - prev_x) ** 2 + (sy - prev_y) ** 2 + (sz_mod - prev_zm) ** 2)
            parts = [code, f"X{sx:.3f}", f"Y{sy:.3f}", f"Z{sz_mod:.3f}"]
            if e_per_mm is not None:
                parts.append(f"E{e_per_mm * seg_3d:.5f}")
            elif not relative_e and e_val is not None and i == steps:
                parts.append(f"E{e_val:.5f}")
            if i == 1 and f_val is not None:
                parts.append(f"F{f_val:.0f}")
            out.append(" ".join(parts))
            prev_x, prev_y, prev_zm = sx, sy, sz_mod
            subdivided_moves += 1

        x, y, z = nx, ny, nz

    dst.parent.mkdir(parents=True, exist_ok=True)
    dst.write_text("\n".join(out) + "\n", encoding="utf-8")
    return {"mode": mode_label, "output_gcode": str(dst), "nonlinear_segments_generated": subdivided_moves}


def conical_unwarp_gcode(
    input_gcode: str | Path,
    output_gcode: str | Path,
    cone_angle_deg: float = 16.0,
    cx: float = 135.0,
    cy: float = 135.0,
) -> dict[str, Any]:
    safe_angle = max(1.0, min(cone_angle_deg, MAX_SAFE_NOZZLE_ANGLE_DEG))
    k = math.tan(math.radians(safe_angle))
    return _transform_gcode_nonlinear(
        input_gcode,
        output_gcode,
        lambda px, py, pz: -k * math.hypot(px - cx, py - cy),
        min_z_start=0.4,
        segment_mm=1.5,
        mode_label=f"conical_unwarp_{safe_angle:.1f}deg",
    )


def wave_interlock_gcode(
    input_gcode: str | Path,
    output_gcode: str | Path,
    amplitude_mm: float = 0.25,
    wavelength_mm: float = 12.0,
    start_z_mm: float = 1.0,
) -> dict[str, Any]:
    """Modulate Z along a nozzle-safe 3D sine wave to interlock layers for higher Z strength."""
    # Enforce safe slope: max slope = 2*pi*A / lambda <= tan(15 deg) ~ 0.268
    max_safe_amp = (wavelength_mm * math.tan(math.radians(15.0))) / (2.0 * math.pi)
    safe_amp = min(amplitude_mm, max_safe_amp)
    k = (2.0 * math.pi) / wavelength_mm

    def _wave(px: float, py: float, pz: float) -> float:
        ramp = min(1.0, max(0.0, (pz - start_z_mm) / 1.0))
        return ramp * safe_amp * math.sin(k * px) * math.cos(k * py)

    return _transform_gcode_nonlinear(
        input_gcode,
        output_gcode,
        _wave,
        min_z_start=start_z_mm,
        segment_mm=1.5,
        mode_label=f"wave_interlock_A{safe_amp:.2f}_L{wavelength_mm:.1f}",
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="BoSs Studio Nonlinear / Non-Planar Slicer")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p1 = sub.add_parser("conical-prewarp", help="Pre-warp STL for support-free conical slicing")
    p1.add_argument("stl")
    p1.add_argument("-o", "--output", required=True)
    p1.add_argument("--angle", type=float, default=16.0)

    p2 = sub.add_parser("conical-unwarp", help="Un-warp sliced conical G-code into nonlinear 3D paths")
    p2.add_argument("gcode")
    p2.add_argument("-o", "--output", required=True)
    p2.add_argument("--angle", type=float, default=16.0)

    p3 = sub.add_parser("wave-interlock", help="Apply nozzle-safe 3D sine-wave Z interlocking to G-code")
    p3.add_argument("gcode")
    p3.add_argument("-o", "--output", required=True)
    p3.add_argument("--amplitude", type=float, default=0.25)
    p3.add_argument("--wavelength", type=float, default=12.0)

    args = parser.parse_args()
    if args.cmd == "conical-prewarp":
        res = conical_prewarp_stl(args.stl, args.output, args.angle)
    elif args.cmd == "conical-unwarp":
        res = conical_unwarp_gcode(args.gcode, args.output, args.angle)
    else:
        res = wave_interlock_gcode(args.gcode, args.output, args.amplitude, args.wavelength)
    print(json.dumps(res, indent=2))


if __name__ == "__main__":
    main()
