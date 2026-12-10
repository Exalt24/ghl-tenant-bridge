// LIFESPAN: permanent
// Fills in and submits a published HighLevel form in a headless browser, the way a visitor would.
//
//   node tests/submit_form.cjs <form url> <first name> <last name> <email> <phone> [screenshot.png]
//
// Playwright is found through PLAYWRIGHT_PATH, else a normal module lookup. It prints one line,
// SUBMITTED or NOT SUBMITTED with what the page said, and exits 0 only when the page left the
// form state (a thank you text, or the fields gone). The live runner then checks the contact. Used by tests/lead_followup_live.py
// with invented contacts only.
const [url, first, last, email, phone, shot] = process.argv.slice(2);
if (!url || !email) { console.error("usage: node submit_form.cjs <form url> <first> <last> <email> <phone> [screenshot]"); process.exit(2); }
const { chromium } = require(process.env.PLAYWRIGHT_PATH || "playwright");

const pageText = (page) => page.evaluate(() => document.body.innerText.replace(/\s+/g, " ").slice(0, 400)).catch(() => "");

// poll in short steps until the page satisfies the test, reading the page each time
async function until(page, test, steps) {
  let seen = "";
  for (let i = 0; i < steps; i++) {
    seen = await pageText(page);
    if (test(seen)) return { ok: true, seen };
    await page.waitForTimeout(250);
  }
  return { ok: false, seen };
}

(async () => {
  const browser = await chromium.launch({ headless: true });
  try {
    const page = await browser.newPage({ viewport: { width: 900, height: 1100 } });
    await page.goto(url, { waitUntil: "domcontentloaded", timeout: 30000 });
    const formUp = await until(page, (t) => /first name|email/i.test(t), 40);
    if (!formUp.ok) throw new Error("the form did not show: " + formUp.seen);
    await page.waitForTimeout(1200);
    // typed key by key: the form's own scripts ignore a value that is set in one go
    const fill = async (name, value) => {
      const box = page.locator(`input[name="${name}"]`).first();
      await box.click({ timeout: 8000 });
      await box.pressSequentially(value, { delay: 25 });
    };
    await fill("first_name", first);
    await fill("last_name", last);
    await fill("phone", phone);
    await fill("email", email);
    // read the boxes back before submitting, a blank one means the page dropped the typing
    const firstNow = await page.locator('input[name="first_name"]').first().inputValue();
    const emailNow = await page.locator('input[name="email"]').first().inputValue();
    if (firstNow !== first || emailNow !== email) throw new Error(`the form did not keep the typing (${firstNow} / ${emailNow})`);
    // the consent boxes that come with the copied form, when they are there
    for (const box of await page.locator('input[type="checkbox"]').all()) {
      if (!(await box.isChecked())) await box.check({ force: true }).catch(() => {});
    }
    await page.locator('button[type="submit"], button:has-text("Submit")').first().click({ timeout: 8000 });
    // the human check runs behind the button, so give it up to 40 seconds, reading every quarter second
    const done = await until(page, (t) => /thank you|submitted|received|success/i.test(t) || !/First Name/i.test(t), 160);
    await page.waitForTimeout(2500);
    const final = await pageText(page);
    if (shot) await page.screenshot({ path: shot }).catch(() => {});
    console.log((done.ok ? "SUBMITTED " : "NOT SUBMITTED ") + JSON.stringify(final.slice(0, 160)));
    process.exitCode = done.ok ? 0 : 1;
  } catch (e) {
    console.log("NOT SUBMITTED " + String(e).split("\n")[0]);
    process.exitCode = 1;
  } finally {
    await browser.close();
  }
})();
