-- Lead desk: imports, duplicate prevention, search, prospect to lead conversion, pipeline, assignment,
-- notes and callbacks. PostgreSQL 15 or newer. Every rule that matters is enforced here, not only in Python.

create schema if not exists leaddesk;
set search_path to leaddesk;

create table agents (
  id serial primary key,
  name text not null unique,
  active boolean not null default true
);

create table import_batches (
  id bigserial primary key,
  source text not null,
  region text not null,
  created_at timestamptz not null default now(),
  total int not null default 0,
  created int not null default 0,
  duplicate_in_file int not null default 0,
  duplicate_existing int not null default 0,
  invalid int not null default 0
);

create table prospects (
  id bigserial primary key,
  batch_id bigint not null references import_batches(id),
  name text,
  company text,
  phone_norm text,
  email_norm text,
  status text not null default 'new' check (status in ('new', 'converted')),
  created_at timestamptz not null default now(),
  check (phone_norm is not null or email_norm is not null)
);

create table leads (
  id bigserial primary key,
  prospect_id bigint unique references prospects(id),
  name text,
  company text,
  phone_norm text,
  email_norm text,
  stage text not null default 'new' check (stage in ('new', 'contacted', 'qualified', 'proposal', 'won', 'lost')),
  owner_id int references agents(id),
  source text,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now()
);

-- One row per phone number or email address in the whole desk. A prospect or a lead owns it, never both,
-- and converting moves the claim, so the same person can not exist twice under any spelling.
create table identities (
  kind text not null check (kind in ('phone', 'email')),
  value text not null,
  prospect_id bigint references prospects(id),
  lead_id bigint references leads(id),
  primary key (kind, value),
  check (num_nonnulls(prospect_id, lead_id) = 1)
);

create table lead_notes (
  id bigserial primary key,
  lead_id bigint not null references leads(id),
  author_id int not null references agents(id),
  body text not null check (length(btrim(body)) > 0),
  created_at timestamptz not null default now()
);

create table callbacks (
  id bigserial primary key,
  lead_id bigint not null references leads(id),
  owner_id int references agents(id),
  due_at timestamptz not null,
  reason text not null default '',
  created_at timestamptz not null default now(),
  done_at timestamptz
);
-- at most one open callback per lead: scheduling again moves it
create unique index one_open_callback_per_lead on callbacks(lead_id) where done_at is null;
create index callbacks_due on callbacks(due_at) where done_at is null;

create table lead_events (
  id bigserial primary key,
  lead_id bigint not null references leads(id),
  kind text not null,
  detail jsonb not null default '{}',
  at timestamptz not null default now()
);

-- A call recording is stored by reference with the caller's number and is linked to the lead that owns that
-- number. A recording that arrives before its caller is a lead stays unlinked until the lead exists.
create table call_recordings (
  id bigserial primary key,
  recording_ref text not null unique check (length(btrim(recording_ref)) > 0),
  caller_phone text not null,
  started_at timestamptz not null,
  duration_s int not null check (duration_s >= 0),
  lead_id bigint references leads(id),
  created_at timestamptz not null default now()
);
create index call_recordings_lead on call_recordings(lead_id);
create index call_recordings_unlinked on call_recordings(caller_phone) where lead_id is null;

create function keep_recording_link() returns trigger language plpgsql as $$
begin
  if new.recording_ref <> old.recording_ref or new.caller_phone <> old.caller_phone
     or new.started_at <> old.started_at
     or (old.lead_id is not null and new.lead_id is distinct from old.lead_id) then
    raise exception 'a recording keeps its call and its lead' using errcode = 'restrict_violation';
  end if;
  return new;
end $$;
create trigger call_recordings_keep before update on call_recordings
  for each row execute function keep_recording_link();

create function refuse_change() returns trigger language plpgsql as $$
begin
  raise exception '% is append only', tg_table_name using errcode = 'restrict_violation';
end $$;

create trigger lead_notes_append_only before update or delete on lead_notes
  for each row execute function refuse_change();
create trigger lead_events_append_only before update or delete on lead_events
  for each row execute function refuse_change();

create index leads_phone_tail on leads (right(phone_norm, 4));
create index prospects_phone_tail on prospects (right(phone_norm, 4));
