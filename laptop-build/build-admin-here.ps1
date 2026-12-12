# Rebuilds the MoriSafe ADMIN Android app (APK) straight from the build copy in C:\mb\admin (no need for the morisafe folder).
#   powershell -ExecutionPolicy Bypass -File C:\mb\build-admin-here.ps1
# Optional: add  -Link https://your-new-link.trycloudflare.com  when the server link has changed.
# Without -Link it keeps the link used for the last build (and keeps new-report alerts as they were). The result is C:\mb\MoriSafe-admin.apk.
param([string]$Link = "")
$ErrorActionPreference = "Stop"
$work = Split-Path -Parent $MyInvocation.MyCommand.Path
$dst = Join-Path $work "admin"
$envFile = Join-Path $dst ".env.android"
function Check([string]$what) { if ($LASTEXITCODE -ne 0) { throw "$what failed (exit code $LASTEXITCODE). See the messages above." } }
if (-not (Test-Path $envFile)) { Write-Host "Cannot find $envFile. Run this script from the folder that holds the 'admin' build copy (C:\mb)." -ForegroundColor Red; exit 1 }

# The server link: the one given, otherwise the one from the last build.
$lines = @(Get-Content $envFile)
$push = $lines | Where-Object { $_ -like "VITE_PUSH_ENABLED=*" } | Select-Object -First 1
if (-not $push) { $push = "VITE_PUSH_ENABLED=false" }
if ($Link) {
  $Link = $Link.Trim().TrimEnd("/")
  if ($Link -notmatch '^https://[^/\s]+$') { Write-Host "Use the server address only, starting with https://, e.g. https://xxxx.trycloudflare.com" -ForegroundColor Red; exit 1 }
  "VITE_API_URL=$Link", $push | Set-Content -Encoding ascii $envFile
} else {
  $old = $lines | Where-Object { $_ -like "VITE_API_URL=*" } | Select-Object -First 1
  $Link = ("$old" -replace '^VITE_API_URL=', '').Trim()
  if ($Link -notmatch '^https://[^/\s]+$') { Write-Host "No server link found in $envFile. Run again with -Link https://your-link.trycloudflare.com" -ForegroundColor Red; exit 1 }
}
Write-Host "Building for $Link ($push)"

# Keeps the app upright (already set in this build copy; checked again to be safe).
function Lock-Portrait([string]$manifest) {
  $xml = [System.IO.File]::ReadAllText($manifest)
  if ($xml -match 'android:screenOrientation="portrait"') { return }
  if ($xml -match 'android:screenOrientation="[^"]*"') { $xml = $xml -replace 'android:screenOrientation="[^"]*"', 'android:screenOrientation="portrait"' }
  else { $xml = $xml -replace '(<activity\b[^>]*?android:name="\.MainActivity")', '$1 android:screenOrientation="portrait"' }
  if ($xml -notmatch 'android:screenOrientation="portrait"') { throw "Could not lock the app to portrait in $manifest" }
  [System.IO.File]::WriteAllText($manifest, $xml, (New-Object System.Text.UTF8Encoding($false)))
}
# Android 13+ only shows notifications once the app has asked for the POST_NOTIFICATIONS permission (already in this build copy; checked again to be safe).
function Add-NotificationPermission([string]$manifest) {
  $xml = [System.IO.File]::ReadAllText($manifest)
  if ($xml -notmatch "POST_NOTIFICATIONS") {
    $line = '<uses-permission android:name="android.permission.POST_NOTIFICATIONS" />'
    $xml = $xml -replace '(<uses-permission android:name="android\.permission\.INTERNET"\s*/>)', ('$1' + "`r`n    " + $line)
    if ($xml -notmatch "POST_NOTIFICATIONS") { throw "Could not add the notification permission to $manifest" }
    [System.IO.File]::WriteAllText($manifest, $xml, (New-Object System.Text.UTF8Encoding($false)))
  }
}

# 1. The web part of the app.
Push-Location $dst
try {
  if (-not (Test-Path "node_modules")) { npm install --no-audit --no-fund; Check "npm install" }
  npx vite build --mode android; Check "The web build"
  npx cap sync android; Check "cap sync"
} finally { Pop-Location }
$main = Join-Path $dst "android\app\src\main"
Lock-Portrait (Join-Path $main "AndroidManifest.xml")
if ($push -eq "VITE_PUSH_ENABLED=true" -and (Test-Path (Join-Path $dst "android\app\google-services.json"))) { Add-NotificationPermission (Join-Path $main "AndroidManifest.xml") }

# 2. The Android build.
$jdk = Get-ChildItem "$env:LOCALAPPDATA\Programs\MicrosoftJDK" -Directory -ErrorAction SilentlyContinue | Select-Object -First 1
if ($jdk) { $env:JAVA_HOME = $jdk.FullName }
$env:ANDROID_HOME = "$env:LOCALAPPDATA\Android\Sdk"
$android = Join-Path $dst "android"
Push-Location $android
try {
  if (Test-Path "keystore.properties") { $task = "assembleRelease"; $apk = "app\build\outputs\apk\release\app-release.apk"; $kind = "signed release" }
  else { $task = "assembleDebug"; $apk = "app\build\outputs\apk\debug\app-debug.apk"; $kind = "debug (no signing key found)" }
  Remove-Item $apk -ErrorAction SilentlyContinue   # never copy an old APK by mistake
  .\gradlew.bat $task; Check "Gradle"
  if (-not (Test-Path $apk)) { throw "Gradle finished but $apk was not produced." }
  $out = Join-Path $work "MoriSafe-admin.apk"
  Copy-Item $apk $out -Force
} finally { Pop-Location }

$f = Get-Item $out
Write-Host ""
Write-Host "Built a $kind APK for $Link" -ForegroundColor Green
Write-Host ("  {0}  ({1} MB, {2})" -f $f.FullName, [math]::Round($f.Length / 1MB, 1), $f.LastWriteTime)
Start-Process explorer.exe "/select,`"$($f.FullName)`""
