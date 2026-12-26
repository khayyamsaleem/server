#!/usr/bin/env python3
"""Reproduce the "blank output while it thinks" report, streaming and not.

Two different things produce blank output on inkling2 and they need separating:
  (a) think:false -- the parser drops the model's effort-0 thought frame, so `content` is
      empty and a small num_predict returns nothing at all. That is an engine bug.
  (b) think on -- while the thought is open, tokens arrive in `message.thinking` and
      `content` stays empty by design. A client that renders only `content` shows blank.
This measures both, so the answer is evidence rather than recollection.

Waits for the GPU so it does not disturb another harness.
"""
import json, os, subprocess, sys, time, urllib.error, urllib.request

URL = "http://172.17.0.17:11434"
MODEL = "inkling-2-mini:131k"
CTX = 131072
PROMPT = "How many r's are in the word strawberry? Answer with the number, then one sentence."


def free_mib():
    o = subprocess.run(["nvidia-smi", "--query-gpu=memory.free", "--format=csv,noheader,nounits"],
                       capture_output=True, text=True).stdout.strip()
    return int(o) if o.isdigit() else 0


def busy():
    """Other harnesses, matched on the interpreter rather than the bare script name: a wrapper
    shell running a chain of scripts carries every script name in its own command line, so a
    name-only match sees the wrapper and waits on itself forever."""
    return _matched_harness(("bench_suite.py", "verify_tag.py", "kv_probe.py"))


def _matched_harness(names):
    r = subprocess.run(["pgrep", "-af", "|".join(names)], capture_output=True, text=True)
    me = str(os.getpid())
    for line in r.stdout.splitlines():
        pid, _, cmd = line.partition(" ")
        if pid == me:
            continue
        if cmd.strip().startswith(("python3 ", "/usr/bin/python3 ")):
            return True
    return False


def wait_free(max_s=2700):
    """Wait for other harnesses only. This probe needs the production model RESIDENT, so it
    must never wait on free VRAM -- that is what deadlocked it on the first launch."""
    t0 = time.time()
    while time.time() - t0 < max_s:
        if not busy():
            return True
        time.sleep(5)
    return False


def post(path, body, timeout=900):
    req = urllib.request.Request(URL + path, data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"HTTP {e.code}: {e.read().decode('utf-8', 'replace')[:200]}") from None


def non_stream(think, np_):
    r = post("/api/chat", {"model": MODEL, "stream": False, "think": think, "keep_alive": "10m",
                           "messages": [{"role": "user", "content": PROMPT}],
                           "options": {"num_ctx": CTX, "num_predict": np_, "temperature": 0.0, "seed": 7}})
    m = r.get("message") or {}
    c, t = m.get("content") or "", m.get("thinking") or ""
    return {"think": think, "num_predict": np_, "content_chars": len(c), "thinking_chars": len(t),
            "eval_count": r.get("eval_count"), "done_reason": r.get("done_reason"),
            "content_head": c.strip()[:60], "blank": not c.strip()}


def stream(think):
    """Faithful reproduction: how much text is visible at each point of the stream."""
    req = urllib.request.Request(URL + "/api/chat", data=json.dumps({
        "model": MODEL, "stream": True, "think": think, "keep_alive": "10m",
        "messages": [{"role": "user", "content": PROMPT}],
        "options": {"num_ctx": CTX, "num_predict": 400, "temperature": 0.0, "seed": 7}}).encode(),
        headers={"Content-Type": "application/json"})
    t_c = t_t = 0          # chars seen in content / thinking
    first_c = first_t = None
    t0 = time.time()
    with urllib.request.urlopen(req, timeout=900) as r:
        for line in r:
            line = line.strip()
            if not line:
                continue
            try:
                d = json.loads(line)
            except Exception:
                continue
            m = d.get("message") or {}
            if m.get("thinking"):
                t_t += len(m["thinking"])
                first_t = first_t if first_t is not None else round(time.time() - t0, 2)
            if m.get("content"):
                t_c += len(m["content"])
                first_c = first_c if first_c is not None else round(time.time() - t0, 2)
    return {"think": think, "first_thinking_s": first_t, "first_content_s": first_c,
            "thinking_chars": t_t, "content_chars": t_c,
            "content_blank_at_think_end": first_c is None or (first_t is not None and first_c > first_t)}


def main():
    global MODEL, CTX
    a = sys.argv[1:]
    if "--model" in a:
        MODEL = a[a.index("--model") + 1]
    if "--ctx" in a:
        CTX = int(a[a.index("--ctx") + 1])
    print(f"== model={MODEL} num_ctx={CTX} ==")
    if not wait_free():
        print("another harness never finished; aborting")
        sys.exit(1)
    print("== non-streaming: does `content` come back empty? ==")
    print(f"  {'think':>7} {'np':>5} {'content':>8} {'thinking':>9} {'eval':>5} {'done':>6}  blank  head")
    rows = []
    for think, np_ in ((False, 16), (False, 64), (False, 256), ("low", 16), ("low", 256)):
        try:
            r = non_stream(think, np_)
        except RuntimeError as e:
            print(f"  {str(think):>7} {np_:>5}  ERROR {e}")
            continue
        rows.append(r)
        print(f"  {str(think):>7} {np_:>5} {r['content_chars']:>8} {r['thinking_chars']:>9} "
              f"{str(r['eval_count']):>5} {str(r['done_reason']):>6}  {'YES' if r['blank'] else 'no':>5}  "
              f"{r['content_head']!r}")
    print()
    print("== streaming: when does text first appear in each channel? ==")
    for think in ("low", False):
        try:
            s = stream(think)
            print(f"  think={str(think):>5}  first thinking at {s['first_thinking_s']}s, "
                  f"first content at {s['first_content_s']}s  |  thinking {s['thinking_chars']} chars, "
                  f"content {s['content_chars']} chars")
        except RuntimeError as e:
            print(f"  think={str(think):>5}  ERROR {e}")
    with open("thinking_probe.jsonl", "a") as f:
        f.write(json.dumps({"ts": time.time(), "non_stream": rows}) + "\n")


if __name__ == "__main__":
    main()
