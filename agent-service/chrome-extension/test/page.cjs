// Builds test-pages/boards/greenhouse_react.jsx: the markup as a server would send it, and the script that brings it to life.
// usage: node page.cjs <node_modules with react, react-dom, react-select, esbuild> <source> <output folder>
const path = require("node:path"), fs = require("node:fs");
const [, , modules, source, out] = process.argv;
const { buildSync } = require(path.join(modules, "esbuild"));
const base = { bundle: true, write: true, jsx: "automatic", nodePaths: [modules], define: { "process.env.NODE_ENV": '"production"' }, logLevel: "error" };
buildSync({ ...base, entryPoints: [source], outfile: path.join(out, "form.js"), format: "iife", platform: "browser", minify: true });
buildSync({ ...base, stdin: { contents: `import { renderToString } from "react-dom/server"; import { Form } from ${JSON.stringify(source)}; export const html = renderToString(<Form />);`, loader: "jsx", resolveDir: path.dirname(source) }, outfile: path.join(out, "server.cjs"), format: "cjs", platform: "node" });
const { html } = require(path.join(out, "server.cjs"));
fs.writeFileSync(path.join(out, "form.html"), `<!doctype html><html lang="en"><head><meta charset="utf-8"><title>Job Application for Backend Engineer at Acme</title>
<style>body{font-family:sans-serif;max-width:640px;margin:24px auto}.visually-hidden{position:absolute;width:1px;height:1px;overflow:hidden;clip:rect(0 0 0 0)}.field-wrapper{margin:12px 0}input[type=text],input[type=tel]{width:100%;padding:8px;box-sizing:border-box}</style></head>
<body><div id="root">${html}</div><script src="/form.js"></script></body></html>`);
