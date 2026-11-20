-- NOT a migration: run once by hand, after 000, 001 and 002, to create the first dashboard administrator.
-- 1. Supabase dashboard > Authentication > Users > Add user (email + password, tick "Auto Confirm User").
-- 2. Replace the three values below and run this in the SQL editor.
insert into public.admins (user_id, full_name, email, role)
select id, 'Your Name', email, 'admin'
from auth.users
where email = 'you@example.com'          -- the email you just created
on conflict (user_id) do update set role = 'admin';

-- Check: must list your user.
select user_id, email, role from public.admins;
