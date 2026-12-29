"""BoSs Studio 3D Mesh / Model Tools — Pure-Python STL Analyzer, Auto-Orient & Quick Transforms.

Zero external dependencies required. Inspects binary or ASCII STL meshes for QIDI Q2 fit (270x270x256),
overhang ratio, bed contact area, volume/weight, and performs auto-orientation, scaling, centering,
and drop-to-bed transforms.
"""

from __future__ import annotations

import argparse
import json
import math
import struct
from pathlib import Path
from typing import Any

Q2_BUILD_VOLUME = (270.0, 270.0, 256.0)
FILAMENT_DENSITY_G_CM3 = {"PLA": 1.24, "PETG": 1.27, "ABS": 1.04, "ASA": 1.07, "TPU": 1.21}

Triangle = tuple[tuple[float, float, float], tuple[float, float, float], tuple[float, float, float]]


def load_stl(path: str | Path) -> list[Triangle]:
    data = Path(path).read_bytes()
    if len(data) >= 84:
        tri_count = struct.unpack_from("<I", data, 80)[0]
        if 84 + tri_count * 50 == len(data):
            tris: list[Triangle] = []
            offset = 84
            for _ in range(tri_count):
                _, _, _, x1, y1, z1, x2, y2, z2, x3, y3, z3, _ = struct.unpack_from("<12fH", data, offset)
                tris.append(((x1, y1, z1), (x2, y2, z2), (x3, y3, z3)))
                offset += 50
            return tris
    # Fallback ASCII STL
    text = data.decode("utf-8", errors="ignore")
    verts: list[tuple[float, float, float]] = []
    for line in text.splitlines():
        s = line.strip().split()
        if len(s) == 4 and s[0].lower() == "vertex":
            verts.append((float(s[1]), float(s[2]), float(s[3])))
    return [(verts[i], verts[i + 1], verts[i + 2]) for i in range(0, len(verts) - 2, 3)]


def save_binary_stl(path: str | Path, tris: list[Triangle], header_text: str = "BoSs Studio Mesh Tools") -> Path:
    out = Path(path)
    out.parent.mkdir(parents=True, exist_ok=True)
    header = header_text.encode("ascii", errors="ignore")[:80].ljust(80, b"\x00")
    buf = bytearray(header)
    buf += struct.pack("<I", len(tris))
    for v1, v2, v3 in tris:
        nx, ny, nz = _normal(v1, v2, v3)
        buf += struct.pack("<12fH", nx, ny, nz, *v1, *v2, *v3, 0)
    out.write_bytes(bytes(buf))
    return out


def _sub(a: tuple[float, float, float], b: tuple[float, float, float]) -> tuple[float, float, float]:
    return (a[0] - b[0], a[1] - b[1], a[2] - b[2])


def _cross(a: tuple[float, float, float], b: tuple[float, float, float]) -> tuple[float, float, float]:
    return (a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0])


def _normal(v1: tuple[float, float, float], v2: tuple[float, float, float], v3: tuple[float, float, float]) -> tuple[float, float, float]:
    c = _cross(_sub(v2, v1), _sub(v3, v1))
    mag = math.sqrt(c[0] ** 2 + c[1] ** 2 + c[2] ** 2)
    return (c[0] / mag, c[1] / mag, c[2] / mag) if mag > 1e-12 else (0.0, 0.0, 0.0)


def _area(v1: tuple[float, float, float], v2: tuple[float, float, float], v3: tuple[float, float, float]) -> float:
    c = _cross(_sub(v2, v1), _sub(v3, v1))
    return 0.5 * math.sqrt(c[0] ** 2 + c[1] ** 2 + c[2] ** 2)


