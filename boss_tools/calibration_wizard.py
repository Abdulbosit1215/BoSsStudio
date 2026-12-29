"""BoSs Studio Calibration Wizard — QIDI Q2 Combo + QIDI Box Ready-to-Print G-code Generators.

Generates standalone Klipper calibration G-code directly tailored for the QIDI Q2 (270x270x256),
supporting PEO Diamond, PET Carbon Fiber, and Textured PEI plates plus optional QIDI Box slot selection.
"""

from __future__ import annotations

import argparse
import math
from pathlib import Path

BED_CX = 135.0
BED_CY = 135.0

PLATE_DEFAULT_BED_TEMP = {
    "peo_diamond": {"PLA": 60, "PETG": 75, "TPU": 50},
    "pet_carbon": {"PLA": 60, "PETG": 78, "TPU": 50},
    "textured_pei": {"PLA": 60, "PETG": 80, "ABS": 105, "ASA": 105, "TPU": 50},
}


def _e_len(dist: float, line_w: float = 0.45, layer_h: float = 0.20, fil_d: float = 1.75) -> float:
    fil_area = math.pi * (fil_d * 0.5) ** 2
    return (dist * line_w * layer_h) / fil_area


def _q2_header(
    test_name: str,
    nozzle_temp: int,
    bed_temp: int,
    chamber_temp: int = 0,
    box_slot: int | None = None,
) -> list[str]:
    lines = [
        f"; BoSs Studio Calibration Wizard — {test_name}",
        f"; Target Printer: QIDI Q2 Combo (270x270x256) | Nozzle={nozzle_temp}C Bed={bed_temp}C Chamber={chamber_temp}C",
    ]
    if box_slot is not None:
        lines.append(f"SAVE_VARIABLE VARIABLE=enable_box VALUE=1")
        lines.append(f"SAVE_VARIABLE VARIABLE=value_t0 VALUE=\"'slot{box_slot}'\"")
    lines.extend([
        f"PRINT_START BED={bed_temp} HOTEND={nozzle_temp} CHAMBER={chamber_temp} EXTRUDER=0",
        "M83 ; relative extrusion",
        "G90 ; absolute positioning",
        f"M140 S{bed_temp}",
        f"M104 S{nozzle_temp}",
        f"M190 S{bed_temp}",
        f"M109 S{nozzle_temp}",
        "; Prime line",
        "G0 X30 Y10 Z0.24 F9000",
        f"G1 X120 E{_e_len(90, 0.5, 0.24):.4f} F1500",
        "G1 E-0.6 F2400",
    ])
    return lines


def _q2_footer() -> list[str]:
    return [
        "; BoSs Studio Calibration End",
        "G1 E-2.5 F1800",
        "G91",
        "G0 Z15 F900",
        "G90",
        "G0 X135 Y260 F12000",
        "M104 S0",
        "M140 S0",
        "M141 S0",
        "M106 S0",
        "PRINT_END",
    ]


def generate_pressure_advance(
    output_path: str,
    nozzle_temp: int = 215,
    bed_temp: int = 60,
    pa_start: float = 0.0,
    pa_end: float = 0.08,
    pa_step: float = 0.005,
    box_slot: int | None = None,
) -> Path:
    """Generate a fast single-layer Klipper Pressure Advance line pattern test."""
    lines = _q2_header("Pressure Advance Pattern", nozzle_temp, bed_temp, box_slot=box_slot)
    lines.append("G0 Z0.22 F600")
    steps = max(1, int(round((pa_end - pa_start) / pa_step)) + 1)
    y0 = 60.0
    x_left = 65.0
    x_mid1 = 105.0
    x_mid2 = 165.0
    x_right = 205.0

    for i in range(steps):
        pa = pa_start + i * pa_step
        y = y0 + i * 6.0
        if y > 240.0:
            break
        lines.append(f"; Line {i + 1}: PA = {pa:.4f}")
        lines.append(f"SET_PRESSURE_ADVANCE ADVANCE={pa:.4f}")
        lines.append(f"G0 X{x_left:.2f} Y{y:.2f} F9000")
        lines.append("G1 E0.6 F2400")
        lines.append(f"G1 X{x_mid1:.2f} E{_e_len(x_mid1 - x_left, 0.48, 0.22):.4f} F1500 ; slow lead-in")
        lines.append(f"G1 X{x_mid2:.2f} E{_e_len(x_mid2 - x_mid1, 0.48, 0.22):.4f} F9000 ; fast middle")
        lines.append(f"G1 X{x_right:.2f} E{_e_len(x_right - x_mid2, 0.48, 0.22):.4f} F1500 ; slow lead-out")
        lines.append("G1 E-0.6 F2400")

    lines.extend(_q2_footer())
    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return out


