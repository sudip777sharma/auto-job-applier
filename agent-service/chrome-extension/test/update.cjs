// A newer version of the extension reaches a Chrome that is already open: the app puts the files into the folder and says
// "reload" the next time the old version speaks. The new one may know sites that the old one didn't.
// usage: node update.cjs <playwright-core> <chromium> <extension source> <empty folder>
const fs = require("fs"), http = require("http"), path = require("path");
const [, , core, chromium, source, work] = process.argv;
const folder = path.join(work, "ext"), heard = [];
const manifest = JSON.parse(fs.readFileSync(path.join(source, "manifest.json"), "utf8"));
const put = (port, version, sites) => { // what OwnChrome.install() does, with the pages of this test
  fs.mkdirSync(folder, { recursive: true });
  for (const name of ["worker.js", "fill.js"]) fs.copyFileSync(path.join(source, name), path.join(folder, name));
  fs.writeFileSync(path.join(folder, "key.js"), `self.AJA = { key: "k", port: ${port} };`);
  const scripts = [{ ...manifest.content_scripts[0], matches: sites.map((s) => `http://127.0.0.1/${s}/*`) }];
  fs.writeFileSync(path.join(folder, "manifest.json"), JSON.stringify({ ...manifest, version, content_scripts: scripts }));
};
const server = http.createServer((q, a) => {
  let body = "";
  q.on("data", (d) => body += d).on("end", () => {
    if (q.method !== "POST") return a.writeHead(200, { "Content-Type": "text/html" }).end("<title>A job</title><form><input name=name></form>");
    const said = JSON.parse(body), what = q.url.split("/").pop(), at = said.url ? new URL(said.url).pathname.split("/")[1] : "";
    heard.push([what, at, said.version]);
    const old = what === "form" && said.version === "1.0.1" && (put(server.address().port, "1.0.2", ["first", "second"]), true);
    a.writeHead(200, { "Content-Type": "application/json" }).end(JSON.stringify(old ? { form: null, reload: true } : { form: null, reload: false }));
  });
});
server.listen(0, "127.0.0.1", async () => {
  const at = `http://127.0.0.1:${server.address().port}`, sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  const until = async (what) => { for (let i = 0; i < 100 && !what(); i++) await sleep(100); return what(); };
  let ctx;
  try {
    put(server.address().port, "1.0.1", ["first"]);
    ctx = await require(core).chromium.launchPersistentContext(path.join(work, "profile"), { executablePath: chromium, headless: false,
      args: ["--headless=new", "--no-sandbox", `--disable-extensions-except=${folder}`, `--load-extension=${folder}`] });
    await until(() => heard.some(([w, , v]) => w === "hello" && v === "1.0.1"));
    const page = await ctx.newPage();
    await page.goto("chrome://extensions"); // the user turns this on to put the helper in; without it Chrome switches the helper off when it reloads
    await page.evaluate(() => new Promise((r) => chrome.developerPrivate.updateProfileConfiguration({ inDeveloperMode: true }, r)));
    await page.goto(`${at}/second/1/apply`);
    await sleep(1500);
    await page.goto(`${at}/first/1/apply`);
    await until(() => heard.some(([w, , v]) => w === "hello" && v === "1.0.2"));
    await page.goto(`${at}/second/1/apply`);
    await until(() => heard.some(([w, s, v]) => w === "form" && s === "second" && v === "1.0.2"));
  } catch (e) { heard.push(["error", "", String(e).slice(0, 300)]); }
  console.log(JSON.stringify(heard));
  await ctx?.close();
  server.close(() => process.exit(0));
  setTimeout(() => process.exit(0), 3000);
});
