@echo off
rem ===== Auto Comfy - CLI Batch Runner =====
cd /d "%~dp0"
chcp 65001 >nul 2>nul

set "PY="
if defined COMFY_PYTHON if exist "%COMFY_PYTHON%" set "PY=%COMFY_PYTHON%" & goto run
python -c "import sys" >nul 2>nul && set "PY=python" && goto run
py -3 -c "import sys" >nul 2>nul && set "PY=py -3" && goto run

echo [ERROR] Python 3.10+ not found. Install Python or set COMFY_PYTHON.
pause
exit /b 1

:run
%PY% tag_batch.py %*
pause
