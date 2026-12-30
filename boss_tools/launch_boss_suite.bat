@echo off
setlocal
for %%I in ("%~dp0..") do set "BOSS_ROOT=%%~fI"
cd /d "%BOSS_ROOT%"
set "PYTHONPATH=%BOSS_ROOT%;%PYTHONPATH%"
where pyw >nul 2>&1 && (start "" pyw "%~dp0boss_studio_hub.py" & goto :eof)
where pythonw >nul 2>&1 && (start "" pythonw "%~dp0boss_studio_hub.py" & goto :eof)
where py >nul 2>&1 && (start "" /B py "%~dp0boss_studio_hub.py" & goto :eof)
where python >nul 2>&1 && (start "" /B python "%~dp0boss_studio_hub.py" & goto :eof)
endlocal
