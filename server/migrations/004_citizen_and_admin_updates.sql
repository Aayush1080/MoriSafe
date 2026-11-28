-- MoriSafe update 4. Paste into the Supabase SQL Editor and click Run. Safe to run again.
-- Run it BEFORE starting the server with update 4 (the photo column below must exist first).

-- 1. An optional photo can go with an "is it still there?" answer (taken on the spot in the app).
alter table public.report_feedback add column if not exists photo_path text;

-- 2. "Notify me within 1 km": store the phone's position to ~110 m instead of ~1 km so 1 km means 1 km.
--    Only phones that turned that switch on have a position stored at all.
alter table public.devices
  alter column approx_lat type numeric(6, 3),
  alter column approx_lng type numeric(6, 3);

-- 3. The "superadmin" role is gone (it had the same powers as admin).
update public.admins set role = 'admin' where role = 'superadmin';

-- 4. The name shown in "Welcome, ..." on the dashboard.
update public.admins set full_name = 'Aayush' where lower(email) = 'aayushseeboruth@gmail.com';

notify pgrst, 'reload schema';

-- Check: your row should now say Aayush.
select email, full_name, role from public.admins order by created_at;
