"""Dry run of the GA6 pipeline against a LOCAL fake exam site and fake GitHub (nothing real is touched, no AI cost).
  py ga6_selftest.py              -> sandbox check + full pipeline through the rule-based extractor (needs Edge/Chrome)
  py ga6_selftest.py --force-llm  -> same, but skips the rule-based stage and uses the AI model (costs a few cents)
  py ga6_selftest.py --fake-llm   -> with --force-llm: a scripted stand-in for the model (free)
"""
import asyncio
import hashlib
import json
import os
import re
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from dotenv import load_dotenv

load_dotenv()          # load your real AIPIPE_TOKEN first, so the dummy below is only a fallback
EXAM, GH = 8765, 8766
os.environ.update({
    "GA6_URL": f"http://127.0.0.1:{EXAM}/night-chart-status?email=test%40example.com&quizSign=v2.TESTSIGN%2Babc123%3D%3D&questionId=q-night-chart-server",
    "GITHUB_API": f"http://127.0.0.1:{GH}", "GITHUB_TOKEN": "ghp_faketoken123456", "GITHUB_REPO": "test/ga6-selftest",
    "GA6_POLL_SECS": "2"})
os.environ.setdefault("AIPIPE_TOKEN", "unused-in-fake-mode")

TRUTH = {f"D{i:02d}": 10000 + i * 1111 for i in range(1, 9)}
START = time.time() + 6
STORE = {}
NSHA = [0]


class Exam(BaseHTTPRequestHandler):
    def log_message(self, *a): pass

    def _send(self, body, ctype="application/json"):
        b = body.encode()
        self.send_response(200); self.send_header("Content-Type", ctype); self.send_header("Content-Length", str(len(b)))
        self.end_headers(); self.wfile.write(b)

    def _authed(self):
        return "quizSign=v2.TESTSIGN%2Babc123%3D%3D" in self.path or "quizSign=v2.TESTSIGN+abc123==" in self.path or "TESTSIGN" in self.path

    def do_GET(self):
        if self.path.startswith("/night-chart-status"):
            self._send(json.dumps({"active": time.time() > START, "deadline": "2099-01-01T00:00:00Z", "score": 0, "history": []}))
        elif self.path.startswith("/night-chart-data"):
            if not self._authed():
                self.send_response(403); self.end_headers(); return
            self._send(json.dumps({"assignment": "ASG-7731", "rows": [[k, v] for k, v in TRUTH.items()]}))
        elif self.path.startswith("/questionData"):
            html = ("<html><body><h1>Revenue chart</h1><svg id=chart width=300 height=100></svg><script>"
                    "fetch('/night-chart-data?email=test%40example.com&quizSign=v2.TESTSIGN%2Babc123%3D%3D&questionId=q-night-chart-server')"
                    ".then(r=>r.json()).then(d=>{/* draw bars */});</script></body></html>")
            self._send(html, "text/html")
        else:
            self.send_response(404); self.end_headers()

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        m = re.match(r"https://github\.com/([^/]+/[^/]+)/blob/([0-9a-f]{40})/report\.json$", body.get("url", ""))
        if not m:
            return self._send("bad url format")
        files = COMMITS.get(m.group(2), {})
        rep = json.loads(files.get("report.json", "{}") or "{}")
        ok = sum(1 for k, v in TRUTH.items() if rep.get("values", {}).get(k) == v)
        missing = [f for f in ("report.json", "README.md", "extract.txt") if f not in files]
        leak = any("TESTSIGN" in t or "test@example.com" in t for t in files.values())
        self._send(f"{ok}/{len(TRUTH)} exact values. Best mark: {ok / len(TRUTH):.2f}. Saved automatically."
                   + (f" [MISSING FILES: {missing}]" if missing else "") + (" [LEAK DETECTED]" if leak else ""))


COMMITS = {"c0": {"README.md": "# placeholder"}}      # sha -> {path: text}
STATE = {"head": "c0", "n": 0}


