# MoriSafe Admin

The reviewers' dashboard (React, Tailwind). It runs as a website.

## Website
1. `npm install`
2. Copy `.env.example` to `.env` and set `VITE_API_URL` to the MoriSafe API (e.g. http://localhost:8000).
3. `npm run dev` → http://localhost:5173/admin and sign in with a Supabase account listed in `public.admins`.

When the server hosts it (the tablet and Docker setups), build it with `VITE_API_URL` empty so it calls the server it is
loaded from: `npx vite build`, then copy `dist` to `server/site/admin`. It is then at `https://<your address>/admin`.

## Pages
Overview (review queue, live map, history), Review queue, Incident map, Analytics, Citizen accounts (disable an account),
and Settings (change your own password; administrators add, change or remove dashboard accounts and roles).
Approving a report needs all six points of the review checklist ticked.

The dashboard holds no database keys. Every action goes through the API, which checks the session and role.
See the top-level README for setup, deployment and roles.
