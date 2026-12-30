"""Streaming G-code parser for Live Toolpath (G0/G1, G2/G3 arcs, variable layer heights, multi-object)."""
from __future__ import annotations

import hashlib
import math
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

_CMD_TOKEN = re.compile(r"([A-Za-z])([-+]?\d*\.?\d+)")
_OBJ_START_KLIPPER = re.compile(r"^EXCLUDE_OBJECT_START\s+NAME=([^\s;]+)", re.IGNORECASE)
_OBJ_START_COMMENT = re.compile(r"^;\s*printing object\s+(.+?)\s*$", re.IGNORECASE)
_OBJ_END_KLIPPER = re.compile(r"^EXCLUDE_OBJECT_END\b", re.IGNORECASE)
_OBJ_END_COMMENT = re.compile(r"^;\s*stop printing object\b", re.IGNORECASE)
_OBJ_DEFINE = re.compile(r"^EXCLUDE_OBJECT_DEFINE\s+NAME=([^\s;]+)", re.IGNORECASE)
_TYPE_COMMENT = re.compile(r"^;\s*TYPE\s*:\s*(.+?)\s*$", re.IGNORECASE)
_LAYER_CHANGE = re.compile(r"^;\s*(?:LAYER_CHANGE|LAYER:\s*\d+)", re.IGNORECASE)
_Z_COMMENT = re.compile(r"^;\s*Z\s*:\s*([-+]?\d*\.?\d+)", re.IGNORECASE)


def _interpolate_arc(
    x0: float,
    y0: float,
    x1: float,
    y1: float,
    i_off: float,
    j_off: float,
    cw: bool,
    max_seg_mm: float = 1.5,
) -> List[Tuple[float, float]]:
    cx = x0 + i_off
    cy = y0 + j_off
    r = math.hypot(x0 - cx, y0 - cy)
    if r < 1e-6:
        return [(x1, y1)]
    a0 = math.atan2(y0 - cy, x0 - cx)
    a1 = math.atan2(y1 - cy, x1 - cx)
    if cw:
        if a1 >= a0:
            a1 -= 2.0 * math.pi
        sweep = a0 - a1
    else:
        if a1 <= a0:
            a1 += 2.0 * math.pi
        sweep = a1 - a0
    arc_len = abs(sweep) * r
    steps = max(2, min(48, int(math.ceil(arc_len / max_seg_mm))))
    pts: List[Tuple[float, float]] = []
    for k in range(1, steps + 1):
        t = k / steps
        ang = a0 - sweep * t if cw else a0 + sweep * t
        pts.append((cx + r * math.cos(ang), cy + r * math.sin(ang)))
    pts[-1] = (x1, y1)
    return pts


