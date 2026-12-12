Building the two Android apps on the Windows laptop
===================================================
build-both.bat        builds both apps in one go (double-click it, or run it from a terminal)
build-here.ps1        builds the citizen app    -> C:\mb\MoriSafe-app.apk
build-admin-here.ps1  builds the admin app      -> C:\mb\MoriSafe-admin.apk

Why C:\mb: the project folder may sit inside OneDrive, whose file locking breaks Gradle. So the apps are built from a plain
copy in C:\mb\app and C:\mb\admin, and the APKs are written next to them.

These three scripts only build what is already in C:\mb. They do not copy anything from the project folder. To bring
changed code across, run the project's own scripts once from the morisafe folder (they refresh the C:\mb copies first):

    powershell -ExecutionPolicy Bypass -File build-apk.ps1 -Link https://morisafe.YOURNAME.workers.dev
    powershell -ExecutionPolicy Bypass -File build-admin-apk.ps1 -Link https://morisafe.YOURNAME.workers.dev

The first run creates C:\mb\app and C:\mb\admin and writes a .env.android in each (the server address, and
VITE_PUSH_ENABLED=true only when that app's android\app\google-services.json from Firebase exists). After that, copy
build-both.bat, build-here.ps1 and build-admin-here.ps1 from this folder into C:\mb.

Every time, when nothing in the app code changed
    C:\mb\build-both.bat                                          (keeps the address from the last build)
    C:\mb\build-both.bat https://morisafe.YOURNAME.workers.dev    (sets a new address)

The address is the permanent Cloudflare Worker address (see edge\README.txt). Because it never changes, the apps only
need rebuilding when the app code changes, not when the tablet's tunnel address changes.

Needs: Node.js 20 or newer, a Java 21 JDK (looked for in %LOCALAPPDATA%\Programs\MicrosoftJDK) and the Android SDK
(%LOCALAPPDATA%\Android\Sdk).

Signed or debug: if C:\mb\app\android\keystore.properties (and C:\mb\admin\android\keystore.properties) exists, the build is
a signed release APK that can update an installed copy. Without it, a debug APK is built, which is fine for demos. The
signing key (.jks) and keystore.properties are secrets: keep them only on the laptop, never in the project folder, a zip or Git.
Both app scripts also keep the citizen app locked to portrait and named "MoriSafe".
