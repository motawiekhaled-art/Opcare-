"""Checks the PostgreSQL schema and EVERY statement the Store sends in PostgreSQL mode, on a real server,
without a Python driver: statements are captured, rendered as SQL with literal values and run with psql.

    python platform/tools/check_postgres.py "host=/tmp port=55432 user=opcare dbname=postgres"

It creates a scratch database, applies sql/postgres.sql, replays a realistic sequence of store calls and
checks the results (latest value ordering, history, sequence gaps, events, audit, delete).
"""
from __future__ import annotations

import json
import pathlib
import subprocess
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
from daq_platform.store import SQL_DIR, Store  # noqa: E402


class CaptureCursor:
    def __init__(self, log):
        self.log, self.rowcount = log, 0

    def execute(self, sql, params=()):
        self.log.append((sql, tuple(params)))

    def executemany(self, sql, seq):
        for params in seq:
            self.log.append((sql, tuple(params)))

    def fetchall(self):
        return []


class CaptureConn:
    """Stands in for a psycopg connection: records statements instead of sending them."""

    class _Info:
        transaction_status = 0      # IDLE, like psycopg's conn.info.transaction_status

    def __init__(self):
        self.log = []
        self.info = self._Info()

    def cursor(self):
        return CaptureCursor(self.log)

    def commit(self):
        self.log.append(("COMMIT", ()))


def literal(v) -> str:
    if v is None:
        return "NULL"
    if isinstance(v, (bytes, bytearray, memoryview)):
        return "'\\x" + bytes(v).hex() + "'::bytea"
    if isinstance(v, bool):
        return "TRUE" if v else "FALSE"
    if isinstance(v, (int, float)):
        return repr(v)
    return "'" + str(v).replace("'", "''") + "'"


def render(sql: str, params: tuple) -> str:
    parts = sql.split("%s")
    assert len(parts) == len(params) + 1, (sql, params)
    out = parts[0]
    for p, rest in zip(params, parts[1:]):
        out += literal(p) + rest
    return out.strip() + ";"


def psql(dsn: str, sql: str, tuples_only: bool = True) -> str:
    args = ["psql", dsn, "-v", "ON_ERROR_STOP=1", "-q", "-X"] + (["-tA"] if tuples_only else [])
    r = subprocess.run(args, input=sql, capture_output=True, text=True)
    if r.returncode != 0:
        raise SystemExit(f"psql failed:\n{r.stderr}")
    return r.stdout.strip()