class Github(BaseHTTPRequestHandler):
    def log_message(self, *a): pass

    def _send(self, code, obj):
        b = json.dumps(obj).encode()
        self.send_response(code); self.send_header("Content-Length", str(len(b))); self.end_headers(); self.wfile.write(b)

    def _body(self):
        return json.loads(self.rfile.read(int(self.headers["Content-Length"])))

    def do_GET(self):
        p = self.path.split("?")[0]
        if p == "/repos/test/ga6-selftest":
            return self._send(200, {"private": False, "default_branch": "main", "permissions": {"push": True}})
        if p == "/repos/test/ga6-selftest/git/ref/heads/main":
            return self._send(200, {"object": {"sha": STATE["head"]}})
        if "/git/commits/" in p:
            return self._send(200, {"tree": {"sha": "tree-of-" + p.rsplit("/", 1)[1]}})
        if "/contents/" in p:
            ref = self.path.split("ref=")[1] if "ref=" in self.path else STATE["head"]
            name = p.split("/contents/")[1]
            if name in COMMITS.get(ref, {}):
                return self._send(200, {"sha": "blob-" + name})
        self._send(404, {"message": "Not Found"})

    def do_POST(self):
        p, body = self.path, self._body()
        if p.endswith("/git/blobs"):
            sha = hashlib.sha1(body["content"].encode()).hexdigest()
            BLOBS[sha] = body["content"]
            return self._send(201, {"sha": sha})
        if p.endswith("/git/trees"):
            base = COMMITS[body["base_tree"].replace("tree-of-", "")]
            files = dict(base); files.update({e["path"]: BLOBS[e["sha"]] for e in body["tree"]})
            tsha = "t" + hashlib.sha1(json.dumps(files, sort_keys=True).encode()).hexdigest()
            TREES[tsha] = files
            return self._send(201, {"sha": tsha})
        if p.endswith("/git/commits"):
            STATE["n"] += 1
            sha = hashlib.sha1(f"commit{STATE['n']}".encode()).hexdigest()
            COMMITS[sha] = TREES[body["tree"]]
            return self._send(201, {"sha": sha})
        self._send(404, {})

    def do_PATCH(self):
        body = self._body()
        STATE["head"] = body["sha"]
        self._send(200, {"object": {"sha": body["sha"]}})


BLOBS, TREES = {}, {}


def fake_llm():
    """Scripted stand-in for the model: fetch data, parse it, submit. Costs nothing."""
    import types
    steps = iter([
        ("ga6_get", {"url": "/night-chart-data"}),
        ("run_python", {"code": "import json\nd=json.load(open('fetch_1.txt'))\nprint(d['assignment'], len(d['rows']))"}),
        ("submit_extraction", {"assignment": "ASG-7731", "values": TRUTH,
                               "extract_txt": "GET /night-chart-data with the sign-in params (<QUIZ_SIGN>), map rows to values."}),
    ])

    def create(**kw):
        name, args = next(steps)
        tc = types.SimpleNamespace(id="1", function=types.SimpleNamespace(name=name, arguments=json.dumps(args)))
        return types.SimpleNamespace(choices=[types.SimpleNamespace(message=types.SimpleNamespace(content=None, tool_calls=[tc]))])
    return types.SimpleNamespace(chat=types.SimpleNamespace(completions=types.SimpleNamespace(create=create)))



def sandbox_check():
    """Proves the code runner protects your files on THIS machine. Probe files hold dummy text and are deleted after."""
    import tools
    from pathlib import Path
    td = tools.WORK / "sandbox-check"
    td.mkdir(parents=True, exist_ok=True)
    (td / "data.json").write_text('{"a": [1, 2, 3]}')
    home_probe, root_probe = Path.home() / "p2_sandbox_probe.txt", tools.ROOT / "p2_sandbox_probe.txt"
    outside = tools.ROOT / "p2_should_not_exist.txt"
    for f in (home_probe, root_probe):
        f.write_text("dummy")
    cases = [
        ("reads a file in its own folder", "import json; print(sum(json.load(open('data.json'))['a']))", True),
        ("writes a file in its own folder", "open('o.txt','w').write('x'); print('ok')", True),
        ("reads your home folder", f"print(open({str(home_probe)!r}).read())", False),
        ("reads the agent project folder", f"print(open({str(root_probe)!r}).read())", False),
        ("writes outside its folder", f"open({str(outside)!r},'w').write('x')", False),
        ("starts a program", "import os; os.popen('echo hi').read()", False),
    ]
    bad = 0
    try:
        for name, code, should_work in cases:
            out = tools.run_python(code, td)
            worked = "exit=0" in out
            ok = worked == should_work
            bad += not ok
            print(("PASS" if ok else "FAIL"), "-", name, "(allowed)" if should_work else "(must be blocked)")
    finally:
        for f in (home_probe, root_probe, outside):
            f.unlink(missing_ok=True)
    print("SANDBOX CHECK:", "all good" if not bad else f"{bad} PROBLEM(S): do not run the agent unattended")
    print()


async def main():
    sandbox_check()
    for port, h in ((EXAM, Exam), (GH, Github)):
        threading.Thread(target=ThreadingHTTPServer(("127.0.0.1", port), h).serve_forever, daemon=True).start()
    if "--force-llm" in sys.argv:
        os.environ["GA6_SKIP_DETERMINISTIC"] = "1"
    if "--fake-llm" in sys.argv:
        import ai_engine
        ai_engine.client = fake_llm()
    import ga6
    done = asyncio.Event()

    async def notify(t):
        print("[NOTIFY]", t)
        if "attempt 1" in t and "published" in t:
            done.set()
    task = asyncio.create_task(ga6.ga6_loop(notify, {"paused": False}))
    try:
        await asyncio.wait_for(done.wait(), 300)
    finally:
        task.cancel()
    final = COMMITS[STATE["head"]]
    leak = any("TESTSIGN" in t or "test@example.com" in t for t in final.values())
    print("\nFILES IN THE FINAL COMMIT:", sorted(final))
    print("PUBLISHED FILES CONTAIN SECRETS:", leak)
    print("expected result: '8/8 exact values' and no secrets")

asyncio.run(main())