def parse_gcode_bytes(
    raw: bytes,
    filename: str,
    max_segments_per_layer: int = 1200,
) -> Dict[str, Any]:
    """Parse G-code into layer-indexed toolpath geometry with trusted SHA-256 identity."""
    sha256 = hashlib.sha256(raw).hexdigest()
    size_bytes = len(raw)

    layers: List[Dict[str, Any]] = []
    objects_list: List[str] = []
    objects_idx: Dict[str, int] = {}

    def ensure_object(name: str) -> int:
        clean = name.strip().strip('"')
        if clean not in objects_idx:
            objects_idx[clean] = len(objects_list)
            objects_list.append(clean)
        return objects_idx[clean]

    abs_xyz = True
    abs_e = True
    cur_x = 0.0
    cur_y = 0.0
    cur_z = 0.0
    cur_e = 0.0
    cur_type = "Perimeter"
    cur_obj = -1

    min_x, max_x = float("inf"), float("-inf")
    min_y, max_y = float("inf"), float("-inf")
    min_z, max_z = float("inf"), float("-inf")

    current_layer: Optional[Dict[str, Any]] = None
    last_extrude_z = -1.0
    total_moves = 0

    def start_layer(z_val: float, byte_offset: int) -> None:
        nonlocal current_layer
        idx = len(layers)
        current_layer = {
            "index": idx,
            "z": round(z_val, 3),
            "height": round(z_val - layers[-1]["z"], 3) if layers else round(max(0.0, z_val), 3),
            "byte_start": byte_offset,
            "byte_end": byte_offset,
            "segments": [],  # [x0, y0, x1, y1, kind(0=travel,1=extrude), obj_idx, byte_pos]
            "truncated": False,
        }
        layers.append(current_layer)

    byte_pos = 0
    for line_bytes in raw.splitlines(keepends=True):
        line_len = len(line_bytes)
        line = line_bytes.decode("utf-8", errors="ignore").strip()
        line_byte_end = byte_pos + line_len

        if not line:
            byte_pos = line_byte_end
            continue

        if line.startswith(";"):
            m_type = _TYPE_COMMENT.match(line)
            if m_type:
                cur_type = m_type.group(1).strip()
            elif _LAYER_CHANGE.match(line):
                start_layer(cur_z, byte_pos)
            else:
                m_z = _Z_COMMENT.match(line)
                if m_z:
                    z_hint = float(m_z.group(1))
                    if current_layer is not None and current_layer["z"] == 0.0 and not current_layer["segments"]:
                        current_layer["z"] = round(z_hint, 3)
                        if len(layers) > 1:
                            current_layer["height"] = round(z_hint - layers[-2]["z"], 3)
                else:
                    m_obj = _OBJ_START_COMMENT.match(line)
                    if m_obj:
                        cur_obj = ensure_object(m_obj.group(1))
                    elif _OBJ_END_COMMENT.match(line):
                        cur_obj = -1
            byte_pos = line_byte_end
            continue

        # Klipper EXCLUDE_OBJECT commands
        m_def = _OBJ_DEFINE.match(line)
        if m_def:
            ensure_object(m_def.group(1))
            byte_pos = line_byte_end
            continue
        m_os = _OBJ_START_KLIPPER.match(line)
        if m_os:
            cur_obj = ensure_object(m_os.group(1))
            byte_pos = line_byte_end
            continue
        if _OBJ_END_KLIPPER.match(line):
            cur_obj = -1
            byte_pos = line_byte_end
            continue

        code_part = line.split(";", 1)[0].strip()
        if not code_part:
            byte_pos = line_byte_end
            continue

        upper = code_part.upper()
        if upper.startswith("G90"):
            abs_xyz = True
            byte_pos = line_byte_end
            continue
        if upper.startswith("G91"):
            abs_xyz = False
            byte_pos = line_byte_end
            continue
        if upper.startswith("M82"):
            abs_e = True
            byte_pos = line_byte_end
            continue
        if upper.startswith("M83"):
            abs_e = False
            byte_pos = line_byte_end
            continue
        if upper.startswith("G92"):
            tokens = dict((k.upper(), float(v)) for k, v in _CMD_TOKEN.findall(code_part))
            if "E" in tokens:
                cur_e = tokens["E"]
            if "X" in tokens:
                cur_x = tokens["X"]
            if "Y" in tokens:
                cur_y = tokens["Y"]
            if "Z" in tokens:
                cur_z = tokens["Z"]
            byte_pos = line_byte_end
            continue

        cmd_head = upper.split()[0]
        if cmd_head not in ("G0", "G1", "G2", "G3"):
            byte_pos = line_byte_end
            continue

        tokens = dict((k.upper(), float(v)) for k, v in _CMD_TOKEN.findall(code_part))
        nx = cur_x
        ny = cur_y
        nz = cur_z
        if "X" in tokens:
            nx = tokens["X"] if abs_xyz else cur_x + tokens["X"]
        if "Y" in tokens:
            ny = tokens["Y"] if abs_xyz else cur_y + tokens["Y"]
        if "Z" in tokens:
            nz = tokens["Z"] if abs_xyz else cur_z + tokens["Z"]

        extruding = False
        if "E" in tokens:
            de = (tokens["E"] - cur_e) if abs_e else tokens["E"]
            cur_e = tokens["E"] if abs_e else cur_e + tokens["E"]
            extruding = de > 1e-6

        if extruding and (current_layer is None or (nz > last_extrude_z + 0.015 and nz > 0)):
            if current_layer is None or abs(current_layer["z"] - nz) > 0.015:
                start_layer(nz, byte_pos)
            last_extrude_z = nz

        if current_layer is None:
            start_layer(nz, byte_pos)

        current_layer["byte_end"] = line_byte_end

        if cmd_head in ("G2", "G3") and ("I" in tokens or "J" in tokens):
            pts = _interpolate_arc(
                cur_x,
                cur_y,
                nx,
                ny,
                tokens.get("I", 0.0),
                tokens.get("J", 0.0),
                cw=(cmd_head == "G2"),
            )
        else:
            pts = [(nx, ny)]

        moved_xy = (abs(nx - cur_x) > 1e-5) or (abs(ny - cur_y) > 1e-5) or (len(pts) > 1)
        if moved_xy:
            px, py = cur_x, cur_y
            kind = 1 if extruding else 0
            for tx, ty in pts:
                if extruding:
                    min_x = min(min_x, px, tx)
                    max_x = max(max_x, px, tx)
                    min_y = min(min_y, py, ty)
                    max_y = max(max_y, py, ty)
                    min_z = min(min_z, nz)
                    max_z = max(max_z, nz)
                if len(current_layer["segments"]) < max_segments_per_layer:
                    current_layer["segments"].append(
                        [round(px, 2), round(py, 2), round(tx, 2), round(ty, 2), kind, cur_obj, line_byte_end]
                    )
                else:
                    current_layer["truncated"] = True
                px, py = tx, ty
                total_moves += 1

        cur_x, cur_y, cur_z = nx, ny, nz
        byte_pos = line_byte_end

    # Filter empty non-extruding preamble layers if later layers have extrusions
    extrusion_layers = [ly for ly in layers if any(seg[4] == 1 for seg in ly["segments"])]
    if extrusion_layers:
        for i, ly in enumerate(extrusion_layers):
            ly["index"] = i
        layers = extrusion_layers

    if min_x == float("inf"):
        min_x, max_x, min_y, max_y, min_z, max_z = 0.0, 270.0, 0.0, 270.0, 0.0, 0.0

    return {
        "filename": filename,
        "sha256": sha256,
        "size_bytes": size_bytes,
        "layer_count": len(layers),
        "total_moves": total_moves,
        "objects": objects_list,
        "bounds": {
            "min_x": round(min_x, 2),
            "max_x": round(max_x, 2),
            "min_y": round(min_y, 2),
            "max_y": round(max_y, 2),
            "min_z": round(min_z, 2),
            "max_z": round(max_z, 2),
        },
        "layers": layers,
    }


def parse_gcode_file(path: Path, max_segments_per_layer: int = 1200) -> Dict[str, Any]:
    raw = Path(path).read_bytes()
    return parse_gcode_bytes(raw, Path(path).name, max_segments_per_layer=max_segments_per_layer)
