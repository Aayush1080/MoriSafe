# Packs the MoriSafe server (with its built website) into one zip to copy to the tablet.
# Run in PowerShell from the project folder:
#   powershell -ExecutionPolicy Bypass -File tablet\make-tablet-zip.ps1
# Add -Rebuild after you change the app or the admin dashboard (it rebuilds server\site first).
# The zip contains server\.env (your Supabase key). It is written to %TEMP% (not OneDrive). Move it by USB cable and delete it afterwards.
param([switch]$Rebuild)
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
$server = Join-Path $root "server"
$envFile = Join-Path $server ".env"

if (-not (Test-Path $envFile)) { Write-Host "server\.env is missing." -ForegroundColor Red; exit 1 }
if ((Get-Content $envFile -Raw) -match "PASTE-SERVICE-ROLE-KEY-HERE") { Write-Host "server\.env still needs your Supabase service_role key." -ForegroundColor Red; exit 1 }

# The website the server hands out (app at /, dashboard at /admin). Built the same way as start-phone.ps1 does.
$site = Join-Path $server "site"
if ($Rebuild -or -not (Test-Path (Join-Path $site "app\index.html")) -or -not (Test-Path (Join-Path $site "admin\index.html"))) {
  Write-Host "Building the app and admin website..."
  foreach ($d in "app", "admin") {
    Push-Location (Join-Path $root $d)
    if (-not (Test-Path node_modules)) { npm install --no-audit --no-fund | Out-Null }
    npx vite build --mode phone | Out-Null
    Pop-Location
  }
  if (Test-Path $site) { Remove-Item -Recurse -Force $site }
  New-Item -ItemType Directory $site | Out-Null
  Copy-Item -Recurse (Join-Path $root "app\dist") (Join-Path $site "app")
  Copy-Item -Recurse (Join-Path $root "admin\dist") (Join-Path $site "admin")
}

Add-Type -AssemblyName System.IO.Compression
Add-Type -AssemblyName System.IO.Compression.FileSystem
$zipPath = Join-Path $env:TEMP "MoriSafe-tablet.zip"
if (Test-Path $zipPath) { Remove-Item $zipPath -Force }
$skipDirs = @(".venv", "__pycache__", "tests", "devstack", ".pytest_cache", "logs")
$script:count = 0
$zip = [System.IO.Compression.ZipFile]::Open($zipPath, [System.IO.Compression.ZipArchiveMode]::Create)
function Add-Tree([string]$dir, [string]$prefix) {
  foreach ($item in Get-ChildItem -LiteralPath $dir -Force) {
    if ($item.PSIsContainer) {
      if ($skipDirs -contains $item.Name) { continue }
      Add-Tree $item.FullName ($prefix + "/" + $item.Name)
    } else {
      if ($item.Name -eq "firebase-key.json" -or $item.Extension -eq ".pyc") { continue }
      [void][System.IO.Compression.ZipFileExtensions]::CreateEntryFromFile($zip, $item.FullName, ($prefix + "/" + $item.Name), [System.IO.Compression.CompressionLevel]::Optimal)
      $script:count++
    }
  }
}
try {
  Add-Tree $server "morisafe/server"
  Add-Tree (Join-Path $root "tablet") "morisafe/tablet"
} finally { $zip.Dispose() }

$mb = [math]::Round((Get-Item $zipPath).Length / 1MB, 1)
Write-Host ""
Write-Host "Made $zipPath ($mb MB, $($script:count) files)" -ForegroundColor Green
Write-Host "Copy it to the tablet's Download folder (USB cable is best), then delete this zip from the laptop."
Start-Process explorer.exe "/select,`"$zipPath`""
