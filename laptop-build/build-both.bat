@echo off
rem Builds both MoriSafe apps (citizen + admin) from the build copies in C:\mb.
rem   Double-click it, or from a terminal:  C:\mb\build-both.bat [https://your-new-link.trycloudflare.com]
rem Without a link it keeps the link from the last build. The results are C:\mb\MoriSafe-app.apk and C:\mb\MoriSafe-admin.apk.
setlocal
cd /d C:\mb
set LINKARG=
if not "%~1"=="" set LINKARG=-Link "%~1"

echo ===== 1 of 2: the citizen app =====
powershell -NoProfile -ExecutionPolicy Bypass -File "C:\mb\build-here.ps1" %LINKARG%
if errorlevel 1 goto failed

echo.
echo ===== 2 of 2: the admin app =====
powershell -NoProfile -ExecutionPolicy Bypass -File "C:\mb\build-admin-here.ps1" %LINKARG%
if errorlevel 1 goto failed

echo.
echo ===== Done. Both apps are built: =====
dir /b C:\mb\*.apk
echo.
echo C:\mb\MoriSafe-app.apk    (citizen app)
echo C:\mb\MoriSafe-admin.apk  (admin app)
pause
exit /b 0

:failed
echo.
echo ===== Something failed. Read the messages above (the last red lines say what). =====
pause
exit /b 1
