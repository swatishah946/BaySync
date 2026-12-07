param([ValidateSet("Start","Stop","Reset")][string]$Action = "Start")
$ErrorActionPreference = "Stop"
Push-Location $PSScriptRoot
$settings = @{
    APP_PORT = "127.0.0.1:3100"
    POSTGRES_DB = "tekqubit_night"
    PUBLIC_API_URL = "/"
    CORS_ORIGINS = "http://localhost:3100,http://127.0.0.1:3100"
}
$previous = @{}
function Invoke-NightCompose {
    docker compose -p tekqubit-night -f docker-compose.yml @args
    if ($LASTEXITCODE -ne 0) { throw "Night workshop Docker command failed (exit $LASTEXITCODE)." }
}
try {
    if (-not (Test-Path .env)) { throw "Start from your configured ZIP 4 folder with its local .env." }
    foreach ($key in $settings.Keys) {
        $previous[$key] = [Environment]::GetEnvironmentVariable($key, "Process")
        [Environment]::SetEnvironmentVariable($key, $settings[$key], "Process")
    }
    if ($Action -eq "Stop") { Invoke-NightCompose stop; return }
    if ($Action -eq "Reset") {
        if ((Read-Host "Delete ONLY tekqubit-night practice data and uploads? Type NIGHT") -cne "NIGHT") { return }
        Invoke-NightCompose down --volumes
        return
    }
    Invoke-NightCompose build api worker web
    Invoke-NightCompose up -d --wait db redis
    Invoke-NightCompose run --rm --no-deps api python -m app.seed_night
    Invoke-NightCompose up -d --wait
    Write-Host "Night workshop: http://localhost:3100"
} finally {
    foreach ($key in $previous.Keys) {
        [Environment]::SetEnvironmentVariable($key, $previous[$key], "Process")
    }
    Pop-Location
}
