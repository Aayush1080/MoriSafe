# MoriSafe

Community incident reporting and public alerts for Mauritius. Citizens report hazards (fire, accident,
flooding, falling debris, other) with a photo and location from their phone; administrators review each
report; approved reports appear in the public Alerts list and Map for 48 hours.

MoriSafe is not an emergency dispatch service. In immediate danger, call 999 (Police), 114 (SAMU) or 115 (Fire).

```
 Citizen app (app/)               Admin dashboard (admin/)
 web page or Android app          web page or Android app
            │  HTTPS                         │  HTTPS, admin session token
            └───────────────┬────────────────┘
                            ▼
        Cloudflare Worker  (edge/)  the one permanent address
                            │  forwards to the tablet's current tunnel address
                            ▼
        Cloudflare tunnel  (cloudflared, started from tablet/)
                            │
                            ▼
    MoriSafe API (server/)  FastAPI on an Android tablet, port 8000, this tablet only
    validation · photo checks · sessions · roles · audit · rate limits · proof-of-work
                            │  service-role key (server only)
                            ▼
                     Supabase project
   Postgres (reports, photos, audit, accounts) · Auth (admins) · private Storage bucket (photos)

   The server also calls: Gmail or any SMTP service (password-reset codes), Firebase Cloud Messaging (push alerts),
   and MyMemory or Google Translate (translation of report text).
```

## Where it runs now

| Part | Where | Details |
|---|---|---|
| API server | An Android tablet, in Termux (a Debian container) | `tablet/README.md`. A watcher restarts the server and tunnel by itself |
| Permanent address | A free Cloudflare Worker | `edge/`. Phones and browsers only ever use this address |
| Link to the tablet | A Cloudflare quick tunnel | Its address changes when it restarts; the Worker is told the new one automatically |
| Database, photos, admin sign-in | Supabase (free plan) | `server/migrations/` |
| Android apps (APK) | Built on a Windows laptop | `laptop-build/build-both.bat`, see "Android apps" below |

The Dockerfile and `render.yaml` are an alternative: one container on Render serving the app, dashboard and API. The
free Render plan sleeps when idle and blocks outgoing mail ports, so password-reset emails do not work there.

## Project structure

| Folder or file | What it is |
|---|---|
| `app/` | Citizen app: web and Android (Capacitor). `src/main.js` is the whole UI, `src/api.js` every call to the server, `src/pow.js` the human check. `public/` and `web-push/` hold browser push; `android/` is the generated Android project |
| `admin/` | Admin dashboard (React, Tailwind): web, and an Android app (`android/`) that stays signed in and receives new-report alerts |
| `server/` | API server (`server.py` → `app/`), database migrations, tests and a local test stack |
| `tablet/` | Runs the server on an Android tablet: set-up, start and stop scripts, and the watcher |
| `edge/` | The Cloudflare Worker that gives the tablet a permanent address |
| `laptop-build/` | Windows scripts that build both Android apps from a build copy in `C:\mb` |
| `build-apk.ps1`, `build-admin-apk.ps1` | Original per-app APK build scripts, run from this folder |
| `Dockerfile`, `render.yaml` | Alternative hosting on Render (see above) |
| `start-all.ps1` | Windows: runs API, dashboard and app on the laptop in one go |
| `start-phone.ps1` | Windows: runs everything behind a temporary public HTTPS link for phones |
| `e2e/` | Browser end-to-end test (see Testing) |
| `legacy/` | The original HTML prototypes, kept for reference |

## Requirements