def generate_first_layer_plate_test(
    output_path: str,
    plate: str = "pet_carbon",
    filament: str = "PLA",
    nozzle_temp: int = 215,
    bed_temp: int | None = None,
    first_layer_speed_mm_s: float = 25.0,
    box_slot: int | None = None,
) -> Path:
    """Generate a 5-patch first-layer adhesion & pattern-transfer test for PEO Diamond / PET Carbon plates."""
    if bed_temp is None:
        bed_temp = PLATE_DEFAULT_BED_TEMP.get(plate, {}).get(filament.upper(), 60)

    lines = _q2_header(f"First Layer Plate Test ({plate})", nozzle_temp, bed_temp, box_slot=box_slot)
    lines.append("M106 S0 ; keep cooling off on layer 1 for crisp pattern transfer")
    lines.append("G0 Z0.24 F600")
    feed = first_layer_speed_mm_s * 60.0

    centers = [(55.0, 55.0), (215.0, 55.0), (135.0, 135.0), (55.0, 215.0), (215.0, 215.0)]
    size = 36.0
    spacing = 0.45

    for idx, (cx, cy) in enumerate(centers, 1):
        x0, y0 = cx - size / 2, cy - size / 2
        x1, y1 = cx + size / 2, cy + size / 2
        lines.append(f"; Patch {idx} at ({cx}, {cy})")
        lines.append(f"G0 X{x0:.2f} Y{y0:.2f} F9000")
        lines.append("G1 E0.6 F2400")
        # Perimeter
        lines.append(f"G1 X{x1:.2f} Y{y0:.2f} E{_e_len(size, 0.46, 0.24):.4f} F{feed:.0f}")
        lines.append(f"G1 X{x1:.2f} Y{y1:.2f} E{_e_len(size, 0.46, 0.24):.4f} F{feed:.0f}")
        lines.append(f"G1 X{x0:.2f} Y{y1:.2f} E{_e_len(size, 0.46, 0.24):.4f} F{feed:.0f}")
        lines.append(f"G1 X{x0:.2f} Y{y0:.2f} E{_e_len(size, 0.46, 0.24):.4f} F{feed:.0f}")
        # Zig-zag fill
        y = y0 + spacing
        toggle = True
        while y < y1 - spacing * 0.5:
            tx = x1 - spacing if toggle else x0 + spacing
            lines.append(f"G1 Y{y:.2f} F{feed:.0f}")
            lines.append(f"G1 X{tx:.2f} E{_e_len(size - 2 * spacing, 0.46, 0.24):.4f} F{feed:.0f}")
            toggle = not toggle
            y += spacing
        lines.append("G1 E-0.6 F2400")

    lines.extend(_q2_footer())
    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return out