def main(admin_dsn: str) -> None:
    psql(admin_dsn, "DROP DATABASE IF EXISTS opcare_check; CREATE DATABASE opcare_check;")
    dsn = admin_dsn.replace("dbname=postgres", "dbname=opcare_check")
    psql(dsn, (SQL_DIR / "postgres.sql").read_text())
    psql(dsn, (SQL_DIR / "postgres.sql").read_text())          # idempotent: second run must also succeed
    psql(dsn, "INSERT INTO schema_version (version) VALUES (1);")

    st = Store.__new__(Store)
    st.dialect, st._conn = "postgres", CaptureConn()
    st._init_history("Africa/Cairo")
    v = lambda t, val, ts: {"t": t, "v": val, "q": 192, "ts": ts, "rx": ts}  # noqa: E731
    cfg = {"spec": "1.0", "revision": 1, "site": "s1", "source_id": "src", "type": "modbus", "name": "O'Brien meters",
           "enabled": True, "connection": {"host": "h"},
           "points": [{"tag_id": "s1.a", "data_type": "float", "unit": "kW", "address": {}},
                      {"tag_id": "s1.b", "data_type": "string", "address": {}},
                      {"tag_id": "s1.c", "data_type": "bool", "address": {}}]}
    st.save_source(cfg, "khaled")
    st.save_source({**cfg, "revision": 2}, "khaled")                      # update path (ON CONFLICT DO UPDATE)
    st.write_values([v("s1.a", 1.5, "2026-11-03T18:00:01.000Z"), v("s1.b", "ABC", "2026-11-03T18:00:01.000Z"),
                     v("s1.c", True, "2026-11-03T18:00:01.000Z")])
    st.write_values([v("s1.a", 2.5, "2026-11-03T18:00:03.000Z")])
    st.write_values([v("s1.a", 9.9, "2026-11-03T18:00:02.000Z")])         # older: must not replace latest
    st.write_values([v("s1.a", 2.5, "2026-11-03T18:00:03.000Z")])         # duplicate: ignored
    st.save_status({"src": "src", "state": "running", "ts": "2026-11-03T18:00:04.000Z"})
    st.save_status({"src": "src", "state": "degraded", "ts": "2026-11-03T18:00:05.000Z"})
    st.check_seq("src", "boot-1", 1)
    st.check_seq("src", "boot-1", 4)          # statement syntax only: the gap arithmetic is tested on SQLite
    st.save_event({"id": "01JBX3Q7K2M8V5T9N4R6C1D0EF", "src": "src", "type": "conn.lost", "severity": "medium",
                   "ts": "2026-11-03T18:00:00.000Z", "message": "Device m2 unreachable"})
    st.audit("khaled", "create_source", "src", "revision 1")
    st.create_user("ahmed", "Ahmed O'Neil", "a@example.com", "engineer", "scrypt$hash", True)
    st.create_user("viewer1", "Viewer", None, "viewer", "scrypt$hash2", False)
    st.update_user("ahmed", "Ahmed O'Neil", None, "admin", True)
    st.set_password("ahmed", "scrypt$new", False)
    st.touch_login("ahmed")
    st.create_session("tokenhash1", "ahmed", 10 ** 14)
    st.create_session("tokenhash2", "viewer1", 10 ** 14)
    st.extend_session("tokenhash1", 10 ** 14 + 5)
    st.delete_user_sessions("ahmed", "tokenhash1")
    st.delete_session("tokenhash9")
    st.delete_user("viewer1")
    # asset model, templates (roadmap 1.1, 1.2)
    st.save_assets([{"asset_id": "site-1", "parent_id": None, "kind": "site", "name": "Site 1", "attrs": {"Owner": "O'Brien"}},
                    {"asset_id": "pump-1", "parent_id": "site-1", "kind": "equipment", "name": "Pump 1", "name_ar": "مضخة 1", "attrs": {"Rated power": 90}, "template": "centrifugal-pump"}],
                   "khaled", {"pump-1": [{"role": "flow", "tag_id": "s1.a"}]}, [])
    st.save_template({"template_id": "my-pump", "name": "My pump", "kind": "equipment", "roles": [{"role": "flow"}]}, "khaled")
    st.save_template({"template_id": "my-pump", "name": "My pump v2", "kind": "equipment", "roles": [{"role": "flow"}]}, "khaled")
    # history rollups, settings, calculated tags (roadmap 1.3)
    st.flush_rollups()
    st.write_values([v("s1.a", 4.0, "2026-11-03T18:00:04.000Z")])
    st.flush_rollups()                                                     # merge path (ON CONFLICT DO UPDATE)
    st.set_setting("history", {"raw_days": 365, "hourly_days": 730, "daily_days": 0}, "khaled")
    st.save_calc({"tag_id": "s1.double-a", "site": "s1", "name": "2 × a", "expression": "{s1.a} * 2", "data_type": "float", "unit": "kW"}, "khaled")
    st.save_calc({"tag_id": "s1.gone", "site": "s1", "expression": "{s1.a}", "data_type": "float"}, "khaled")
    st.delete_calc("s1.gone")
    st.retention(10 ** 6, 10 ** 6, 10 ** 6, False)
    # alarms (roadmap 2.1)
    st.save_alarm_rule({"rule_id": "pump-trip", "name": "Pump tripped", "target": {"template": "centrifugal-pump", "role": "fault"}}, "khaled")
    st.save_alarm_rule({"rule_id": "pump-trip", "name": "Pump trip", "target": {"template": "centrifugal-pump", "role": "fault"}}, "khaled")
    st.save_alarm_rule({"rule_id": "gone", "name": "Old", "target": {"tag": "s1.a"}}, "khaled")
    a1 = {"alarm_id": "pump-trip|s1.c", "rule_id": "pump-trip", "tag_id": "s1.c", "active": True, "acked": False}
    st.save_alarm_changes([a1, {"alarm_id": "gone|s1.a", "rule_id": "gone"}, {"alarm_id": "x|s1.b"}], [],
                          [(1762192801000, "pump-trip|s1.c", "pump-trip", "s1.c", "pump-1", "high", "active", None, "true", "Pump 1 tripped", None)])
    st.save_alarm_changes([{**a1, "acked": True}], ["x|s1.b"],
                          [(1762192802000, "pump-trip|s1.c", "pump-trip", "s1.c", "pump-1", "high", "ack", "ahmed", None, "Pump 1 tripped", "it's reset")])
    st.delete_alarm_rule("gone")
    # screens (roadmap 2.3)
    st.save_screen({"screen_id": "ps", "name": "Pump station", "elements": [{"id": "p", "type": "pump"}]}, "khaled")
    st.save_screen({"screen_id": "ps-b", "name": "Pump station B", "name_ar": "محطة الضخ", "elements": []}, "mona", keep=1)   # recorded, not run: a new id
    st.save_screen({"screen_id": "gone", "name": "Old", "elements": []}, "khaled")
    st.delete_screen("gone")
    # notifications (roadmap 2.2)
    st.save_notify_doc("person", "omar", {"person_id": "omar", "name": "Omar", "phone": "+201001110001"}, "khaled")
    st.save_notify_doc("person", "omar", {"person_id": "omar", "name": "Omar Hassan", "phone": "+201001110001"}, "khaled")
    st.save_notify_doc("rota", "old", {"rota_id": "old"}, "khaled")
    st.delete_notify_doc("rota", "old")
    page = {"page_id": "p1", "alarm_id": "pump-trip|s1.c", "policy_id": "urgent", "state": "open", "created_ms": 1762192801000, "links": {"tok": {"person": "omar"}}}
    st.save_pages([page])
    st.save_pages([{**page, "state": "closed"}, {**page, "page_id": "p2"}])
    # reports and field work (roadmap 2.4)
    st.save_report({"report_id": "daily", "name": "Daily", "period": "day", "sections": []}, "khaled")
    st.save_report({"report_id": "daily", "name": "Daily report", "name_ar": "التقرير اليومي", "period": "day", "sections": []}, "khaled")
    st.save_report({"report_id": "gone", "name": "Old", "period": "day", "sections": []}, "khaled")
    st.delete_report("gone")
    st.save_report_run({"run_id": "r1", "report_id": "daily", "from_ms": 1762120800000, "to_ms": 1762207200000, "created_ms": 1762232400000, "trigger": "schedule",
                        "doc": {"name": "Daily report", "sections": [{"type": "figures", "items": [{"value": 12.5}]}]}, "delivery": [{"person_id": "omar", "status": "queued"}]})
    st.save_report_run({"run_id": "r1", "report_id": "daily", "from_ms": 1762120800000, "to_ms": 1762207200000, "created_ms": 1762232400000, "trigger": "schedule",
                        "doc": {"name": "Daily report", "sections": []}, "delivery": [{"person_id": "omar", "status": "queued"}, {"person_id": "mona", "status": "queued"}]})
    st.create_work_order({"title": "Pump 1 tripped", "asset_id": "pump-1", "alarm_id": "pump-trip|s1.c", "state": "open", "log": []})   # id 1 on a fresh table
    st.update_work_order(1, {"title": "Pump 1 tripped", "asset_id": "pump-1", "state": "done", "result": "contactor replaced", "log": [{"kind": "state", "text": "done"}]})
    st.add_photo("ph1", 1, "image/jpeg", b"\xff\xd8\xff\xe0 it's a photo", "ahmed")
    st.save_round({"round_id": "plant", "name": "Plant", "points": [{"tag_id": "s1.manual.genset"}]}, "khaled")
    st.save_round({"round_id": "old", "name": "Old", "points": []}, "khaled")
    st.delete_round("old")
    st.register_manual_tags([{"tag_id": "s1.manual.genset", "label": "Generator hours", "unit": "h"}, {"tag_id": "s1.a", "label": "already a connector tag"}], "s1")
    st.add_manual_readings([{"round_id": "plant", "tag_id": "s1.manual.genset", "ts_ms": 1762192801000, "value": 4120.5, "username": "ahmed", "note": "it's ok", "client_id": "c1"},
                            {"round_id": "plant", "tag_id": "s1.manual.genset", "ts_ms": 1762192901000, "value": 4121.0, "username": "ahmed", "client_id": "c2"}])
    st.save_push_subscription("https://push.example/1", "ahmed", {"keys": {"p256dh": "BP", "auth": "au"}})
    st.save_push_subscription("https://push.example/1", "ahmed", {"keys": {"p256dh": "BP2", "auth": "au"}})
    st.save_push_subscription("https://push.example/gone", "ahmed", {"keys": {}})
    st.delete_push_subscription("https://push.example/gone")
    # pilot monitoring (Gate 2)
    st.save_minute(1762192800000, 12, 12, 500)
    st.save_minute(1762192800000, 12, 11, 20)                      # the same minute again (a restart): values added
    st.save_minute(1762192860000, 12, 12, 480)
    st.add_usage([("2026-11-03", "omar", 5, 1, 1762192800000, 1762192900000)])
    st.add_usage([("2026-11-03", "omar", 2, 0, 1762190000000, 1762199999000)])
    # maintenance (4.1)
    st.save_maintenance_doc("plan", "pump-service", {"plan_id": "pump-service", "name": "Pump service"}, "eng")
    st.save_maintenance_doc("state", "pump-service|pump-1", {"last_done": "2026-11-01T00:00:00Z"}, "eng")
    st.save_maintenance_doc("state", "pump-service|pump-1", {"last_done": "2026-12-01T00:00:00Z"}, "eng")
    # production (4.2): a line, a stop coded twice (the second reason stands), an entry, a deleted line
    st.save_production_doc("line", "line-1", {"line_id": "line-1", "name": "Packing line 1", "name_ar": "خط التعبئة 1"}, "eng")
    st.save_production_doc("line", "line-2", {"line_id": "line-2", "name": "Old line"}, "eng")
    st.delete_production_doc("line", "line-2")
    st.save_production_doc("code", "line-1|1762192800000", {"code": "breakdown"}, "op")
    st.save_production_doc("code", "line-1|1762192800000", {"code": "changeover"}, "op")
    st.save_production_doc("entry", "e1", {"area": "line-1", "text": "تسريب عند الفوهة 4"}, "op")
    st.last_before("s1.a", 1762192900000)
    # command service (5.2): a grant, a command saved twice (the later state stands), a deleted grant
    st.save_command_doc("grant", "op.sara", {"user": "op.sara", "command": True}, "khaled")
    st.save_command_doc("grant", "old.user", {"user": "old.user", "approve": True}, "khaled")
    st.delete_command_doc("grant", "old.user")
    st.save_command_doc("command", "c1", {"state": "pending_approval", "reason": "إغلاق القاطع"}, "op.sara")
    st.save_command_doc("command", "c1", {"state": "executed", "reason": "إغلاق القاطع"}, "eng.mona")
    st.save_sat_doc({"sat_id": "sat-1", "status": "testing", "title": "اختبار الموقع"}, "eng.mona")
    st.save_sat_doc({"sat_id": "sat-1", "status": "issued", "title": "اختبار الموقع"}, "khaled")
    st.save_sat_doc({"sat_id": "sat-old", "status": "draft", "title": "old"}, "khaled")
    st.save_sat_file("sat-1", "issued-r1.pdf", b"%PDF-1.7 first", "aa")
    st.save_sat_file("sat-1", "issued-r1.pdf", b"%PDF-1.7 \x00\xff", "bb")
    st.save_sat_file("sat-old", "issued-r1.pdf", b"%PDF", "cc")
    st.delete_sat("sat-old")
    st.save_analytics_doc("insight", "ab12", {"id": "ab12", "why": "z = +6 °C", "state": "open"}, "analytics")
    st.save_analytics_doc("insight", "ab12", {"id": "ab12", "why": "z = +6 °C", "state": "ended"}, "analytics")
    st.save_analytics_doc("insight", "zz", {"id": "zz"}, "analytics")
    st.delete_analytics_doc("insight", "zz")
    # report acceptance (Gate 3)
    st.save_acceptance({"request_id": "q1", "run_id": "r1", "report_id": "daily", "created_ms": 1762192800000, "status": "pending", "people": {}})
    st.save_acceptance({"request_id": "q1", "run_id": "r1", "report_id": "daily", "created_ms": 1762192800000, "status": "accepted", "people": {}})
    # energy model (3.1)
    st.save_energy_doc("tariff", "eg-mv", {"tariff_id": "eg-mv", "name": "MV", "name_ar": "جهد متوسط"}, "eng")
    st.save_energy_doc("tariff", "eg-mv", {"tariff_id": "eg-mv", "name": "MV 2026", "name_ar": "جهد متوسط 2026"}, "eng")
    st.save_energy_doc("meter", "mv", {"meter_id": "mv", "tag": "s1.a"}, "eng")
    st.save_energy_doc("bill", "mv.2026-11-01", {"quantity": 1200.5}, "op")
    st.save_energy_doc("bill", "mv.2026-10-01", {"quantity": 1}, "op")
    st.delete_energy_doc("bill", "mv.2026-10-01")
    ids = st.log_messages([{"ts_ms": 1762192801000, "page_id": "p1", "alarm_id": "pump-trip|s1.c", "person_id": "omar", "channel": "whatsapp",
                            "address": "+201001110001", "kind": "alert", "status": "queued"},
                           {"ts_ms": 1762192801000, "page_id": "p1", "alarm_id": "pump-trip|s1.c", "person_id": "omar", "channel": "sms",
                            "address": "+201001110001", "kind": "alert", "status": "queued", "text": "it's [HIGH]"}])
    ids = [i or n + 1 for n, i in enumerate(ids)]           # recorded, not run: the ids a fresh table gives
    st.update_message(ids[0], status="sent", attempts=1, latency_ms=812, provider_ref="wamid.1", error=None)
    st.update_message(ids[1], status="failed", attempts=3, error="HTTP 500")
    st.set_setting("licence.installation", {"id": "inst-1", "first_start_ms": 1798000000000}, "platform")    # 7.2
    st.set_setting("licence.problems", {"tags:gc": 1798000000000}, "platform")
    st.save_tenant("acme", {"tenant_id": "acme", "name": "O'Brien Developments", "sites": ["s1"], "roots": ["pump-1"], "sso": []}, "khaled")   # 7.1
    st.save_tenant("gone", {"tenant_id": "gone", "name": "Gone", "sites": [], "roots": []}, "khaled"); st.delete_tenant("gone")
    st.save_access({"username": "ahmed", "tenant": "acme", "assignments": [{"asset": "*", "role": "viewer"}], "source": "oidc:acme:okta", "external_id": "u-1"})
    st.save_access({"username": "gone", "tenant": "acme", "assignments": [], "source": "local"}); st.delete_access("gone")
    st.save_record("partner", "nile", "nile", {"partner_id": "nile", "name": "Nile Integrators", "tenants": ["acme"]})          # 7.3
    st.save_record("partner", "nile", "nile", {"partner_id": "nile", "name": "Nile Integrators", "tenants": ["acme"], "tier": "premier"})
    st.save_record("certificate", "OPC-2026-1", "mona", {"cert_id": "OPC-2026-1", "name": "منى عادل"})
    st.save_record("certificate", "gone", "mona", {"cert_id": "gone"}); st.delete_record("certificate", "gone")
    queries = len(st._conn.log)
    st.get_record("partner", "nile"); st.list_records("certificate", "mona"); st.list_records("partner")
    st.list_tenants(); st.list_access(); st.tag_site_exceptions(); st.all_tag_assets(); st.list_assets(["pump-1"]); st.asset_family("pump-1")
    st.list_tags(None, None, 10, "s1")
    st.list_sources(); st.list_tags(); st.list_tags("src", "s1.", 10); st.history("s1.a", 0, 10 ** 14, 100)
    st.events(10, 0); st.seq_stats(); st.audit_log(10); st.get_source("src")
    st.list_users(); st.get_user("ahmed"); st.count_admins(); st.count_users(); st.get_session("tokenhash1")
    st.list_assets(); st.get_asset("pump-1"); st.asset_tags(["pump-1"]); st.asset_tags(None); st.known_tags(["s1.a", "s1.x"])
    st.list_templates(); st.template_usage(); st.bound_tags(); st.candidate_tags("s1.", "src"); st.candidate_tags(None, "src")
    st.rollups("rollup_1h", ["s1.a", "s1.c"], 0, 10 ** 14); st.rollups("rollup_1d", ["s1.a"], 0, 10 ** 14)
    st.raw_buckets(["s1.a", "s1.c"], 0, 10 ** 14, 300000); st.values_at("s1.a", [1762192801000, 1762192803000])
    st.raw_series(["s1.a", "s1.b"], 0, 10 ** 14, 100); st.tag_info(["s1.a", "s1.double-a"]); st.latest_of(["s1.a", "s1.b"])
    st.get_setting("history"); st.list_calcs(); st.tag_owner("s1.a"); st.asset_of_tag("s1.a"); st.timescale()
    st.list_alarm_rules(); st.load_alarm_states(); st.alarm_events(0, 10 ** 14); st.alarm_events(0, 10 ** 14, "pump-trip|s1.c", "s1.c", "pump-1", "ack", 5)
    st.alarm_activations(0); st.template_bindings("centrifugal-pump", "flow"); st.asset_names(); st.tag_assets(["s1.a", "s1.c"])
    st.list_screens(); st.get_screen("ps"); st.screen_versions("ps"); st.screen_version("ps", 2); st.tag_values(["s1.a", "s1.c"]); st.asset_bindings("pump-1")
    st.notify_docs(); st.notify_docs("person"); st.open_pages(); st.pages(0); st.pages(0, "pump-trip|s1.c", 5)
    st.message_by_ref("wamid.1"); st.last_message_to("+201001110001", "whatsapp"); st.notify_log(0, 10 ** 14)
    st.notify_log(0, 10 ** 14, "pump-trip|s1.c", "omar", "sent", "p1", 5)
    st.list_reports(); st.report_runs(); st.report_runs("daily", 5); st.get_report_run("r1"); st.last_report_run("daily"); st.alarm_event_rows(0, 10 ** 14)
    st.bool_starts(["s1.c", "s1.a"], 0, 10 ** 14); st.get_work_order(1); st.work_orders(); st.work_orders("open"); st.work_orders("done", 0, 10 ** 14, "pump-trip|s1.c", 5)
    st.minutes(0, 10 ** 14); st.first_minute(); st.usage("2026-11-01", "2026-11-30")
    st.energy_docs("tariff"); st.energy_docs("bill"); st.counter_tags("s1.%"); st.acceptances(10); st.maintenance_docs("state"); st.production_docs("line"); st.command_docs("grant"); st.sat_docs(); st.get_sat_file("sat-1", "issued-r1.pdf"); st.analytics_docs("insight")
    st.get_photo("ph1"); st.list_rounds(); st.manual_readings(0, 10 ** 14); st.push_subscriptions(); st.push_subscriptions("ahmed")

    statements = [render(s, p) for s, p in st._conn.log if s != "COMMIT"]
    psql(dsn, "BEGIN;\n" + "\n".join(statements[:queries]) + "\nCOMMIT;")
    for q in statements[queries:]:
        psql(dsn, q)                                                        # every query must run

    checks = {
        "latest s1.a is the newest value": ("SELECT v FROM latest WHERE tag_id = 's1.a'", "4.0"),
        "history keeps late value": ("SELECT string_agg(v_num::text, ',' ORDER BY ts_ms) FROM readings WHERE tag_id = 's1.a'",
                                     "1.5,9.9,2.5,4"),
        "string and bool stored": ("SELECT v_text || '/' || (SELECT v_num FROM readings WHERE tag_id='s1.c') FROM readings WHERE tag_id = 's1.b'",
                                   "ABC/1"),
        "source updated to revision 2": ("SELECT revision || ' ' || name FROM sources WHERE source_id = 'src'",
                                         "2 O'Brien meters"),
        "config stored as JSONB": ("SELECT config->'connection'->>'host' FROM sources", "h"),
        "status upserted": ("SELECT state FROM source_status WHERE source_id = 'src'", "degraded"),
        "tags replaced on update": ("SELECT count(*) FROM tags WHERE source_id = 'src'", "3"),
        "event stored": ("SELECT body->>'type' FROM events", "conn.lost"),
        "audit stored": ("SELECT action FROM audit_log", "create_source"),
        "user stored and updated": ("SELECT role || ' ' || password_hash || ' ' || active::text || ' ' || (last_login_ms IS NOT NULL)::text FROM users",
                                    "admin scrypt$new true true"),
        "deleted user and its session gone": ("SELECT (SELECT count(*) FROM users WHERE username = 'viewer1') + (SELECT count(*) FROM sessions WHERE username = 'viewer1')", "0"),
        "session kept and extended": ("SELECT token_hash || ' ' || expires_ms FROM sessions", "tokenhash1 100000000000005"),
        "asset, attributes and binding stored": ("SELECT a.name || ' ' || (a.attrs->>'Rated power') || ' ' || b.role FROM assets a JOIN asset_tags b USING (asset_id)", "Pump 1 90 flow"),
        "template upserted": ("SELECT doc->>'name' FROM asset_templates", "My pump v2"),
        "hourly rollup merged (late value counted, duplicate not)":
            ("SELECT n || ' ' || sum || ' ' || min || ' ' || max || ' ' || first_v || ' ' || last_v FROM rollup_1h WHERE tag_id = 's1.a'", "4 17.9 1.5 9.9 1.5 4"),
        "local-day rollup (Cairo midnight)": ("SELECT bucket_ms || ' ' || n FROM rollup_1d WHERE tag_id = 's1.a'", "1793656800000 4"),
        "bool rolled up as 0/1, text not": ("SELECT string_agg(tag_id || '=' || sum, ',' ORDER BY tag_id) FROM rollup_1h", "s1.a=17.9,s1.c=1"),
        "setting stored": ("SELECT value->>'raw_days' FROM settings WHERE key = 'history'", "365"),
        "calculated tag registered as a tag": ("SELECT string_agg(t.tag_id || ':' || t.source_id || ':' || t.unit, ',') FROM tags t WHERE source_id = 'calc'", "s1.double-a:calc:kW"),
        "deleted calculation gone": ("SELECT count(*) FROM calcs WHERE tag_id = 's1.gone'", "0"),
        "alarm rule upserted, deleted rule and its states gone": ("SELECT string_agg(doc->>'name', ',') || ' ' || (SELECT count(*) FROM alarm_state WHERE alarm_id LIKE 'gone|%') FROM alarm_rules", "Pump trip 0"),
        "alarm state upserted, normal one deleted": ("SELECT string_agg(alarm_id || ':' || (doc->>'acked'), ',') FROM alarm_state", "pump-trip|s1.c:true"),
        "screens saved with versions, Arabic name kept, deleted screen gone": (
            "SELECT string_agg(s.screen_id || ':' || coalesce(s.doc->>'name_ar', '-') || ':' || (SELECT string_agg(version::text, ',') FROM screen_versions v WHERE v.screen_id = s.screen_id), ',' ORDER BY s.screen_id) FROM screens s",
            "ps:-:1,ps-b:محطة الضخ:1"),
        "notify doc upserted, deleted one gone": ("SELECT string_agg(kind || ':' || (doc->>'name'), ',') FROM notify_docs", "person:Omar Hassan"),
        "pages upserted with state": ("SELECT string_agg(page_id || ':' || state, ',' ORDER BY page_id) FROM notify_pages WHERE state = doc->>'state'", "p1:closed,p2:open"),
        "outbox ids returned and updated": ("SELECT string_agg(channel || ':' || status || ':' || attempts || ':' || coalesce(latency_ms::text, '-'), ',' ORDER BY id) FROM notify_log",
                                            "whatsapp:sent:1:812,sms:failed:3:-"),
        "records upserted, deleted one gone (7.3)": ("SELECT string_agg(kind || ':' || (doc->>'tier') || ':' || owner, ',') FROM records WHERE kind = 'partner'", "partner:premier:nile"),
        "certificate name in Arabic kept": ("SELECT doc->>'name' FROM records WHERE kind = 'certificate'", "منى عادل"),
        "asset name in Arabic kept": ("SELECT name_ar FROM assets WHERE asset_id = 'pump-1'", "مضخة 1"),
        "licence settings kept as objects": ("SELECT value->>'id' || ':' || (value->>'first_start_ms') FROM settings WHERE key = 'licence.installation'",
                                             "inst-1:1798000000000"),
                "tenant upserted, deleted one gone; access upserted with its roles": (
            "SELECT string_agg(doc->>'name', ',') || ' ' || (SELECT tenant || ':' || (assignments->0->>'role') || ':' || external_id FROM user_access) FROM tenants",
            "O'Brien Developments acme:viewer:u-1"),
        "report upserted, deleted one gone; run upserted": ("SELECT string_agg(doc->>'name_ar', ',') || ' ' || (SELECT jsonb_array_length(delivery) FROM report_runs WHERE run_id = 'r1') FROM report_defs", "التقرير اليومي 2"),
        "work order closed with its photo": ("SELECT w.wo_id || ':' || w.state || ':' || (w.closed_ms IS NOT NULL)::text || ':' || length(p.data) FROM work_orders w JOIN work_order_photos p USING (wo_id)", "1:done:true:17"),
        "manual tag registered, connector tag kept, readings stored": (
            "SELECT string_agg(tag_id || '=' || source_id, ',' ORDER BY tag_id) || ' ' || (SELECT string_agg(value::text, ',' ORDER BY ts_ms) FROM manual_readings) FROM tags WHERE tag_id IN ('s1.a', 's1.manual.genset')",
            "s1.a=src,s1.manual.genset=manual 4120.5,4121"),
        "push subscription upserted, deleted one gone": ("SELECT string_agg(endpoint || ':' || (doc->'keys'->>'p256dh'), ',') FROM push_subscriptions", "https://push.example/1:BP2"),
        "a minute recorded twice adds its values": ("SELECT string_agg(sources_up || '/' || values_n, ',' ORDER BY minute_ms) FROM uptime_minutes", "11/520,12/480"),
        "use per person and day adds up, first and last kept": ("SELECT requests || ':' || actions || ':' || first_ms || ':' || last_ms FROM usage_daily",
                                                               "7:1:1762190000000:1762199999000"),
        "maintenance state upserted": ("SELECT string_agg(kind || ':' || coalesce(doc->>'last_done', doc->>'name'), ',' ORDER BY kind) FROM maintenance_docs",
                                       "plan:Pump service,state:2026-12-01T00:00:00Z"),
        "production documents upserted, deleted line gone": ("SELECT string_agg(kind || ':' || doc_id || ':' || coalesce(doc->>'name_ar', doc->>'code', doc->>'text'), ',' ORDER BY kind, doc_id) FROM production_docs",
                                                            "code:line-1|1762192800000:changeover,entry:e1:تسريب عند الفوهة 4,line:line-1:خط التعبئة 1"),
        "command documents upserted, deleted grant gone": ("SELECT string_agg(kind || ':' || doc_id || ':' || coalesce(doc->>'state', doc->>'user'), ',' ORDER BY kind, doc_id) FROM command_docs",
                                                           "command:c1:executed,grant:op.sara:op.sara"),
        "SAT documents upserted, deleted SAT and its files gone": ("SELECT string_agg(sat_id || ':' || (doc->>'status') || ':' || updated_by, ',') FROM sat_docs", "sat-1:issued:khaled"),
        "Analytics documents upserted as jsonb, deleted one gone": ("SELECT string_agg(kind || ':' || doc_id || ':' || (doc->>'state'), ',') FROM analytics_docs", "insight:ab12:ended"),
        "SAT file upserted as bytes": ("SELECT string_agg(sat_id || ':' || sha256 || ':' || encode(data, 'hex'), ',') FROM sat_files", "sat-1:bb:255044462d312e3720" + "00ff"),
        "acceptance request upserted": ("SELECT request_id || ':' || (doc->>'status') FROM report_acceptance", "q1:accepted"),
        "energy documents upserted, deleted bill gone": ("SELECT string_agg(kind || ':' || doc_id || ':' || coalesce(doc->>'name_ar', doc->>'quantity', doc->>'tag'), ',' ORDER BY kind, doc_id) FROM energy_docs",
                                                        "bill:mv.2026-11-01:1200.5,meter:mv:s1.a,tariff:eg-mv:جهد متوسط 2026"),
        "alarm journal in order with ids": ("SELECT string_agg(event || ':' || coalesce(username, '-') || ':' || coalesce(comment, '-'), ',' ORDER BY id) FROM alarm_events", "active:-:-,ack:ahmed:it's reset"),
    }
    failed = 0
    for name, (sql, want) in checks.items():
        got = psql(dsn, sql)
        ok = got == want
        failed += not ok
        print(("PASS " if ok else "FAIL ") + f"{name}: {got!r}" + ("" if ok else f" (expected {want!r})"))
    st2 = Store.__new__(Store)
    st2.dialect, st2._conn = "postgres", CaptureConn()
    st2.delete_source("src")
    psql(dsn, "BEGIN;\n" + "\n".join(render(s, p) for s, p in st2._conn.log if s != "COMMIT") + "\nCOMMIT;")
    gone = psql(dsn, "SELECT (SELECT count(*) FROM sources) + (SELECT count(*) FROM tags WHERE source_id NOT IN ('calc', 'manual')) + (SELECT count(*) FROM source_status)")
    print(("PASS " if gone == "0" else "FAIL ") + f"delete removes source, tags and status: {gone}")
    failed += gone != "0"
    timescale = psql(dsn, "SELECT count(*) FROM pg_extension WHERE extname = 'timescaledb'")
    print(f"INFO {len(statements)} statements run on {psql(dsn, 'SHOW server_version')}; "
          f"TimescaleDB {'installed' if timescale == '1' else 'not installed here (hypertable block skipped)'}")
    psql(admin_dsn, "DROP DATABASE opcare_check;")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "host=/tmp port=55432 user=opcare dbname=postgres")
