# Start the app on http://localhost:8080 (Windows PowerShell).
# Run with:  powershell -ExecutionPolicy Bypass -File .\run.ps1
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

if (-not (Get-Command ffmpeg -ErrorAction SilentlyContinue)) {
    Write-Host "ffmpeg not found. Install it with:  winget install --id Gyan.FFmpeg  (then open a NEW PowerShell window)" -ForegroundColor Red
    exit 1
}
if (-not (Test-Path .venv)) {
    Write-Host "Creating virtual environment and installing packages (first run only)..."
    python -m venv .venv
    .\.venv\Scripts\python.exe -m pip install --upgrade pip
    .\.venv\Scripts\python.exe -m pip install -r requirements.txt
}
if (-not (Test-Path .env)) { Copy-Item .env.example .env; Write-Host "Created .env - edit LLM settings in it." }

$port = if ($env:PORT) { $env:PORT } else { "8080" }
Write-Host "Open http://localhost:$port" -ForegroundColor Green
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port $port
