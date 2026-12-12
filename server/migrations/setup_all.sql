-- MoriSafe: complete database setup in one go (000 + 001 + users guard + 002 + first admin).
-- Paste ALL of this into the Supabase SQL Editor and click Run. Safe to run again.

-- ===== Reset: rebuild MoriSafe's tables from the migrations, but ONLY if every one is empty =====
-- (Hand-made tables with different columns would otherwise be skipped by "create table if not exists".)
-- If any table holds rows, this stops with a message and changes nothing. Supabase Auth users are untouched.
do $$
declare
  t text; n bigint;
  names text[] := array['report_feedback','report_photos','report_audit','devices','translations','users','admins','reports'];
begin
  foreach t in array names loop
    if exists (select 1 from information_schema.tables where table_schema = 'public' and table_name = t) then
      execute format('select count(*) from public.%I', t) into n;
      if n > 0 then
        raise exception 'public.% has % rows, so nothing was reset. Ask for help before continuing.', t, n;
      end if;
    end if;
  end loop;
  foreach t in array names loop
    execute format('drop table if exists public.%I cascade', t);
  end loop;
end $$;

-- ===== 000 =====
-- Original MoriSafe schema (morisafe-admin/supabase.sql), kept verbatim as the baseline.
-- Already applied to the live project. Apply 001_api_gateway.sql on top of it.
-- ============================================================
-- MoriSafe: full database setup (safe to re-run)
-- ============================================================

-- 1. Reports table
create table if not exists public.reports (
  id            uuid primary key default gen_random_uuid(),
  title         text not null,
  category      text not null,
  description   text,
  latitude      numeric not null,
  longitude     numeric not null,
  location_name text,
  image_url     text,
  status        text not null default 'pending' check (status in ('pending','approved','rejected')),
  created_at    timestamptz not null default now(),
  rejection_reason text,
  approved_at   timestamptz,
  observed_time text
);

