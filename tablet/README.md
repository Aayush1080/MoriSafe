# MoriSafe on an Android tablet (Termux)

The tablet runs the same FastAPI server as the laptop. The database stays on Supabase, so nothing is lost if the tablet is switched off.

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

## Every time

    bash ~/morisafe/tablet/start-tablet.sh

It prints the phone link and the admin link. Keep Termux open and the tablet plugged in; the screen may turn off. Stop with `bash ~/morisafe/tablet/stop-tablet.sh`.

The link changes each start. The web links work immediately; an installed APK has the old link baked in and must be rebuilt with the new one.

## After changing the app on the laptop

Re-make the zip with `-Rebuild`, copy it over, run the `unzip -o` line again, then start-tablet.sh. No need to run setup again.

Logs are in `~/morisafe/tablet/logs/`.
