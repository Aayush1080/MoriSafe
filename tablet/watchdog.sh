#!/data/data/com.termux/files/usr/bin/bash
# Runs in the background after start-tablet.sh. Every few seconds it checks the server and the tunnel, and repairs them:
#   - server not answering         -> starts it again (same address)
#   - tunnel gone ("Tunnel not found", or its address stops answering while the internet works)
#                                  -> opens a new tunnel and tells the permanent address about it
# While the tablet has no internet it simply waits. Everything it does is written to tablet/logs/watchdog.log.
HERE="$(cd "$(dirname "$0")" && pwd)"
. "$HERE/lib.sh"

EVERY="${WATCH_EVERY:-20}"          # seconds between checks
REREG="${REREG_EVERY_LOOPS:-45}"    # tell the permanent address again every this many checks (about 15 minutes)
URL="$(cat "$ROOT/tablet/link.txt" 2>/dev/null)"
bad_server=0; bad_tunnel=0; bad_edge=0; loops=0

new_tunnel() {
  log "opening a new tunnel ($1)"
  if start_tunnel; then
    URL="$TUNNEL_URL"; log "new tunnel $URL"
    if [ -n "$EDGE_URL" ]; then
      if register_link "$URL"; then log "permanent address updated"; else log "could not update the permanent address yet; will retry"; bad_edge=3; fi
    fi
  else
    log "the new tunnel did not open; will retry"
  fi
  bad_tunnel=0
}

log "watcher started (permanent address: ${EDGE_URL:-none})"
while true; do
  sleep "$EVERY"
  loops=$((loops + 1))

  # 1. the server itself
  if server_ok; then bad_server=0; else
    bad_server=$((bad_server + 1))
    if [ "$bad_server" -ge 3 ]; then log "server not answering; starting it again"; if start_server; then log "server is back"; else log "server did not start (see logs/server.log)"; fi; bad_server=0; fi
  fi

  # 2. no internet: nothing else can be judged, so wait
  if ! internet_ok; then bad_tunnel=0; bad_edge=0; continue; fi

  # 3. the tunnel
  if tail -n 5 "$LOGS/tunnel.log" 2>/dev/null | grep -q "Tunnel not found"; then
    new_tunnel "Cloudflare no longer knows the tunnel"
  elif [ -n "$URL" ] && ! curl -s -m 15 -o /dev/null -f "$URL/api/health"; then
    bad_tunnel=$((bad_tunnel + 1))
    server_ok && [ "$bad_tunnel" -ge 3 ] && new_tunnel "the tunnel address stopped answering"
  else
    bad_tunnel=0
  fi

  # 4. the permanent address: if it cannot reach us although the tunnel works, tell it again
  if [ -n "$EDGE_URL" ]; then
    if edge_ok; then bad_edge=0; else
      bad_edge=$((bad_edge + 1))
      if [ "$bad_edge" -ge 3 ] && [ -n "$URL" ]; then if register_link "$URL"; then log "permanent address was not reaching us; told it again"; else log "permanent address still unreachable"; fi; bad_edge=0; fi
    fi
    if [ $((loops % REREG)) -eq 0 ] && [ -n "$URL" ]; then register_link "$URL" || log "periodic update of the permanent address failed"; fi
  fi
done
