#!/data/data/com.termux/files/usr/bin/bash
# Shared helpers for start-tablet.sh, watchdog.sh and edge-setup.sh. Not run by itself.
ROOT="${MORISAFE_ROOT:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}"
LOGS="$ROOT/tablet/logs"; mkdir -p "$LOGS"
ENVF="$ROOT/server/.env"

# Reads one value from server/.env without printing anything.
env_get() { grep -m1 "^$1=" "$ENVF" 2>/dev/null | cut -d= -f2- | tr -d '\r' | sed -e 's/^"//' -e 's/"$//' -e "s/^'//" -e "s/'\$//"; }
EDGE_URL="$(env_get EDGE_URL)"; EDGE_URL="${EDGE_URL%/}"
PROXY_KEY="$(env_get PROXY_KEY)"

log() { echo "$(date '+%Y-%m-%d %H:%M:%S') $*" >> "$LOGS/watchdog.log"; }

server_ok() { curl -s -m 5 -o /dev/null -f http://127.0.0.1:8000/api/health; }

start_server() {
  pkill -f "uvicorn server:app" 2>/dev/null; sleep 1
  nohup proot-distro login debian --bind "$ROOT:/morisafe" -- bash -lc \
    'cd /morisafe/server && exec .venv/bin/python -m uvicorn server:app --host 127.0.0.1 --port 8000 --proxy-headers --forwarded-allow-ips 127.0.0.1' \
    > "$LOGS/server.log" 2>&1 &
  echo $! > "$LOGS/server.pid"
  local i; for i in $(seq 1 "${SERVER_WAIT:-60}"); do server_ok && return 0; sleep 1; done
  return 1
}

# Opens a fresh tunnel (the old one, if any, is stopped) and puts its address in TUNNEL_URL and tablet/link.txt.
start_tunnel() {
  pkill -f "cloudflared tunnel" 2>/dev/null; sleep 1
  : > "$LOGS/tunnel.log"
  nohup cloudflared tunnel --no-autoupdate --url http://127.0.0.1:8000 --logfile "$LOGS/tunnel.log" > "$LOGS/tunnel.out" 2>&1 &
  echo $! > "$LOGS/tunnel.pid"
  TUNNEL_URL=""
  local i; for i in $(seq 1 "${TUNNEL_WAIT:-60}"); do
    TUNNEL_URL="$(grep -ho 'https://[a-z0-9-]*\.trycloudflare\.com' "$LOGS/tunnel.log" "$LOGS/tunnel.out" 2>/dev/null | head -n 1)"
    [ -n "$TUNNEL_URL" ] && break
    sleep 1
  done
  [ -n "$TUNNEL_URL" ] || return 1
  echo "$TUNNEL_URL" > "$ROOT/tablet/link.txt"
  return 0
}

# Tells the Cloudflare Worker where the tablet is now. The key goes in through a private file, never on the command line.
register_link() {
  [ -n "$EDGE_URL" ] && [ -n "$PROXY_KEY" ] || return 2
  local hdr="$LOGS/.edge-header" code
  ( umask 077; printf 'x-morisafe-proxy-key: %s\n' "$PROXY_KEY" > "$hdr" )
  code="$(curl -s -m 20 -o /dev/null -w '%{http_code}' -X POST "$EDGE_URL/__morisafe/register" -H "@$hdr" -H 'Content-Type: application/json' -d "{\"url\":\"$1\"}")"
  rm -f "$hdr"
  [ "$code" = "200" ]
}

# True when the permanent address reaches the server (it can take up to a minute after a change).
edge_ok() { [ -n "$EDGE_URL" ] && curl -s -m 15 -o /dev/null -f "$EDGE_URL/api/health"; }

internet_ok() { curl -s -m 8 -o /dev/null -f https://www.cloudflare.com/cdn-cgi/trace; }
