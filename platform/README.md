# Central platform — `opcare/daq-platform` 0.1.0 (MVP slice)

Receives values, events and status from connectors, stores them, pushes configuration to connectors, relays
admin requests, and serves the HTTP API and the live-values screen. Architecture OSS-DAQ-ARC-001 section 9.

## Try it in one command

```bash
pip install starlette uvicorn jsonschema referencing
python tools/demo/run_demo.py          # prints http://127.0.0.1:8080/?token=...
```

The demo runs a simulated substation (three Modbus devices with changing values) → the real Modbus connector →
the platform → the browser, in one process. Meter 2 drops off the network for 20 s every 90 s so you can watch
quality, source state and events react. `--no-faults` turns that off.

## Parts

| File | Responsibility |
|---|---|
| `daq_platform/bus.py` | Message bus. `PahoBus` → central Mosquitto in production. `InMemoryBus` behaves like a broker (wildcards, retained messages, Last Will) for tests and the demo, and can host connectors |
| `daq_platform/store.py` + `sql/` | Storage. Same tables and statements on PostgreSQL (+TimescaleDB hypertable, compression, retention) and SQLite. All database work on one worker thread |
| `daq_platform/services.py` | Ingest (batches grouped for fewer writes, sequence-gap detection, never stops on a bad message), configuration service (schema validation, revisions, tag ownership, retained publish, delete), admin relay, live hub |
| `daq_platform/api.py` | Starlette HTTP API (FastAPI is built on Starlette, so it can move to FastAPI later unchanged in behaviour) and the Server-Sent-Events live stream |
| `daq_platform/server.py` | Production entry point (environment variables documented in the file) |
| `web/` | Live-values screen (sources, KPIs, live table, history chart, events) and configuration screens (`config.js`): sources list with enable/disable/delete, and the four-step wizard from the Opcare design — source type and protocol, connection and devices, tags (with Excel/CSV paste and Read), review with server-side check. Plain JavaScript, no build step |
| `daq_platform/catalog.py` | Source types and protocols shown in the wizard, each marked Available (connector installed), In development (specified) or Planned |
| `tools/check_postgres.py` | Runs the schema and every Store statement on a real PostgreSQL server |

## API (all JSON; `Authorization: Bearer <token>`)