def generate_temp_tower(
    output_path: str,
    temp_start: int = 230,
    temp_end: int = 190,
    temp_step: int = -5,
    bed_temp: int = 60,
    box_slot: int | None = None,
) -> Path:
    """Generate a compact stepped temperature calibration tower for QIDI Q2."""
    lines = _q2_header(f"Temp Tower ({temp_start}C -> {temp_end}C)", temp_start, bed_temp, box_slot=box_slot)
    layer_h = 0.20
    section_layers = 25  # 5mm per temp block
    temps = list(range(temp_start, temp_end + (1 if temp_step > 0 else -1), temp_step))
    z = 0.20
    x0, y0, x1, y1 = 115.0, 125.0, 155.0, 145.0

    for sec_idx, temp in enumerate(temps):
        lines.append(f"; Section {sec_idx + 1}: {temp}C")
        lines.append(f"M104 S{temp}")
        if sec_idx > 0:
            lines.append("M106 S200")
        for lyr in range(section_layers):
            lines.append(f"G0 Z{z:.2f} F600")
            feed = 1800 if (sec_idx == 0 and lyr == 0) else 6000
            for wall in range(2):
                off = wall * 0.44
                ax, ay, bx, by = x0 + off, y0 + off, x1 - off, y1 - off
                lines.append(f"G0 X{ax:.2f} Y{ay:.2f} F9000")
                lines.append(f"G1 X{bx:.2f} Y{ay:.2f} E{_e_len(bx - ax, 0.44, layer_h):.4f} F{feed}")
                lines.append(f"G1 X{bx:.2f} Y{by:.2f} E{_e_len(by - ay, 0.44, layer_h):.4f} F{feed}")
                lines.append(f"G1 X{ax:.2f} Y{by:.2f} E{_e_len(bx - ax, 0.44, layer_h):.4f} F{feed}")
                lines.append(f"G1 X{ax:.2f} Y{ay:.2f} E{_e_len(by - ay, 0.44, layer_h):.4f} F{feed}")
            z += layer_h

    lines.extend(_q2_footer())
    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return out


def generate_vfa_speed_tower(
    output_path: str,
    nozzle_temp: int = 220,
    bed_temp: int = 60,
    speeds: tuple[int, ...] = (60, 100, 150, 200, 250, 300, 350),
    box_slot: int | None = None,
) -> Path:
    """Generate a VFA (Vertical Fine Artifacts) speed sweep wall for QIDI Q2 CoreXY belt tuning."""
    lines = _q2_header("VFA Speed Sweep Tower", nozzle_temp, bed_temp, box_slot=box_slot)
    layer_h = 0.20
    z = 0.20
    x0, y0, x1, y1 = 100.0, 120.0, 170.0, 150.0
    for idx, spd in enumerate(speeds):
        lines.append(f"; VFA Band {idx + 1}: {spd} mm/s")
        feed = spd * 60
        for lyr in range(25):
            lines.append(f"G0 Z{z:.2f} F600")
            f_use = 1800 if (idx == 0 and lyr == 0) else feed
            lines.append(f"G0 X{x0:.2f} Y{y0:.2f} F9000")
            lines.append(f"G1 X{x1:.2f} Y{y0:.2f} E{_e_len(x1 - x0, 0.45, layer_h):.4f} F{f_use}")
            lines.append(f"G1 X{x1:.2f} Y{y1:.2f} E{_e_len(y1 - y0, 0.45, layer_h):.4f} F{f_use}")
            lines.append(f"G1 X{x0:.2f} Y{y1:.2f} E{_e_len(x1 - x0, 0.45, layer_h):.4f} F{f_use}")
            lines.append(f"G1 X{x0:.2f} Y{y0:.2f} E{_e_len(y1 - y0, 0.45, layer_h):.4f} F{f_use}")
            z += layer_h
    lines.extend(_q2_footer())
    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return out


def main() -> None:
    parser = argparse.ArgumentParser(description="BoSs Studio QIDI Q2 Calibration Wizard")
    parser.add_argument("test", choices=["pressure_advance", "first_layer", "temp_tower", "vfa_speed"])
    parser.add_argument("-o", "--output", required=True, help="Output .gcode path")
    parser.add_argument("--nozzle", type=int, default=215)
    parser.add_argument("--bed", type=int, default=60)
    parser.add_argument("--plate", default="pet_carbon", choices=["pet_carbon", "peo_diamond", "textured_pei"])
    parser.add_argument("--slot", type=int, default=None, help="Optional QIDI Box slot (0-15)")
    args = parser.parse_args()

    if args.test == "pressure_advance":
        p = generate_pressure_advance(args.output, args.nozzle, args.bed, box_slot=args.slot)
    elif args.test == "first_layer":
        p = generate_first_layer_plate_test(args.output, args.plate, nozzle_temp=args.nozzle, bed_temp=args.bed, box_slot=args.slot)
    elif args.test == "temp_tower":
        p = generate_temp_tower(args.output, bed_temp=args.bed, box_slot=args.slot)
    else:
        p = generate_vfa_speed_tower(args.output, args.nozzle, args.bed, box_slot=args.slot)
    print(f"Generated calibration G-code: {p}")


if __name__ == "__main__":
    main()
