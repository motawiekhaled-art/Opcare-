"""The operations assistant (roadmap 6.3): the read-only tools on a running platform, the answer loop with a scripted
model (tool calls, the answer, numbers checked against what the tools returned, Arabic), the two model connectors'
wire formats, conversations and feedback, the settings, and the shift handover drafted into the logbook."""
import asyncio
import json
import pathlib
import sys
from datetime import datetime

ROOT = pathlib.Path(__file__).resolve().parents[2]
for p in ("platform", "edge", "connectors/sdk-python", "tools/simulators"):
    sys.path.insert(0, str(ROOT / p))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

from daq_platform import assistant as A  # noqa: E402


class Scripted:
    """A stand-in model: each step is a function of the history (what it asked, what the tools said)."""
    name = "scripted"

    def __init__(self, steps):
        self.steps, self.seen = list(steps), []

    async def step(self, system, history, tools):
        self.seen.append({"system": system, "history": list(history), "tools": [t["name"] for t in tools]})
        f = self.steps.pop(0)
        return f(history)


def call(name, **args):
    return lambda h: {"text": "", "calls": [{"id": f"c{len(h)}", "name": name, "args": args}]}


def last_result(h):
    return next(m["result"] for m in reversed(h) if m["role"] == "tool")


def test_numbers_are_checked_against_the_tools():
    assert A.numbers_in("Tank 1 is at 63.4 % (12:00 on 2026-12-21), pump P-2 ran 7.5 h; WO #41") == [63.4, 7.5]
    assert A.numbers_in("الخزان ١ عند ٦٣٫٤ ٪") == [63.4]
    assert A.numbers_in("1,234.5 kWh and 3,5 bar") == [1234.5, 3.5]
    # a figure that happens to lie between 1900 and 2100 is not a year when it has a decimal point (it was skipped,
    # and the GC.17 question on yesterday's bulk water failed on the days the intake came to about 2,000 m³)
    assert A.numbers_in("Yesterday 2034.0 m³ came in, in 2026") == [2034.0]
    res = [{"value": 63.4211, "x": [{"kw": 1234.46}], "share": 0.42, "seconds": 5400}]
    assert A.verify("Tank 1 is at 63.4 %, 1,234.5 kWh, 42 % of it, for 90 minutes (1.5 h)", res) == []
    assert A.verify("Tank 1 is at 71.2 %", res) == [71.2]
    assert A.verify("Three pumps; 2 of them ran", res) == []


def test_model_wire_formats():
    asyncio.run(_wire())


async def _wire():
    sent = []

    def fake(url, body, headers, timeout):
        sent.append((url, body, headers))
        if "anthropic" in url or url.endswith("/v1/messages"):
            return {"content": [{"type": "text", "text": "Looking."}, {"type": "tool_use", "id": "tu1", "name": "latest", "input": {"tags": ["a.b"]}}], "usage": {}}
        return {"choices": [{"message": {"content": "", "tool_calls": [{"id": "x1", "type": "function", "function": {"name": "latest", "arguments": "{\"tags\": [\"a.b\"]}"}}]}}]}
    orig = A._post
    A._post = fake
    try:
        hist = [{"role": "user", "text": "q"}, {"role": "assistant", "text": "", "calls": [{"id": "tu0", "name": "now", "args": {}}]},
                {"role": "tool", "id": "tu0", "name": "now", "result": {"now": "2026-12-21 10:00"}}]
        r = await A.AnthropicModel("sk-test", "claude-sonnet-5-5").step("sys", hist, A.TOOLS)
        url, body, headers = sent[-1]
        assert url == "https://api.anthropic.com/v1/messages" and headers["x-api-key"] == "sk-test" and headers["anthropic-version"]
        assert body["system"] == "sys" and body["messages"][1]["content"][0]["type"] == "tool_use" and body["messages"][2]["content"][0]["type"] == "tool_result"
        assert {t["name"] for t in body["tools"]} == A.TOOL_NAMES
        assert r["calls"] == [{"id": "tu1", "name": "latest", "args": {"tags": ["a.b"]}}] and r["text"] == "Looking."
        r = await A.OpenAIModel("http://gpu-box:8000/v1", "qwen", None).step("sys", hist, A.TOOLS)
        url, body, headers = sent[-1]
        assert url == "http://gpu-box:8000/v1/chat/completions" and "Authorization" not in headers and body["temperature"] == 0
        assert body["messages"][0] == {"role": "system", "content": "sys"} and body["messages"][2]["tool_calls"][0]["function"]["name"] == "now"
        assert body["messages"][3]["role"] == "tool" and body["messages"][3]["tool_call_id"] == "tu0"
        assert r["calls"][0]["name"] == "latest" and r["calls"][0]["args"] == {"tags": ["a.b"]}
    finally:
        A._post = orig


