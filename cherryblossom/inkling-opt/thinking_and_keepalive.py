#!/usr/bin/env python3
"""Two things that decide whether a 5s budget holds AFTER the prefix is warm:

1. Thought length. Reasoning tokens are emitted before the answer starts, so at ~62 tok/s a
   200-token thought is 3.2s of dead air on every turn. `none`/`false` is unusable (the parser
   discards the effort-0 frame and content comes back empty), so the question is whether
   `minimal` keeps content populated while shrinking the thought.

2. What keep_alive is actually in force, i.e. how long the cache survives an idle gap. If the
   server default unloads the model after a few minutes, every lull costs a 15s cold start.
"""
import json, subprocess, time, urllib.error, urllib.request

BASE = "http://172.17.0.17:11434"
CT = "cherryblossom-ollama-3090-1"
MODEL = "inkling-2-mini:131k"


def post(path, body, timeout=900):
    req = urllib.request.Request(BASE + path, data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"HTTP {e.code}: {e.read().decode('utf-8','replace')[:160]}") from None


def ps_until():
    out = subprocess.run(["docker", "exec", CT, "ollama", "ps"], capture_output=True, text=True).stdout
    lines = [l for l in out.strip().splitlines()]
    return lines[-1] if len(lines) > 1 else "(none loaded)"


PROMPT = "How many r's are in strawberry? Answer the number, then one short sentence."

print(f"== thought cost by reasoning level, model={MODEL} ==")
print(f"  {'think':>8} {'thought ch':>11} {'content ch':>11} {'eval tok':>9} {'wall s':>7}  content head")
rows = []
for think in ("minimal", "low", "medium", False):
    t0 = time.monotonic()
    try:
        r = post("/api/chat", {"model": MODEL, "stream": False, "think": think, "keep_alive": "30m",
                               "messages": [{"role": "user", "content": PROMPT}],
                               "options": {"num_ctx": 131072, "num_predict": 500, "temperature": 0.0}})
    except RuntimeError as e:
        print(f"  {str(think):>8}  ERROR {e}")
        continue
    wall = time.monotonic() - t0
    m = r.get("message") or {}
    c = (m.get("content") or "").strip()
    th = (m.get("thinking") or "").strip()
    ec = r.get("eval_count") or 0
    rows.append({"think": think, "thinking_chars": len(th), "content_chars": len(c),
                 "eval_count": ec, "wall_s": round(wall, 2)})
    print(f"  {str(think):>8} {len(th):>11} {len(c):>11} {ec:>9} {wall:>7.1f}  {c[:60]!r}")

print("\n  (eval_count ~= thought + answer tokens; at ~62 tok/s each 60 tokens is ~1s of waiting)")

# now what keep_alive the server actually applies when a client sends none
print("\n== keep_alive in force with no client override ==")
post("/api/generate", {"model": MODEL, "keep_alive": 0}, timeout=180)
time.sleep(3)
post("/api/chat", {"model": MODEL, "stream": False, "think": "minimal",
                   "messages": [{"role": "user", "content": "Reply OK."}],
                   "options": {"num_ctx": 131072, "num_predict": 4}})          # no keep_alive at all
time.sleep(1)
print(f"  ollama ps -> {ps_until()}")

with open("thinking_and_keepalive.json", "a") as f:
    f.write(json.dumps({"rows": rows, "ps": ps_until()}) + "\n")
