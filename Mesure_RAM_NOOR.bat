@echo off
title Mesure RAM NOOR
cd /d "%~dp0"
set "VENV=%LOCALAPPDATA%\NOOR\venv"
if not exist "%VENV%\Scripts\python.exe" (
  echo Environnement NOOR absent : relance Installer_NOOR.bat
  pause
  exit /b 1
)
echo Laisse NOOR ouvert pendant la mesure. Lecture seule, rien n'est modifie.
echo.
"%VENV%\Scripts\python.exe" -m noor.ramcheck
echo.
echo Rapport enregistre dans %APPDATA%\NOOR\ram.txt
pause