def analyze_stl(path: str | Path, filament: str = "PLA", infill_ratio: float = 0.20) -> dict[str, Any]:
    tris = load_stl(path)
    if not tris:
        raise ValueError("STL contains no triangles.")

    min_x = min_y = min_z = float("inf")
    max_x = max_y = max_z = float("-inf")
    signed_vol_mm3 = 0.0
    total_area = 0.0
    overhang_area = 0.0
    bed_contact_area = 0.0
    degenerate = 0

    for v1, v2, v3 in tris:
        for x, y, z in (v1, v2, v3):
            min_x, max_x = min(min_x, x), max(max_x, x)
            min_y, max_y = min(min_y, y), max(max_y, y)
            min_z, max_z = min(min_z, z), max(max_z, z)
        # Signed tetrahedron volume
        signed_vol_mm3 += (
            v1[0] * (v2[1] * v3[2] - v2[2] * v3[1])
            - v1[1] * (v2[0] * v3[2] - v2[2] * v3[0])
            + v1[2] * (v2[0] * v3[1] - v2[1] * v3[0])
        ) / 6.0

    for v1, v2, v3 in tris:
        a = _area(v1, v2, v3)
        if a <= 1e-9:
            degenerate += 1
            continue
        total_area += a
        _, _, nz = _normal(v1, v2, v3)
        z_max_tri = max(v1[2], v2[2], v3[2])
        if z_max_tri <= min_z + 0.25 and nz < -0.7:
            bed_contact_area += a
        elif nz < -0.7071 and min(v1[2], v2[2], v3[2]) > min_z + 0.5:
            # Steep downward-facing overhang (>45 deg from vertical) above bed
            overhang_area += a

    sx, sy, sz = max_x - min_x, max_y - min_y, max_z - min_z
    vol_cm3 = abs(signed_vol_mm3) / 1000.0
    density = FILAMENT_DENSITY_G_CM3.get(filament.upper(), 1.24)
    # Approximate shell + infill mass
    est_weight_g = round(vol_cm3 * density * (0.35 + 0.65 * infill_ratio), 1)
    fits_q2 = sx <= Q2_BUILD_VOLUME[0] and sy <= Q2_BUILD_VOLUME[1] and sz <= Q2_BUILD_VOLUME[2]
    overhang_pct = round((overhang_area / total_area) * 100.0, 2) if total_area > 0 else 0.0

    advice: list[str] = []
    if not fits_q2:
        advice.append(f"Model ({sx:.1f}x{sy:.1f}x{sz:.1f} mm) exceeds QIDI Q2 build volume (270x270x256 mm). Scale or cut it.")
    if overhang_pct > 12.0:
        advice.append(f"High overhang ratio ({overhang_pct}%). Run auto_orient or enable Tree Supports.")
    if bed_contact_area < 25.0:
        advice.append(f"Small bed contact area ({bed_contact_area:.1f} mm2). Add a 5mm outer brim (especially on Carbon/Diamond plates).")
    if degenerate > 0:
        advice.append(f"Detected {degenerate} degenerate zero-area triangles; run mesh repair before slicing.")

    return {
        "file": str(path),
        "triangles": len(tris),
        "degenerate_triangles": degenerate,
        "dimensions_mm": {"x": round(sx, 2), "y": round(sy, 2), "z": round(sz, 2)},
        "fits_qidi_q2": fits_q2,
        "volume_cm3": round(vol_cm3, 2),
        "estimated_weight_g": est_weight_g,
        "bed_contact_mm2": round(bed_contact_area, 1),
        "overhang_mm2": round(overhang_area, 1),
        "overhang_pct": overhang_pct,
        "advice": advice,
    }


def _rotate_xyz(v: tuple[float, float, float], rx_deg: float, ry_deg: float) -> tuple[float, float, float]:
    rx, ry = math.radians(rx_deg), math.radians(ry_deg)
    x, y, z = v
    # Rotate around X
    y1 = y * math.cos(rx) - z * math.sin(rx)
    z1 = y * math.sin(rx) + z * math.cos(rx)
    # Rotate around Y
    x2 = x * math.cos(ry) + z1 * math.sin(ry)
    z2 = -x * math.sin(ry) + z1 * math.cos(ry)
    return (x2, y1, z2)


