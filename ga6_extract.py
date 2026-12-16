"""Deterministic chart-data extraction for GA6 'The chart without a CSV'.  No model, no network, no secrets.

  attach_listener(page, base) -> list that fills with the page's JSON responses
  collect(page, responses)    -> dump of everything the page knows (chart-library data, SVG/DOM data, tables, text)
  hover_sweep(page)           -> tooltip texts found by moving the mouse over chart shapes
  parse(dump)                 -> {values, assignment, expected, complete, confident, source, notes}
"""
import json
import re
import time

GEOMETRY = {"x", "y", "cx", "cy", "r", "width", "height", "x1", "x2", "y1", "y2", "dx", "dy", "rx", "ry",
            "tag", "class", "id", "transform", "opacity", "stroke-width", "font-size", "index", "idx", "i"}
REV_HINT = re.compile(r"rev|sales|amount|total|usd|dollar|income|value", re.I)

# ------------------------------------------------------------------ browser side
JS_DUMP = r"""() => {
  const out = {title: document.title, text: (document.body ? document.body.innerText : '').slice(0, 20000),
               libs: {}, nodes: [], tables: [], globals: []};
  const stack = new Set();
  const safe = (v, d = 0) => {
    if (v === null || typeof v === 'undefined') return v;
    if (typeof v === 'function') return undefined;
    if (typeof v !== 'object') return v;
    if (stack.has(v) || d > 6) return undefined;
    stack.add(v);
    let r;
    if (Array.isArray(v)) r = v.slice(0, 500).map(x => safe(x, d + 1));
    else { r = {}; for (const k of Object.keys(v).slice(0, 60)) { try { const x = safe(v[k], d + 1); if (x !== undefined) r[k] = x; } catch (e) {} } }
    stack.delete(v);
    return r;
  };
  const lib = (name, fn) => { try { const r = fn(); if (r !== undefined && !(Array.isArray(r) && !r.length)) out.libs[name] = safe(r); } catch (e) {} };
  lib('chartjs', () => { if (!window.Chart) return; const inst = [];
    if (Chart.instances) inst.push(...Object.values(Chart.instances));
    document.querySelectorAll('canvas').forEach(c => { try { const ch = Chart.getChart && Chart.getChart(c); if (ch && !inst.includes(ch)) inst.push(ch); } catch (e) {} });
    return inst.map(c => ({type: c.config && c.config.type, labels: c.data && c.data.labels, datasets: ((c.data && c.data.datasets) || []).map(d => ({label: d.label, data: d.data}))})); });
  lib('plotly', () => [...document.querySelectorAll('.js-plotly-plot')].map(e => (e.data || []).map(t => ({type: t.type, name: t.name, x: t.x, y: t.y, text: t.text, labels: t.labels, values: t.values}))));
  lib('echarts', () => { if (!window.echarts) return; return [...document.querySelectorAll('div,canvas')].slice(0, 600).map(el => { try { const i = echarts.getInstanceByDom(el); return i ? i.getOption() : null; } catch (e) { return null; } }).filter(Boolean); });
  lib('highcharts', () => { if (!window.Highcharts || !Highcharts.charts) return; return Highcharts.charts.filter(Boolean).map(c => ({title: c.title && c.title.textStr, series: c.series.map(s => ({name: s.name, points: s.points.map(p => ({x: p.x, y: p.y, name: p.name, category: p.category}))}))})); });
  try {
    const els = [...document.querySelectorAll('svg *, [data-value], [data-date], [data-code], [data-revenue], [aria-label], canvas, td, th')].slice(0, 4000);
    out.nodes = els.map(e => { const o = {tag: e.tagName.toLowerCase()};
      for (const a of e.attributes) if (/^(data-|aria-|id$|title$)/.test(a.name) && a.value.length < 200) o[a.name] = a.value;
      if (e.__data__ !== undefined) { try { o.bound = safe(e.__data__); } catch (_) {} }
      if (['title', 'text', 'tspan', 'td', 'th'].includes(o.tag)) o.t = (e.textContent || '').trim().slice(0, 120);
      return o; }).filter(o => Object.keys(o).length > 1);
  } catch (e) {}
  try { out.tables = [...document.querySelectorAll('table')].slice(0, 5).map(t => [...t.rows].slice(0, 300).map(r => [...r.cells].map(c => c.innerText.trim()))); } catch (e) {}
  try { const f = document.createElement('iframe'); document.body.appendChild(f); const base = new Set(Object.getOwnPropertyNames(f.contentWindow)); f.remove();
    out.globals = Object.getOwnPropertyNames(window).filter(k => !base.has(k) && !k.startsWith('webkit')).slice(0, 80)
      .map(k => { let p = ''; try { p = JSON.stringify(safe(window[k])).slice(0, 400); } catch (e) {} return {name: k, preview: p}; }); } catch (e) {}
  return out;
}"""