- Python 3.12 or newer, Node.js 20 or newer, Git
- A free [Supabase](https://supabase.com) project (database, auth and photo storage)
- For the Android apps: Java 21 and the Android SDK (or Android Studio)
- For the tablet: Termux from F-Droid. For the permanent address: a free Cloudflare account
- Optional: an SMTP account (for example Gmail with an app password) so citizens can reset a forgotten password by
  email, and a Firebase project for push notifications

## Quick start on a laptop (Windows)

1. Set up the database once (step 1 below).
2. `copy server\.env.example server\.env` and fill in `SUPABASE_URL`, `SUPABASE_SERVICE_ROLE_KEY` and `APP_SECRET`.
3. `powershell -ExecutionPolicy Bypass -File start-all.ps1`

It creates the Python environment and installs packages on first run, then opens:
API http://localhost:8000/api/health · Dashboard http://localhost:5175/admin · App http://localhost:5174

To open it on phones over HTTPS from the laptop: `powershell -ExecutionPolicy Bypass -File start-phone.ps1`
(prints a temporary `trycloudflare.com` link that changes each run). For something that stays up, use the tablet.

## Step by step

### 1. Set up the database (Supabase SQL editor)

| File | What it does |
|---|---|
| `000_existing_schema.sql` | The starting schema (reports, admin list, access rules) |
| `001_api_gateway.sql` | Moves everything behind the API: new report columns, `report_photos`, `report_audit`, `devices`; closes direct access with the anon key |
| `002_accounts_and_review.sql` | Citizen accounts (`users`), police reports, duplicate merging, "still there?" answers (`report_feedback`), translation cache |
| `003_admin_push.sql` | `admin_devices`: phones of administrators that receive new-report alerts |
| `004_citizen_and_admin_updates.sql` | Optional photo on "still there?" answers; a phone's position stored to about 1 km for the "within 1 km" alerts |
| `005_password_reset.sql` | Recovery email and reset-code columns on `users`; one account per email address |
| `first_admin.sql` | Not a migration. Run by hand to make a Supabase Auth user the first administrator |
| `setup_all.sql` | Everything above in one script, **for a brand-new empty project only**. It stops without changing anything if any table already holds rows |

- **New project:** create it, run `setup_all.sql`, then add a user in Supabase → Authentication → Users and run
  `first_admin.sql` (edit the email in it first). `select * from public.admins;` must list that user.
- **Existing project:** back up first (Table Editor → `reports` → export to CSV), then run each numbered migration you
  have not run yet, in order. They are safe to run again and never delete reports.
- Roles: `admin` (everything, including accounts), `moderator` (review and edit, cannot delete), `viewer` (read only).

After step 1 the old HTML prototypes can no longer read or write reports, and old public photo links stop working.
That is intentional: anyone holding the anon key could previously read every photo, including pending ones.

### 2. Run the API server

```bash
cd server
python -m venv .venv && . .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env                               # then fill in the three required values
uvicorn server:app --reload --host 0.0.0.0 --port 8000
```

`SUPABASE_URL` and `SUPABASE_SERVICE_ROLE_KEY` are in Supabase → Project Settings → API.
`APP_SECRET` is yours to make: `python -c "import secrets; print(secrets.token_urlsafe(48))"`.
Open http://localhost:8000/api/health: it should say `{"status":"ok","database":"ok"}`. Interactive API docs: `/docs`.
The server refuses to start if a required value is missing.

Settings (all in `server/.env`; `.env.example` explains each one):

| Setting | Purpose |
|---|---|
| `SUPABASE_URL`, `SUPABASE_SERVICE_ROLE_KEY`, `APP_SECRET` | Required. The service-role key stays on the server. `APP_SECRET` signs sessions and hashes NIDs: keep it fixed |
| `ALLOWED_ORIGINS` | Browser origins allowed to call the API (the Android apps are `https://localhost` and `capacitor://localhost`) |
| `ADMIN_SESSION_HOURS`, `ADMIN_REMEMBER_DAYS` | Dashboard sign-in length (8 hours) and the Android admin app's (30 days) |
| `AUTO_DELETE_HOURS` | Reviewed reports (approved or rejected) are deleted this long after the decision, with their photos. 48; 0 = never. Preview with `python -m app.cleanup --dry-run` |
| `AUDIT_KEEP` | The admin audit log keeps the newest 100 entries |
| `MAX_UPLOAD_MB`, `PHOTO_BUCKET` | Photo size limit (10) and the private bucket name |
| `SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASSWORD`, `SMTP_FROM` | Email for password-reset codes. Leave empty to switch it off. Test with `python -m app.emailtest you@example.com` |
| `FIREBASE_SERVICE_ACCOUNT` | Path to (or JSON of) a Firebase service-account key, for push notifications. Empty = push off |
| `PROXY_KEY` | Shared with the Cloudflare Worker so the server can trust the visitor address it passes along. `tablet/edge-setup.sh` fills it in |
| `GOOGLE_TRANSLATE_API_KEY` | Optional. Without it translation uses the free MyMemory service |

**Windows, all three locally in one go:** `powershell -ExecutionPolicy Bypass -File start-all.ps1`
(API :8000, app :5174, dashboard :5175/admin).

### 3. Run the admin dashboard

```bash
cd admin
npm install
cp .env.example .env        # VITE_API_URL=http://localhost:8000, or your deployed API address
npm run dev                 # http://localhost:5173/admin
```

The dashboard has Overview (reports table, review checklist, history), Map, Users (citizen accounts), Analytics and
Settings (change your own password; administrators manage dashboard accounts). The server can also serve the built
dashboard at `/admin` and the built app at `/`, from `server/site/` (this is how the tablet and Docker image work).

### 4. Run the citizen app

```bash
cd app
npm install
cp .env.example .env        # VITE_API_URL = your server's HTTPS address
npm run dev                 # http://localhost:5174
```

### 5. Android apps

Both apps are Capacitor projects (`app/android`, `admin/android`; package names `mu.morisafe.app` and
`mu.morisafe.admin`). The server address is written into an APK when it is built, so build against the **permanent
address** (the Worker's `https://morisafe.<name>.workers.dev`) and the APK never needs rebuilding when the tunnel changes.
Android blocks plain `http://`, so the address must be HTTPS.

**With the laptop build copy (what is used now):** the apps are built in `C:\mb` (outside OneDrive, whose file locks break
Gradle). Run `build-apk.ps1 -Link https://morisafe.<name>.workers.dev` and `build-admin-apk.ps1 -Link ...` from the project
folder to refresh `C:\mb\app` and `C:\mb\admin` and build. When the app code has not changed, `laptop-build\build-both.bat`
(copied into `C:\mb`) rebuilds both without copying anything, keeping the last address or taking a new one. The results are
`C:\mb\MoriSafe-app.apk` and `C:\mb\MoriSafe-admin.apk`; `laptop-build\README.txt` has the details. The address and the push
switch are kept in `.env.android` in each build copy:

```
VITE_API_URL=https://morisafe.<name>.workers.dev
VITE_PUSH_ENABLED=true        # written automatically when android/app/google-services.json exists (see Notifications)
```

**By hand:** put the address in `app/.env.android`, then in `app/`: `npx vite build --mode android && npx cap sync android`,
and in `app/android/`: `gradlew.bat assembleRelease` (with `JAVA_HOME` set to Java 21). A release build is signed with
the key named in `app/android/keystore.properties` (the key file and that file are both git-ignored). Keep that key:
Android only accepts an update signed with the same key. Without it the scripts build a debug APK, which is fine for demos.

The citizen app is locked to portrait. iOS: `npx cap add ios` on a Mac, then open in Xcode; the code is platform-neutral.
On an iPhone the web app can also be added to the Home Screen.

### 6. Host it on a tablet (permanent address)

Full instructions are in `tablet/README.md` (the server, tunnel and watcher) and `edge/README.txt` (the Worker). In short:

1. On the laptop, `tablet\make-tablet-zip.ps1` packs the server and the built website; copy the zip to the tablet.
2. In Termux, `bash ~/morisafe/tablet/setup-tablet.sh` once, then `bash ~/morisafe/tablet/start-tablet.sh` every time.
3. Once, put the Worker on a free Cloudflare account (`edge/`), copy `morisafe-edge.txt` to the tablet, and run
   `bash ~/morisafe/tablet/edge-setup.sh`. Delete `morisafe-edge.txt` afterwards: it holds the shared key.
4. Build the apps once against the Worker's address.

## Demo script (about 4 minutes)

1. Phone: first launch asks you to create an account: full name, email (used to reset a forgotten password), NID
   (such as `A0101901234567`), optional phone and a password with at least 8 characters, a letter and a number.
   Pick Français or Kreol on that screen: the whole app switches, including report descriptions.
2. Report: step 1, choose the type and the place. The place must be within 500 m of where you are (the map shows the
   circle). Step 2, take the photo and describe it. Step 3, review and send. It says "Report received", and Alerts does
   **not** show it yet.
3. Send the same incident again from another account: it is merged, not duplicated.
4. Laptop: dashboard → sign in → one incident "+1 merged", with both photos. Approve opens the review checklist; all
   six points must be ticked. The history shows who approved it and when.
5. Phone: Alerts → the incident appears with its photo and type symbol; filter Citizens / Police; Map shows type symbols
   plus police stations, hospitals and fire stations. Come within 100 m of it and the app asks "Is it still there?"
   (an optional photo taken on the spot can be added); the dashboard shows the answers and the photos, and reviewers get
   an alert once 10 people say it is gone.
6. Dashboard → Mark resolved: the incident and its photos are deleted. (Approved and rejected reports are also deleted
   automatically 48 hours after the decision.)
7. Forgot password: sign-in screen → "Forgot password?" → email → 6-digit code → new password (needs the SMTP settings).
8. Admin Android app: sign in once and it stays signed in for 30 days; a new report sends reviewers a push alert (needs
   Firebase).

## API

All responses are JSON. Errors always look like `{"error": {"code": "...", "message": "...", "details": ...}}`.

| Method & path | Who | What |
|---|---|---|
| `GET /api/health` | anyone | Server and database status |
| `GET /api/reports` | anyone | Approved reports published in the last 48 h. Filters: `category`, `town`, `near_lat`+`near_lng`+`radius_km`, `lang=en\|fr\|mfe`. Includes `server_time`, `older` (over 24 h) and a signed `photo_url` (valid 1 h) |
| `GET /api/reports/{id}` | anyone | One public report; 404 if pending, rejected, resolved, archived or expired |
| `POST /api/reports` | signed-in citizen | Multipart: `category`, `custom_category` (Other), `location_name`, `latitude`, `longitude`, `my_latitude`, `my_longitude`, `observed_time` (HH:MM), `description`, `photo`, `client_ref`, `confirm_distinct`, `merge_into`. The incident must be within 500 m of `my_*`. Needs `X-Human-Proof`. Saved as **pending**. Same type within 500 m: merged into a pending incident, or 409 `possible_duplicate` for a published one |
| `GET /api/reports/mine` | signed-in citizen, or the device | Status of the reports this account (or phone) sent in the last 30 days |
| `POST /api/reports/{id}/feedback` | anyone | `still_there` true/false, with an optional photo, from someone passing near a published incident. One answer per person |
| `GET /api/auth/challenge?purpose=` | anyone | Single-use proof-of-work challenge (`register`, `login`, `report`, `reset`) |
| `POST /api/auth/register` | anyone | NID, name, email, password (+ optional phone). Needs `X-Human-Proof`. Returns a 30-day token |
| `POST /api/auth/login` | anyone | NID + password. Needs `X-Human-Proof`. 5 wrong passwords lock the account for 15 minutes |
| `GET /api/auth/me` | signed-in citizen | The account (the email is returned only as a hint such as `j***@gmail.com`) |
| `PUT /api/auth/me/email` | signed-in citizen | Add or change the recovery email (needs the password). For accounts made before email was required |
| `POST /api/auth/forgot` | anyone | Emails a 6-digit code, valid 15 minutes. The reply is the same whether or not the address has an account |
| `POST /api/auth/reset` | anyone | Email + code + new password. 5 wrong codes discard the code |
| `PUT` / `DELETE /api/devices` | the phone | Save or forget notification choices (`categories`, `only_nearby`, position rounded to about 1 km) and push token |
| `POST /api/admin/login` | admins | Email + password checked by Supabase Auth, then `public.admins`. Returns an 8-hour session token (30 days for the Android admin app) |
| `POST /api/admin/logout` | admins | Revokes the token |
| `GET /api/admin/me` | admins | Current admin and permissions |
| `POST /api/admin/password` | admins | Change your own dashboard password (needs the current one); audited |
| `PUT` / `DELETE /api/admin/devices` | admins | Register or forget an admin phone for new-report alerts |
| `GET /api/admin/reports` | read | One item per incident (merged duplicates nested in `duplicates`), signed photo URLs (15 min), "still there?" counts |
| `GET /api/admin/reports/{id}` | read | One incident plus its audit history |
| `PATCH /api/admin/reports/{id}` | edit | Change type, description, location, town, coordinates, time observed |
| `PATCH /api/admin/reports/{id}/status` | review | `pending`, `approved` (all six `checklist` items must be true: photo, location, category, content, not_duplicate, current), `rejected` (reason required), `archived`, `resolved` (**deletes** the incident, its merged reports and photos) |
| `POST /api/admin/reports/{id}/merge` / `unmerge` | edit | Merge a report into another incident, or split it back out |
| `DELETE /api/admin/reports/{id}` | delete | Removes the photos from storage, then the incident and its merged reports. The audit entry stays |
| `GET /api/admin/audit` | read | The admin audit log (newest 100 entries) |
| `GET /api/admin/admins`, `POST`, `PATCH /{user_id}`, `DELETE /{user_id}` | read / admin | List dashboard administrators; create, change the role of, or remove one |
| `GET /api/admin/users`, `PATCH /api/admin/users/{id}` | read / admin | Citizen accounts; `PATCH` only sets `disabled` |

Phones send `X-Device-Id`: a random UUID the app generates (only an HMAC of it is stored; used for rate limits and
notification choices). Behind the Worker, the server also reads `X-MoriSafe-Client-IP`, but only when
`X-MoriSafe-Proxy-Key` matches `PROXY_KEY`.

## Accounts and sign-in

- **Citizens** sign up with NID, name, email and password. The NID is stored only as an HMAC (for sign-in) plus a masked
  copy (`A*********4567`); passwords as salted scrypt hashes. Passwords need 8 to 128 characters with a letter and a
  number, must not be on a list of common passwords, and must not contain the NID or birth date. Reporting needs an
  account.
- **Forgotten password:** the server emails a 6-digit code (valid 15 minutes, five tries) to the address on the account.
  Accounts made before email was required add one in Profile (needs the password). Nobody can learn from the reply
  whether an address has an account.
- **Administrators** sign in with an email and password held in Supabase Auth, and must also be listed in
  `public.admins`. They change their own password in Settings.
- Changing `APP_SECRET` makes existing citizen accounts unable to sign in, so keep it fixed once people have accounts.

Spam protection: every sign-up, sign-in, password reset and report needs a single-use proof-of-work (`X-Human-Proof`), on
top of per-IP and per-account rate limits and the account requirement. AWS WAF CAPTCHA was considered, but it only works
when the server is hosted behind AWS (CloudFront, an ALB or API Gateway); add it there if you move to AWS.

Translation: `GET /api/reports?lang=en|fr|mfe` translates descriptions with Google Cloud Translation when
`GOOGLE_TRANSLATE_API_KEY` is set, otherwise the free MyMemory service (Kreol falls back to French). Only published text
is sent, and results are cached in `public.translations`.

## What the migrations change

`reports` gains `custom_category`, `town`, `observed_at`, `reviewed_by`, `reviewed_at`, `updated_at`, `reporter_hash`,
`user_id`, `client_ref`, duplicate-merge links, and the statuses `resolved` and `archived`. New tables: `report_photos`
(storage path, MIME type, size, dimensions, SHA-256), `report_audit` (who did what, old and new status, changed fields),
`devices` (notification choices; location rounded to about 1 km, stored only if "notify me within 1 km" is on),
`users`, `report_feedback`, `translations` and `admin_devices`. Existing rows are backfilled: "Other" text moved into
`custom_category`, photo URLs turned into storage paths, missing `approved_at` filled.

## Security

- The service-role key exists only in the server's environment. The app and dashboard contain no keys.
- **Network path.** The tablet makes only outgoing connections, so no port is open on the router. The server listens on
  `127.0.0.1` only, so the only program that can reach it is the tunnel on the same tablet. The Worker deletes any
  `X-MoriSafe-*` headers a visitor sends, then adds the shared key and the visitor's real address; the server believes that
  address only when the key matches (constant-time comparison). The Worker's own control address answers 404 without the
  key, and accepts only `trycloudflare.com` addresses. Redirects are rewritten so the tunnel address is never shown.
- Admin access is enforced by the server on every request: the token is verified, and `public.admins` is re-read each
  time, so removing someone takes effect immediately. The acting admin's identity always comes from the token, never
  from the request.
- Photos: the real file contents are decoded (the name and declared type are ignored). Only JPEG, PNG, WebP and HEIC are
  accepted, 10 MB maximum, 50 megapixels maximum. Every photo is re-encoded as a new JPEG, which removes GPS and other
  metadata and anything hidden in the file. Files get server-generated names in a private bucket. Public phones only ever
  get short-lived links to photos of approved, current reports.
- Validation on the server: Mauritius bounds, the 500 m rule, type, lengths, time format. Text is stored as plain text and
  HTML-escaped wherever it is displayed. Database access is parameterised through PostgREST.
- Request bodies are limited to 12 MB. CORS allows only the origins in `ALLOWED_ORIGINS`. Responses carry `nosniff`,
  `no-referrer` and `DENY` framing headers.
- Rate limits (held in memory):

| Action | Limit |
|---|---|
| Send a report | 6 per 10 minutes and 30 per day per account; 30 per hour per IP address |
| Create an account | 10 per hour per IP address |
| Citizen sign-in | 30 per 15 minutes per IP address, 10 per 15 minutes per NID; 5 wrong passwords lock the account for 15 minutes |
| Forgot password | 10 per hour per IP address, 3 per hour per email address; reset: 30 per hour per IP, 15 per hour per email |
| Dashboard sign-in | 30 per 15 minutes per IP address, 8 per 15 minutes per email address |
| Admin password change | 6 per 15 minutes per admin |
| "Is it still there?" answers | 30 per hour per person, 120 per hour per IP address |

- The prototype said reports were "encrypted (AES-256-GCM) before they are sent"; that encryption happened and was undone
  inside the same page. The app now says what is true: reports travel over HTTPS. The profile is still stored on the
  phone encrypted with AES-256-GCM, as before.

## Notifications

- **In-app alerts** work without any setup. The app checks for newly approved reports every minute and when reopened,
  and shows a notification matching the incident types and the "within 1 km" choice set in Profile. On a phone this only
  happens while the app is open or recently backgrounded.
- **Background push** needs a Firebase project (cannot be configured without your account):
  1. Firebase console → add an Android app with package `mu.morisafe.app` (and `mu.morisafe.admin` for the admin app) →
     download each `google-services.json` into `app/android/app/` and `admin/android/app/`. These files are git-ignored.
  2. Project settings → Service accounts → Generate new private key. Put the file's path (or its JSON) in the server's
     `FIREBASE_SERVICE_ACCOUNT`.
  3. Rebuild the apps. `build-apk.ps1` and `build-admin-apk.ps1` write `VITE_PUSH_ENABLED=true` into `.env.android` by
     themselves when `google-services.json` is present; by hand, set it yourself. (Leave it `false` until step 1 is done:
     registering for push without `google-services.json` crashes the Android app on start.)
  4. For iPhone and browsers, fill in `app/public/push-config.js` (blank means web push is off). `app/web-push/build.sh`
     rebuilds the browser push files.
  Citizens then get a push when a report of a type they follow is approved (optionally only within 1 km). Reviewers get a
  push on their admin phone when a new report arrives, and when 10 people say an incident is gone. The push code has
  automated tests with a stand-in for Firebase; delivery to a real phone depends on your Firebase project.

## Testing

### Results (12 December 2026): 66 of 66 automated tests pass

| File | Tests | What it covers |
|---|---|---|
| `server/tests/test_api.py` | 16 | The six scenarios from the brief (below), plus the migrations, duplicates, retries, rules, rate limits and "Your reports" |
| `server/tests/test_passwords.py` | 15 | Email at sign-up, "forgot password" by emailed code, recovery email for older accounts, an administrator changing their own password |
| `server/tests/test_admin_push.py` | 32 | The Android admin app's long sign-in and new-report alerts, automatic deletion and audit trimming (in-memory stand-in, no database) |
| `server/tests/test_proxy_ip.py` | 3 | The Worker's visitor address is believed only with the right shared key |

The six scenarios in `test_api.py`:

| Brief test | Result |
|---|---|
| 1 Submit a report | A signed-in citizen's report is saved as pending with photo metadata; the stored photo is a re-encoded JPEG with orientation applied and no EXIF; not in the public list; public lookup returns 404 |
| 2 Administrator review | Admin signs in, sees the report with coordinates and a working photo link; approval needs all six checklist points, then updates status, reviewer and time; audit entry written |
| 3 Public visibility | Approved report appears with correct coordinates, type and a working photo link |
| 4 Rejection | Rejection needs a reason; rejected (and later resolved) reports never appear publicly |
| 5 Persistence | A brand-new server process still returns the report and its photo |
| 6 Security | Missing, invalid, forged and expired tokens refused; public cannot approve; non-admin Supabase account refused; viewer role cannot approve or delete; removing an admin revokes access at once; logout revokes; text, PHP and GIF files posing as photos refused; 11 MB photo refused; outside-Mauritius, NaN and malformed fields refused; SQL-like and HTML text stored literally |

Also covered: the migrations' backfills and lock-down of direct anon-key access; a duplicate within 500 m asks for
confirmation instead of rejecting; retrying with the same `client_ref` never creates a second report; admin edits are
validated and audited; deleting removes the photo file; HEIC and transparent PNG are converted; the 48-hour public window
and the 24-hour "older" flag; rate limits; each account sees only its own reports; push targeting by type and distance.

### How these were tested, and what was not

The tests run against a local copy of Supabase: real PostgreSQL 16 with the migrations applied, real PostgREST 12.2.3
(the software behind Supabase's database API), and small stand-ins for Supabase Auth and Storage (`server/devstack/`). The
server code itself is unchanged between the tests and production. Not covered by automated tests: sign-in through the real
Supabase Auth, photo storage in the real Supabase Storage, delivery of email through a real SMTP account, delivery of push
notifications through a real Firebase project, and the Cloudflare Worker and tunnel (the Worker was checked with a local
Wrangler and in real use). Run the demo script once after changing any of those.

### Running the tests yourself (Linux or WSL)

Needs PostgreSQL 16 and the `postgrest` binary.

```bash
cd server
python -m venv .venv && . .venv/bin/activate
pip install -r requirements-dev.txt
devstack/reset_db.sh            # fresh database: your schema + prototype-style rows + migrations 001 to 005, each applied twice
devstack/serve.sh &             # PostgREST and the Auth/Storage stand-ins
python -m pytest -q             # all four files; test_admin_push.py and test_proxy_ip.py also run on their own, without a database
```

The browser test `e2e/e2e_test.py` drives the real screens with Playwright: a citizen signs up and sends a report in the
three steps (live camera, 500 m rule), an administrator ticks all six checklist points and approves it, and the citizen's
app then shows it in Alerts, on the map and under Your reports. It passed three runs in a row on 12 December 2026. The note
at the top of the file lists what it needs (both sites built into `server/site`, the API running with `HUMAN_CHECK=off`).

## Limits worth knowing

- The server is one tablet. If it is off, asleep or offline, phones see "MoriSafe is reconnecting" until it returns; it does
  not start by itself after a reboot, so run `start-tablet.sh` again. Nothing is lost: reports live in Supabase.
- Cloudflare quick tunnels are meant for testing: no uptime guarantee, 200 requests in progress at once, no Server-Sent
  Events. The Worker hides the changing address but not that limit. A named tunnel (needs a domain) is the production
  upgrade. The free Worker allows 100,000 requests a day; the watcher uses about 4,300 of them.
- Supabase's free plan pauses a project after about a week without activity; restore it from the dashboard.
- Rate limits and logout revocation are held in memory: fine for one server instance; they reset on restart.
- Street names come from OpenStreetMap's free Nominatim service (about one lookup per second is allowed).
- Password-reset emails need working SMTP settings; until they are set the app says the feature is not available yet.
