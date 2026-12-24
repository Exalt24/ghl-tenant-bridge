/**
 * Pull one sub-account into Supabase.
 *
 *   GHL_PIT=... node --env-file=.env.local scripts/ghl-sync.mjs --location <id>
 *        [--only contacts|opportunities] [--page-size 100] [--max-pages N]
 *
 * GHL_PIT is a location-scoped Private Integration Token. The location must already
 * have a row in ghl_locations.
 */
import { parseArgs } from "node:util";
import { createClient } from "@supabase/supabase-js";
import { createGhlClient, syncResource } from "../src/lib/ghl-sync.ts";

const { values } = parseArgs({
  options: {
    location: { type: "string" },
    only: { type: "string" },
    "page-size": { type: "string", default: "100" },
    "max-pages": { type: "string" },
  },
});

const need = ["GHL_PIT", "NEXT_PUBLIC_SUPABASE_URL", "SUPABASE_SERVICE_ROLE_KEY"].filter((n) => !process.env[n]);
if (!values.location || need.length) {
  console.error(`usage: ghl-sync.mjs --location <id>   missing: ${[values.location ? null : "--location", ...need].filter(Boolean).join(", ")}`);
  process.exit(2);
}
if (values.only && !["contacts", "opportunities"].includes(values.only)) {
  console.error("--only takes contacts or opportunities");
  process.exit(2);
}

const db = createClient(process.env.NEXT_PUBLIC_SUPABASE_URL, process.env.SUPABASE_SERVICE_ROLE_KEY, {
  auth: { persistSession: false },
});
const request = createGhlClient({ token: process.env.GHL_PIT });

for (const resource of values.only ? [values.only] : ["contacts", "opportunities"]) {
  const r = await syncResource({
    db,
    request,
    locationId: values.location,
    resource,
    pageSize: Number(values["page-size"]),
    maxPages: values["max-pages"] ? Number(values["max-pages"]) : undefined,
  });
  console.log(
    `${r.resource}: ${r.rows} rows in ${r.pages} page(s)${r.resumed ? ", resumed from a saved cursor" : ""}, ` +
      (r.complete ? "complete" : "stopped early, cursor saved")
  );
}