-- 2. Admins table (user_id = the admin's login id in auth.users)
create table if not exists public.admins (
  user_id    uuid primary key references auth.users(id) on delete cascade,
  full_name  text,
  email      text,
  phone      text,
  location   text,
  role       text not null default 'admin',
  created_at timestamptz not null default now()
);

-- If the table already existed with only user_id, add the new columns
alter table public.admins
  add column if not exists full_name  text,
  add column if not exists email      text,
  add column if not exists phone      text,
  add column if not exists location   text,
  add column if not exists role       text not null default 'admin',
  add column if not exists created_at timestamptz not null default now();

-- Fill in email for any existing admins
update public.admins a
set email = u.email
from auth.users u
where u.id = a.user_id and a.email is null;

alter table public.admins enable row level security;

create or replace function public.is_admin() returns boolean
language sql security definer stable set search_path = public as
$$ select exists (select 1 from public.admins where user_id = auth.uid()) $$;

drop policy if exists "admins read admins" on public.admins;
create policy "admins read admins" on public.admins
  for select to authenticated using (public.is_admin());

-- 3. Row level security on reports
alter table public.reports enable row level security;
drop policy if exists "public reads approved" on public.reports;
drop policy if exists "admins read all"       on public.reports;
drop policy if exists "public submits"        on public.reports;
drop policy if exists "admins update"         on public.reports;
drop policy if exists "admins delete"         on public.reports;
create policy "public reads approved" on public.reports for select using (status = 'approved');
create policy "admins read all"       on public.reports for select to authenticated using (public.is_admin());
create policy "public submits"        on public.reports for insert to anon, authenticated with check (status = 'pending');
create policy "admins update"         on public.reports for update to authenticated using (public.is_admin()) with check (public.is_admin());
create policy "admins delete"         on public.reports for delete to authenticated using (public.is_admin());

-- 4. Only accept locations inside Mauritius
alter table public.reports drop constraint if exists reports_in_mauritius;
alter table public.reports add constraint reports_in_mauritius
  check (latitude between -20.65 and -19.85 and longitude between 57.18 and 58.1);

-- 5. Photo bucket
insert into storage.buckets (id, name, public) values ('report-photos', 'report-photos', true) on conflict do nothing;
drop policy if exists "anyone uploads report photos" on storage.objects;
drop policy if exists "public reads report photos"   on storage.objects;
drop policy if exists "admins delete report photos"  on storage.objects;
create policy "anyone uploads report photos" on storage.objects for insert to anon, authenticated with check (bucket_id = 'report-photos');
create policy "public reads report photos"   on storage.objects for select using (bucket_id = 'report-photos');
create policy "admins delete report photos"  on storage.objects for delete to authenticated using (bucket_id = 'report-photos' and public.is_admin());
-- ===== 001 =====
-- ============================================================
-- MoriSafe 001: route everything through the API server
-- Run in the Supabase SQL editor AFTER 000_existing_schema.sql.
-- Safe to re-run. Never deletes report rows.
--
-- What changes:
--   * reports gains custom_category, severity, town, observed_at,
--     reviewed_by/at, updated_at, reporter_hash, client_ref
--   * statuses: pending | approved | rejected | resolved | archived
--   * photo metadata moves to report_photos (path + MIME + size), backfilled
--   * report_audit (admin actions) and devices (notification preferences)
--   * BREAKING for the old prototypes: anonymous INSERT/SELECT on reports
--     and anonymous upload/read on the photo bucket are removed. The bucket
--     becomes private; the API issues short-lived signed URLs instead.
-- ============================================================
begin;

-- 1. New report columns -------------------------------------------------
alter table public.reports
  add column if not exists custom_category text,
  add column if not exists severity        text,
  add column if not exists town            text,
  add column if not exists observed_at     timestamptz,
  add column if not exists reviewed_by     uuid references auth.users(id) on delete set null,
  add column if not exists reviewed_at     timestamptz,
  add column if not exists updated_at      timestamptz not null default now(),
  add column if not exists reporter_hash   text,
  add column if not exists client_ref      uuid;

-- 2. Statuses ------------------------------------------------------------
alter table public.reports drop constraint if exists reports_status_check;
alter table public.reports add constraint reports_status_check
  check (status in ('pending', 'approved', 'rejected', 'resolved', 'archived'));

-- 3. Categories: the prototype stored "Other" text directly in category --
update public.reports
   set custom_category = nullif(left(btrim(category), 60), ''),
       category        = 'Other'
 where category not in ('Falling debris', 'Accident', 'Fire', 'Flooding', 'Other');
alter table public.reports drop constraint if exists reports_category_check;
alter table public.reports add constraint reports_category_check
  check (category in ('Falling debris', 'Accident', 'Fire', 'Flooding', 'Other'));
alter table public.reports drop constraint if exists reports_custom_category_check;
alter table public.reports add constraint reports_custom_category_check
  check (custom_category is null or char_length(custom_category) between 1 and 60);

-- 4. Severity drives the Urgent / Warning / Information notification options
alter table public.reports alter column severity set default 'info';
update public.reports set severity = case
    when category in ('Fire', 'Accident')           then 'urgent'
    when category in ('Flooding', 'Falling debris') then 'warning'
    else 'info' end
 where severity is null;
alter table public.reports alter column severity set not null;
alter table public.reports drop constraint if exists reports_severity_check;
alter table public.reports add constraint reports_severity_check
  check (severity in ('urgent', 'warning', 'info'));

-- 5. Timestamps -----------------------------------------------------------
update public.reports set approved_at = created_at
 where status = 'approved' and approved_at is null;

-- observed_time was 'HH:MM' Mauritius time: take the latest such moment at or
-- before the submission time (23:59 sent at 00:30 means the previous day).
update public.reports r set observed_at = (
    case when ((r.created_at at time zone 'Indian/Mauritius')::date + r.observed_time::time)
              <= (r.created_at at time zone 'Indian/Mauritius')
         then ((r.created_at at time zone 'Indian/Mauritius')::date + r.observed_time::time)
         else ((r.created_at at time zone 'Indian/Mauritius')::date - 1 + r.observed_time::time)
    end) at time zone 'Indian/Mauritius'
 where r.observed_at is null
   and r.observed_time ~ '^([01][0-9]|2[0-3]):[0-5][0-9]$';

create or replace function public.touch_updated_at() returns trigger
language plpgsql as $$ begin new.updated_at := now(); return new; end $$;
drop trigger if exists reports_touch_updated_at on public.reports;
create trigger reports_touch_updated_at before update on public.reports
  for each row execute function public.touch_updated_at();

-- 6. Photo metadata (objects are referenced by storage path, never by URL)
create table if not exists public.report_photos (
  id           uuid primary key default gen_random_uuid(),
  report_id    uuid not null references public.reports(id) on delete cascade,
  storage_path text not null unique,
  mime_type    text not null default 'image/jpeg',
  size_bytes   integer,
  width        integer,
  height       integer,
  sha256       text,
  created_at   timestamptz not null default now()
);
create index if not exists report_photos_report_id_idx on public.report_photos (report_id);

-- Backfill photos the prototype uploaded (public URLs stored in image_url).
-- image_url itself is left untouched but is no longer used by the API.
insert into public.report_photos (report_id, storage_path, created_at)
select r.id,
       substring(r.image_url from '/storage/v1/object/public/report-photos/([^?#]+)'),
       r.created_at
  from public.reports r
 where r.image_url ~ '/storage/v1/object/public/report-photos/[^?#]+'
   and not exists (select 1 from public.report_photos p where p.report_id = r.id)
on conflict (storage_path) do nothing;

-- 7. Audit log. No foreign key, so history survives report deletion. ------
create table if not exists public.report_audit (
  id          bigint generated always as identity primary key,
  report_id   uuid,
  admin_id    uuid,
  admin_email text,
  action      text not null,
  old_status  text,
  new_status  text,
  changes     jsonb,
  created_at  timestamptz not null default now()
);
create index if not exists report_audit_report_idx on public.report_audit (report_id, created_at desc);

-- 8. Anonymous devices for notifications --------------------------------
--    device_hash is an HMAC of a random id the app generates; location is
--    rounded to ~1 km and only stored when "notify me within 10 km" is on.
create table if not exists public.devices (
  device_hash    text primary key,
  push_token     text unique,
  platform       text check (platform in ('android', 'ios', 'web')),
  notify_urgent  boolean not null default true,
  notify_warning boolean not null default true,
  notify_info    boolean not null default false,
  only_nearby    boolean not null default false,
  approx_lat     numeric(5, 2),
  approx_lng     numeric(5, 2),
  language       text,
  updated_at     timestamptz not null default now()
);

-- 9. Indexes --------------------------------------------------------------
create unique index if not exists reports_client_ref_key on public.reports (client_ref);
create index if not exists reports_public_idx   on public.reports (status, approved_at desc);
create index if not exists reports_created_idx  on public.reports (created_at desc);
create index if not exists reports_reporter_idx on public.reports (reporter_hash, created_at desc);

-- 10. Row level security --------------------------------------------------
-- The API server uses the service role (bypasses RLS) and is the only writer
-- and the only public reader. New tables get RLS with no policies at all.
alter table public.report_photos enable row level security;
alter table public.report_audit  enable row level security;
alter table public.devices       enable row level security;

drop policy if exists "public submits"        on public.reports;
drop policy if exists "public reads approved" on public.reports;
-- Kept: "admins read all", "admins update", "admins delete" (Supabase dashboard use).

-- 11. Private photo bucket -----------------------------------------------
insert into storage.buckets (id, name, public, file_size_limit, allowed_mime_types)
values ('report-photos', 'report-photos', false, 8388608, array['image/jpeg'])
on conflict (id) do update
   set public = false,
       file_size_limit = excluded.file_size_limit,
       allowed_mime_types = excluded.allowed_mime_types;
drop policy if exists "anyone uploads report photos" on storage.objects;
drop policy if exists "public reads report photos"   on storage.objects;
-- Kept: "admins delete report photos".

commit;

-- Ask PostgREST to pick up the new table and columns immediately.
notify pgrst, 'reload schema';

-- ===== Guard: remove a hand-made, EMPTY users table that lacks the server's columns =====
do $$
declare n bigint;
begin
  if exists (select 1 from information_schema.tables where table_schema = 'public' and table_name = 'users')
     and not exists (select 1 from information_schema.columns
                     where table_schema = 'public' and table_name = 'users' and column_name = 'nid_hash') then
    execute 'select count(*) from public.users' into n;
    if n = 0 then
      drop table public.users cascade;
    else
      raise exception 'public.users has % rows and no nid_hash column; not dropping it. Ask for help.', n;
    end if;
  end if;
end $$;

-- ===== 002 =====
-- ============================================================
-- MoriSafe 002: citizen accounts (NID sign-in), police reports, duplicate
-- merging, "is it still there?" feedback, translation cache.
-- Run in the Supabase SQL editor AFTER 001_api_gateway.sql. Safe to re-run.
-- Never deletes report rows.
-- ============================================================
begin;

-- 1. Citizen accounts ------------------------------------------------------
--    The NID is never stored in plain text: nid_hash is an HMAC of it (for sign-in
--    lookup) and nid_masked shows only the first and last characters to admins.
--    password_hash is a salted scrypt hash produced by the API server.
create table if not exists public.users (
  id             uuid primary key default gen_random_uuid(),
  nid_hash       text not null unique,
  nid_masked     text not null,
  full_name      text not null check (char_length(full_name) between 2 and 80),
  phone          text,
  password_hash  text not null check (password_hash like 'scrypt$%'),
  role           text not null default 'citizen' check (role in ('citizen', 'police')),
  disabled       boolean not null default false,
  failed_logins  integer not null default 0,
  locked_until   timestamptz,
  last_login_at  timestamptz,
  created_at     timestamptz not null default now()
);
alter table public.users enable row level security;  -- API server only (service role)

-- 2. Reports: author, source, duplicate group -------------------------------
alter table public.reports
  add column if not exists user_id      uuid references public.users(id) on delete set null,
  add column if not exists source       text not null default 'citizen',
  add column if not exists duplicate_of uuid references public.reports(id) on delete set null;
alter table public.reports drop constraint if exists reports_source_check;
alter table public.reports add constraint reports_source_check check (source in ('citizen', 'police'));
create index if not exists reports_duplicate_of_idx on public.reports (duplicate_of);
create index if not exists reports_user_idx on public.reports (user_id, created_at desc);

-- 3. Severity is no longer used (kept, nullable, so old rows are untouched) --
alter table public.reports alter column severity drop not null;
alter table public.reports alter column severity drop default;

-- 4. "Is it still there?" answers from people passing nearby -----------------
create table if not exists public.report_feedback (
  report_id   uuid not null references public.reports(id) on delete cascade,
  voter       text not null,              -- 'u:<user id>' or 'd:<device hash>'
  still_there boolean not null,
  created_at  timestamptz not null default now(),
  primary key (report_id, voter)
);
alter table public.report_feedback enable row level security;

-- 5. Machine-translation cache for report descriptions ------------------------
create table if not exists public.translations (
  key        text primary key,             -- sha256 of target language + source text
  lang       text not null,
  text       text not null,
  created_at timestamptz not null default now()
);
alter table public.translations enable row level security;

-- 6. Notification choices per incident type ----------------------------------
alter table public.devices add column if not exists notify_categories text[];

-- 7. Administrator phones that get an alert when a new report needs review ---
create table if not exists public.admin_devices (
  push_token text primary key,
  admin_id   uuid not null references public.admins(user_id) on delete cascade,
  platform   text check (platform in ('android', 'ios', 'web')),
  updated_at timestamptz not null default now()
);
create index if not exists admin_devices_admin_idx on public.admin_devices (admin_id);
alter table public.admin_devices enable row level security;

commit;

notify pgrst, 'reload schema';

-- ===== First admin: the most recently added Supabase Auth user =====
insert into public.admins (user_id, full_name, email, role)
select id, 'Admin', email, 'admin'
from auth.users
order by created_at desc
limit 1
on conflict (user_id) do update set role = 'admin';

-- ===== Update 4 (see 004_citizen_and_admin_updates.sql) =====
alter table public.report_feedback add column if not exists photo_path text;
alter table public.devices
  alter column approx_lat type numeric(6, 3),
  alter column approx_lng type numeric(6, 3);
update public.admins set role = 'admin' where role = 'superadmin';
update public.admins set full_name = 'Aayush' where lower(email) = 'aayushseeboruth@gmail.com';
-- ===== Update 5 (see 005_password_reset.sql) =====
alter table public.users add column if not exists email text;
alter table public.users add column if not exists reset_code_hash text;
alter table public.users add column if not exists reset_expires_at timestamptz;
alter table public.users add column if not exists reset_attempts integer not null default 0;
create unique index if not exists users_email_unique on public.users (lower(email)) where email is not null;
notify pgrst, 'reload schema';

-- Check: this must list your email, and the tables below must all exist.
select user_id, email, role from public.admins;
select table_name from information_schema.tables
 where table_schema = 'public' order by table_name;
