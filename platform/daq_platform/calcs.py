"""Calculated tags (roadmap step 1.3): a tag whose value is an expression of other tags, worked out by the platform as
its inputs change, stored and streamed like any other tag (source "calc"), bindable to assets, with history.

    {tag_id, site, name, expression, data_type: float|int|bool, unit, description, enabled}

Expressions reference tags in braces and use ordinary arithmetic:

    {ps-west.p101.flow} * {ps-west.p101.head} * 9.81 / 3600 / {ps-west.p101.power} * 100
    {ps-west.p101.running} and {ps-west.p101.flow} < 20
    max({a}, {b}) if {mode} == 1 else 0

Operators: + - * / // % ** , comparisons, and / or / not, x if c else y. Functions: abs min max round floor ceil sqrt
exp log log10 sin cos tan clamp(x, lo, hi) avg(...) sum(...). Constants: pi, e, true, false. Nothing else is allowed:
the expression is parsed and checked node by node before it is compiled, so it cannot reach Python.

The result's quality is the worst quality of its inputs; a Bad input, an error (division by zero, a text input) or a
result that is not a finite number gives a Bad value. Its timestamp is the newest input timestamp (one millisecond
after the previous result when that would not move forward, so every change is kept in history). Calculations may use
other calculations; loops are refused.
"""
from __future__ import annotations

import ast
import math
import re
import time
from datetime import datetime, timezone

from .services import ApiError
from .store import Store, iso_to_ms, ms_to_iso

TAG_ID_RE = re.compile(r"^(?=.{1,200}$)[a-z0-9][a-z0-9-]*(\.[a-z0-9][a-z0-9-]*)*$")
REF_RE = re.compile(r"\{\s*([^{}]*?)\s*\}")
DATA_TYPES = ("float", "int", "bool")
GOOD, BAD = 192, 0


def _clamp(x, lo, hi):
    return max(lo, min(hi, x))


def _avg(*a):
    return sum(a) / len(a)


FUNCS = {"abs": abs, "min": min, "max": max, "round": round, "floor": math.floor, "ceil": math.ceil, "sqrt": math.sqrt,
         "exp": math.exp, "log": math.log, "log10": math.log10, "sin": math.sin, "cos": math.cos, "tan": math.tan,
         "clamp": _clamp, "avg": _avg, "sum": lambda *a: math.fsum(a)}
CONSTS = {"pi": math.pi, "e": math.e, "true": True, "false": False}
ALLOWED = (ast.Expression, ast.BinOp, ast.UnaryOp, ast.BoolOp, ast.Compare, ast.IfExp, ast.Call, ast.Name, ast.Load,
           ast.Constant, ast.Add, ast.Sub, ast.Mult, ast.Div, ast.FloorDiv, ast.Mod, ast.Pow, ast.USub, ast.UAdd, ast.Not,
           ast.And, ast.Or, ast.Eq, ast.NotEq, ast.Lt, ast.LtE, ast.Gt, ast.GtE)


class ExprError(ValueError):
    pass


class _Floats(ast.NodeTransformer):
    """Number constants become floats, so ** can only overflow (an error), never build a huge integer."""
    def visit_Constant(self, node):
        if isinstance(node.value, int) and not isinstance(node.value, bool):
            return ast.copy_location(ast.Constant(float(node.value)), node)
        return node


