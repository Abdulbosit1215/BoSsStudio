@echo off
setlocal
for %%I in ("%~dp0..") do set "BOSS_ROOT=%%~fI"
cd /d "%BOSS_ROOT%"
set "PYTHONPATH=%BOSS_ROOT%;%PYTHONPATH%"
where pyw >nul 2>&1 && (start "" pyw -m boss_tools.device_plus.server & goto :eof)
where pythonw >nul 2>&1 && (start "" pythonw -m boss_tools.device_plus.server & goto :eof)
where py >nul 2>&1 && (start "" /B py -m boss_tools.device_plus.server & goto :eof)
where python >nul 2>&1 && (start "" /B python -m boss_tools.device_plus.server & goto :eof)
endlocal
