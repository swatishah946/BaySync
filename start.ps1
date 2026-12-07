<#
  BaySync launcher for Windows PowerShell (Docker Desktop).

  .\start.ps1                     start (or restart) on real server time, keep all existing data
  .\start.ps1 -Practice           ALSO load fictional practice data (only into an EMPTY database)
  .\start.ps1 -Sandbox judge2     add ANOTHER isolated fictional workshop (logins get +judge2 before the @)
  .\start.ps1 -Stop               stop the containers (data is kept)
  .\start.ps1 -Status             show web/API URLs, health and worker status

  It never deletes data. To start completely fresh you must remove the Docker volumes yourself:
      docker compose down -v      (this deletes the database)
#>
param([switch]$Practice, [string]$Sandbox = "", [switch]$Stop, [switch]$Status)
$ErrorActionPreference = "Stop"
Set-Location -Path $PSScriptRoot

function Read-Env([string]$key, [string]$default) {
  if (Test-Path .env) {
    $line = Get-Content .env | Where-Object { $_ -match "^\s*$key\s*=" } | Select-Object -First 1
    if ($line) { return ($line -split "=", 2)[1].Trim() }
  }
  return $default
}

if (-not (Get-Command docker -ErrorAction SilentlyContinue)) {
  Write-Host "Docker is not installed or not on PATH. Install Docker Desktop, start it, then run .\start.ps1 again." -ForegroundColor Red
  exit 1
}
cmd.exe /c "docker info >nul 2>&1"
if ($LASTEXITCODE -ne 0) { Write-Host "Docker Desktop is not running. Start it and wait until it says 'Running'." -ForegroundColor Red; exit 1 }

if ($Stop) { docker compose stop; Write-Host "Stopped. Your data is kept. Start again with .\start.ps1"; exit 0 }

$appPort = [int](Read-Env "APP_PORT" "3000")

function Show-Status {
  try {
    $h = Invoke-RestMethod -Uri "http://localhost:$appPort/api/health" -TimeoutSec 5
    Write-Host ""
    Write-Host "  App (one origin): http://localhost:$appPort" -ForegroundColor Green
    Write-Host "  Health          : http://localhost:$appPort/api/health  (database: $($h.database), redis: $($h.redis))"
    Write-Host "  Workers : planner=$($h.workers.planner)  monitor=$($h.workers.monitor)  relay=$($h.workers.relay)  notifier=$($h.workers.notifier)"
    Write-Host "  Server time (UTC): $($h.time)   - the platform always runs on real time"
    if ($h.workers.planner -ne "ok") { Write-Host "  Worker not reporting yet: check with  docker compose logs worker" -ForegroundColor Yellow }
  } catch { Write-Host "Nothing is answering on port $appPort yet. Check: docker compose logs api gateway" -ForegroundColor Yellow }
}
if ($Status) { Show-Status; exit 0 }

if (-not (Test-Path .env)) {
  Copy-Item .env.example .env
  Write-Host "Created .env from .env.example." -ForegroundColor Cyan
}

# first manager: ask once if no bootstrap values are set (stored only in your local .env)
$bootEmail = Read-Env "BOOTSTRAP_MANAGER_EMAIL" ""
if (-not $Practice -and -not $Sandbox -and -not $bootEmail) {
  Write-Host "First start: create the first manager account (you can change the password later in the app)." -ForegroundColor Cyan
  $email = Read-Host "Manager email"
  $pw = Read-Host "Manager password (8+ characters, letters and digits)" -AsSecureString
  $plain = [Runtime.InteropServices.Marshal]::PtrToStringAuto([Runtime.InteropServices.Marshal]::SecureStringToBSTR($pw))
  Add-Content .env "`nBOOTSTRAP_MANAGER_EMAIL=$email`nBOOTSTRAP_MANAGER_PASSWORD=$plain"
}

# occupied ports (only matters if our own containers are not the ones using them)
$running = docker compose ps --status running --services 2>$null
foreach ($pp in @(@{n="APP_PORT";p=$appPort;s="gateway"})) {
  $busy = Get-NetTCPConnection -LocalPort $pp.p -State Listen -ErrorAction SilentlyContinue
  if ($busy -and -not ($running -contains $pp.s)) {
    Write-Host "Port $($pp.p) is already used by another program. Set $($pp.n) to a free port in .env and run again." -ForegroundColor Red
    exit 1
  }
}

Write-Host "Starting BaySync (first build can take several minutes)..." -ForegroundColor Cyan
docker compose up -d --build
if ($LASTEXITCODE -ne 0) { Write-Host "docker compose failed. See the messages above." -ForegroundColor Red; exit 1 }

Write-Host "Waiting for the API (migrations run automatically)..."
$ok = $false
for ($i = 0; $i -lt 90; $i++) {
  try { Invoke-RestMethod -Uri "http://localhost:$appPort/api/health" -TimeoutSec 3 *> $null; $ok = $true; break } catch { Start-Sleep -Seconds 2 }
}
if (-not $ok) { Write-Host "API did not become healthy. Run: docker compose logs api" -ForegroundColor Red; exit 1 }

if ($Practice) {
  Write-Host "Loading fictional practice data (refused if the database already holds a real dealership)..."
  docker compose exec -T api python -m app.seed --practice
}
if ($Sandbox) {
  Write-Host "Adding isolated practice workshop '$Sandbox' (other workshops are not touched)..."
  docker compose exec -T api python -m app.seed --practice --sandbox $Sandbox
}
Start-Sleep -Seconds 3
Show-Status
Write-Host ""
Write-Host "Open http://localhost:$appPort and choose Staff sign in." -ForegroundColor Green
Write-Host "For judges: put an HTTPS tunnel in front of port $appPort (see DEPLOYMENT_AND_JUDGE_GUIDE.md)."
