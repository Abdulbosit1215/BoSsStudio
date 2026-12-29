# BoSs Studio MCP Server & AI Power Toolkit

Local-first Model Context Protocol (MCP) server for **BoSs Studio**, your **QIDI Q2 Combo**, **QIDI Box**, and custom slicing/mesh/calibration tools.

## Available MCP Tools (11 Total)
| Tool | What it does |
| :--- | :--- |
| `qidi_q2_status` | Live nozzle/bed/chamber temps, print progress, and QIDI Box slot state over local LAN Moonraker (no cloud login). |
| `qidi_box_control` | Direct LAN QIDI Box control (`enable_box`, `disable_box`, `map_slot`, `load`, `unload`, `eject`, `read_rfid`, `start_drying`, `stop_drying`). |
| `analyze_print_setup` | Audits `.3mf` / `.gcode` settings against **PEO Diamond**, **PET Carbon Fiber**, or **Textured PEI** plate limits. |
| `analyze_stl_mesh` | Inspects STL size, Q2 fit, volume/weight, bed contact area, overhangs, and degenerate triangles. |
| `auto_orient_model` | Finds the optimal print orientation to minimize supports & maximize bed contact. |
| `generate_calibration_test` | Generates Q2-ready G-code for `pressure_advance`, `first_layer`, `temp_tower`, and `vfa_speed`. |
| `postprocess_gcode` | Runs QIDI Box purge scaling, Carbon/Diamond plate protection, Brick-Layer Z-interlocking, and Klipper PA injection. |
| `nonlinear_conical_prewarp` | Pre-warps STL meshes conically for support-free nonlinear overhang printing. |
| `nonlinear_conical_unwarp` | Un-warps conical G-code into 3D non-planar toolpaths with 3D extrusion compensation. |
| `nonlinear_wave_interlock` | Applies nozzle-safe 3D sine-wave Z interlocking to boost inter-layer Z strength. |
| `batch_slice_models` | Batch-analyzes and slices an entire folder of `.stl` / `.3mf` files. |

## Quick Setup
```powershell
pip install -r requirements.txt
$env:QIDI_Q2_IP = "192.168.1.XXX"
python boss_studio_mcp.py
```