JS_TARGETS = r"""() => {
  const sel = 'svg rect, svg circle, svg path, [data-date], [data-value], [data-code]';
  const t = [];
  for (const e of document.querySelectorAll(sel)) {
    const r = e.getBoundingClientRect();
    if (r.width >= 2 && r.height >= 2 && r.width < 400 && r.height < 600 && r.top >= 0 && r.top < innerHeight)
      t.push([r.left + r.width / 2, r.top + Math.min(r.height / 2, 6)]);
    if (t.length >= 150) break;
  }
  const c = [...document.querySelectorAll('canvas')].map(e => { const r = e.getBoundingClientRect(); return [r.left, r.top, r.width, r.height]; });
  return {t, c};
}"""

JS_TIP = r"""() => [...document.querySelectorAll('[role=tooltip], [class*=tooltip i], .tippy-box, .hovertext, .highcharts-tooltip')]
  .filter(e => { const r = e.getBoundingClientRect(); return r.width > 0 && r.height > 0; })
  .map(e => (e.innerText || e.textContent || '').trim()).filter(Boolean).join(' | ').slice(0, 300)"""


def attach_listener(page, base):
    responses = []

    def on(r):
        try:
            ct = r.headers.get("content-type", "")
            if r.status == 200 and r.url.startswith(base) and ("json" in ct or "text/plain" in ct):
                body = r.text()
                if 0 < len(body) < 400_000:
                    responses.append({"url": r.url.split("?")[0], "body": body})   # path only: never the query/token
        except Exception:  # noqa: BLE001
            pass
    page.on("response", on)
    return responses


def collect(page, responses):
    return {"page": page.evaluate(JS_DUMP), "responses": responses, "tooltips": []}


def hover_sweep(page, budget_s=60):
    tips, seen, t0 = [], set(), time.time()

    def grab():
        tip = page.evaluate(JS_TIP)
        if tip and tip not in seen:
            seen.add(tip)
            tips.append(tip)
    tg = page.evaluate(JS_TARGETS)
    for x, y in tg["t"]:
        if time.time() - t0 > budget_s:
            return tips
        page.mouse.move(x, y)
        page.wait_for_timeout(50)
        grab()
    for left, top, w, h in tg["c"]:
        for fy in (0.3, 0.6, 0.85):
            for i in range(61):
                if time.time() - t0 > budget_s:
                    return tips
                page.mouse.move(left + w * i / 60, top + h * fy)
                page.wait_for_timeout(40)
                grab()
    return tips


# ------------------------------------------------------------------ parsing
def num(v):
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return v if v == v and abs(v) != float("inf") else None
    if isinstance(v, str):
        s = re.sub(r"[\s,$₹€£]", "", v)
        if re.fullmatch(r"-?\d+(\.\d+)?", s):
            return float(s)
    return None


def walk(o, depth=0):
    yield o
    if depth > 14:
        return
    if isinstance(o, dict):
        for v in o.values():
            yield from walk(v, depth + 1)
    elif isinstance(o, list):
        for v in o:
            yield from walk(v, depth + 1)


def all_strings(objs):
    for root in objs:
        for o in walk(root):
            if isinstance(o, str):
                yield o
            elif isinstance(o, dict):
                for k in o:
                    if isinstance(k, str):
                        yield k


def _json(s):
    try:
        return json.loads(s)
    except Exception:  # noqa: BLE001
        return None


def detect_code_regex(objs, texts):
    seen = {}
    for s in list(all_strings(objs)) + list(texts):
        for m in re.finditer(r"(?<![A-Za-z0-9])([A-Z]{1,2})(\d{1,3})(?![A-Za-z0-9])", s):
            seen.setdefault(m.group(1), set()).add(m.group(0))
    best = max(seen, key=lambda p: (len(seen[p]), p == "D")) if seen else None
    if not best or len(seen[best]) < 3:
        best = "D"
    return re.compile(rf"^{best}\d{{1,3}}$")


def _cand(values, source, hint=False, amb=False):
    return {"values": values, "source": source, "hint": hint, "amb": amb}


def _flatten(r):
    if isinstance(r.get("bound"), dict):
        m = dict(r)
        m.update(r["bound"])
        return m
    return r


def _numfield(d):
    f = [(k, num(v)) for k, v in d.items() if num(v) is not None and str(k).lower() not in GEOMETRY]
    hinted = [n for k, n in f if REV_HINT.search(str(k))]
    return (hinted[-1], True, False) if hinted else ((f[0][1], False, False) if len(f) == 1 else
                                                       ((f[-1][1], False, True) if f else (None, False, False)))


