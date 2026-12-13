$ErrorActionPreference = "Stop"

$RootDir = $PSScriptRoot
$BackendDir = Join-Path $RootDir "backend"
$VbsPath = Join-Path $BackendDir "start-usapi-hidden.vbs"
$StartupDir = [Environment]::GetFolderPath("Startup")
$StartupVbs = Join-Path $StartupDir "USAPI-AutoStart.vbs"

$vbsContent = @"
Set WshShell = CreateObject("WScript.Shell")
WshShell.CurrentDirectory = "$BackendDir"
WshShell.Run """$BackendDir\.venv\Scripts\uvicorn.exe"" app.main:app --host 0.0.0.0 --port 8000", 0, False
"@

Set-Content -Path $VbsPath -Value $vbsContent -Encoding ASCII
Copy-Item -Path $VbsPath -Destination $StartupVbs -Force

Write-Host "USAPI silent background auto-start installed at: $StartupVbs" -ForegroundColor Green
Write-Host "Starting USAPI silently now..." -ForegroundColor Cyan
Start-Process -FilePath "wscript.exe" -ArgumentList "`"$StartupVbs`""
