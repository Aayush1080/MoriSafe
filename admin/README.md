# MoriSafe Admin

The reviewers' dashboard (React, Tailwind). It runs as a website and as an Android app (`android/`, package `mu.morisafe.admin`).

## Website
1. `npm install`
2. Copy `.env.example` to `.env` and set `VITE_API_URL` to the MoriSafe API (e.g. http://localhost:8000).
3. `npm run dev` → http://localhost:5173/admin and sign in with a Supabase account listed in `public.admins`.

When the server hosts it (the tablet and Docker setups), build it with `VITE_API_URL` empty so it calls the server it is
loaded from: `npx vite build`, then copy `dist` to `server/site/admin`. It is then at `https://<your address>/admin`.

## Android app
Build with `npm run android` (or the laptop scripts, see `../laptop-build/README.txt`). The server address comes from
`.env.android`; use the permanent Cloudflare Worker address so the app never needs rebuilding when the tunnel changes. The
app keeps the reviewer signed in for 30 days and, once Firebase is set up (`android/app/google-services.json` and
`VITE_PUSH_ENABLED=true`), sends a push alert when a new report arrives.

## Pages
Overview (review queue, live map, history), Review queue, Incident map, Analytics, Citizen accounts (disable an account),
and Settings (change your own password; administrators add, change or remove dashboard accounts and roles).
Approving a report needs all six points of the review checklist ticked.

The dashboard holds no database keys. Every action goes through the API, which checks the session and role.
See the top-level README for setup, deployment and roles.