def candidates(objs, code_re):
    isc = lambda v: isinstance(v, str) and bool(code_re.match(v.strip()))   # noqa: E731
    out = []
    for root in objs:
        for o in walk(root):
            if isinstance(o, dict):
                vals, hint, amb = {}, False, False
                for k, v in o.items():                                      # {D01: 123} or {D01: {revenue: 123}}
                    if isc(k):
                        if num(v) is not None:
                            vals[k.strip()] = num(v)
                        elif isinstance(v, dict):
                            n, h, a = _numfield(v)
                            if n is not None:
                                vals[k.strip()] = n; hint |= h; amb |= a
                if len(vals) >= 3:
                    out.append(_cand(vals, "dict", hint, amb))
                labels, ds = o.get("labels"), o.get("datasets")             # Chart.js
                if isinstance(labels, list) and isinstance(ds, list) and sum(isc(x) for x in labels) >= 3:
                    for d in ds:
                        data = d.get("data") if isinstance(d, dict) else None
                        if isinstance(data, list) and len(data) == len(labels):
                            vv = {str(c).strip(): num(x.get("y", x.get("value")) if isinstance(x, dict) else x)
                                  for c, x in zip(labels, data) if isc(c)}
                            vv = {k: v for k, v in vv.items() if v is not None}
                            out.append(_cand(vv, "chartjs", bool(REV_HINT.search(str(d.get("label", "")))),
                                             len(ds) > 1 and not REV_HINT.search(str(d.get("label", "")))))
                if isinstance(o.get("series"), list):                       # ECharts option / Highcharts
                    codes = []
                    for sub in walk(o):
                        if isinstance(sub, list) and len(sub) >= 3 and all(isc(c) for c in sub) and len(sub) > len(codes):
                            codes = sub
                    for s in o["series"]:
                        if not isinstance(s, dict):
                            continue
                        data = s.get("data")
                        if codes and isinstance(data, list) and len(data) == len(codes):
                            vv = {str(c).strip(): num(x.get("value") if isinstance(x, dict) else x) for c, x in zip(codes, data)}
                            vv = {k: v for k, v in vv.items() if v is not None}
                            out.append(_cand(vv, "echarts", bool(REV_HINT.search(str(s.get("name", "")))), len(o["series"]) > 1))
                        pts = s.get("points")
                        if isinstance(pts, list):                           # Highcharts points
                            vv = {}
                            for p in pts:
                                code = next((p.get(k) for k in ("category", "name") if isc(p.get(k))), None)
                                if code and num(p.get("y")) is not None:
                                    vv[code.strip()] = num(p["y"])
                            if len(vv) >= 3:
                                out.append(_cand(vv, "highcharts", bool(REV_HINT.search(str(s.get("name", "")))), len(o["series"]) > 1))
                for k, v in o.items():                                      # parallel arrays (Plotly x/y, generic)
                    if isinstance(v, list) and len(v) >= 3 and all(isc(c) for c in v):
                        for k2, v2 in o.items():
                            if k2 != k and isinstance(v2, list) and len(v2) == len(v) and all(num(n) is not None for n in v2):
                                out.append(_cand({c.strip(): num(n) for c, n in zip(v, v2)}, "parallel",
                                                 bool(REV_HINT.search(str(o.get("name", "") or o.get("label", "") or k2)))))
            elif isinstance(o, list) and len(o) >= 3:
                rows = [_flatten(r) for r in o if isinstance(r, dict)]
                if len(rows) == len(o):                                      # list of row dicts (SVG bound data, JSON rows)
                    vals, hint, amb = {}, False, False
                    for r in rows:
                        code = next((v.strip() for v in r.values() if isc(v)), None)
                        if not code:
                            continue
                        n, h, a = _numfield({k: v for k, v in r.items() if not isc(k)})
                        if n is not None:
                            vals[code] = n; hint |= h; amb |= a
                    if len(vals) >= 3:
                        out.append(_cand(vals, "rows", hint, amb))
                lists = [r for r in o if isinstance(r, (list, tuple)) and len(r) >= 2]
                if len(lists) >= 3:                                          # [[code, value, ...], ...] or table rows
                    header = next((r for r in lists if not isc(r[0]) and any(isinstance(c, str) for c in r)), None)
                    col = next((i for i, c in enumerate(header or []) if REV_HINT.search(str(c))), None)
                    vals, amb = {}, False
                    for r in lists:
                        if not isc(r[0]):
                            continue
                        nums = [num(c) for c in r[1:] if num(c) is not None]
                        if col is not None and col < len(r) and num(r[col]) is not None:
                            vals[r[0].strip()] = num(r[col])
                        elif len(nums) == 1:
                            vals[r[0].strip()] = nums[0]
                        elif nums:
                            vals[r[0].strip()] = nums[0]; amb = True
                    if len(vals) >= 3:
                        out.append(_cand(vals, "pairs", col is not None, amb))
    return out


