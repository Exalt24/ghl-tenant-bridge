/**
 * Which organisation do this device's captures belong to, including with no signal?
 *
 * The answer comes from org_members, which needs the network. A page reloaded on a
 * roof has none, so the last answer is kept on the device. It is only a routing hint:
 * RLS still decides what the signed-in user may write.
 */
import type { SupabaseClient } from "@supabase/supabase-js";

const KEY = "bridge.orgId";

export async function resolveOrg(
  client: Pick<SupabaseClient, "auth" | "from">,
  store: Pick<Storage, "getItem" | "setItem" | "removeItem">
): Promise<string | null> {
  const { data, error } = await client.auth.getSession();
  if (!data.session) {
    // An error here means the session could not be refreshed (no signal). No error
    // means nobody is signed in, and then nothing remembered applies.
    if (error) return store.getItem(KEY)?.split(":")[1] ?? null;
    store.removeItem(KEY);
    return null;
  }

  const key = `${data.session.user.id}:`;
  const remembered = store.getItem(KEY);
  const rows = await client.from("org_members").select("org_id").limit(1);
  if (rows.error) {
    return remembered?.startsWith(key) ? remembered.slice(key.length) : null;
  }
  const orgId = (rows.data?.[0]?.org_id as string | undefined) ?? null;
  if (orgId) store.setItem(KEY, key + orgId);
  else store.removeItem(KEY);
  return orgId;
}
