// Test-only (CI): zigbee-herdsman-converters (MIT, npm — the device definitions Zigbee2MQTT runs on) gives real
// models' exposes and converts raw Zigbee attribute reports into Zigbee2MQTT state. Prints JSON for test_zigbee.py:
// [{model, vendor, exposes, state, expect: {property: [data_type, value]}}]; expected values follow from the ZCL
// attribute definitions (e.g. MeasuredValue 2150 = 21.50 °C), not from the converters.
const zhc = require("zigbee-herdsman-converters");
const quiet = () => {};
zhc.setLogger({debug: quiet, info: quiet, warning: quiet, error: (m) => console.error(m)});

function fakeDevice(modelID, manufacturerName) {
  const ep = {ID: 1, getInputClusters: () => [], getOutputClusters: () => [], supportsInputCluster: () => true,
              supportsOutputCluster: () => false, clusters: {}, getClusterAttributeValue: () => undefined,
              saveClusterAttributeKeyValue: () => {}, getDevice: () => null, read: async () => {}, bind: async () => {}};
  const dev = {modelID, manufacturerName, endpoints: [ep], getEndpoint: () => ep, type: "EndDevice", ieeeAddr: "0x00158d0000000001",
               interviewing: false, meta: {}, customClusters: {}, save: () => {}};
  ep.getDevice = () => dev;
  return [dev, ep];
}

async function convert(def, dev, ep, cluster, data) {
  const state = {};
  for (const c of def.fromZigbee) {
    if (c.cluster !== cluster || ![].concat(c.type).includes("attributeReport")) continue;
    const msg = {data, endpoint: ep, device: dev, type: "attributeReport", cluster, linkquality: 120, meta: {}};
    const out = await c.convert(def, msg, () => {}, {}, {state, device: dev, deviceExposesChanged: () => {}});
    if (out) Object.assign(state, out);
  }
  return state;
}

(async () => {
  const cases = [
    {id: ["lumi.weather", "LUMI"], reports: [["msTemperatureMeasurement", {measuredValue: 2150}], ["msRelativeHumidity", {measuredValue: 4520}],
                                              ["msPressureMeasurement", {measuredValue: 1012}]],
     expect: {temperature: ["float", 21.5], humidity: ["float", 45.2], pressure: ["float", 1012]}},
    {id: ["lumi.sensor_magnet.aq2", "LUMI"], reports: [["genOnOff", {onOff: 0}]],
     expect: {contact: ["bool", false]}},                                   // closed: contact true = value_off (false)
    {id: ["LCA001", "Signify Netherlands B.V."], reports: [["genOnOff", {onOff: 1}], ["genLevelCtrl", {currentLevel: 200}],
                                                            ["lightingColorCtrl", {currentX: 29970, currentY: 26869, colorMode: 1}]],
     expect: {state: ["bool", true], brightness: ["int", 200], "color.x": ["float", 0.4573], "color.y": ["float", 0.41]}},
  ];
  const out = [];
  for (const c of cases) {
    const [dev, ep] = fakeDevice(...c.id);
    const def = await zhc.findByDevice(dev);
    if (!def) throw new Error("no definition for " + c.id);
    const exposes = (typeof def.exposes === "function" ? def.exposes(dev, {}) : def.exposes).map(e => JSON.parse(JSON.stringify(e)));
    const state = {};
    for (const [cluster, data] of c.reports) Object.assign(state, await convert(def, dev, ep, cluster, data));
    out.push({model: def.model, vendor: def.vendor, exposes, state, expect: c.expect});
  }
  process.stdout.write(JSON.stringify(out));
})().catch(e => { console.error(e); process.exit(1); });
