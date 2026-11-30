@echo off
setlocal
chcp 65001 >nul
title MatchIQ - Demarrage local
cd /d "%~dp0"
echo ==========================================
echo   MatchIQ - Demarrage
echo ==========================================
if not exist "frontend\index.html" (
  echo ERREUR : frontend\index.html introuvable.
  echo Decompresse tout le ZIP dans un dossier avant de lancer ce fichier.
  pause
  exit /b 1
)
echo Ouverture de l'interface de demonstration...
start "" "%~dp0frontend\index.html"
set "PY="
where py >nul 2>nul
if %errorlevel%==0 set "PY=py"
if not defined PY (
  where python >nul 2>nul
  if %errorlevel%==0 set "PY=python"
)
if not defined PY (
  echo.
  echo Python est introuvable. L'interface s'est ouverte, mais le backend ne peut pas demarrer.
  echo Lance d'abord 1_INSTALLER_PYTHON.bat, puis ferme et rouvre cette fenetre.
  pause
  exit /b 1
)
if not exist ".venv\Scripts\python.exe" (
  echo Creation de l'environnement Python...
  %PY% -m venv .venv
  if errorlevel 1 (
    echo Impossible de creer l'environnement. Verifie l'installation Python.
    pause
    exit /b 1
  )
)
echo Installation/verifications des dependances...
".venv\Scripts\python.exe" -m pip install --upgrade pip
".venv\Scripts\python.exe" -m pip install -r "backend\requirements.txt"
if errorlevel 1 (
  echo Echec d'installation des dependances. Verifie ta connexion internet.
  pause
  exit /b 1
)
echo.
echo API locale : http://127.0.0.1:8000/docs
echo Garde cette fenetre ouverte pendant l'utilisation du backend.
".venv\Scripts\python.exe" -m uvicorn backend.app.main:app --host 127.0.0.1 --port 8000
pause
