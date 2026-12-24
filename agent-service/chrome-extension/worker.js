// The only part of the extension that talks to the app on this computer. It alone knows the key (key.js, which the app
// writes into its copy of this folder), so no web page can ask the app for the user's details.
importScripts("key.js");

const app = async (what, body) => {
  const answer = await fetch(`http://127.0.0.1:${self.AJA.port}/api/chrome/${what}`, {
    method: "POST",
    headers: { "Content-Type": "application/json", "X-AJA-Chrome": self.AJA.key },
    body: JSON.stringify({ ...body, version: chrome.runtime.getManifest().version }),
  });
  if (!answer.ok) throw new Error(`the app answered ${answer.status}`);
  const said = await answer.json();
  if (said.reload) chrome.runtime.reload(); // the app has put a newer version into this folder
  return said;
};

// Installed, or Chrome started: the app then knows that it can send forms here.
const hello = () => app("hello", {}).catch(() => { /* the app isn't running */ });
chrome.runtime.onInstalled.addListener(hello);
chrome.runtime.onStartup.addListener(hello);

const ASKS = new Set(["form", "said"]);
chrome.runtime.onMessage.addListener((msg, sender, reply) => {
  if (sender.id !== chrome.runtime.id || !sender.tab || sender.frameId !== 0 || !ASKS.has(msg?.what)) return;
  // The address comes from Chrome, not from the page.
  app(msg.what, { ...msg.body, url: sender.url }).then(reply, (e) => reply({ error: String(e.message || e) }));
  return true;
});