def test_answers_on_a_running_platform():
    asyncio.run(_answers())


async def _answers():
    import test_config_screens as TC
    from test_config_screens import Stack, pump_cfg
    TC.TOKENS.setdefault("t-op", {"user": "op.sara", "role": "operator"})
    async with Stack() as s:
        c = s.call
        assert (await c("POST", f"{s.base}/api/sources", "t-admin", pump_cfg(s.sim_port)))[0] in (200, 201)
        tag = "ps-west.pump-station-west.flow"
        for _ in range(100):
            v = (await c("GET", f"{s.base}/api/tags?source=pump-station-west", "t-view"))[1]
            if v and v[0].get("q") == 192:
                break
            await asyncio.sleep(0.1)
        await asyncio.sleep(1.0)
        s.store.flush_rollups()
        svc = s.platform.assistant
        # not configured: a clear refusal, the settings say why
        st, d = await c("POST", f"{s.base}/api/assistant/ask", "t-view", {"question": "What is the flow?"})
        assert st == 409 and d["error"]["code"] == "NOT_CONFIGURED"
        st, d = await c("GET", f"{s.base}/api/assistant/settings", "t-eng")
        assert st == 200 and d["ready"] is False and "history" in d["tools"]
        assert (await c("PUT", f"{s.base}/api/assistant/settings", "t-eng", {"provider": "openai"}))[0] == 403
        st, d = await c("PUT", f"{s.base}/api/assistant/settings", "t-admin", {"provider": "openai", "base_url": "http://127.0.0.1:9/v1", "model": "local-llm"})
        assert st == 200 and d["ready"] and d["model_name"] == "openai:local-llm"
        assert (await c("PUT", f"{s.base}/api/assistant/settings", "t-admin", {"provider": "magic"}))[0] == 400
        # an on-premise server that is not there: the person is told, nothing breaks
        st, d = await c("POST", f"{s.base}/api/assistant/ask", "t-view", {"question": "What is the flow?"})
        assert st == 502 and d["error"]["code"] == "MODEL_ERROR"
        # the tools, as the model sees them
        tb = A.Toolbox(s.platform)
        f = await tb.call("find", {"query": "pump station flow"})
        assert any(t["tag"] == tag for t in f["tags"]) or any(sig["tag"] == tag for a in f["assets"] for sig in a["signals"]), f
        lat = await tb.call("latest", {"tags": [tag, "nope.tag"]})
        assert lat["values"][0]["quality"] == "good" and lat["values"][1]["error"] == "no such tag"
        now = datetime.now(tb.tz)
        hist = await tb.call("history", {"tag": tag, "from": now.strftime("%Y-%m-%d"), "to": (now.replace(hour=23, minute=59)).strftime("%Y-%m-%dT%H:%M"), "agg": "max"})
        assert hist["value"] is not None and hist["unit"] == "m3/h", hist
        assert (await tb.call("history", {"tag": tag, "from": "yesterday", "to": "now", "agg": "max"}))["error"].startswith("not a time")
        assert (await tb.call("alarms_active", {}))["count"] == 0
        assert (await tb.call("work_orders", {"state": "all"}))["count"] == 0
        assert (await tb.call("shift_logbook", {}))["areas"] == []
        assert (await tb.call("open_valve", {}))["error"] == "no tool open_valve"
        assert "now" in await tb.call("now", {})
        # an answer: find, read, answer with the value; the number is found in what the tools returned
        val = lat["values"][0]["value"]
        model = Scripted([call("find", query="pump station flow"), call("latest", tags=[tag]),
                          lambda h: {"text": f"The flow at Pump Station West is {last_result(h)['values'][0]['value']} m³/h now.", "calls": []}])
        svc.model_override = model
        st, d = await c("POST", f"{s.base}/api/assistant/ask", "t-view", {"question": "What is the flow at pump station west now?"})
        assert st == 200 and d["verified"] and d["unverified"] == [] and [t["tool"] for t in d["tools"]] == ["find", "latest"] and d["steps"] == 3, d
        assert "Pump Station West" in model.seen[0]["system"] or "site" in model.seen[0]["system"]
        assert "You can only read" in model.seen[0]["system"] and "now" in model.seen[0]["system"]
        cid = d["conversation"]
        # a made-up figure is caught
        svc.model_override = Scripted([lambda h: {"text": "The flow was 9876.5 m³/h at midnight.", "calls": []}])
        st, d = await c("POST", f"{s.base}/api/assistant/ask", "t-view", {"question": "And at midnight?", "conversation": cid})
        assert st == 200 and d["unverified"] == [9876.5] and not d["verified"] and d["conversation"] == cid
        assert svc.model_override.seen[0]["history"][0]["text"].startswith("What is the flow")      # the earlier turn goes with it
        # Arabic in, Arabic out; the person's feedback is kept
        svc.model_override = Scripted([call("latest", tags=[tag]), lambda h: {"text": f"التدفق الآن {last_result(h)['values'][0]['value']} م³/ساعة.", "calls": []}])
        st, d = await c("POST", f"{s.base}/api/assistant/ask", "t-view", {"question": "كم التدفق في محطة الضخ الآن؟", "conversation": cid})
        assert st == 200 and d["verified"], d
        st, fb = await c("POST", f"{s.base}/api/assistant/conversations/{cid}/turns/{d['id']}/feedback", "t-view", {"verdict": "right", "note": "صحيح"})
        assert st == 200 and fb["feedback"]["verdict"] == "right"
        st, convs = await c("GET", f"{s.base}/api/assistant/conversations", "t-view")
        assert st == 200 and len(convs["conversations"]) == 1 and len(convs["conversations"][0]["turns"]) == 3
        assert (await c("GET", f"{s.base}/api/assistant/conversations", "t-eng"))[1]["conversations"] == []     # each person sees their own
        assert (await c("POST", f"{s.base}/api/assistant/conversations/{cid}/turns/{d['id']}/feedback", "t-eng", {"verdict": "right"}))[0] == 404
        # a model that keeps calling tools is stopped and must answer
        svc.model_override = Scripted([call("now")] * 8 + [lambda h: {"text": "I could not find it.", "calls": []}])
        st, d = await c("POST", f"{s.base}/api/assistant/ask", "t-view", {"question": "loop"})
        assert st == 200 and d["steps"] == 9 and svc.model_override.seen[-1]["tools"] == []
        assert (await c("POST", f"{s.base}/api/assistant/ask", "t-view", {"question": ""}))[0] == 400
        assert (await c("POST", f"{s.base}/api/assistant/ask", None, {"question": "x"}))[0] == 401
        assert val is not None
        svc.model_override = None