def _transform_tris(tris: list[Triangle], rx_deg: float, ry_deg: float, scale: float = 1.0, center_q2: bool = True) -> list[Triangle]:
    out = [
        (
            tuple(c * scale for c in _rotate_xyz(v1, rx_deg, ry_deg)),
            tuple(c * scale for c in _rotate_xyz(v2, rx_deg, ry_deg)),
            tuple(c * scale for c in _rotate_xyz(v3, rx_deg, ry_deg)),
        )
        for v1, v2, v3 in tris
    ]
    xs = [v[0] for t in out for v in t]
    ys = [v[1] for t in out for v in t]
    zs = [v[2] for t in out for v in t]
    dx = (135.0 - 0.5 * (min(xs) + max(xs))) if center_q2 else 0.0
    dy = (135.0 - 0.5 * (min(ys) + max(ys))) if center_q2 else 0.0
    dz = -min(zs)
    return [
        ((v1[0] + dx, v1[1] + dy, v1[2] + dz), (v2[0] + dx, v2[1] + dy, v2[2] + dz), (v3[0] + dx, v3[1] + dy, v3[2] + dz))
        for v1, v2, v3 in out
    ]


def auto_orient_stl(input_path: str | Path, output_path: str | Path) -> dict[str, Any]:
    """Search cardinal orientations to minimize overhang area and maximize flat bed contact."""
    tris = load_stl(input_path)
    candidates = [
        (0, 0), (90, 0), (180, 0), (270, 0),
        (0, 90), (0, 270), (45, 0), (0, 45),
    ]
    best_score = float("inf")
    best_rot = (0, 0)
    best_tris = tris

    for rx, ry in candidates:
        t = _transform_tris(tris, rx, ry, 1.0, center_q2=True)
        bed_area = 0.0
        overhang_area = 0.0
        for v1, v2, v3 in t:
            a = _area(v1, v2, v3)
            _, _, nz = _normal(v1, v2, v3)
            if max(v1[2], v2[2], v3[2]) <= 0.25 and nz < -0.7:
                bed_area += a
            elif nz < -0.7071 and min(v1[2], v2[2], v3[2]) > 0.5:
                overhang_area += a
        # Lower score is better: strongly penalize overhangs, reward bed contact
        score = overhang_area * 3.0 - bed_area * 1.2
        if score < best_score:
            best_score = score
            best_rot = (rx, ry)
            best_tris = t

    saved = save_binary_stl(output_path, best_tris)
    return {"output": str(saved), "best_rotation_deg": {"rx": best_rot[0], "ry": best_rot[1]}, "score": round(best_score, 2)}


def main() -> None:
    parser = argparse.ArgumentParser(description="BoSs Studio 3D Mesh Tools")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_an = sub.add_parser("analyze")
    p_an.add_argument("stl")
    p_an.add_argument("--filament", default="PLA")

    p_or = sub.add_parser("auto-orient")
    p_or.add_argument("stl")
    p_or.add_argument("-o", "--output", required=True)

    p_sc = sub.add_parser("scale")
    p_sc.add_argument("stl")
    p_sc.add_argument("--factor", type=float, required=True)
    p_sc.add_argument("-o", "--output", required=True)

    args = parser.parse_args()
    if args.cmd == "analyze":
        print(json.dumps(analyze_stl(args.stl, args.filament), indent=2))
    elif args.cmd == "auto-orient":
        print(json.dumps(auto_orient_stl(args.stl, args.output), indent=2))
    elif args.cmd == "scale":
        tris = _transform_tris(load_stl(args.stl), 0, 0, args.factor, center_q2=True)
        save_binary_stl(args.output, tris)
        print(json.dumps({"output": args.output, "scale_factor": args.factor}, indent=2))


if __name__ == "__main__":
    main()
