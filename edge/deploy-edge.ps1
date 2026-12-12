# Puts the MoriSafe Worker on your Cloudflare account and prepares the files the tablet needs.
# Run it by double-clicking deploy-edge.bat. It is safe to run again (for example after the Worker code changes).
$ErrorActionPreference = 'Stop'
Set-Location $PSScriptRoot

function Fail($msg) { Write-Host ""; Write-Host $msg -ForegroundColor Red; exit 1 }
# Wrangler runs through cmd.exe (npx.cmd), the most reliable way to start it from PowerShell on Windows. The version is pinned
# to the one this was tested with. Commands you answer (sign-in, upload) run normally; the ones whose output we read run with
# no keyboard attached, so wrangler never stops to ask a question we cannot see.
$WR = 'wrangler@4.170.0'
function Wrangler([string]$what) { cmd /c "npx --yes $WR $what" }
function WranglerText([string]$what) { (cmd /c "npx --yes $WR $what < nul 2>&1" | Out-String) }

if (-not (Get-Command node -ErrorAction SilentlyContinue)) { Fail "Node.js is not installed on this computer (you already use it to build the apps). Install it from nodejs.org and run this again." }

Write-Host "1/5  Signing in to Cloudflare (a browser window opens the first time; click Allow)..." -ForegroundColor Cyan
function SignedIn { $w = WranglerText 'whoami'; return ($w -notmatch 'not authenticated' -and $w -match '@') }
if (-not (SignedIn)) {
  Wrangler 'login'
  if (-not (SignedIn)) { Wrangler 'auth login' }
  if (-not (SignedIn)) {
    Fail ("Not signed in to Cloudflare yet. Open PowerShell and run:`n    npx --yes $WR login`nClick Allow in the browser, then double-click deploy-edge.bat again.")
  }
}

Write-Host "2/5  Preparing the storage the Worker uses (one small KV store)..." -ForegroundColor Cyan
$toml = Get-Content wrangler.toml -Raw
if ($toml -match 'REPLACED-BY-DEPLOY-SCRIPT') {
  $id = $null
  $out = WranglerText 'kv namespace create LINK'
  if ($out -match '(?:"id"\s*:|\bid\s*=)\s*"([0-9a-f]{32})"') { $id = $Matches[1] }
  if (-not $id) {
    # Probably it already exists from an earlier run: look it up by name.
    $list = WranglerText 'kv namespace list'
    $start = $list.IndexOf('['); $end = $list.LastIndexOf(']')
    if ($start -ge 0 -and $end -gt $start) {
      $found = ($list.Substring($start, $end - $start + 1) | ConvertFrom-Json) | Where-Object { $_.title -like '*LINK' } | Select-Object -First 1
      if ($found) { $id = $found.id }
    }
  }
  if (-not $id) { $id = (Read-Host "Could not find it by itself. Paste the KV namespace id (32 letters and digits) from the Cloudflare dashboard").Trim() }
  if ($id -notmatch '^[0-9a-f]{32}$') { Fail "That does not look like a KV namespace id." }
  ($toml -replace 'REPLACED-BY-DEPLOY-SCRIPT', $id) | Set-Content wrangler.toml -Encoding ascii
}

Write-Host "3/5  Uploading the Worker (the first time, it asks you to choose a name for your workers.dev address)..." -ForegroundColor Cyan
Wrangler 'deploy'
if ($LASTEXITCODE -ne 0) { Fail "The upload failed. Read the red lines above." }

Write-Host "4/5  Setting the shared key..." -ForegroundColor Cyan
$keyFile = Join-Path $PSScriptRoot 'morisafe-edge.txt'
$existingKey = $null
if (Test-Path $keyFile) { $m = Select-String -Path $keyFile -Pattern '^PROXY_KEY=([0-9a-f]{48})$'; if ($m) { $existingKey = $m.Matches[0].Groups[1].Value } }
if ($existingKey) { $key = $existingKey } else {
  $bytes = New-Object byte[] 24
  $rng = [System.Security.Cryptography.RandomNumberGenerator]::Create(); $rng.GetBytes($bytes)
  $key = ([BitConverter]::ToString($bytes)).Replace('-', '').ToLower()
}
$key | cmd /c "npx --yes $WR secret put PROXY_KEY"
if ($LASTEXITCODE -ne 0) { Fail "Could not save the shared key." }

Write-Host ""
Write-Host "5/5  Which address did the upload print? It looks like https://morisafe.something.workers.dev" -ForegroundColor Cyan
$edge = (Read-Host "Paste it here").Trim().TrimEnd('/')
if ($edge -notmatch '^https://[a-z0-9-]+(\.[a-z0-9-]+)*\.workers\.dev$') { Fail "That is not a workers.dev address." }

"EDGE_URL=$edge", "PROXY_KEY=$key" | Set-Content $keyFile -Encoding ascii

Write-Host ""
Write-Host "Done." -ForegroundColor Green
Write-Host "Your permanent address:  $edge"
Write-Host ""
Write-Host "Next:"
Write-Host "  1. Copy  $keyFile  to the tablet's Download folder (USB cable). It holds the shared key: keep it private."
Write-Host "  2. On the tablet, in Termux, follow the steps in the instructions (bash ~/morisafe/tablet/edge-setup.sh)."
Write-Host "  3. When that works, delete morisafe-edge.txt from the Download folder and from this computer."
