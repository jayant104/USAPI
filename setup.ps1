$ErrorActionPreference = "Stop"

Write-Host "=== USAPI Windows Setup ===" -ForegroundColor Cyan
Set-Location "$PSScriptRoot\backend"

if (-not (Test-Path ".venv")) {
    python -m venv .venv
}

.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
.\.venv\Scripts\playwright.exe install chromium

Write-Host ""
Write-Host "USAPI installed! Start the server with:" -ForegroundColor Green
Write-Host "  cd backend; .\.venv\Scripts\uvicorn.exe app.main:app --host 0.0.0.0 --port 8000"
Write-Host "Bootstrap Admin Key will be written to backend\data\.admin.key on first boot."
