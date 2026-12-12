#!/data/data/com.termux/files/usr/bin/bash
# One-time: reads morisafe-edge.txt (made on the laptop by deploy-edge.bat) from the Download folder and stores
# the permanent address and the shared key in server/.env. Then it removes the file.
#   bash ~/morisafe/tablet/edge-setup.sh
HERE="$(cd "$(dirname "$0")" && pwd)"
. "$HERE/lib.sh"
FILE="${1:-$HOME/storage/downloads/morisafe-edge.txt}"

[ -f "$FILE" ] || { echo "Cannot find $FILE"; echo "Copy morisafe-edge.txt from the laptop into the tablet's Download folder first."; [ -d "$HOME/storage" ] || echo "(Termux cannot see the Download folder yet. Run  termux-setup-storage  and tap Allow, then try again.)"; exit 1; }
[ -f "$ENVF" ] || { echo "server/.env is missing."; exit 1; }
url="$(grep -m1 '^EDGE_URL=' "$FILE" | cut -d= -f2- | tr -d '\r ')"
key="$(grep -m1 '^PROXY_KEY=' "$FILE" | cut -d= -f2- | tr -d '\r ')"
echo "$url" | grep -Eq '^https://[a-z0-9-]+(\.[a-z0-9-]+)*\.workers\.dev$' || { echo "The address in the file does not look right."; exit 1; }
echo "$key" | grep -Eq '^[0-9a-f]{48}$' || { echo "The key in the file does not look right."; exit 1; }

grep -v -e '^EDGE_URL=' -e '^PROXY_KEY=' "$ENVF" > "$ENVF.new" || true
printf '\nEDGE_URL=%s\nPROXY_KEY=%s\n' "$url" "$key" >> "$ENVF.new"
mv "$ENVF.new" "$ENVF"
rm -f "$FILE"
echo "Saved. Your permanent address is:  $url"
echo "The file was removed from the Download folder (delete it on the laptop too)."
echo "Now start MoriSafe:  bash ~/morisafe/tablet/start-tablet.sh"
