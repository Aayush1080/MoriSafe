#!/data/data/com.termux/files/usr/bin/bash
# Starts the MoriSafe server + an HTTPS link on this tablet.
#   bash ~/morisafe/tablet/start-tablet.sh
# Leave Termux open (do not swipe it away) and keep the tablet plugged in. The link changes every time you start.
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
LOGS="$ROOT/tablet/logs"; mkdir -p "$LOGS"
bash "$ROOT/tablet/stop-tablet.sh" >/dev/null 2>&1 || true
termux-wake-lock 2>/dev/null || true

echo "Starting the server..."
nohup proot-distro login debian --bind "$ROOT:/morisafe" -- bash -lc \
  'cd /morisafe/server && exec .venv/bin/python -m uvicorn server:app --host 127.0.0.1 --port 8000 --proxy-headers --forwarded-allow-ips 127.0.0.1' \
  > "$LOGS/server.log" 2>&1 &
echo $! > "$LOGS/server.pid"

up=""
for i in $(seq 1 60); do
  if curl -s -o /dev/null http://127.0.0.1:8000/api; then up=1; break; fi
  sleep 1
done
if [ -z "$up" ]; then echo "The server did not start. Last lines of the log:"; tail -n 25 "$LOGS/server.log"; exit 1; fi

echo "Opening the HTTPS link..."
: > "$LOGS/tunnel.log"
nohup cloudflared tunnel --no-autoupdate --url http://127.0.0.1:8000 --logfile "$LOGS/tunnel.log" > "$LOGS/tunnel.out" 2>&1 &
echo $! > "$LOGS/tunnel.pid"

url=""
for i in $(seq 1 60); do
  url="$(grep -ho 'https://[a-z0-9-]*\.trycloudflare\.com' "$LOGS/tunnel.log" "$LOGS/tunnel.out" 2>/dev/null | head -n 1)"
  [ -n "$url" ] && break
  sleep 1
done
if [ -z "$url" ]; then echo "The link did not open. See $LOGS/tunnel.out"; tail -n 15 "$LOGS/tunnel.out"; exit 1; fi

echo "$url" > "$ROOT/tablet/link.txt"
health="$(curl -s -o /dev/null -w '%{http_code}' http://127.0.0.1:8000/api/health)"
echo
echo "MoriSafe is online (tablet server)"
echo "  Phones (app):  $url"
echo "  Admin:         $url/admin"
if [ "$health" = "200" ]; then echo "  Database:      connected"; else echo "  Database:      NOT reachable (health check returned $health) - check the Supabase values in server/.env"; fi
echo
echo "Keep Termux open. Stop with:  bash ~/morisafe/tablet/stop-tablet.sh"
