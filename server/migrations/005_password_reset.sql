-- MoriSafe update 5. Paste into the Supabase SQL Editor and click Run. Safe to run again.
-- Run it BEFORE starting the server with update 5 (the server reads these columns).

-- Citizens give an email when they create an account; it is used to send a code to reset a forgotten password.
alter table public.users add column if not exists email text;
alter table public.users add column if not exists reset_code_hash text;       -- the 6-digit code is never stored, only a keyed hash of it
alter table public.users add column if not exists reset_expires_at timestamptz;
alter table public.users add column if not exists reset_attempts integer not null default 0;

-- One account per email address (compared without capital letters). Accounts made before this update have no email yet:
-- they add one in the app (Profile > Recovery email).
create unique index if not exists users_email_unique on public.users (lower(email)) where email is not null;

notify pgrst, 'reload schema';

-- Check: this should list the four new columns.
select column_name from information_schema.columns
 where table_schema = 'public' and table_name = 'users' and column_name in ('email', 'reset_code_hash', 'reset_expires_at', 'reset_attempts');