| Method and path | Role | Purpose |
|---|---|---|
| `GET /api/health` | none | Liveness |
| `GET /api/me` | viewer | Who am I |
| `GET /api/sources` · `GET /api/sources/{id}` | viewer | Sources with live status · one source's configuration and status |
| `POST /api/sources` · `PUT /api/sources/{id}` | engineer | Create · update (validated against the connector schema; revision +1; pushed to the connector) |
| `DELETE /api/sources/{id}` | admin | Delete (connector receives the empty retained configuration) |
| `POST /api/sources/{id}/admin/{op}` | engineer (`ping`, `get_diagnostics`: viewer) | Relay `test_connection`, `read_now`, `browse`, … to the connector |
| `GET /api/catalog` | viewer | Source types and protocols with availability; demo devices when running the demo |
| `POST /api/sources-check?mode=create\|update&source_id=` | engineer | Validate exactly as saving would, without saving |
| `POST /api/sources-test?mode=create\|update&source_id=` | engineer | Test the connection of a configuration that is not saved yet (the site's edge agent opens a short connection) |
| `GET /api/tags?source=&q=` | viewer | Tags with latest value, quality and timestamps |
| `GET /api/tags/{tag}/history?minutes=` (or `from`, `to`) | viewer | Stored history |
| `GET /api/history?tags=&from=&to=&interval=&agg=&max_points=&format=csv` | viewer | History of up to 1,000 tags: `interval` auto (fits `max_points`), `raw`, `30s` … `12h`, `1d`, `7d`, `1w`, `1mo`; `agg` avg, min, max, first, last, count, sum, delta (counter increase). Under 1 h from raw values (ranges ≤ 31 days), else from hourly / local-day rollups |
| `GET /api/history-settings` · `PUT` | viewer · admin | Retention in days for raw values, hourly and daily rollups (0 = keep); the history time zone |
| `GET /api/calcs` · `GET /api/calcs/{tag}` | viewer | Calculated tags with their current value, quality and last error |
| `POST /api/calcs` · `PUT /api/calcs/{tag}` | engineer | Create (optionally `backfill_days`) · change a calculation; checked (syntax, tags, loops) and worked out at once |
| `DELETE /api/calcs/{tag}` | admin | Delete a calculation no other calculation or asset uses (its history stays) |
| `POST /api/calcs-check` · `POST /api/calcs/{tag}/backfill` | engineer | Try an expression on the current values · work a calculation out over stored history (`days` or `from`, `to`) |
| `GET /api/alarms?priority=&area=&asset=&rule=&tag=&state=&q=&shelved=&limit=` | viewer | Active alarms (ISA-18.2): most important first, then unacknowledged, newest; with the summary |
| `GET /api/alarms-summary` | viewer | Counts by priority (active, unacknowledged), shelved, new alarms in the last 10 minutes, `flood` (more than 10) |
| `POST /api/alarms-ack` | operator | Acknowledge `ids`, or `all: true` with the same filters as the list; optional `comment` |
| `POST /api/alarms/{id}/shelve` · `/unshelve` · `/comment` | operator | Shelve for 1 min … 7 days with a reason (critical: at most 8 h) · unshelve · add a comment to the journal |
| `GET /api/alarm-history?hours=&from=&to=&alarm=&tag=&asset=&event=&limit=` | viewer | The alarm journal: active, cleared, ack, shelved, unshelved, comment — who, when, value |
| `GET /api/alarm-kpis?hours=` | viewer | Alarm-management figures: alarms per hour and per 10 min, time in flood, chattering, standing, shelved, priority mix, most frequent |
| `GET /api/alarm-rules` · `POST` · `PUT /api/alarm-rules/{id}` · `DELETE` | viewer · engineer | Rules on one tag or on a role of a template (every asset of it): high, high-high, low, low-low with deadband, equals, not equals, bad quality; priority; on/off delays; message |
| `GET /api/screens` · `POST` · `GET /api/screens/{id}` · `PUT` (with `base_version`) · `DELETE` | viewer · engineer | Screens; saving answers the version and warnings (tags that do not exist yet) |
| `GET /api/screens/{id}/data?asset=` | viewer | Latest values (value, quality, time, unit) of every tag the screen shows; for a template screen, of that asset's roles |
| `GET /api/screens/{id}/versions` · `POST /api/screens/{id}/restore {version}` | engineer | The last 30 saved versions; bring one back (saved as a new version) |
| `GET /api/values?tags=a,b` | viewer | Latest value, quality, time, unit and type of some tags |
| `GET /api/notify` | operator | Who is on call now (per rota, until when), escalations in progress, counts, which channels are set up |
| `GET /api/notify/log?hours=&from=&to=&alarm=&person=&status=&page=&limit=` | operator | Every message: who, channel, kind (alarm, escalation, reminder, acknowledged, test), status, delay, attempts, error; addresses masked below engineer |
| `GET /api/notify/pages?hours=&alarm=` | operator | Escalations (open and closed): steps sent, who was told, who acknowledged |
| `GET /api/notify/{people\|rotas\|policies}` · `POST` · `PUT …/{id}` · `DELETE` | engineer | People, on-call rotas (with who is on call now), escalation policies |
| `GET /api/notify/channels` · `PUT /api/notify/channels/{whatsapp\|sms\|email\|webhook}` · `DELETE` | engineer · admin | Channel set-up (secret names, never values) |
| `GET /api/notify/settings` · `PUT` | engineer · admin | Public address (for links and webhooks), group window |
| `POST /api/notify/test` | engineer | Send a test message `{person, channel}`; answers sent or the reason, with the delay |
| `GET` · `POST /a/{token}` | — (the link) | Acknowledge from a message |
| `POST /api/notify/inbound/twilio` · `GET` · `POST /api/notify/inbound/meta` | — (signed) | Replies ("ACK", "تم") and delivery receipts |
| `GET /api/events?limit=&since=` | viewer | Events |
| `GET /api/stats` | viewer | Ingest counters, sequence gaps, live clients |
| `GET /api/assets` · `GET /api/assets/{id}` | viewer | The asset hierarchy (enterprise › site › area › unit › equipment, ISA-95) with tag counts · one asset with its path, children, attributes and bound tags with live values |
| `POST /api/assets` · `PUT /api/assets/{id}` | engineer | Create · update or move (parent rules and loops are checked; 422 `ASSET_INVALID` with details) |
| `PUT /api/assets/{id}/tags` | engineer | Bind tags to the asset by role (`[{role, tag_id}]`); only configured tags; a tag belongs to one asset |
| `DELETE /api/assets/{id}?recursive=1` | admin | Delete an asset (409 `HAS_CHILDREN` unless recursive) |
| `GET /api/assets-export` · `POST /api/assets-import` | viewer · engineer | Whole model as JSON (`opcare-assets/1`) · import JSON `{assets}` or `{csv}` (columns `asset_id, parent_id, kind, name, description, tags` = `role=tag; …`, other columns become attributes), `mode` merge or replace, one transaction |
| `POST /api/assets/{id}/auto-bind` | viewer (with `apply`: engineer) | Match the asset's template roles to tags under `prefix` or in `source_id` (tag ids and point-address names, data type and unit checked); returns the proposal, and with `apply: true` saves it (or the edited `bindings`) |
| `GET /api/templates` · `GET /api/templates/{id}` | viewer | Equipment templates (built-in industry packs and custom) with use counts · one template's attributes and tag roles |
| `POST /api/templates` · `PUT /api/templates/{id}` | engineer | Create a custom template (or `{copy_of}` a built-in one) · change a custom one (version +1) |
| `DELETE /api/templates/{id}` | admin | Delete a custom template no asset uses |
| `POST /api/templates/{id}/instantiate` | engineer | Create assets from a template, each auto-bound: `{parent_id, items: [{name, prefix \| source_id, attrs?}], require_complete?}`; all or nothing |
| `GET /api/audit` | admin | Audit trail of configuration changes |
| `GET /api/live?token=` | viewer | Server-Sent Events: `values`, `status`, `event` messages |

Errors: `{"error": {"code", "message", "details"?}}` with 400, 401, 403, 404, 409 (exists / tag in use),
422 (configuration invalid, with schema messages), 502 (connector answered with an error), 504 (connector did not answer).

## Asset model and templates

`daq_platform/assets.py` keeps the ISA-95 hierarchy and the tag bindings of each asset. `daq_platform/templates.py`
holds equipment templates: typed attributes plus tag roles (data type, accepted units, required, and the words that name
the role). The built-in industry packs are the JSON files in `daq_platform/packs/`. There are 27: pumps, chillers, meters,
compressors and transformers; residential communities (villa, vehicle gate, street-light pillar, waste bin, soil sensor);
buildings (lift, AHU, pool plant, fire panel, HVAC summary, lighting zone); water (tank, bulk meter, wet well,
submersible pump, irrigation valve, pumping station); energy (PV inverter, EV charger); security (intrusion zone and
panel, CCTV camera). To add one, drop a file there; it is
checked when the platform starts. Custom templates live in the database (`asset_templates`).

Auto-binding reads each candidate tag as words. It uses the last segment of the tag id, the part after the prefix, and
the names inside its point address: an OPC UA node id, a JSON pointer, a Sparkplug metric. Camel case, separators,
compound words ("dischargepressure") and abbreviations ("disch", "chw", "pf") are normalised. A role takes the tag with
its longest matching phrase, as long as the tag's data type and unit suit the role. Each tag goes to one role, and ties
are reported. The hosted demo's stand-in backend uses the same word lists, generated from this module at build time.

## History and calculated tags

Raw values go to `readings` (a TimescaleDB hypertable on PostgreSQL). As values arrive, the store also keeps
`rollup_1h` and `rollup_1d`: count, sum, min, max, first and last of the Good numeric values per tag, per hour and per
local day in `OPCARE_TIMEZONE`. It merges them into the database every few seconds. A value already stored (a replayed
batch, an integrity snapshot) is not counted twice; a late value from store-and-forward is.
`daq_platform/history.py` answers a query from raw values for intervals under an hour, from the hours up to a day, and
from the days beyond that (weeks from Monday, calendar months). A year of a tag reads 365 or 8,760 rows, however many
tags the site has.

Retention: raw values 730 days, hours 5 years, days kept (defaults; Admin page or `PUT /api/history-settings`). It is
applied every hour; on TimescaleDB, raw values are dropped by its retention policy.

`daq_platform/calcs.py` works out calculated tags as their inputs change, in dependency order. An expression such as
`{ps.p1.flow} / 3600 * {ps.p1.head} * 9.81` is parsed and checked node by node (arithmetic, comparisons, and / or / not,
`if` / `else`, a fixed list of functions) before it is compiled, so it cannot reach Python. Results are stored and
streamed as tags of source `calc`, so they can be bound to assets and have history.

## Alarms (ISA-18.2)

`daq_platform/alarms.py` checks every arriving value (device tags and calculated tags) against the alarm rules. A rule
watches one tag, or a role of a template, so one rule covers every pump, tank or villa built from it, including assets
added later. Conditions: high, high-high, low, low-low with a deadband (it clears only that far back past the limit),
equals, not equals, and Bad quality. On and off delays stop brief excursions from alarming. Priorities are critical,
high, medium and low.

Each alarm follows the ISA-18.2 states: unacknowledged, acknowledged, cleared but not acknowledged. It leaves the list
once it has cleared and been acknowledged. Operators acknowledge one alarm, a selection, or everything a filter shows.
They can shelve an alarm for up to 7 days with a reason (critical alarms for at most 8 hours), unshelve it, and comment.
Every change goes into `alarm_events`, the journal. State and journal are written in one transaction. Live changes go out on
`/api/live` as `{"type": "alarm"}`, and the screen applies them in batches. An alarm that activates 3 or more times in a
minute is marked chattering. More than 10 new alarms in 10 minutes is a flood. The figures page reports the
ISA-18.2 section 16 measures: alarms per 10 minutes, time in flood, chattering, standing, shelved, priority mix and
the most frequent alarms.

Not yet: suppression by design (state-based alarming) and alarm grouping. These are later roadmap steps.

## Notifications

`daq_platform/notify.py` decides who is told about an alarm, how, and what happens when nobody acknowledges it.
`notify_channels.py` sends the messages, using the Python standard library only.

- **People:** name, mobile, WhatsApp number, e-mail, language of messages (English or Arabic), and optionally the
  platform user they are.
- **Rotas:** who is on call now.
  - Weekly shifts, with several people per shift. A shift may cross midnight.
  - Or a rotation: one person a set number of days, handing over at a set local time.
  - Cover overrides (leave, sickness) and a fallback when nobody is on shift.
- **Escalation policies:** which alarms they apply to (priorities, areas, rules, asset prefixes), and up to 6 steps.
  - Each step names rotas and people, the channels, and the minutes after the alarm.
  - Optionally, repeat the last step every N minutes until someone acknowledges.
- **Channels:**
  - SMS by Twilio, or by any HTTP SMS gateway (URL, body and headers are configurable, so local operators' APIs
    work without code).
  - WhatsApp by the WhatsApp Cloud API (Meta) or Twilio.
  - E-mail by SMTP.
  - A signed webhook (Teams, Slack, a ticketing system).
  - Passwords and tokens are secrets, named in the configuration and never stored in it. Without a secrets folder,
    the platform reads them from `OPCARE_SECRET_<NAME>`.

**WhatsApp template.** Business-initiated WhatsApp messages need an approved template with four body parameters:
`{{1}}` priority, `{{2}}` alarm, `{{3}}` time, `{{4}}` acknowledge link. For example:
"Opcare alarm ({{1}}): {{2}} at {{3}}. Acknowledge: {{4}}". In Arabic: "إنذار Opcare ({{1}}): {{2}} الساعة {{3}}. للإقرار: {{4}}".

**How it runs:**
- An alarm that a policy matches opens a *page*. The first step goes out at once.
- If nobody has acknowledged by the next step's minute, that step goes out, and so on.
- Acknowledging closes the page, from any of:
  - the Alarms screen;
  - the link in the message (`/a/<token>`: a page that needs no sign-in, with a button; the link is the key);
  - a reply of "ACK", "OK", "1" or "تم" by SMS or WhatsApp.
- Everyone who was told then hears who acknowledged. Shelving also closes the page. A policy can also stop when the
  alarm clears by itself.
- Messages go through an outbox, retried 3 times (after 5 and 20 s). Every message is logged with its delay from the
  alarm, its attempts and the provider's id. Delivery and read receipts from Twilio and Meta update the log.
- Messages for one person on one channel within the group window (default 30 s) go as one message, with one link that
  acknowledges them all. A flood of 50 alarms is one WhatsApp, not 50.

For replies and receipts, set the platform's public address (Alarms › Notify › Channels). Point the webhooks to
`<address>/api/notify/inbound/twilio` and `<address>/api/notify/inbound/meta`. Both are signature-checked (Twilio's
auth token; Meta's app secret and verify token).

## Screens (ISA-101)

`daq_platform/screens.py` stores screens; `web/hmi-symbols.js` draws them; `web/hmi.js` shows them; `web/hmi-editor.js`
edits them.

A screen is a canvas (1920 x 1080 by default) of **symbols** and **widgets**:
- **Symbols:** pumps, fans, motors, valves, tanks, basins, pipes, busbars, breakers, transformers, solar, inverters,
  batteries, EV chargers, chillers, AHUs, lifts, fire panels, gates, cameras, fences, lights, buildings, villas, bins …
- **Widgets:** values, analog indicators, trends, KPI tiles, state texts, alarm lists, buttons, frames, a clock.

**Style (high-performance HMI):**
- Grey equipment on a grey background; colour only when something needs attention.
- Running and open are dark; stopped and closed are light.
- An alarm puts a priority marker next to the equipment, with shape, colour and number together: 1 red square,
  2 orange triangle, 3 yellow diamond, 4 blue circle. It blinks until acknowledged.
- A value of Bad quality shows "?" with a dashed outline, never a stale number.

**Bindings.** Each part of an element shows a tag. On a screen made for a template, it shows a role instead, filled in
for whichever asset the screen is opened for: one "pump" screen serves every pump.

**Labels.** Every label has an Arabic version.

**Versions.** Every save is kept as a version (the last 30), and an older one can be brought back. A save made over
someone else's newer save is refused with their name.

**Where it is used:**
- **Viewer:** scales to the window, with zoom.
- **Faceplate:** clicking equipment shows its values, a 24-hour trend, its alarms (acknowledge or shelve there) and
  the asset.
- **Navigation:** buttons and frames show the most important alarm of their areas.
- **Phone:** narrower than 720 px, the screen becomes a list in reading order.
- **Wall display:** `#wall-<id>,<id>~<seconds>`, full screen, no menus, cycling through the screens.
- **Home screen:** the screen marked home opens after sign-in.

**Editor (engineers):**
- palette with search, drag and drop;
- 10 px grid, rubber-band selection, corner handles;
- pipes, cables and fences drawn point by point;
- align and distribute, layer order, undo and redo, copy, paste and duplicate, keyboard nudging;
- bindings with tag search; links to screens, assets and pages;
- "From an asset" (a frame with a value for each of its tags), and versions.

## Language (English, Arabic)

`web/i18n.js` and `web/i18n-ar.js`. The language button in the header switches the whole interface to Arabic, right
to left; the choice is remembered in the browser.

**How it works.** The screens are written in English. In Arabic, a translator watches the page and replaces any text,
placeholder, title or aria-label it has in the dictionary. Texts with numbers in them are matched by patterns. Data is
never translated: tag ids, names, alarm messages, and anything inside `translate="no"`.

**Bilingual data:**
- screen and element labels (`label_ar`);
- alarm rules (`name_ar`, `message_ar`); people whose language is Arabic also get their notifications in Arabic.

**Dates and numbers.** Dates are in Arabic with Latin digits (`ar-EG-u-nu-latn`).

**Drawings.** They keep left-to-right coordinates; each text in them still reads in its own direction.

**Coverage.** Every page an operator uses is translated (a test fails if English is left on them). The connector
set-up forms for engineers are mostly still English.

## Tests

```bash
python -m pytest platform/tests -q
python platform/tools/check_postgres.py "host=... port=... user=... dbname=postgres"
```

`test_full_stack` drives simulator → connector → platform → HTTP: roles, schema rejection, create, live values,
the live stream, history, test connection via the API, update to revision 2, a meter going silent and coming
back, the connector process dying (Last Will → offline, admin → 504), delete and the audit trail.
`test_gui_in_browser` loads the screen in Chromium and checks live rows, quality badges, the chart and filtering
with no script errors.

## Changes from the architecture document, and what is not done yet

- **Live updates use Server-Sent Events instead of WebSocket.** One-way push is all the screen needs, it works
  through proxies, and it needs no extra library. Video overlays (later) may still use WebSocket.
- **Starlette instead of FastAPI** for this slice, because FastAPI could not be installed where it was built.
  Starlette is the framework FastAPI is built on, so moving later is mechanical.
- **Not done yet:** LDAP/AD login and multi-factor login (tokens for now), HTTPS termination (use the site's
  reverse proxy), threshold alarms and e-mail, OPC UA server and MQTT northbound, CSV export, configuration forms
  for protocols other than Modbus (they appear once their connectors exist).