def merge(cands):
    kept = []
    for c in sorted(cands, key=lambda c: -len(c["values"])):
        same = next((k for k in kept if all(k["values"].get(code) == v for code, v in c["values"].items()
                                           if code in k["values"]) and set(c["values"]) <= set(k["values"])), None)
        if same:
            same["hint"] |= c["hint"]
            same["amb"] &= c["amb"]
        else:
            kept.append(dict(c))
    return kept


def text_values(strings, code_re):
    core = code_re.pattern[1:-1]
    gap = rf"(?:(?!(?<![A-Za-z0-9]){core}(?![A-Za-z0-9]))[^0-9\n.]){{0,14}}?"      # a few words, never another date code
    pat = re.compile(rf"(?<![A-Za-z0-9])({core})(?![A-Za-z0-9]){gap}"
                     r"([$₹€£]?[ \t]*-?\d[\d,]*(?:\.\d+)?)(?![A-Za-z0-9]|\.\d)")
    vals = {}
    for s in strings:
        for code, n in pat.findall(s):
            v = num(n)
            if v is not None:
                vals[code] = v
    return vals


def expected_codes(objs, code_re):
    best = []
    for root in objs:
        for o in walk(root):
            if isinstance(o, list) and len(o) >= 3 and all(isinstance(c, str) and code_re.match(c.strip()) for c in o):
                if len(o) > len(best):
                    best = [c.strip() for c in o]
    return best


def _contiguous(values):
    ns = sorted(int(re.sub(r"\D", "", k) or -1) for k in values)
    return len(ns) >= 3 and ns == list(range(ns[0], ns[0] + len(ns)))


def find_assignment(objs, texts):
    for root in objs:
        for o in walk(root):
            if isinstance(o, dict):
                for k, v in o.items():
                    if re.fullmatch(r"(assignment|chart)(_?id)?", str(k), re.I) and isinstance(v, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{2,60}", v):
                        return v
    for t in texts:
        m = re.search(r"(?:assignment|chart)\s*(?:id|code)?\s*[:#=]\s*([A-Za-z0-9][A-Za-z0-9_.-]{2,60})", t, re.I)
        if m:
            return m.group(1)
    return None


def parse(dump):
    page = dump.get("page") or {}
    objs = [page.get("libs", {}), page.get("nodes", []), page.get("tables", [])]
    for r in dump.get("responses", []):
        j = _json(r.get("body", ""))
        if j is not None:
            objs.append(j)
    texts = [page.get("text", "")] + list(dump.get("tooltips", []))
    code_re = detect_code_regex(objs, texts)
    cands = merge(candidates(objs, code_re))
    notes = []
    tv = text_values(texts + [s for s in all_strings([page.get("nodes", []), page.get("tables", [])]) if len(s) < 200], code_re)
    best, source, confident = {}, "none", True
    if cands:
        top = max(len(c["values"]) for c in cands)
        close = [c for c in cands if len(c["values"]) >= 0.8 * top]
        hinted = [c for c in close if c["hint"] and not c["amb"]]
        pick = (hinted or close)[0] if (len(hinted) == 1 or len(close) == 1) else None
        if pick is None:
            pick = (hinted or close)[0]
            confident = False
            notes.append(f"{len(hinted or close)} competing value sets, cannot tell which is revenue")
        elif pick["amb"]:
            confident = False
            notes.append("several numeric fields per row, cannot tell which is revenue")
        best, source = pick["values"], pick["source"]
    if len(best) < 3 and len(tv) >= 3:
        best, source = dict(tv), "text"
    elif tv:
        bad = [c for c in set(best) & set(tv) if round(best[c]) != round(tv[c])]
        if bad:
            confident = False
            notes.append(f"{len(bad)} values disagree with the text/tooltips (e.g. {bad[0]})")
    expected = expected_codes(objs, code_re)
    complete = (bool(expected) and set(expected) <= set(best)) or (not expected and _contiguous(best))
    if not complete and best:
        notes.append("incomplete: " + (f"{len(set(expected) - set(best))} of {len(expected)} dates missing" if expected
                                       else "date numbering has gaps or is too short"))
    assignment = find_assignment(objs, texts)
    if not assignment:
        notes.append("assignment id not found")
    return {"values": {k: int(round(v)) for k, v in best.items()}, "assignment": assignment, "expected": expected,
            "complete": complete, "confident": confident, "source": source, "notes": notes,
            "code_pattern": code_re.pattern}


def is_good(parsed):
    return bool(parsed["values"] and parsed["assignment"] and parsed["complete"] and parsed["confident"])
