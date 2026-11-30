$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
Set-Location -LiteralPath $root
$venvPython = Join-Path $root '.venv\Scripts\python.exe'
if (-not (Test-Path $venvPython)) {
    Write-Host 'Lance 2_DEMARRER_MATCHIQ.bat une premiere fois pour installer Python et les dependances.' -ForegroundColor Yellow
    exit 1
}
& $venvPython -m pytest -q
if ($LASTEXITCODE -eq 0) {
    Write-Host 'Tous les tests MatchIQ ont reussi.' -ForegroundColor Green
} else {
    Write-Host 'Au moins un test a echoue. Copie le resultat pour diagnostic.' -ForegroundColor Red
    exit $LASTEXITCODE
}
