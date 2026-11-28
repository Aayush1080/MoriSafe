# Builds the MoriSafe ADMIN Android app (APK) for a given server link.
#   cd to the morisafe folder, then:
#   powershell -ExecutionPolicy Bypass -File build-admin-apk.ps1 -Link https://your-link.trycloudflare.com
# Same idea as build-apk.ps1 (the citizen app), but for the admin dashboard in the "admin" folder.
# The link is baked into the APK, so rebuild whenever it changes (the quick-tunnel link changes each time the server restarts).
# It builds in C:\mb (outside OneDrive, whose file locks break Gradle) and writes C:\mb\MoriSafe-admin.apk.
#   - If android\keystore.properties exists in the build copy (C:\mb\admin\android), it builds a signed release APK.
#   - Otherwise it builds a debug APK (Android signs it automatically; fine for your own team and testing).
#   - Alerts for new reports (push) are switched on only when admin\google-services.json exists and is for the app
#     mu.morisafe.admin (Firebase console > Project settings > Your apps > add Android app > download the file).
# The app id is mu.morisafe.admin, so it installs next to the citizen app (mu.morisafe.app) without replacing it.
param(
  [Parameter(Mandatory = $true)][string]$Link,
  [string]$Work = "C:\mb"
)
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
$Link = $Link.Trim().TrimEnd("/")
if ($Link -notmatch '^https://[^/\s]+$') { Write-Host "Use the server address only, starting with https:// (Android blocks plain http), e.g. https://xxxx.trycloudflare.com" -ForegroundColor Red; exit 1 }

function Check([string]$what) { if ($LASTEXITCODE -ne 0) { throw "$what failed (exit code $LASTEXITCODE). See the messages above." } }

# Keeps the app upright: the phone's auto-rotate never turns it sideways. Adds android:screenOrientation="portrait" to the
# launcher activity of the generated manifest (cap sync does not touch it, so this runs on every build; no change if already set).
function Lock-Portrait([string]$manifest) {
  $xml = [System.IO.File]::ReadAllText($manifest)
  if ($xml -match 'android:screenOrientation="portrait"') { return }
  if ($xml -match 'android:screenOrientation="[^"]*"') { $xml = $xml -replace 'android:screenOrientation="[^"]*"', 'android:screenOrientation="portrait"' }
  else { $xml = $xml -replace '(<activity\b[^>]*?android:name="\.MainActivity")', '$1 android:screenOrientation="portrait"' }
  if ($xml -notmatch 'android:screenOrientation="portrait"') { throw "Could not lock the app to portrait in $manifest" }
  [System.IO.File]::WriteAllText($manifest, $xml, (New-Object System.Text.UTF8Encoding($false)))
}

# Android 13+ only shows notifications once the app has asked for the POST_NOTIFICATIONS permission, and the push plugin
# does not declare it. Adds it to the generated manifest (no change if it is already there).
function Add-NotificationPermission([string]$manifest) {
  $xml = [System.IO.File]::ReadAllText($manifest)
  if ($xml -notmatch "POST_NOTIFICATIONS") {
    $line = '<uses-permission android:name="android.permission.POST_NOTIFICATIONS" />'
    $xml = $xml -replace '(<uses-permission android:name="android\.permission\.INTERNET"\s*/>)', ('$1' + "`r`n    " + $line)
    if ($xml -notmatch "POST_NOTIFICATIONS") { throw "Could not add the notification permission to $manifest" }
    [System.IO.File]::WriteAllText($manifest, $xml, (New-Object System.Text.UTF8Encoding($false)))
  }
}

$src = Join-Path $root "admin"
$dst = Join-Path $Work "admin"
if (-not (Test-Path $src)) { throw "Cannot find the admin folder at $src. Run this from the morisafe folder." }
New-Item -ItemType Directory -Force $Work | Out-Null

# 1. Working copy outside OneDrive. First time: everything. Afterwards: refresh the code only (keeps node_modules, the android project and Gradle caches).
#    The old .env is left out on purpose: the only setting the app needs is the server link, written in step 2.
if (-not (Test-Path $dst)) {
  Write-Host "Creating the build copy in $dst ..."
  robocopy $src $dst /E /XD node_modules dist build .gradle android /XF .env google-services.json /NFL /NDL /NJH /NJS | Out-Null
} else {
  robocopy (Join-Path $src "src") (Join-Path $dst "src") /MIR /NFL /NDL /NJH /NJS | Out-Null
  foreach ($f in "index.html", "package.json", "package-lock.json", "vite.config.js", "capacitor.config.json") {
    if (Test-Path (Join-Path $src $f)) { Copy-Item (Join-Path $src $f) $dst -Force }
  }
}

# 2. Alerts on: only with the Firebase file for THIS app (registering for push without it crashes the app at start).
$gs = Join-Path $src "google-services.json"
$push = "false"
if (Test-Path $gs) {
  if (Select-String -Path $gs -Pattern '"package_name"\s*:\s*"mu\.morisafe\.admin"' -Quiet) { $push = "true" }
  else { Write-Host "admin\google-services.json is not for the app mu.morisafe.admin, so alerts stay OFF. In Firebase add an Android app with that exact package name and download the file again." -ForegroundColor Yellow }
}

# 3. Point the app at the server and build the web part.
"VITE_API_URL=$Link", "VITE_PUSH_ENABLED=$push" | Set-Content -Encoding ascii (Join-Path $dst ".env.android")
Push-Location $dst
try {
  # npm install also when the alerts plugin is new to this build copy (an older copy was made before it existed)
  if (-not (Test-Path "node_modules") -or -not (Test-Path "node_modules\@capacitor\push-notifications")) { npm install --no-audit --no-fund; Check "npm install" }
  npx vite build --mode android; Check "The web build"
  # The Android project does not exist yet the first time: create it (needs the web build above).
  if (-not (Test-Path "android")) { npx cap add android; Check "cap add android" }
  npx cap sync android; Check "cap sync"
} finally { Pop-Location }

# Always upright (the phone's auto-rotate never turns the app sideways).
Lock-Portrait (Join-Path $dst "android\app\src\main\AndroidManifest.xml")

$gsDst = Join-Path $dst "android\app\google-services.json"
if ($push -eq "true") {
  Copy-Item $gs $gsDst -Force
  Add-NotificationPermission (Join-Path $dst "android\app\src\main\AndroidManifest.xml")
} elseif (Test-Path $gsDst) { Remove-Item $gsDst -Force }

# 4. Android build.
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
  $out = Join-Path $Work "MoriSafe-admin.apk"
  Copy-Item $apk $out -Force
} finally { Pop-Location }

$f = Get-Item $out
Write-Host ""
Write-Host "Built a $kind admin APK for $Link" -ForegroundColor Green
Write-Host ("  {0}  ({1} MB, {2})" -f $f.FullName, [math]::Round($f.Length / 1MB, 1), $f.LastWriteTime)
if ($push -eq "true") { Write-Host "  New-report alerts: ON (Firebase file found)" } else { Write-Host "  New-report alerts: OFF (no admin\google-services.json for mu.morisafe.admin)" }
Start-Process explorer.exe "/select,`"$($f.FullName)`""