def test_shift_handover_draft_in_the_logbook():
    asyncio.run(_draft())


async def _draft():
    import test_config_screens as TC
    from test_config_screens import Stack
    TC.TOKENS.setdefault("t-op", {"user": "op.sara", "role": "operator"})
    async with Stack() as s:
        c = s.call
        await c("PUT", f"{s.base}/api/production/settings", "t-admin", {"areas": [{"area_id": "security", "name": "Security", "name_ar": "الأمن",
                                                                                    "shifts": [{"name": "Day", "from": "00:00", "to": "12:00"}, {"name": "Night", "from": "12:00", "to": "00:00"}]}]})
        st, e = await c("POST", f"{s.base}/api/logbook-entries", "t-op", {"area": "security", "text": "Gate 2 barrier slow to open", "issue": True})
        assert st == 201, e
        await s.platform.field.create({"title": "Check gate 2 barrier", "priority": "medium"}, "op.sara")
        # without a model: the facts, set out
        st, d = await c("POST", f"{s.base}/api/logbook/security/draft", "t-op", {"lang": "en"})
        assert st == 200 and d["by"] == "facts" and "Gate 2 barrier slow to open" in d["text"] and "Check gate 2 barrier" in d["text"] and "Open issues" in d["text"], d
        st, d_ar = await c("POST", f"{s.base}/api/logbook/security/draft", "t-op", {"lang": "ar"})
        assert st == 200 and "قضايا مفتوحة" in d_ar["text"]
        # with a model: its prose, checked against the facts
        s.platform.assistant.model_override = Scripted([lambda h: {"text": "Next shift: gate 2 barrier is slow to open (open issue); a work order is open for it. No alarms.", "calls": []}])
        st, d = await c("POST", f"{s.base}/api/logbook/security/draft", "t-op", {"lang": "en"})
        assert st == 200 and d["by"] == "scripted" and d["unverified"] == [] and "gate 2" in d["text"]
        prompt = s.platform.assistant.model_override.seen[0]["history"][0]["text"]
        assert "Gate 2 barrier slow to open" in prompt and "Check gate 2 barrier" in prompt and "English" in prompt
        s.platform.assistant.model_override = None
        # the shift lead edits it; the logbook shows it; signing keeps the signed text
        st, v = await c("GET", f"{s.base}/api/logbook/security", "t-view")
        sh = v["shift"]
        assert v["draft"]["text"].startswith("Next shift")
        st, d = await c("PUT", f"{s.base}/api/logbook/security/draft", "t-op", {"date": sh["date"], "shift": sh["name"], "text": "Edited by the shift lead."})
        assert st == 200 and d["edited_by"] == "op.sara"
        assert (await c("POST", f"{s.base}/api/logbook/security/draft", "t-view", {"lang": "en"}))[0] == 403
        # (the shift is not over: signing is refused, as before)
        assert (await c("POST", f"{s.base}/api/logbook/security/sign", "t-op", {"date": sh["date"], "shift": sh["name"]}))[0] in (200, 409)
        prod = s.platform.production
        key = f"security|{sh['date']}|{sh['name']}"
        if key not in prod.signoffs:
            prod.clock = lambda: sh["to_ms"] + 60_000
            await prod.sign("security", sh["date"], sh["name"], "op.omar")
        assert prod.signoffs[key]["handover"] == "Edited by the shift lead."
        assert (await c("PUT", f"{s.base}/api/logbook/security/draft", "t-op", {"date": sh["date"], "shift": sh["name"], "text": "late"}))[0] == 409


