/**
 * Lets node import the Next.js source as it is: resolves `@/x` to src/x.ts.
 * BRIDGE_SRC points the tests at a mutated copy of src/. When TEST_GHL_PUBLIC_KEY is
 * set, the route's signature module is swapped for one that runs the REAL verifier
 * with that key, since nobody outside HighLevel can sign with the published one.
 */
import { registerHooks } from "node:module";
import path from "node:path";
import { pathToFileURL, fileURLToPath } from "node:url";

const here = path.dirname(fileURLToPath(import.meta.url));
export const SRC = process.env.BRIDGE_SRC ?? path.join(here, "..", "..", "src");
const srcUrl = (rel) => pathToFileURL(path.join(SRC, rel)).href;
export const load = (rel) => import(srcUrl(rel));

const withTestKey = `
import { verifyGhlWebhook as real } from ${JSON.stringify(srcUrl("lib/ghl-signature.ts"))};
export * from ${JSON.stringify(srcUrl("lib/ghl-signature.ts"))};
export const verifyGhlWebhook = (raw, headers) =>
  real(raw, headers, { ed25519PublicKey: process.env.TEST_GHL_PUBLIC_KEY });
`;

registerHooks({
  resolve(specifier, context, next) {
    if (specifier === "@/lib/ghl-signature" && process.env.TEST_GHL_PUBLIC_KEY) {
      return { url: "data:text/javascript," + encodeURIComponent(withTestKey), shortCircuit: true };
    }
    if (specifier.startsWith("@/")) return next(srcUrl(specifier.slice(2) + ".ts"), context);
    return next(specifier, context);
  },
});
