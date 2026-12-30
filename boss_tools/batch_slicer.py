"""BoSs Studio Batch Slicing Engine.

Automatically slices an entire folder of .stl / .3mf files using BoSs Studio (or installed QIDIStudio) CLI,
runs 3D mesh pre-checks, optionally applies BoSs G-code post-processors, and writes a JSON summary report.
"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

from mesh_tools import analyze_stl

CANDIDATE_BINS = [
    str(Path.home() / "AppData" / "Local" / "BoSsStudio" / "BoSsStudio-console.exe"),
    str(Path.home() / "AppData" / "Local" / "BoSsStudio" / "BoSsStudio.exe"),
    str(Path.home() / "AppData" / "Local" / "BoSsStudio" / "qidi-studio-console.exe"),
    str(Path.home() / "AppData" / "Local" / "BoSsStudio" / "qidi-studio.exe"),
    r"C:\Users\Abdulbosit\Documents\BoSsStudio\release_windows\BoSsStudio-console.exe",
    r"C:\Users\Abdulbosit\Documents\BoSsStudio\install_dir\BoSsStudio.exe",
    r"C:\Program Files\QIDIStudio\qidi-studio.exe",
]


def find_slicer_cli(explicit_bin: str = "") -> str | None:
    if explicit_bin and Path(explicit_bin).exists():
        return explicit_bin
    for candidate in CANDIDATE_BINS:
        if Path(candidate).exists():
            return candidate
    for name in ("BoSsStudio-console", "BoSsStudio", "boss-studio", "qidi-studio", "qidi-studio-console"):
        found = shutil.which(name)
        if found:
            return found
    return None


def batch_slice_folder(
    input_dir: str | Path,
    output_dir: str | Path,
    slicer_bin: str = "",
    filament: str = "PLA",
    dry_run: bool = False,
) -> dict[str, Any]:
    src = Path(input_dir)
    dst = Path(output_dir)
    dst.mkdir(parents=True, exist_ok=True)
    cli = find_slicer_cli(slicer_bin)

    files = sorted([p for p in src.iterdir() if p.suffix.lower() in (".stl", ".3mf")])
    results: list[dict[str, Any]] = []

    for model in files:
        entry: dict[str, Any] = {"model": str(model), "status": "pending"}
        if model.suffix.lower() == ".stl":
            try:
                entry["mesh_analysis"] = analyze_stl(model, filament=filament)
            except Exception as exc:
                entry["mesh_error"] = str(exc)

        out_dir = dst / model.stem
        out_dir.mkdir(parents=True, exist_ok=True)
        if dry_run or not cli:
            entry["status"] = "analyzed_only" if dry_run else "slicer_binary_not_found"
            results.append(entry)
            continue

        cmd = [cli, "--slice", "0", "--outputdir", str(out_dir), str(model)]
        proc = subprocess.run(cmd, capture_output=True, text=True)
        entry["returncode"] = proc.returncode
        entry["status"] = "sliced" if proc.returncode == 0 else "failed"
        if proc.returncode != 0:
            entry["stderr"] = proc.stderr[-500:]
        results.append(entry)

    report = {
        "input_dir": str(src),
        "output_dir": str(dst),
        "slicer_cli": cli,
        "total_models": len(files),
        "results": results,
    }
    (dst / "batch_slice_report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description="BoSs Studio Batch Slicer")
    parser.add_argument("input_dir", help="Folder containing .stl / .3mf models")
    parser.add_argument("-o", "--output-dir", required=True)
    parser.add_argument("--slicer", default="", help="Path to BoSs Studio / qidi-studio.exe")
    parser.add_argument("--filament", default="PLA")
    parser.add_argument("--dry-run", action="store_true", help="Analyze meshes without invoking slicer")
    args = parser.parse_args()
    report = batch_slice_folder(args.input_dir, args.output_dir, args.slicer, args.filament, args.dry_run)
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
