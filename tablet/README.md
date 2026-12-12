# MoriSafe on an Android tablet (Termux)

The tablet runs the same FastAPI server as the laptop. The database stays on Supabase, so nothing is lost if the tablet is switched off.

How phones reach it: **phones -> your permanent address (a free Cloudflare Worker) -> a Cloudflare tunnel -> the tablet.**
The tunnel address changes whenever the tunnel is replaced, but the Worker's address never does, so the apps never need rebuilding.
A watcher on the tablet repairs the server and the tunnel by itself and tells the Worker the new tunnel address.

## One-time setup

**On the laptop** (PowerShell, in the morisafe folder):

    powershell -ExecutionPolicy Bypass -File tablet\make-tablet-zip.ps1

This makes `MoriSafe-tablet.zip` in your TEMP folder (Explorer opens on it). It includes `server\.env`, which holds your Supabase key, so move it by USB cable and delete it afterwards. Add `-Rebuild` if you have changed the app or admin.

**On the tablet:**

1. Install **Termux from F-Droid** (not the Play Store version) and open it.
2. `termux-setup-storage` (tap Allow)
3. Copy the zip into the tablet's Download folder (USB cable), then in Termux:

       cd ~ && unzip -o ~/storage/downloads/MoriSafe-tablet.zip
       bash ~/morisafe/tablet/setup-tablet.sh

   Takes 10-20 minutes, only the first time.
4. Settings > Apps > Termux > Battery > **Unrestricted** (so Android does not stop it).

## The permanent address (one time, free)

1. **Laptop:** double-click `edge\deploy-edge.bat`. It signs in to your free Cloudflare account, puts the Worker online, and writes `morisafe-edge.txt` (the address and a shared key).
2. Copy `morisafe-edge.txt` to the tablet's Download folder.
3. **Tablet:** `bash ~/morisafe/tablet/edge-setup.sh` (it stores the address and key in `server/.env`, then removes the file).
4. Delete `morisafe-edge.txt` from the laptop too. It holds the shared key.
5. Build the apps once with the permanent address: `C:\mb\build-both.bat https://morisafe.YOURNAME.workers.dev`

## Every time

    bash ~/morisafe/tablet/start-tablet.sh

It prints the address and the admin link. Keep Termux open and the tablet plugged in; the screen may turn off. Stop with `bash ~/morisafe/tablet/stop-tablet.sh`.

## What the watcher does (every 20 seconds)

- Server stops answering (3 checks in a row): starts it again. The address does not change.
- No internet on the tablet: waits. It does not open new tunnels while the Wi-Fi is down.
- Cloudflare forgets the tunnel ("Tunnel not found"), or the tunnel stops answering while the internet works: opens a new tunnel and tells the Worker. Visitors see "MoriSafe is reconnecting" for about a minute and then it works again.
- The Worker cannot reach the tablet although the tunnel is fine: tells the Worker again. It also does this every 15 minutes anyway.

Everything it does is written to `~/morisafe/tablet/logs/watchdog.log`:

    tail -n 20 ~/morisafe/tablet/logs/watchdog.log

## If the tablet is off or has no Wi-Fi

Phones see "MoriSafe is reconnecting". When the tablet is back, start-tablet.sh (or the watcher, if Termux was left running) reconnects it. Nothing is lost: reports live in Supabase.

## Without the permanent address

Skip the section above and start-tablet.sh still works, but it prints a temporary `trycloudflare.com` link that changes whenever the tunnel is replaced. The web links work immediately; an installed APK has the old link baked in and must be rebuilt.

## After changing the app on the laptop

Re-make the zip with `-Rebuild`, copy it over, and unzip it **without touching the tablet's own settings file** (the tablet's `server/.env` holds the permanent address, the shared key and the email settings, and the laptop's copy does not have them):

    cd ~ && unzip -o ~/storage/downloads/MoriSafe-tablet.zip -x 'morisafe/server/.env'

Then run start-tablet.sh. No need to run setup again.

Logs are in `~/morisafe/tablet/logs/`.
