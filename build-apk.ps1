# Builds the MoriSafe Android app (APK) for a given server link.
#   cd to the morisafe folder, then:
#   powershell -ExecutionPolicy Bypass -File build-apk.ps1 -Link https://your-link.trycloudflare.com
# The link is baked into the APK, so rebuild whenever it changes (the quick-tunnel link changes each time the server restarts).
# It builds in C:\mb (outside OneDrive, whose file locks break Gradle) and writes C:\mb\MoriSafe-app.apk.
#   - If android\keystore.properties exists in the build copy, it builds a signed release APK.
#   - Otherwise it builds a debug APK (Android signs it automatically; fine for demos and testing).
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

# The name shown under the app icon and in the app list. cap sync never changes it after the first build, so it is set here.
function Set-AppName([string]$strings, [string]$name) {
  $xml = [System.IO.File]::ReadAllText($strings)
  $new = $xml -replace '(<string name="app_name">)[^<]*(</string>)', ('${1}' + $name + '${2}')
  $new = $new -replace '(<string name="title_activity_main">)[^<]*(</string>)', ('${1}' + $name + '${2}')
  if ($new -ne $xml) { [System.IO.File]::WriteAllText($strings, $new, (New-Object System.Text.UTF8Encoding($false))) }
}

$src = Join-Path $root "app"
$dst = Join-Path $Work "app"
New-Item -ItemType Directory -Force $Work | Out-Null

# 1. Working copy outside OneDrive. First time: everything. Afterwards: refresh the code only (keeps node_modules and Gradle caches).
if (-not (Test-Path $dst)) {
  Write-Host "Creating the build copy in $dst ..."
  robocopy $src $dst /E /XD node_modules dist build .gradle /NFL /NDL /NJH /NJS | Out-Null
} else {
  robocopy (Join-Path $src "src") (Join-Path $dst "src") /MIR /NFL /NDL /NJH /NJS | Out-Null
  foreach ($f in "index.html", "package.json", "package-lock.json", "vite.config.js", "capacitor.config.json") {
    if (Test-Path (Join-Path $src $f)) { Copy-Item (Join-Path $src $f) $dst -Force }
  }
}

# 2. Point the app at the server and build the web part.
#    Push notifications are switched on only when the Firebase file google-services.json exists
#    (app\android\app\google-services.json): the app crashes at start if push is on without it.
$gs = Join-Path $src "android\app\google-services.json"
$gsDst = Join-Path $dst "android\app\google-services.json"
if (Test-Path $gs) { New-Item -ItemType Directory -Force (Split-Path $gsDst) | Out-Null; Copy-Item $gs $gsDst -Force }
$push = if (Test-Path $gsDst) { "true" } else { "false" }
"VITE_API_URL=$Link", "VITE_PUSH_ENABLED=$push" | Set-Content -Encoding ascii (Join-Path $dst ".env.android")
Push-Location $dst
try {
  if (-not (Test-Path "node_modules")) { npm install --no-audit --no-fund; Check "npm install" }
  npx vite build --mode android; Check "The web build"
  npx cap sync android; Check "cap sync"
} finally { Pop-Location }

# 2b. Always upright, and the app is called just MoriSafe.
$main = Join-Path $dst "android\app\src\main"
Lock-Portrait (Join-Path $main "AndroidManifest.xml")
Set-AppName (Join-Path $main "res\values\strings.xml") "MoriSafe"

# 3. Android build.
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
  $out = Join-Path $Work "MoriSafe-app.apk"
  Copy-Item $apk $out -Force
} finally { Pop-Location }

$f = Get-Item $out
Write-Host ""
Write-Host "Built a $kind APK for $Link" -ForegroundColor Green
Write-Host ("  {0}  ({1} MB, {2})" -f $f.FullName, [math]::Round($f.Length / 1MB, 1), $f.LastWriteTime)
if ($push -eq "true") { Write-Host "  Push notifications: ON (Firebase file found)" } else { Write-Host "  Push notifications: OFF (no google-services.json)" }
Start-Process explorer.exe "/select,`"$($f.FullName)`""
