$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
Set-Location -LiteralPath $root

Write-Host ''
Write-Host '==========================================' -ForegroundColor Cyan
Write-Host ' MATCHIQ - DEMARRAGE LOCAL GRATUIT' -ForegroundColor Cyan
Write-Host '==========================================' -ForegroundColor Cyan
Write-Host ''

# Ouvre le frontend de démonstration sans attendre le backend.
$frontend = Join-Path $root 'frontend\index.html'
if (Test-Path $frontend) {
    Start-Process $frontend
    Write-Host 'Apercu du frontend ouvert dans le navigateur.' -ForegroundColor Green
} else {
    Write-Host 'ERREUR : frontend\index.html est introuvable. Verifie que le ZIP est extrait en entier.' -ForegroundColor Red
    exit 1
}

# Priorité à Python 3.13 pour la compatibilité avec les dépendances épinglées.
$pythonCommand = $null
$pythonPrefix = @()
$pyCommand = Get-Command py -ErrorAction SilentlyContinue
$pythonCommandFound = Get-Command python -ErrorAction SilentlyContinue

if ($pyCommand) {
    & py -3.13 --version *> $null
    if ($LASTEXITCODE -ne 0) {
        Write-Host 'Python 3.13 n''est pas encore installe via le gestionnaire Python.' -ForegroundColor Yellow
        Write-Host 'Tentative d''installation gratuite de Python 3.13...' -ForegroundColor Yellow
        & py install 3.13
        if ($LASTEXITCODE -eq 0) {
            & py -3.13 --version
            if ($LASTEXITCODE -eq 0) {
                $pythonCommand = 'py'
                $pythonPrefix = @('-3.13')
            }
        }
    } else {
        $pythonCommand = 'py'
        $pythonPrefix = @('-3.13')
    }
}

if (-not $pythonCommand -and $pythonCommandFound) {
    & python --version
    if ($LASTEXITCODE -eq 0) {
        $pythonCommand = 'python'
        $pythonPrefix = @()
    }
}

if (-not $pythonCommand) {
    Write-Host ''
    Write-Host 'Le frontend est ouvert, mais le backend ne peut pas demarrer : Python est absent ou introuvable.' -ForegroundColor Yellow
    Write-Host 'ETAPE A : double-clique sur 1_INSTALLER_PYTHON.bat.' -ForegroundColor White
    Write-Host 'ETAPE B : ferme cette fenetre et ouvre-la de nouveau.' -ForegroundColor White
    Write-Host 'ETAPE C : double-clique sur 2_DEMARRER_MATCHIQ.bat.' -ForegroundColor White
    Write-Host 'L''installation de Python est gratuite. Aucun compte ni cle API n''est requis.' -ForegroundColor Green
    exit 0
}

$venvPython = Join-Path $root '.venv\Scripts\python.exe'
if (-not (Test-Path $venvPython)) {
    Write-Host 'Creation de l''environnement Python isole...' -ForegroundColor Cyan
    & $pythonCommand @pythonPrefix -m venv (Join-Path $root '.venv')
    if ($LASTEXITCODE -ne 0 -or -not (Test-Path $venvPython)) {
        Write-Host 'Impossible de creer .venv. Verifie l''installation Python puis relance le script.' -ForegroundColor Red
        exit 1
    }
}

Write-Host 'Verification / installation des dependances gratuites...' -ForegroundColor Cyan
& $venvPython -m pip install --disable-pip-version-check -r (Join-Path $root 'backend\requirements.txt')
if ($LASTEXITCODE -ne 0) {
    Write-Host 'Echec de pip. Verifie la connexion Internet puis relance le script.' -ForegroundColor Red
    exit 1
}

# Evite de lancer deux serveurs sur le meme port.
try {
    $existing = Invoke-RestMethod -Uri 'http://127.0.0.1:8001/health' -TimeoutSec 2
    if ($existing.status -eq 'ok') {
        Write-Host 'Le backend MatchIQ repond deja sur le port 8001.' -ForegroundColor Green
        Start-Process 'http://127.0.0.1:8001/docs'
        exit 0
    }
} catch { }

$pythonQuoted = $venvPython.Replace("'", "''")
$rootQuoted = $root.Replace("'", "''")
$serverCommand = "Set-Location -LiteralPath '$rootQuoted'; & '$pythonQuoted' -m uvicorn backend.app.main:app --host 127.0.0.1 --port 8001"
Start-Process -FilePath 'powershell.exe' -ArgumentList @('-NoLogo','-NoExit','-NoProfile','-ExecutionPolicy','Bypass','-Command',$serverCommand)

Write-Host 'Demarrage du backend ; la premiere installation peut durer quelques instants.' -ForegroundColor Cyan
$ready = $false
for ($i = 0; $i -lt 15; $i++) {
    Start-Sleep -Seconds 1
    try {
        $health = Invoke-RestMethod -Uri 'http://127.0.0.1:8001/health' -TimeoutSec 2
        if ($health.status -eq 'ok') { $ready = $true; break }
    } catch { }
}
if ($ready) {
    Write-Host 'Backend actif : http://127.0.0.1:8001' -ForegroundColor Green
    Write-Host 'Documentation API : http://127.0.0.1:8001/docs' -ForegroundColor Green
    Write-Host 'Les donnees restent fictives tant qu''aucun fournisseur reel n''est connecte.' -ForegroundColor Yellow
    Start-Process 'http://127.0.0.1:8001/docs'
} else {
    Write-Host 'Le frontend est ouvert. Le backend ne repond pas encore ; regarde la nouvelle fenetre PowerShell pour l''erreur.' -ForegroundColor Yellow
    Write-Host 'Si le port 8001 est deja utilise, ferme l''ancien serveur ou redemarre Windows.' -ForegroundColor Yellow
}
