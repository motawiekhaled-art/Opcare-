// Builds www/ for Capacitor from the residents' web app the platform serves (platform/web/resident), so the store
// apps and the browser app are the same code: index.html without the web manifest and service worker, the files
// referenced relative to the app, a content security policy that lets the app call the compound's server, and
// native.js before resident.js.
import {copyFileSync, mkdirSync, readFileSync, rmSync, writeFileSync} from "node:fs";
import {dirname, join} from "node:path";
import {fileURLToPath} from "node:url";

const here = dirname(fileURLToPath(import.meta.url));
const app = join(here, "..");
const src = join(app, "..", "..", "platform", "web", "resident");
const www = join(app, "www");
rmSync(www, {recursive: true, force: true});
mkdirSync(www, {recursive: true});
for (const f of ["resident.js", "resident.css", "logo.png", "icon-192.png", "icon-512.png"]) copyFileSync(join(src, f), join(www, f));
copyFileSync(join(app, "src", "native.js"), join(www, "native.js"));

let html = readFileSync(join(src, "index.html"), "utf8");
const csp = "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob: https:; connect-src 'self' https: http://localhost:* http://127.0.0.1:*; frame-src 'none'; object-src 'none'; base-uri 'self'";
html = html
  .replace(/\s*<link rel="manifest"[^>]*>/, "")
  .replace(/\s*<meta name="(mobile-web-app-capable|apple-mobile-web-app-capable|apple-mobile-web-app-title)"[^>]*>/g, "")
  .replace(/\/resident\//g, "")
  .replace(/(<meta charset="utf-8">)/, `$1\n<meta http-equiv="Content-Security-Policy" content="${csp}">`)
  .replace('<script src="resident.js"></script>', '<script src="native.js"></script>\n<script src="resident.js"></script>');
if (!html.includes('src="native.js"') || html.includes("/resident/")) throw new Error("www/index.html: the residents' page changed shape; update build-www.mjs");
writeFileSync(join(www, "index.html"), html);
console.log("www/ built from platform/web/resident");
