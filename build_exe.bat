@echo off
rem ===== Optional: Build Console-Free Auto_Comfy.exe via PyInstaller =====
cd /d "%~dp0"

python -m PyInstaller --version >nul 2>nul
if errorlevel 1 (
    echo [INFO] PyInstaller is not installed.
    echo To build a standalone EXE, run: pip install pyinstaller
    echo ^(You can also double-click Auto_Comfy.pyw or the bat launcher directly without EXE.^)
    pause
    exit /b 1
)

echo Building console-free Auto_Comfy.exe ...
python -m PyInstaller ^
    --noconsole ^
    --onefile ^
    --clean ^
    --name Auto_Comfy ^
    --icon "assets\app_icon.ico" ^
    --hidden-import tkinter ^
    --hidden-import tkinter.ttk ^
    --hidden-import tkinter.filedialog ^
    --hidden-import tkinter.messagebox ^
    --hidden-import tkinter.simpledialog ^
    --hidden-import ctypes ^
    --hidden-import urllib.request ^
    --hidden-import urllib.parse ^
    --hidden-import urllib.error ^
    --hidden-import json ^
    --hidden-import csv ^
    --hidden-import webbrowser ^
    --hidden-import unicodedata ^
    --hidden-import queue ^
    --hidden-import threading ^
    --hidden-import subprocess ^
    Auto_Comfy.pyw

if errorlevel 1 (
    echo [ERROR] PyInstaller build failed.
    pause
    exit /b 1
)

copy /y "dist\Auto_Comfy.exe" "Auto_Comfy.exe" >nul
echo [OK] Built Auto_Comfy.exe in project root.
pause
