@echo off
rem ===== Auto Comfy ANIMA GUI (No-Console Launcher) =====
cd /d "%~dp0"

if defined COMFY_PYTHONW if exist "%COMFY_PYTHONW%" (
    start "" "%COMFY_PYTHONW%" "%~dp0tag_gui.py" %*
    exit /b 0
)

pythonw -c "import tkinter" >nul 2>nul
if not errorlevel 1 (
    start "" pythonw "%~dp0tag_gui.py" %*
    exit /b 0
)

pyw -3 -c "import tkinter" >nul 2>nul
if not errorlevel 1 (
    start "" pyw -3 "%~dp0tag_gui.py" %*
    exit /b 0
)

for /f "delims=" %%I in ('where python 2^>nul') do (
    if exist "%%~dpIpythonw.exe" (
        "%%~dpIpythonw.exe" -c "import tkinter" >nul 2>nul
        if not errorlevel 1 (
            start "" "%%~dpIpythonw.exe" "%~dp0tag_gui.py" %*
            exit /b 0
        )
    )
)

echo [ERROR] Python 3.10+ (pythonw.exe with tkinter) not found.
echo Please install Python from https://www.python.org/downloads/ (check tcl/tk),
echo or set environment variable COMFY_PYTHONW to your pythonw.exe path.
pause
exit /b 1
