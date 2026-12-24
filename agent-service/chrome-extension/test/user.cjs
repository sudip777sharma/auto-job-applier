// The user's own Chrome in the tests: a second browser with the extension in it. It opens the page the app names, waits
// until the extension has filled it, and then does what the user does: ticks what is left to the user and presses Submit.
// usage: node user.cjs <playwright-core> <chromium> <extension folder> <profile folder> <address> [picture]
const [, , core, chromium, folder, profile, address, picture] = process.argv;
const out = { rounds: [] };
(async () => {
  const pw = require(core).chromium;
  const ctx = await pw.launchPersistentContext(profile, { executablePath: chromium, headless: false, viewport: { width: 1200, height: 900 },
    args: ["--headless=new", "--no-sandbox", `--disable-extensions-except=${folder}`, `--load-extension=${folder}`] });
  const page = await ctx.newPage();
  const look = (what) => page.evaluate(what).catch((e) => { if (/navigat|destroyed/.test(e)) return null; throw e; }); // the extension may load the page again just now
  const values = () => look(() => Object.fromEntries([...document.querySelectorAll("form input, form select, form textarea")].filter((x) => (x.name || x.id) && (!["radio", "checkbox"].includes(x.type) || x.checked))
    .map((x) => [x.name || x.id, x.type === "file" ? x.files[0]?.name || "" : x.getAttribute("role") === "combobox" && x.closest(".select__control")
      ? [...x.closest(".select__control").querySelectorAll(".select__single-value, .select__multi-value__label")].map((y) => y.textContent).join(" + ") : x.value])));
  const steady = async () => { // the user waits as the card says: until the form is filled and nothing changes any more for two seconds
    let last = "", since = Date.now(); const end = Date.now() + 30000;
    while (Date.now() < end) { const now = JSON.stringify(await values() || {}); if (now !== last) { last = now; since = Date.now(); } if (Date.now() - since > 2000 && Object.values(JSON.parse(now)).filter(Boolean).length > 5 && (/\.pdf/.test(now) || await look(() => /\.pdf/.test(document.body.innerText)))) break; await page.waitForTimeout(200); }
    return JSON.parse(last);
  };
  const started = Date.now();
  await page.goto(address);
  for (let round = 0; round < 3; round++) {
    out.rounds.push(await steady());
    out.seconds ??= (Date.now() - started - 2000) / 1000;
    if (picture && round === 0) await page.screenshot({ path: picture });
    for (const [where, value] of Object.entries(JSON.parse(process.env.USER_TYPES || "{}"))) await page.fill(where, value);
    for (const box of await page.$$("input[type=checkbox]:is([required], [aria-required=true]):not(:checked)")) await box.check({ force: true });
    await Promise.all([page.waitForNavigation({ timeout: 15000 }), page.click("#btn-submit, button[type=submit]")]);
    if (/thanks|confirmation/.test(page.url())) break;
  }
  await page.waitForTimeout(1500);
  out.end = page.url();
  console.log(JSON.stringify(out));
  await ctx.close();
})().catch((e) => { console.log(JSON.stringify({ ...out, error: String(e).slice(0, 600) })); process.exit(1); });
