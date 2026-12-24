-- Pull sync through HighLevel API v2: opportunities, and where each pull got to.

create table if not exists ghl_opportunities (
  id                 uuid primary key default gen_random_uuid(),
  org_id             uuid not null references orgs(id) on delete cascade,
  location_id        text not null references ghl_locations(location_id) on delete cascade,
  ghl_opportunity_id text not null,
  -- HighLevel's contact id, deliberately not a foreign key: an opportunity can arrive
  -- before its contact does.
  ghl_contact_id     text,
  pipeline_id        text,
  pipeline_stage_id  text,
  name               text,
  status             text,
  monetary_value     numeric,
  raw                jsonb,
  synced_at          timestamptz not null default now(),
  unique (location_id, ghl_opportunity_id)
);

create index if not exists ghl_opportunities_org_idx on ghl_opportunities(org_id);

-- One row per sub-account and resource. A cursor that is not null means a pull was
-- interrupted and the next one continues from it.
create table if not exists ghl_sync_state (
  location_id  text not null references ghl_locations(location_id) on delete cascade,
  resource     text not null check (resource in ('contacts', 'opportunities')),
  cursor       jsonb,
  completed_at timestamptz,
  updated_at   timestamptz not null default now(),
  primary key (location_id, resource)
);

alter table ghl_opportunities enable row level security;
alter table ghl_opportunities force row level security;
alter table ghl_sync_state    enable row level security;
alter table ghl_sync_state    force row level security;

drop policy if exists ghl_opportunities_select on ghl_opportunities;
create policy ghl_opportunities_select on ghl_opportunities
  for select using (is_org_member(org_id));

-- ghl_sync_state has no end-user policy: only the server reads or writes it.
