#!/data/data/com.termux/files/usr/bin/bash
# ONE-TIME setup of the MoriSafe server on an Android tablet, inside Termux.
#   bash ~/morisafe/tablet/setup-tablet.sh
# It installs a small Debian container (so the Python packages install normally), then the server's requirements.
# Takes about 10-20 minutes on Wi-Fi. Safe to run again.
set -e
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"

[ -f server/.env ] || { echo "server/.env is missing from the zip. Re-make the zip on the laptop."; exit 1; }
if grep -q "PASTE-SERVICE-ROLE-KEY-HERE" server/.env; then echo "server/.env still needs the Supabase service_role key."; exit 1; fi
if [ "$(uname -m)" != "aarch64" ]; then echo "This tablet is $(uname -m); the setup needs a 64-bit (aarch64) tablet. Stopping."; exit 1; fi

echo "[1/5] Termux packages..."
pkg update -y || true
yes | pkg upgrade -y || true
pkg install -y proot-distro cloudflared curl procps unzip

echo "[2/5] Debian container..."
if [ ! -d "$PREFIX/var/lib/proot-distro/installed-rootfs/debian" ]; then proot-distro install debian; fi

echo "[3/5] .env tidy-up (Windows line endings; push notifications are off on the tablet)..."
sed -i 's/\r$//' server/.env
if grep -q '^FIREBASE_SERVICE_ACCOUNT=.\+' server/.env; then
  sed -i 's/^FIREBASE_SERVICE_ACCOUNT=.*/FIREBASE_SERVICE_ACCOUNT=/' server/.env
  echo "      FIREBASE_SERVICE_ACCOUNT cleared (the key file is not copied to the tablet)."
fi

echo "[4/5] Python and the server's packages (the slow part)..."
proot-distro login debian --bind "$ROOT:/morisafe" -- bash -lc '
  set -e
  export DEBIAN_FRONTEND=noninteractive
  apt-get update -y
  apt-get install -y python3 python3-venv python3-pip ca-certificates tzdata
  cd /morisafe/server
  rm -rf .venv
  python3 -m venv .venv
  .venv/bin/pip install --upgrade pip
  .venv/bin/pip install -r requirements.txt
  .venv/bin/python -c "import app.main; print(\"server code imports fine\")"
'

echo "[5/5] Done."
chmod +x tablet/*.sh
echo
echo "Next:  bash ~/morisafe/tablet/start-tablet.sh"
