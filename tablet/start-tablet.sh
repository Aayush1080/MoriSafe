#!/data/data/com.termux/files/usr/bin/bash
# Starts the MoriSafe server, an HTTPS tunnel, and a watcher that repairs both if they stop.
#   bash ~/morisafe/tablet/start-tablet.sh
# Leave Termux open (do not swipe it away) and keep the tablet plugged in.
HERE="$(cd "$(dirname "$0")" && pwd)"
. "$HERE/lib.sh"

bash "$HERE/stop-tablet.sh" >/dev/null 2>&1 || true
termux-wake-lock 2>/dev/null || true

echo "Starting the server..."
if ! start_server; then echo "The server did not start. Last lines of the log:"; tail -n 25 "$LOGS/server.log"; exit 1; fi

echo "Opening the HTTPS link..."
if ! start_tunnel; then echo "The link did not open. See $LOGS/tunnel.out"; tail -n 15 "$LOGS/tunnel.out"; exit 1; fi

shown="$TUNNEL_URL"
if [ -n "$EDGE_URL" ] && [ -n "$PROXY_KEY" ]; then
  echo "Telling the permanent address where this tablet is..."
  if register_link "$TUNNEL_URL"; then
    echo "Waiting for the permanent address to switch over (up to 2 minutes)..."
    for i in $(seq 1 24); do edge_ok && break; sleep 5; done
    if edge_ok; then shown="$EDGE_URL"; else echo "(The permanent address did not answer yet. The watcher keeps trying.)"; shown="$EDGE_URL"; fi
  else
    echo "Could not reach the permanent address. The watcher keeps trying. Temporary link: $TUNNEL_URL"
  fi
fi

nohup bash "$HERE/watchdog.sh" > "$LOGS/watchdog.out" 2>&1 &
echo $! > "$LOGS/watchdog.pid"

health="$(curl -s -o /dev/null -w '%{http_code}' http://127.0.0.1:8000/api/health)"
echo
echo "MoriSafe is online (tablet server)"
echo "  Phones (app):  $shown"
echo "  Admin:         $shown/admin"
if [ -z "$EDGE_URL" ]; then echo "  (No permanent address set up: this link changes whenever the tunnel is replaced. See edge-setup.sh.)"; fi
if [ "$health" = "200" ]; then echo "  Database:      connected"; else echo "  Database:      NOT reachable (health check returned $health) - check the Supabase values in server/.env"; fi
echo
echo "Keep Termux open. The watcher repairs the server and the tunnel by itself (log: tablet/logs/watchdog.log)."
echo "Stop with:  bash ~/morisafe/tablet/stop-tablet.sh"
