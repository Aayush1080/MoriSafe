#!/data/data/com.termux/files/usr/bin/bash
# Stops the MoriSafe server, the tunnel and the watcher on this tablet.
ROOT="${MORISAFE_ROOT:-$(cd "$(dirname "$0")/.." && pwd)}"
LOGS="$ROOT/tablet/logs"
# The watcher first, so it does not restart what we are about to stop.
for f in watchdog.pid server.pid tunnel.pid; do [ -f "$LOGS/$f" ] && kill "$(cat "$LOGS/$f")" 2>/dev/null; rm -f "$LOGS/$f"; done
pkill -f "tablet/watchdog.sh" 2>/dev/null
pkill -f "uvicorn server:app" 2>/dev/null
pkill -f "cloudflared tunnel" 2>/dev/null
termux-wake-unlock 2>/dev/null
echo "MoriSafe stopped."
