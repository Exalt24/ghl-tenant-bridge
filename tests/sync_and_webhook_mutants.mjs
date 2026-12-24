/**
 * Break one guard at a time in a copy of src/ and require the matching suite to fail.
 *
 * Run: node tests/sync_and_webhook_mutants.mjs
 */
import { spawnSync } from "node:child_process";
import { cpSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const root = path.join(path.dirname(fileURLToPath(import.meta.url)), "..");
const work = path.join(root, ".mutants-tmp", "src");
const SYNC = ["lib/ghl-sync.ts", "ghl-sync.test.mjs"];
const HOOK = ["app/api/webhooks/ghl/route.ts", "webhook-route.test.mjs"];

const mutants = [
  [SYNC, "no tenant mapping check", "if (!mapping.data) throw", "if (false) throw"],
  [SYNC, "saved cursor ignored", "let cursor = (state.data?.cursor as Json | null) ?? null;", "let cursor: Json | null = null;"],
  [SYNC, "row write error ignored", "if (error) throw new Error(`${table} upsert failed", "if (false) throw new Error(`${table} upsert failed"],
  [SYNC, "foreign location accepted", "if (foreign) throw", "if (false) throw"],
  [SYNC, "stuck cursor accepted", "if (page.next && JSON.stringify", "if (false && JSON.stringify"],
  [SYNC, "no retry", "if (!retryable || attempt >= maxTries)", "if (true)"],
  [SYNC, "refusals retried", "res.status === 429 || res.status >= 500", "res.status >= 400"],
  [SYNC, "only the first page", "while (result.pages < maxPages)", "while (result.pages < 1)"],
  [HOOK, "failed events never claimed", 'if (failed.data.length) return "claimed";', ""],
  [HOOK, "failed events claimed as duplicates", '.eq("status", "failed")', '.eq("status", "nothing")'],
  [HOOK, "stale rows never taken over", 'if (stale.data.length) return "claimed";', ""],
  [HOOK, "any age counts as stale", "const STALE_CLAIM_MS = 60 * 1000;", "const STALE_CLAIM_MS = -60_000;"],
  [HOOK, "processed replays reapplied", 'if (claim === "done") return', "if (false) return"],
  [HOOK, "signature not checked", "if (!sig.ok) {", "if (false) {"],
  [HOOK, "secret not checked", "if (!byBearer.ok) {", "if (false) {"],
  [HOOK, "no replay window", "> REPLAY_WINDOW_MS", "> Infinity"],
  [HOOK, "opportunities treated as contacts", 'eventType?.startsWith("Opportunity")', 'eventType === "never"'],
  [HOOK, "every event type writes a contact", 'if (eventType && !eventType.startsWith("Contact")) return;', ""],
  [HOOK, "delete upserts", 'eventType === "ContactDelete"', 'eventType === "never"'],
  [HOOK, "never dead-lettered", "attempts >= MAX_ATTEMPTS", "attempts >= 999"],
];

let survivors = 0;
for (const [[file, suite], name, from, to] of mutants) {
  rmSync(work, { recursive: true, force: true });
  cpSync(path.join(root, "src"), work, { recursive: true });
  const target = path.join(work, file);
  const text = readFileSync(target, "utf8").replace(/\r\n/g, "\n");
  if (!text.includes(from)) {
    console.log(`  STALE     ${name}`);
    survivors++;
    continue;
  }
  writeFileSync(target, text.replace(from, () => to));
  const r = spawnSync(process.execPath, [path.join(root, "tests", suite)], {
    env: { ...process.env, BRIDGE_SRC: work, SYNC_SEEDS: "10" },
    timeout: 60_000,
    encoding: "utf8",
  });
  const caught = r.status !== 0 && /FAIL/.test(r.stdout);
  if (!caught) survivors++;
  console.log(`  ${caught ? "caught  " : "SURVIVED"}  ${name}`);
}
rmSync(path.join(root, ".mutants-tmp"), { recursive: true, force: true });
console.log(`\n${mutants.length - survivors} of ${mutants.length} mutants caught`);
process.exit(survivors ? 1 : 0);
