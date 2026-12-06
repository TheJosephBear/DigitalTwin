@echo off
REM Runs restore_mongo_docker.ps1 with the same arguments, e.g. restore_mongo_docker.bat backups\2026-12-06_191403 -EnvFile .env.local-docker
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0restore_mongo_docker.ps1" %*
pause