class Expression:
    def __init__(self, text: str):
        if not isinstance(text, str) or not text.strip():
            raise ExprError("the expression is empty")
        if len(text) > 2000:
            raise ExprError("the expression is longer than 2000 characters")
        self.text = text.strip()
        self.inputs: list[str] = []
        for m in REF_RE.finditer(self.text):
            if m.group(1) not in self.inputs:
                self.inputs.append(m.group(1))
        for tag in self.inputs:
            if not TAG_ID_RE.match(tag):
                raise ExprError(f"{{{tag}}} is not a tag id")
        names = {tag: f"_v{i}" for i, tag in enumerate(self.inputs)}
        src = REF_RE.sub(lambda m: names[m.group(1)], self.text)
        if "{" in src or "}" in src:
            raise ExprError("a tag reference is not closed: write tags as {site.device.tag}")
        try:
            tree = ast.parse(src, mode="eval")
        except SyntaxError as exc:
            raise ExprError(f"not a valid expression: {exc.msg} (column {exc.offset})") from None
        nodes = list(ast.walk(tree))
        if len(nodes) > 500:
            raise ExprError("the expression is too long (more than 500 parts)")
        allowed_names = set(names.values()) | set(CONSTS)
        for n in nodes:
            if not isinstance(n, ALLOWED):
                raise ExprError(f"'{type(n).__name__}' is not allowed in an expression")
            if isinstance(n, ast.Call):
                if not isinstance(n.func, ast.Name) or n.func.id not in FUNCS or n.keywords:
                    raise ExprError(f"unknown function; use one of {', '.join(sorted(FUNCS))}")
            elif isinstance(n, ast.Name) and n.id not in allowed_names and n.id not in FUNCS:
                raise ExprError(f"'{n.id}' is unknown: write tags in braces, e.g. {{site.device.tag}}")
            elif isinstance(n, ast.Constant) and not isinstance(n.value, (int, float, bool)):
                raise ExprError("only numbers, true and false can be written in an expression")
        for n in nodes:                                        # a function name used as a value
            if isinstance(n, ast.Name) and n.id in FUNCS and not any(isinstance(p, ast.Call) and p.func is n for p in nodes):
                raise ExprError(f"'{n.id}' is a function: call it, e.g. {n.id}(...)")
        tree = ast.fix_missing_locations(_Floats().visit(tree))
        self._code = compile(tree, "<expression>", "eval")
        self._names = [names[t] for t in self.inputs]

    def evaluate(self, values: list):
        env = {"__builtins__": {}, **FUNCS, **CONSTS}
        for name, v in zip(self._names, values):
            if isinstance(v, bool):
                env[name] = 1.0 if v else 0.0
            elif isinstance(v, (int, float)):
                env[name] = float(v)
            else:
                raise ExprError("an input is not a number")
        return eval(self._code, env)                            # noqa: S307 — the tree is checked node by node above


def shape(result, data_type: str):
    """The result as the calc's data type, or raise ExprError."""
    if isinstance(result, bool):
        result = 1.0 if result else 0.0
    if not isinstance(result, (int, float)) or isinstance(result, complex):
        raise ExprError("the result is not a number")
    if not math.isfinite(result):
        raise ExprError("the result is not a finite number")
    if data_type == "bool":
        return bool(result)
    if data_type == "int":
        return int(round(result))
    return float(result)


class Calc:
    def __init__(self, doc: dict):
        self.doc = doc
        self.tag_id = doc["tag_id"]
        self.expr = Expression(doc["expression"])
        self.data_type = doc.get("data_type", "float")
        self.enabled = doc.get("enabled", True)
        self.last_ts = 0

    def compute(self, inputs: dict[str, tuple]) -> tuple | None:
        """inputs: {tag: (v, q, ts_ms)} -> (v, q, ts_ms, error) or None when an input has no value yet."""
        got = [inputs.get(t) for t in self.expr.inputs]
        if any(g is None for g in got):
            return None
        q = min(g[1] for g in got)
        ts = max(g[2] for g in got)
        if q < 64:
            return None, q, ts, "an input is Bad"
        try:
            return shape(self.expr.evaluate([g[0] for g in got]), self.data_type), q, ts, None
        except (ExprError, ArithmeticError, ValueError, TypeError) as exc:
            msg = "division by zero" if isinstance(exc, ZeroDivisionError) else str(exc) or type(exc).__name__
            return None, BAD, ts, msg


