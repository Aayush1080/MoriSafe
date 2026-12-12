@echo off
rem Double-click to put the MoriSafe Worker on your Cloudflare account.
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0deploy-edge.ps1"
echo.
pause
