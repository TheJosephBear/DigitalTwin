# Backs up the app's MongoDB database (mongodump, gzip archive) and the projects folder into backups\<date_time>\.
# The mongodb container must be running. The login comes from the container's own environment.
#
# Usage: .\backup_mongo_docker.ps1 [-EnvFile .env.local-docker] [-OutDir backups] [-NoProjects]
param(
    [string]$EnvFile = ".env",   # env file the stack was started with
    [string]$OutDir = "backups", # folder for the backups
    [switch]$NoProjects          # only the database, not DigitalTwinWebsite\code\projects
)
$ErrorActionPreference = "Stop"
Set-Location (Split-Path -Parent $MyInvocation.MyCommand.Path)

& docker compose version *> $null
if ($LASTEXITCODE -eq 0) { $Compose = @("docker", "compose") }
elseif (Get-Command "docker-compose" -ErrorAction SilentlyContinue) { $Compose = @("docker-compose") }
else { throw "Neither 'docker compose' nor 'docker-compose' was found." }
if (Test-Path $EnvFile) { $Compose += @("--env-file", $EnvFile) }

function Invoke-Compose {
    $exe, $rest = $Compose
    & $exe @rest @args
    if ($LASTEXITCODE -ne 0) { throw "Failed: $($Compose -join ' ') $($args -join ' ')" }
}

$exe, $rest = $Compose
$running = & $exe @rest ps --services --filter "status=running" 2>$null
if (($running -split "`r?`n") -notcontains "mongodb") {
    throw "The 'mongodb' container is not running. Start the stack first."
}

$Dest = Join-Path $OutDir (Get-Date -Format "yyyy-MM-dd_HHmmss")
New-Item -ItemType Directory -Force -Path $Dest | Out-Null
$TmpInContainer = "/tmp/mongo-backup-$PID.archive.gz"

Write-Host "Dumping the database..."
# PowerShell's > would mangle the binary archive, so mongodump writes a file in the container and we copy it out.
# No double quotes in the sh script (Windows PowerShell 5.1 breaks them in native arguments): IFS= and set -f keep
# the variables from being split or globbed instead.
$DumpScript = 'IFS=; set -f; mongodump --quiet -u $MONGO_INITDB_ROOT_USERNAME -p $MONGO_INITDB_ROOT_PASSWORD --authenticationDatabase admin --db $MONGO_INITDB_DATABASE --gzip --archive=$1'
# docker cp, not compose cp: docker-compose v1 has no cp command
$ContainerId = (& $exe @rest ps -q mongodb | Select-Object -First 1).Trim()
try {
    Invoke-Compose exec -T mongodb sh -c $DumpScript sh $TmpInContainer
    & docker cp "${ContainerId}:$TmpInContainer" (Join-Path $Dest "mongo.archive.gz") | Out-Null
    if ($LASTEXITCODE -ne 0) { throw "docker cp failed" }
} finally {
    & $exe @rest exec -T mongodb rm -f $TmpInContainer *> $null
}

if (-not $NoProjects) {
    Write-Host "Packing DigitalTwinWebsite\code\projects..."
    & tar -czf (Join-Path $Dest "projects.tar.gz") -C "DigitalTwinWebsite/code" projects
    if ($LASTEXITCODE -ne 0) { throw "tar failed" }
}

Write-Host "Backup written to ${Dest}:"
Get-ChildItem $Dest | Format-Table Name, @{ Label = "Size"; Expression = { "{0:N0} KB" -f ($_.Length / 1KB) } } -AutoSize
