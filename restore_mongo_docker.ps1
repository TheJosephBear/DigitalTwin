# Restores a backup made by backup_mongo_docker: the database always, the projects folder with -Projects.
# Each collection in the backup replaces the current one (mongorestore --drop). The mongodb container must be running.
#
# Usage: .\restore_mongo_docker.ps1 <backup folder or mongo.archive.gz> [-EnvFile .env.local-docker] [-Projects] [-Yes]
param(
    [Parameter(Mandatory = $true, Position = 0)]
    [string]$Path,               # backup folder, or the mongo.archive.gz in it
    [string]$EnvFile = ".env",   # env file the stack was started with
    [switch]$Projects,           # also unpack projects.tar.gz over DigitalTwinWebsite\code\projects
    [switch]$Yes                 # don't ask for confirmation
)
$ErrorActionPreference = "Stop"
$Path = (Resolve-Path $Path).Path
Set-Location (Split-Path -Parent $MyInvocation.MyCommand.Path)

if (Test-Path $Path -PathType Container) {
    $BackupDir = $Path
    $Archive = Join-Path $Path "mongo.archive.gz"
} else {
    $BackupDir = Split-Path -Parent $Path
    $Archive = $Path
}
if (-not (Test-Path $Archive)) { throw "$Archive not found." }
$ProjectsTar = Join-Path $BackupDir "projects.tar.gz"
if ($Projects -and -not (Test-Path $ProjectsTar)) { throw "-Projects given, but $ProjectsTar not found." }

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

# No double quotes in the sh script (Windows PowerShell 5.1 breaks them in native arguments): IFS= and set -f keep
# the variables from being split or globbed instead.
$Restore = 'IFS=; set -f; mongorestore -u $MONGO_INITDB_ROOT_USERNAME -p $MONGO_INITDB_ROOT_PASSWORD --authenticationDatabase admin --gzip --archive=$1'
$TmpInContainer = "/tmp/mongo-restore-$PID.archive.gz"
try {
    # docker cp, not compose cp: docker-compose v1 has no cp command
    $ContainerId = (& $exe @rest ps -q mongodb | Select-Object -First 1).Trim()
    & docker cp $Archive "${ContainerId}:$TmpInContainer" | Out-Null
    if ($LASTEXITCODE -ne 0) { throw "docker cp failed" }

    Write-Host "Checking the archive..."
    Invoke-Compose exec -T mongodb sh -c "$Restore --dryRun --quiet" sh $TmpInContainer

    if (-not $Yes) {
        Write-Host "This replaces every collection in the backup ($Archive) with the backup's copy."
        if ($Projects) { Write-Host "It also unpacks $ProjectsTar over DigitalTwinWebsite\code\projects." }
        if ((Read-Host "Type 'yes' to continue") -ne "yes") { Write-Host "Cancelled."; exit 1 }
    }

    Write-Host "Restoring the database..."
    Invoke-Compose exec -T mongodb sh -c "$Restore --drop" sh $TmpInContainer
} finally {
    & $exe @rest exec -T mongodb rm -f $TmpInContainer *> $null
}

if ($Projects) {
    Write-Host "Unpacking the projects folder..."
    & tar -xzf $ProjectsTar -C "DigitalTwinWebsite/code"
    if ($LASTEXITCODE -ne 0) { throw "tar failed" }
}

Write-Host "Restore finished."
