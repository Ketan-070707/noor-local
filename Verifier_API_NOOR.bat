@echo off
title Verification de l'API NOOR
cd /d "%~dp0"
set "VENV=%LOCALAPPDATA%\NOOR\venv"
if not exist "%VENV%\Scripts\python.exe" (
  echo Environnement NOOR absent : relance Installer_NOOR.bat
  pause
  exit /b 1
)
echo Cinq essais : ta vraie cle, une fausse cle, une coupure Internet simulee,
echo la mise en cache et les outils charges a la demande.
echo Duree : environ 30 secondes. Cout : moins d'un centime, compte dans le budget.
echo.
"%VENV%\Scripts\python.exe" -m noor.apicheck
echo.
echo Rapport enregistre dans %APPDATA%\NOOR\verif_api.txt
pause
