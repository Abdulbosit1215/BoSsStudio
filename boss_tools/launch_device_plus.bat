@echo off
setlocal
set "BOSS_ROOT=%~dp0.."
set "PYTHONPATH=%BOSS_ROOT%;%PYTHONPATH%"
start "" pyw -m boss_tools.device_plus.server
endlocal
