// Every package the store apps ship or build with must have a permissive licence (the repository's rule: no AGPL,
// BSL or non-commercial licences; and no copyleft in what ships). Reads package-lock.json.
import {readFileSync} from "node:fs";
const ok = /^(MIT|ISC|BSD-2-Clause|BSD-3-Clause|Apache-2\.0|0BSD|BlueOak-1\.0\.0|CC0-1\.0|Unlicense|Python-2\.0)$/;
const lock = JSON.parse(readFileSync(new URL("../package-lock.json", import.meta.url), "utf8"));
const bad = [];
let n = 0;
for (const [path, p] of Object.entries(lock.packages || {})) {
  if (!path) continue;
  n++;
  const lic = String(p.license || "").replace(/[()]/g, "");
  const parts = lic.split(/\s+OR\s+/);
  if (!parts.some((x) => ok.test(x.trim()))) bad.push(`${path.replace(/^node_modules\//, "")}: ${lic || "no licence"}`);
}
if (bad.length) { console.error(`licences not allowed:\n  ${bad.join("\n  ")}`); process.exit(1); }
console.log(`${n} packages, all with permissive licences`);
