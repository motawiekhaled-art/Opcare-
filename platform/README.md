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
| `daq_platform/reports.py` + `report_files.py` | Shift, daily and monthly reports from history, alarms and field work; PDF (Arabic shaping) and Excel; schedule and delivery |
| `daq_platform/fieldwork.py` + `webpush.py` | The technician app's server side: my alarms, work orders with photos, asset cards for QR stickers, meter rounds; Web Push |
| `daq_platform/manuals.py` + `routedoc.py` · `web/docs.js` | The manuals from `docs/manuals/` (a Markdown subset with screenshots; tables of connectors and API routes made from the product), search, PDF with Arabic shaping; the docs view and the **?** help of every page |
| `daq_platform/training.py` + `exams/` · `web/training.js` | Courses, labs, question banks, the exam engine, signed certificates and their public check |
| `daq_platform/partners.py` · `web/partners.js` | The partner portal and licence requests |
| `web/reports.js` · `web/app/` | The Reports tab · the technician app (installable web app with its own service worker) |
| `tools/check_postgres.py` | Runs the schema and every Store statement on a real PostgreSQL server |

## API (all JSON; `Authorization: Bearer <token>`)

| Method and path | Role | Purpose |
|---|---|---|
| `GET /api/health` | none | Liveness |
| `GET /api/me` | viewer | Who am I (a customer's person: also the customer and the roles on equipment) |
| `GET /api/licence` · `PUT /api/licence` · `POST /api/licence/renew` | admin | The licence: state, sites and tiers, add-ons, install a file, renew online (step 7.2, `docs/deploy/licensing.md`) |
| `GET /api/tenants` · `PUT/DELETE /api/tenants/{code}` · `PUT /api/users/{name}/access` | admin | Customers and a person's roles on equipment (step 7.1, `docs/security/multi-site-and-sso.md`) |
| `GET /api/docs` · `GET /api/docs/search?q=&lang=` · `GET /api/docs/{manual}/{lang}/{chapter}` · `GET /api/docs-pdf/{manual}/{lang}` | viewer | The manuals (step 7.3): staff and partners all four, customers' people the operator and administrator manuals and the user guide by role |
| `GET /api/training` · `POST /api/training/exams/{track}/start` · `GET /api/training/attempts/{id}` · `POST /api/training/attempts/{id}/submit` · `GET /api/training/certificates/{id}/pdf` | viewer | Courses, the timed exam (graded on the server, answers never sent), certificates (step 7.3, `docs/partners/training/README.md`) |
| `GET /api/certificates/{id}/verify` · `GET /verify/{id}` | none | Public check of a certificate |
| `GET /api/gate7` · `POST /api/gate7/evidence` · `POST /api/gate7/sign` | admin | Gate 7: product launch — criteria, evidence (release, audit, first paying customer's licence), sign-off |
| `GET /api/platform-health` · `PUT /api/platform-health` | admin | The platform's self-watch (disk, audit failures, lock-outs) and audit retention |
| `GET /api/training/certificates` · `POST /api/training/certificates/{id}/revoke` | admin | Every certificate; revoke with a reason |
| `GET /api/partners` · `PUT/DELETE /api/partners/{id}` · `POST /api/partners/{id}/people` · `GET /api/licence-requests` · `POST /api/licence-requests/{id}/decide` | admin | Partners, the customers they own, their people; licence requests issued with a file signed offline, or refused (step 7.3) |
| `GET /api/partner` · `POST /api/partner/people` · `POST/PUT /api/partner/customers/{tenant}/people…` · `POST /api/partner/licence-requests` · `GET /api/partner/licence-requests/{id}/file` | partner's people | The partner portal: usage, the customers' people, licence requests (`docs/partners/programme-guide.md`) |
| `GET /api/sso/options?tenant=` · `GET /api/sso/start/{code}/{provider}` · `POST /api/sso/ldap` · `POST /api/sso/redeem` | none | Single sign-on for customers' people: OpenID Connect, SAML 2.0, LDAP / Active Directory |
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
| `GET /api/notify/channels` · `PUT /api/notify/channels/{whatsapp\|sms\|email\|webhook\|push}` · `DELETE` | engineer · admin | Channel set-up (secret names, never values) |
| `GET /api/notify/settings` · `PUT` | engineer · admin | Public address (for links and webhooks), group window |
| `POST /api/notify/test` | engineer | Send a test message `{person, channel}`; answers sent or the reason, with the delay |
| `GET` · `POST /a/{token}` | — (the link) | Acknowledge from a message |
| `POST /api/notify/inbound/twilio` · `GET` · `POST /api/notify/inbound/meta` | — (signed) | Replies ("ACK", "تم") and delivery receipts |
| `GET /api/reports` · `POST` · `GET /api/reports/{id}` · `PUT` · `DELETE` | viewer · engineer | Report definitions (with the last report made) |
| `GET /api/reports/{id}/view?day=YYYY-MM-DD[&shift=n] \| ?month=YYYY-MM` | viewer | The report for a period, computed now (none: the last complete period) |
| `GET /api/reports/{id}/file?format=pdf\|xlsx&lang=ar\|en&…` | viewer | The same as a file |
| `POST /api/reports/{id}/send {day, shift, month}` | engineer | Make it and send it to its people now (e-mail with files, WhatsApp summary) |
| `GET /api/report-runs?report=` · `GET /api/report-runs/{run}` · `…/file` | viewer | Reports made (on schedule or by hand), shown again with the figures as sent |
| `GET /api/pilot` · `PUT /api/pilot {start, days, target, source_share}` | viewer · admin | Pilot monitoring (Gate 2): uptime minute by minute, daily use, outages, the verdict |
| `GET /api/energy` · `/usage` · `/monthly` · `/reconcile` · `POST /api/energy/cost` | viewer | Energy model (3.1): meters, tariffs, bills; consumption and cost; bills against the platform (`docs/energy/energy-model.md`) |
| `PUT` · `DELETE /api/energy/meters/{id}` · `/tariffs/{id}` · `PUT /api/energy/settings` | engineer | Meters (counter tags, virtual meters), tariffs, the tolerance |
| `POST /api/energy/bills` · `DELETE /api/energy/bills/{id}` | operator | Utility bills typed in from the paper bill |
| `GET /api/energy/performance` · `/enpis/values` · `/baselines/{id}/savings` · `/data` · `/workbook` | viewer | Energy performance (3.2): EnPIs, baselines, savings, the engineer's workbook (`docs/energy/performance-and-savings.md`) |
| `PUT` · `DELETE /api/energy/enpis/{id}` · `/baselines/{id}` | engineer | Indicators; baselines (fitted when saved) |
| `GET /api/energy/carbon` · `/inventory` · `/audit/{source}` · `/worksheet` | viewer | Carbon (3.3): GHG inventory by scope, audit trail, the GHG worksheet (`docs/energy/carbon-and-esg.md`) |
| `PUT /api/energy/carbon/factors` · `/sources/{id}` · `/settings`; `POST /api/energy/carbon/entries` | engineer; operator | Factor versions, sources, settings; receipts typed in |
| `POST /api/report-runs/{run}/acceptance {people}` · `GET /api/acceptance` | engineer · viewer | Gate 3: send a report made for acceptance; the requests, answers and the verdict |
| `GET` · `POST /r/{token}` · `GET /r/{token}/file` | — (the link) | The customer's page: read the report, accept it or request corrections (`docs/pilot/gate3-acceptance.md`) |
| `GET /api/maintenance` · `/due` · `/assets/{id}` · `POST /api/maintenance/check` | viewer · engineer | Condition-based maintenance (4.1): the due list, an asset's history, check now (`docs/maintenance/condition-based-maintenance.md`) |
| `PUT` · `DELETE /api/maintenance/plans/{id}` · `POST …/plans/{id}/assets/{asset}/done` | engineer · operator | Plans; a service recorded as done |
| `GET` · `PUT /api/sources/{id}/control` | engineer · admin | The source's control document (spec 12a): writable points, limits, direct or select-before-operate |
| `POST /api/sources/{id}/write {tag_id, value, reason}` | control grant | The same as `POST /api/commands` with this source |
| `GET /api/commands/points` · `GET` · `POST /api/commands` · `POST /api/commands/{id}/approve` · `/reject` · `/cancel` | control grants | The command service (5.2): grants, interlocks, four-eyes approval, record (`docs/control/command-service.md`) |
| `GET` · `PUT` · `DELETE /api/control-grants[/{user}]` | admin | Who may command and approve, over which sites, sources and assets |
| `GET /api/production` · `…/lines/{id}/oee` · `…/lines/{id}/stops` · `PUT …/stops/reason` | viewer · operator | OEE, downtime and reasons (4.2; `docs/production/oee-and-shift-logbook.md`) |
| `PUT /api/production/settings` · `PUT` · `DELETE /api/production/lines/{id}` | engineer | Reason tree, logbook areas, lines |
| `GET /api/maintenance/scorecard` · `GET /api/maintenance/gate4` `?from=&to=&asset=` | viewer | The maintenance scorecard and the Gate 4 verdict (`docs/pilot/gate4-maintenance-month.md`) |
| `POST /api/production/lines/{id}/stops/work-order {start_ms}` | operator | A work order for a stop (a breakdown), linked to it |
| `GET /api/logbook/{area}` · `POST /api/logbook-entries` · `…/{id}/close` · `POST /api/logbook/{area}/sign` | viewer · operator | Shift logbook: notes, open issues, summary, handover |
| `GET /api/my/alarms?all=` | viewer | The alarms of the policies that call the signed-in person (directly or through a rota he is in) |
| `GET /api/work-orders?state=open\|done\|…&mine=` · `POST` · `GET /api/work-orders/{n}` · `PATCH` | viewer · operator | Work orders: from an alarm (`{alarm_id}`) or by hand; `PATCH {state, note, assignee, result}` (closing needs `result`) |
| `POST /api/work-orders/{n}/photos?caption=` (body: the image) · `GET /api/photos/{id}` | operator · viewer | JPEG, PNG or WebP up to 6 MB, 12 per work order |
| `GET /api/assets/{id}/card` · `GET /api/assets/{id}/qr.svg?base=` · `GET /api/qr-stickers?parent=` | viewer | What a QR sticker opens: live values, alarms, open work orders · the sticker's QR code · a printable A4 sheet of stickers |
| `GET /api/rounds` · `POST` · `GET /api/rounds/{id}` · `PUT` · `DELETE` | viewer · engineer | Meter rounds: readings taken by hand (new tags are registered with source `manual`) |
| `POST /api/rounds/{id}/readings {readings: [{tag_id, value, ts?, note?, client_id}], confirm}` | operator | Readings into history; a counter going back or a value out of range is questioned first; a `client_id` sent twice is kept once |
| `GET /api/push/key` · `POST /api/push/subscribe {subscription}` · `POST /api/push/unsubscribe` | viewer | Web Push for the technician app |
| `GET /app/` | — | The technician app |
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
| `GET /api/industry-packs` | engineer | Industry packs (Buildings & compounds) with their building types and questions |
| `GET` · `POST /api/site-kit/tag-lists` · `GET /api/site-kit/tag-lists/{id}` (`.csv`) · `DELETE` | engineer | The site's own tag lists (CSV, Excel in base64, JSON, or `{source_id}`) with a suggested equipment and value per row; the suggestions as CSV |
| `POST /api/site-kit/tag-lists/{id}/apply` | engineer | Apply rows `{rows: [{i, asset_id, role, mode: map\|rename}]}`, `{csv}` (the exported CSV, corrected) or `{accept: high\|medium}`: bind as named, or rename the source's point to `<tag prefix><value>` and bind |
| `GET /api/site-kit/commissioning/{site}` · `POST …/mark` · `POST …/go-live` | engineer · engineer · admin | The go-live check (automatic checks, manual items, alarm rules tested) · sign an item or mark a rule tested · go live (with `exceptions` when checks fail) |
| `GET /api/site-kit/gate8/{site}` · `POST …/sign` | engineer · admin | Gate 8: 30 days live on the pack (uptime, use, data, alarms, work orders, week by week) · sign with the customer's name |
| `GET` · `PUT /api/support/link` · `POST …/send` · `GET` · `POST …/bundle` | admin | The site's link to Opcare's support desk · send the health now · download a support bundle · send the one Opcare asked for |
| `GET` · `PUT /api/updates` · `POST /api/updates/check` · `POST /api/updates/install` | admin | The version this installation runs, its channel and feed, the signed releases available, offline update files, earlier updates · settings · check the feed now · ask the host's updater to install `{version}` or `{file}` |
| `GET /api/updates/feeds/{channel}` · `PUT` | anyone · admin | Opcare's desk: the signed feed of `stable` or `preview` (public; nothing secret) · publish one (signature, channel and age checked) |
| `POST /api/support/heartbeat` · `POST /api/support/bundle` | the site's key (HMAC) | Opcare's desk receives a site's health and its bundles |
| `GET` · `POST /api/support/sites` · `DELETE …/{id}` · `POST …/{id}/request-bundle` · `GET …/{id}/bundles/{bid}` | admin | Opcare's support desk: the sites with their health, a key for a new site, ask for and download bundles |
| `POST /api/industry-packs/{pack}/{type}/preview` · `.../apply` | engineer | What the pack would make for `{site_id, name, name_ar, answers, main_meter_tag}` · make it: assets bound by tag name, alarm rules, maintenance plans, screens, reports, energy indicators (only what is missing) |
| `POST /api/templates/{id}/instantiate` | engineer | Create assets from a template, each auto-bound: `{parent_id, items: [{name, prefix \| source_id, attrs?}], require_complete?}`; all or nothing |
| `GET /api/audit` | admin | Audit trail: sign-ins, failed sign-ins with the client address, lock-outs, account and configuration changes, commands |
| `DELETE /api/users/{name}/sessions` | admin | Sign the user out everywhere (open live streams close within 30 s) |
| `GET/POST /api/sat`, `/api/sat/{id}/…` | viewer / engineer / admin | Site acceptance test, Gate 5 (docs/sat/site-acceptance-test.md): made from the configuration, field readings, windows, punch list, issued PDF certified by the platform, signed PDF verified, gate verdict |
| `GET /api/insights`, `GET /api/insights/{id}`, `POST /api/insights/{id}/feedback` | viewer / operator | Insights (step 6.1, docs/analytics/anomaly-detection-and-forecasting.md): what the models found, why, the signal around it; confirm or dismiss with a note |
| `GET /api/benefit` · `GET /api/benefit/report.pdf` · `PUT /api/benefit/settings` · `GET /api/gate6` · `POST /api/gate6/ab` · `POST /api/gate6/sign` | viewer · viewer · admin · viewer · admin · engineer | Measured benefit and Gate 6 (docs/analytics/gate6-measured-benefit.md): the month's water saved and assistant time saved · the monthly PDF · the assumptions · the checks and signatures · save the twin A/B · sign |
| `POST /api/assistant/ask` · `GET /api/assistant/conversations` · `POST …/turns/{id}/feedback` · `GET/PUT /api/assistant/settings` · `POST/PUT /api/logbook/{area}/draft` | viewer · viewer · viewer · engineer/admin · operator | Operations assistant (step 6.3, docs/analytics/operations-assistant.md): an answer from the platform's data with its sources and the numbers it could not verify · the person's conversations · mark an answer right or wrong · the model (Claude or an on-premise server) · draft and edit the shift handover |
| `GET /api/predictive`, `GET /api/predictive/assets/{id}` · `POST /api/predictive/run` · `GET/PUT /api/predictive/settings` · `GET/POST /api/predictive/backtest` | viewer · engineer · engineer/admin · viewer/admin | Failure risk (step 6.2, docs/analytics/predictive-maintenance.md): every rated asset with its risk, health, reasons and trends · rate now · settings · the backtest summary. A high risk opens a work order in state `requested`, which an engineer approves (`open`) or cancels |
| `GET /api/forecasts` · `GET/PUT /api/analytics/settings` · `POST /api/analytics/run` · `GET/POST /api/analytics/backtest` | viewer · engineer/admin · engineer · viewer/admin | Tomorrow's energy forecast per meter · which tags each use case watches, models, promotion to alarms · run now · the backtest summary and its choice of models |
| `POST /api/live/ticket` | viewer | One-use 30-second ticket for the live stream, so the session token never goes into a URL |
| `GET /api/live?ticket=` | viewer | Server-Sent Events: `values`, `status`, `event` messages (scripts may use `?token=`; tokens are accepted in a URL nowhere else) |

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

## Reports

`daq_platform/reports.py`, `report_files.py`, the Reports tab (`web/reports.js`).

**What a report is.** A name in English and Arabic, a period (shift, day or month) and sections:
- **figures** from tags: average, lowest, highest, first, last, the increase of a counter (an energy or water meter),
  a rate times the hours (kW → kWh, m³/h → m³), running hours and starts of an on/off tag;
- **tables** with one row per asset of a template (e.g. every villa, every pump), sorted, optionally the first N, with
  a total of the columns that add up;
- **alarms** (by priority, the most frequent, average time to acknowledge, still active at the end);
- **work orders** (opened, closed, open at the end) and **readings** taken by hand.

**From the same history as everything else.** Shift and day reports read the hourly rollups, monthly reports the daily
ones, the history the History page and `/api/history` read; a counter's increase is its last value in the period minus
its last value before it. So a report reconciles with history (the step's test, `test_reports.py`, adds the readings up
by hand as well). A meter that went backwards gives no figure rather than a wrong one.

**Files.** PDF (ReportLab, font IBM Plex Sans Arabic under the SIL Open Font Licence; the platform writes Arabic in its
joined letter forms and drawing order itself, `shape()` and `visual()`, so the PDF is the same in every reader and with
every ReportLab version) and Excel (XlsxWriter; numbers stay numbers, totals are
live `SUM` formulas, the sheet runs right to left in Arabic). Each in Arabic or English.

**When and to whom.** A day's report the next morning at `send_at`, a month's on the 1st, a shift's 15 minutes after the
shift. People named, and whoever is on call in the rotas named, each in his own language: e-mail with the files,
WhatsApp a summary and a link (a WhatsApp template `report_template` when set). It goes through the notification
outbox, so it is retried and logged like an alarm message. Every report made is kept with its figures.

## Pilot monitoring (Gate 2)

`daq_platform/pilot_monitor.py`, Reports › Pilot monitoring (Gate 2). Always on, so a customer pilot needs no extra tool.
Each minute the platform writes how many enabled sources are connected and how many values arrived; a minute is
**good** when it ran, values arrived and at least 90 % of the sources were connected. Uptime is good minutes over the
pilot's minutes; a minute with no row means the platform was down. Requests by people signed in with a user name (not
machine tokens) count as use, per person and day, and changes as actions. The verdict: on track (the downtime so far
fits the allowance, 216 minutes for 99.5 % of 30 days, and every day used) or passed (30 days over, uptime and daily use
met). Outages of 2 minutes or more are listed with their kind. A report section `pilot` puts any period's uptime, outages
and users into a report. The pilot kit: `docs/pilot/gate2-pilot-kit.md`; the twin rehearsal: `deploy/pilot-twin/`.

## Energy model

`daq_platform/energy.py`, the **Energy** tab (`web/energy.js`), guide `docs/energy/energy-model.md`. Meters are counter
tags on assets (with a factor, an export counter for two-way meters, a demand tag) or virtual meters (sums and
differences of meters and tag patterns: losses, common services, water not billed). Tariffs: classes picked by the
month's total with progressive blocks inside (the Egyptian residential structure; a flat price is one block), time of
use, demand charges, net metering or a feed-in price for solar, monthly and fixed fees, surcharges (sewage, VAT); presets
for Egypt with their source and date. Utility bills are typed in from the paper bill; each is checked against the
platform's consumption between the reading dates and against the tariff, within ±2 % (estimated readings not counted).
Consumption comes from the hourly and daily rollups, so a year of months answers at once.

## Energy performance and savings

`daq_platform/performance.py` and `mv_workbook.py`, Energy › Performance and savings, guide
`docs/energy/performance-and-savings.md`. EnPIs (numerator / denominator from meters, counters, rate × hours, hours on,
averages, degree days, days, constants, asset counts) against a base period; baselines by least squares on up to six
relevant variables (degree days with the balance point found by best fit), checked against ASHRAE Guideline 14;
savings = adjusted baseline − metered with the 90 % uncertainty; the engineer's workbook with live formulas (LINEST,
TINV) to recalculate and sign off.

