@echo off
chcp 65001 >nul
title MatchIQ - Installation Python
echo ==========================================
echo   MatchIQ - Verification de Python
echo ==========================================
where py >nul 2>nul
if %errorlevel%==0 (
  echo Python Launcher deja installe :
  py --version
  goto :end
)
where python >nul 2>nul
if %errorlevel%==0 (
  echo Python est deja accessible :
  python --version
  goto :end
)
echo Python n'est pas trouve. Tentative d'installation via WinGet...
where winget >nul 2>nul
if %errorlevel% neq 0 (
  echo.
  echo WinGet est indisponible sur ce PC.
  echo Ouvre https://www.python.org/downloads/windows/
  echo Telecharge Python 3.12 ou 3.13 et coche "Add python.exe to PATH".
  start https://www.python.org/downloads/windows/
  pause
  exit /b 1
)
winget install --id Python.Python.3.12 --exact --scope user --accept-package-agreements --accept-source-agreements
echo.
echo Si Python vient d'etre installe, ferme cette fenetre et ouvre-la a nouveau.
:end
echo.
pause
