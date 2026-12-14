@echo off
set "VENV=%LOCALAPPDATA%\NOOR\venv"
if not exist "%VENV%\Scripts\pythonw.exe" (
  echo NOOR n est pas encore installe. Lance Installer_NOOR.bat d abord.
  pause
  exit /b 1
)
start "" "%VENV%\Scripts\pythonw.exe" "%~dp0noor_launcher.pyw"
