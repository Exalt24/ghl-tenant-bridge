// LIFESPAN: permanent
// Submits one quote request on the published Base44 getaway calculator the way a visitor would, in a headless
// browser, and prints what the page said. The live read-back (tests/base44_quote_readback.py) then asks HighLevel
// what arrived. Invented contacts only.
//
//   node tests/base44_submit_quote.cjs <app url> <full name> <email> <phone> <note> <room> <nights> <guests> <shot-prefix>
//
// Playwright is found through PLAYWRIGHT_PATH, else a normal module lookup. It prints one JSON line with the
// total the page showed before the form opened (the number the read-back must find in HighLevel) and the
// confirmation or error the page showed after the submit. Exit 0 only when the page said the request was received.
const [url, name, email, phone, note, room, nights, guests, shotPrefix] = process.argv.slice(2);
if (!url || !email) { console.error("usage: node base44_submit_quote.cjs <url> <name> <email> <phone> <note> <room> <nights> <guests> <shot-prefix>"); process.exit(2); }
const { chromium } = require(process.env.PLAYWRIGHT_PATH || "playwright");

const text = (page) => page.evaluate(() => document.body.innerText.replace(/\s+/g, " ")).catch(() => "");

async function until(page, test, steps) {
  let seen = "";
  for (let i = 0; i < steps; i++) {
    seen = await text(page);
    if (test(seen)) return { ok: true, seen };
    await page.waitForTimeout(250);
  }
  return { ok: false, seen };
}

(async () => {
  const browser = await chromium.launch({ headless: true });
  const out = {};
  try {
    const page = await browser.newPage({ viewport: { width: 1280, height: 1000 } });
    await page.goto(url, { waitUntil: "domcontentloaded", timeout: 45000 });
    const up = await until(page, (t) => /Choose your room/i.test(t), 120);
    if (!up.ok) throw new Error("the calculator did not load: " + up.seen.slice(0, 200));
    await page.waitForTimeout(2500);
    // pick the room, then set nights and guests, reading the page after each action
    await page.getByText(room, { exact: true }).first().click();
    await page.waitForTimeout(600);
    const setNum = async (label, value) => {
      const box = page.locator("#" + label);
      await box.click({ clickCount: 3 });
      await box.fill(String(value));
      await page.waitForTimeout(500);
    };
    await setNum("nights", nights);
    await setNum("guests", guests);
    await page.waitForTimeout(1500);
    const before = await text(page);
    const m = before.match(/\$([\d,]+\.\d{2})\s*USD/i) || before.match(/Estimated total\s*\$?\s*([\d,]+\.\d{2})/i);
    out.total_on_page = m ? m[1].replace(/,/g, "") : null;
    await page.screenshot({ path: shotPrefix + "-1-calculator.png" });
    await page.locator("button:visible", { hasText: /request this quote/i }).first().click();
    const formUp = await until(page, (t) => /full name/i.test(t), 40);
    if (!formUp.ok) throw new Error("the quote form did not open: " + formUp.seen.slice(0, 200));
    await page.waitForTimeout(800);
    await page.getByLabel(/full name/i).first().fill(name);
    await page.getByLabel(/email/i).first().fill(email);
    if (phone) await page.getByLabel(/phone/i).first().fill(phone);
    if (note) await page.getByLabel(/note/i).first().fill(note);
    await page.waitForTimeout(600);
    await page.screenshot({ path: shotPrefix + "-2-form.png" });
    await page.getByRole("button", { name: /send|submit|request/i }).last().click();
    const done = await until(page, (t) => /request received|something went wrong|could not|failed|error/i.test(t), 160);
    await page.waitForTimeout(1500);
    // the confirmation sits in a dialog that is not part of the body text
    out.after = (await page.locator("[role=dialog]").first().innerText().catch(() => "")).replace(/\s+/g, " ").slice(0, 600) || (await text(page)).slice(0, 600);
    out.received = /request received/i.test(out.after);
    await page.screenshot({ path: shotPrefix + "-3-confirmation.png" });
    console.log(JSON.stringify(out));
    process.exitCode = out.received ? 0 : 1;
  } catch (e) {
    console.log(JSON.stringify({ ...out, error: String(e).split("\n")[0] }));
    process.exitCode = 1;
  } finally {
    await browser.close();
  }
})();