## Carbon and ESG

`daq_platform/carbon.py` and `ghg_workbook.py`, Energy › Carbon and ESG, guide `docs/energy/carbon-and-esg.md`. A GHG
Protocol inventory:
- Scope 1: fuel, vehicles, refrigerant leaks (from receipts typed in);
- Scope 2: location-based and market-based, from the energy model's meters;
- Scope 3 apart (the residents' homes).

Factors carry their source and keep their versions, so a month uses the version in force on its first day. GWPs are
IPCC AR6 or AR5, and refrigerant blends get their GWP from their components. Every figure has an audit trail back to
its receipts or meter days and its factor. The GHG worksheet recalculates the inventory with live formulas for an
external review. The report section `carbon` puts it into the monthly ESG report.

## Condition-based maintenance

`daq_platform/maintenance.py`, the **Maintenance** tab (`web/maintenance.js`), guide
`docs/maintenance/condition-based-maintenance.md`. Plans on templates or assets.

Triggers:
- run hours, counted hour by hour from the history;
- starts;
- usage (a counter, or a rate integrated over time);
- the calendar;
- condition: a limit, and a trend projected to the limit.

The due list shows each trigger's progress. Work orders open by themselves, with their reasons and checklists, and go
to the technicians' app; closing one starts the plan's next interval.

## OEE, downtime and the shift logbook

`daq_platform/production.py` drives the **Production** tab (`web/production.js`). The guide is
`docs/production/oee-and-shift-logbook.md`.

A line is defined by:
- its running signal;
- its counters (total, and rejects or good);
- its nameplate rate;
- its shifts.

OEE is worked out shift by shift (Nakajima / ISO 22400-2). Stops shorter than the line's threshold count as a speed
loss. Planned reasons give their time back to availability. The losses Pareto ranks the minutes lost by reason.

The shift logbook covers lines, and areas such as security or a control room:
- handover notes;
- open issues carried over until closed;
- the summary (alarms, work orders, and the stops and OEE for a line);
- the handover signed once.

Documents are kept in `production_docs` (schema 13).

## Technician app

`web/app/` (served at `/app/`), `daq_platform/fieldwork.py`, `webpush.py`. An installable web app: opened once in the
phone's browser, "Add to Home screen", and it starts like an app, Arabic by default.

- **My alarms**: the alarms of the policies that call him (his user is linked to his name under Who is told).
  Acknowledge, put aside for a while with a reason, open a work order.
- **Work orders**: opened from an alarm (its message, asset and priority) or by hand; start, notes, photos (shrunk to
  1,600 pixels on the phone), and closed with what was done. Opening and closing are written in the alarm's journal.
- **Scan**: the QR sticker on a pump or a meter (`/api/qr-stickers?parent=…` prints them, three across on A4) opens the
  asset's card: live values, alarms, open work orders. Where the browser cannot read QR codes, search by name.
- **Readings**: meter rounds for what has no connection. What is typed is kept on the phone, and sent when the signal
  comes back; readings go into history like connector values (alarms and calculations included).
- **Alerts**: with the `push` channel set up and alerts turned on in the app, policies can send to `push`: the phone
  shows the alarm even with the app closed (Web Push, RFC 8291 encryption, VAPID; the push service sees only
  encrypted bytes). The server's push key is made on first use.

## Customers, roles on equipment and single sign-on (step 7.1)

One platform, several customers: each sees only its own sites, its people hold roles on parts of its asset tree
(inherited downwards), and sign in with a platform password or their own OpenID Connect, SAML 2.0 or LDAP / Active
Directory. Routes serve customer accounts only where the handler filters by customer (`auth(…, tenant=True)`); every
other route refuses them (403 `TENANT_FORBIDDEN`). `docs/security/multi-site-and-sso.md`; the scale test
(50 sites × 20,000 tags) is `tools/scale/scale_test.py`.

## Language (English, Arabic)

`web/i18n.js` and `web/i18n-ar.js`. The language button in the header switches the whole interface to Arabic, right
to left; the choice is remembered in the browser.

**How it works.** The screens are written in English. In Arabic, a translator watches the page and replaces any text,
placeholder, title or aria-label it has in the dictionary. Texts with numbers in them are matched by patterns. Data is
never translated: tag ids, names, alarm messages, and anything inside `translate="no"`.

**Bilingual data:**
- asset names (`name_ar`, in the asset form, exports and CSV imports), and the names of people, rotas and policies:
  alarm messages, faceplates, lists, reports and the app use them in Arabic;
- screen and element labels (`label_ar`), screen folders (`folder_ar`);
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
- **Not done yet:** multi-factor login for platform passwords (customers' single sign-on, step 7.1, brings their
  provider's), HTTPS termination (use the site's
  reverse proxy), threshold alarms and e-mail, OPC UA server and MQTT northbound, CSV export, configuration forms
  for protocols other than Modbus (they appear once their connectors exist).
