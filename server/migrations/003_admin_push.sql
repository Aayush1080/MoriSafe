-- Phones of administrators that get an alert when a citizen sends a new report that needs review.
-- Safe to run more than once. Run it in the Supabase SQL editor.
-- push_token is the Firebase address of one phone; admin_id is who is signed in on it.
-- Deleting an administrator deletes their phones too.
create table if not exists public.admin_devices (
  push_token text primary key,
  admin_id   uuid not null references public.admins(user_id) on delete cascade,
  platform   text check (platform in ('android', 'ios', 'web')),
  updated_at timestamptz not null default now()
);
create index if not exists admin_devices_admin_idx on public.admin_devices (admin_id);

-- Only the API server (service role) touches this table: row level security on, no policies.
alter table public.admin_devices enable row level security;

notify pgrst, 'reload schema';
