@echo off
setlocal
chcp 65001 >nul
title MatchIQ - Tests
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo L'environnement n'existe pas encore.
  echo Lance d'abord 2_DEMARRER_MATCHIQ.bat.
  pause
  exit /b 1
)
".venv\Scripts\python.exe" -m pytest -q
echo.
pause