def _iso(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


class CalcEngine:
    def __init__(self, store: Store):
        self.store = store
        self.calcs: dict[str, Calc] = {}
        self.order: list[str] = []                 # topological: inputs before the calcs that use them
        self.dependents: dict[str, list[str]] = {}  # input tag -> calcs using it
        self.cache: dict[str, tuple] = {}           # tag -> (v, q, ts_ms): inputs and results
        self.errors: dict[str, str] = {}

    # ------------------------------------------------------------------ model
    @staticmethod
    def _topo(calcs: dict[str, Calc]) -> list[str]:
        order, state = [], {}

        def visit(t, path):
            if state.get(t) == 2:
                return
            if state.get(t) == 1:
                raise ExprError(f"a loop: {' → '.join(path + [t])}")
            state[t] = 1
            for i in calcs[t].expr.inputs:
                if i in calcs:
                    visit(i, path + [t])
            state[t] = 2
            order.append(t)
        for t in sorted(calcs):
            visit(t, [])
        return order

    def _rebuild(self, calcs: dict[str, Calc]) -> None:
        self.order = self._topo(calcs)
        self.calcs = calcs
        self.dependents = {}
        for t, c in calcs.items():
            for i in c.expr.inputs:
                self.dependents.setdefault(i, []).append(t)

    async def load(self) -> None:
        calcs = {}
        for doc in await self.store.run(self.store.list_calcs):
            try:
                calcs[doc["tag_id"]] = Calc(doc)
            except ExprError as exc:
                self.errors[doc["tag_id"]] = str(exc)
        self._rebuild(calcs)
        tags = sorted({i for c in calcs.values() for i in c.expr.inputs} | set(calcs))
        self.cache.update(await self.store.run(self.store.latest_of, tags))
        for t, c in calcs.items():
            if t in self.cache:
                c.last_ts = self.cache[t][2]

    # ------------------------------------------------------------------ evaluation
    def derive(self, values: list[dict]) -> list[dict]:
        """New input values -> the calc results they cause (in dependency order, including chains)."""
        if not self.calcs:
            return []
        changed = set()
        for v in values:
            t = v.get("t")
            if t in self.dependents:
                ts = iso_to_ms(v["ts"])
                old = self.cache.get(t)
                if old is None or ts >= old[2]:
                    self.cache[t] = (v["v"], v["q"], ts)
                    changed.add(t)
        if not changed:
            return []
        todo, stack = set(), list(changed)
        while stack:
            for c in self.dependents.get(stack.pop(), []):
                if c not in todo:
                    todo.add(c)
                    stack.append(c)
        out = []
        for t in self.order:
            if t in todo:
                r = self._run(self.calcs[t])
                if r:
                    out.append(r)
        return out

    def _run(self, c: Calc) -> dict | None:
        if not c.enabled:
            return None
        res = c.compute(self.cache)
        if res is None:
            return None
        v, q, ts, err = res
        if ts <= c.last_ts:
            ts = c.last_ts + 1
        c.last_ts = ts
        if err:
            self.errors[c.tag_id] = err
        else:
            self.errors.pop(c.tag_id, None)
        self.cache[c.tag_id] = (v, q, ts)
        return {"t": c.tag_id, "v": v, "q": q, "ts": _iso(ts), "rx": _iso(int(time.time() * 1000))}

    def run_now(self, tag_id: str) -> list[dict]:
        """Work out a calc (and what depends on it) from the current values, e.g. right after it is saved."""
        c = self.calcs.get(tag_id)
        if c is None:
            return []
        todo, stack = {tag_id}, [tag_id]
        while stack:
            for d in self.dependents.get(stack.pop(), []):
                if d not in todo:
                    todo.add(d)
                    stack.append(d)
        return [r for t in self.order if t in todo for r in [self._run(self.calcs[t])] if r]

    # ------------------------------------------------------------------ definitions
    async def clean(self, doc: dict, create: bool, tag_id: str | None = None) -> tuple[dict, Calc]:
        if not isinstance(doc, dict):
            raise ApiError(400, "BAD_REQUEST", "body must be an object")
        tid = tag_id or str(doc.get("tag_id") or "").strip()
        errors = []
        if not TAG_ID_RE.match(tid):
            errors.append(f"tag_id: '{tid}' — dot-separated segments of lower-case letters, digits and dashes")
        dt = doc.get("data_type") or "float"
        if dt not in DATA_TYPES:
            errors.append(f"data_type: one of {', '.join(DATA_TYPES)}")
        unit = str(doc.get("unit") or "").strip()
        if len(unit) > 32:
            errors.append("unit: at most 32 characters")
        name = str(doc.get("name") or "").strip()[:100]
        try:
            expr = Expression(doc.get("expression") or "")
            if not expr.inputs:
                errors.append("expression: use at least one tag, e.g. {site.device.tag} * 2")
            if tid in expr.inputs:
                errors.append("expression: a calculation cannot use itself")
        except ExprError as exc:
            errors.append(f"expression: {exc}")
            expr = None
        if errors:
            raise ApiError(422, "CALC_INVALID", errors[0], details=errors)
        owner = await self.store.run(self.store.tag_owner, tid)
        if owner and owner != "calc":
            raise ApiError(409, "EXISTS", f"{tid} is a tag of source {owner}")
        if create and tid in self.calcs:
            raise ApiError(409, "EXISTS", f"calculation {tid} already exists")
        known = await self.store.run(self.store.known_tags, expr.inputs)
        unknown = [t for t in expr.inputs if t not in known and t not in self.calcs]
        if unknown:
            raise ApiError(422, "CALC_INVALID", f"expression: not configured: {', '.join(unknown)}", details=[f"unknown tag {t}" for t in unknown])
        site = str(doc.get("site") or "").strip()
        if not site:
            info = await self.store.run(self.store.tag_info, expr.inputs[:1])
            site = (info.get(expr.inputs[0]) or {}).get("site") or tid.split(".")[0]
        clean = {"tag_id": tid, "site": site, "name": name, "expression": expr.text, "data_type": dt, "unit": unit or None,
                 "description": str(doc.get("description") or "").strip()[:1000], "enabled": doc.get("enabled", True) is not False,
                 "inputs": expr.inputs}
        calc = Calc(clean)
        trial = {**self.calcs, tid: calc}
        try:
            self._topo(trial)
        except ExprError as exc:
            raise ApiError(422, "CALC_INVALID", f"expression: {exc}") from None
        return clean, calc

    async def save(self, doc: dict, calc: Calc, user: str) -> list[dict]:
        await self.store.run(self.store.save_calc, doc, user)
        old = self.calcs.get(doc["tag_id"])
        if old:
            calc.last_ts = old.last_ts
        self._rebuild({**self.calcs, doc["tag_id"]: calc})
        missing = [i for i in calc.expr.inputs if i not in self.cache]
        if missing:
            self.cache.update(await self.store.run(self.store.latest_of, missing))
        return self.run_now(doc["tag_id"])

    async def delete(self, tag_id: str) -> None:
        users = [t for t, c in self.calcs.items() if tag_id in c.expr.inputs and t != tag_id]
        if users:
            raise ApiError(409, "IN_USE", f"{tag_id} is used by the calculation(s) {', '.join(users)}")
        asset = await self.store.run(self.store.asset_of_tag, tag_id)
        if asset:
            raise ApiError(409, "IN_USE", f"{tag_id} is bound to the asset {asset}: unbind it first")
        await self.store.run(self.store.delete_calc, tag_id)
        calcs = dict(self.calcs)
        calcs.pop(tag_id, None)
        self._rebuild(calcs)
        self.cache.pop(tag_id, None)
        self.errors.pop(tag_id, None)

    async def preview(self, expression: str, data_type: str = "float") -> dict:
        try:
            expr = Expression(expression)
        except ExprError as exc:
            return {"ok": False, "error": str(exc), "inputs": []}
        latest = await self.store.run(self.store.latest_of, expr.inputs)
        for t in expr.inputs:
            if t in self.cache and (t not in latest or self.cache[t][2] >= latest[t][2]):
                latest[t] = self.cache[t]
        missing = [t for t in expr.inputs if t not in latest]
        inputs = [{"tag_id": t, "v": latest[t][0], "q": latest[t][1], "ts": ms_to_iso(latest[t][2])} if t in latest else
                  {"tag_id": t, "v": None, "q": None, "ts": None} for t in expr.inputs]
        if missing:
            return {"ok": False, "error": f"no value yet for {', '.join(missing)}", "inputs": inputs}
        c = Calc({"tag_id": "preview", "expression": expression, "data_type": data_type if data_type in DATA_TYPES else "float"})
        v, q, ts, err = c.compute(latest)
        return {"ok": err is None, "v": v, "q": q, "ts": ms_to_iso(ts), "error": err, "inputs": inputs}

    async def backfill(self, tag_id: str, from_ms: int, to_ms: int, limit: int = 500000) -> int:
        """Work a calc out over stored history of its inputs (each input holds its last value until it changes) and
        store the results. Existing results at the same timestamps are kept."""
        c = self.calcs.get(tag_id)
        if c is None:
            raise ApiError(404, "NOT_FOUND", f"calculation {tag_id} not found")
        rows = await self.store.run(self.store.raw_series, c.expr.inputs, from_ms, to_ms, limit)
        rows.sort(key=lambda r: (r[1], r[0]))
        state: dict[str, tuple] = {}
        out, last_ts, written = [], 0, 0
        rx = _iso(int(time.time() * 1000))
        i = 0
        while i < len(rows):
            ts = rows[i][1]
            while i < len(rows) and rows[i][1] == ts:
                tag, _, num, text, q = rows[i]
                state[tag] = (text if text is not None else num, q, ts)
                i += 1
            res = c.compute(state)
            if res is None:
                continue
            v, q, t, _ = res
            if c.data_type == "bool" and isinstance(v, float):
                v = bool(v)
            if t <= last_ts:
                continue
            last_ts = t
            out.append({"t": tag_id, "v": v, "q": q, "ts": _iso(t), "rx": rx})
            if len(out) >= 5000:
                await self.store.run(self.store.write_values, out)
                written += len(out)
                out = []
        if out:
            await self.store.run(self.store.write_values, out)
            written += len(out)
        await self.store.run(self.store.flush_rollups)
        return written
