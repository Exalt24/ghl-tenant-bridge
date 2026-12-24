/** Run: node tests/org-cache.test.mjs */
import assert from "node:assert/strict";
import { resolveOrg } from "../src/lib/org-cache.ts";

const memory = () => {
  const m = new Map();
  return { getItem: (k) => m.get(k) ?? null, setItem: (k, v) => m.set(k, v), removeItem: (k) => m.delete(k) };
};
/** state: "online" | "offline" (session readable) | "expired-offline" | "signed-out" */
const client = (state, user = "u1", org = "org-a") => ({
  auth: {
    getSession: async () => ({
      data: { session: state === "online" || state === "offline" ? { user: { id: user } } : null },
      error: state === "expired-offline" ? new Error("fetch failed") : null,
    }),
  },
  from: () => ({
    select: () => ({
      limit: async () =>
        state === "offline" ? { data: null, error: new Error("fetch failed") } : { data: org ? [{ org_id: org }] : [], error: null },
    }),
  }),
});

const store = memory();
assert.equal(await resolveOrg(client("offline"), store), null, "nothing remembered yet");
assert.equal(await resolveOrg(client("online"), store), "org-a");
assert.equal(await resolveOrg(client("offline"), store), "org-a", "offline keeps the organisation");
assert.equal(await resolveOrg(client("expired-offline"), store), "org-a", "an expired token offline keeps it too");
assert.equal(await resolveOrg(client("offline", "u2"), store), null, "another user does not inherit it");
assert.equal(await resolveOrg(client("signed-out"), store), null);
assert.equal(await resolveOrg(client("expired-offline"), store), null, "signing out forgets it");
await resolveOrg(client("online"), store);
assert.equal(await resolveOrg(client("online", "u1", null), store), null, "a removed member");
assert.equal(await resolveOrg(client("offline"), store), null, "stays removed offline");
console.log("9 passed, 0 failed");
