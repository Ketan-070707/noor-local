@echo off
title Diagnostic NOOR
cd /d "%~dp0"
set "VENV=%LOCALAPPDATA%\NOOR\venv"
if not exist "%VENV%\Scripts\python.exe" (
  echo Environnement NOOR absent : relance Installer_NOOR.bat
  pause
  exit /b 1
)
"%VENV%\Scripts\python.exe" -m noor.doctor
echo.
echo Rapport enregistre dans %APPDATA%\NOOR\diagnostic.txt
pause
