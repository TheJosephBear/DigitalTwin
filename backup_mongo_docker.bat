@echo off
REM Runs backup_mongo_docker.ps1 with the same arguments, e.g. backup_mongo_docker.bat -EnvFile .env.local-docker
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0backup_mongo_docker.ps1" %*
pause
