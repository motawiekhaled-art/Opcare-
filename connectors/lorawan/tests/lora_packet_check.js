// Test-only (CI): lora-packet (MIT, npm) reads a frame built by the Opcare simulator.  node lora_packet_check.js <phy hex> <NwkSKey> <AppSKey>
const lp = require("lora-packet");
const [hex, nwk, app] = process.argv.slice(2);
const p = lp.fromWire(Buffer.from(hex, "hex"));
const NwkSKey = Buffer.from(nwk, "hex"), AppSKey = Buffer.from(app, "hex");
console.log(JSON.stringify({devAddr: p.DevAddr.toString("hex"), fCnt: p.getFCnt(), fPort: p.getFPort(),
  payload: lp.decrypt(p, AppSKey, NwkSKey).toString("base64"), micOk: lp.verifyMIC(p, NwkSKey)}));