def test_assistant_tab_gui():
    import pytest
    pytest.importorskip("playwright")
    asyncio.run(_gui())


async def _gui():
    from playwright.async_api import async_playwright
    from test_config_screens import Stack
    async with Stack() as s, async_playwright() as pw:
        svc = s.platform.assistant
        svc.model_override = Scripted([call("now"), lambda h: {"text": f"It is {last_result(h)['now'][11:]} at the site. Nothing is in alarm.", "calls": []},
                                       lambda h: {"text": "الخزان ١ عند 99.9 ٪.", "calls": []}])
        b = await pw.chromium.launch()
        pg = await b.new_page(viewport={"width": 1280, "height": 900})
        errors = []
        pg.on("pageerror", lambda e: errors.append(str(e)))
        await pg.goto(f"{s.base}/?token=t-admin#assistant")
        await pg.wait_for_selector("#as-form")
        await pg.fill("#as-q", "What time is it at the site and is anything in alarm?")
        await pg.click("#as-send")
        await pg.wait_for_selector(".as-turn .as-answer")
        assert "Nothing is in alarm" in await pg.inner_text(".as-turn .as-answer")
        assert "Time and shifts" in await pg.inner_text(".as-turn .as-sources") and await pg.query_selector(".as-turn .as-verified")
        await pg.fill("#as-q", "كم مستوى الخزان ١؟")
        await pg.click("#as-send")
        await pg.wait_for_selector(".as-turn:nth-child(2) .as-unverified")
        assert "99.9" in await pg.inner_text(".as-turn:nth-child(2) .as-unverified")
        assert await pg.get_attribute(".as-turn:nth-child(2) .as-answer", "dir") == "auto"
        await pg.click(".as-turn:nth-child(1) button[data-v=right]")
        await pg.wait_for_selector(".as-turn:nth-child(1) .as-fb-done")
        await pg.goto(f"{s.base}/?token=t-admin#assistant-settings")
        await pg.wait_for_selector("#as-settings [name=provider]")
        await pg.select_option("#as-settings [name=provider]", "openai")
        await pg.fill("#as-settings [name=base_url]", "http://10.0.0.5:8000/v1")
        await pg.fill("#as-settings [name=model]", "qwen2.5-72b-instruct")
        await pg.click("#as-save")
        await pg.wait_for_selector("#toast:not([hidden])")
        assert svc.settings["provider"] == "openai" and svc.settings["model"] == "qwen2.5-72b-instruct"
        await b.close()
        assert errors == [], errors
        svc.model_override = None
        json.dumps(svc.settings)
