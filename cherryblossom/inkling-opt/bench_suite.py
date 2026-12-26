#!/usr/bin/env python3
"""Capability benchmark suite for Inkling 2 Mini on the cherryblossom Ollama endpoint.

  python3 bench_suite.py --section code|vision|longctx|longhorizon|all [--think low|none] [--ctx N]

Sections
  code        : 6 self-contained Python tasks with unit tests, executed in a sandboxed subprocess
  vision      : synthetic images (colours, shape counting, bar chart, 7-seg digits) with known answers
  longctx     : needle retrieval at several depths and lengths, plus a 3-needle multi-hop
  longhorizon : a tool-loop grid navigation episode plus a cross-turn state-retention test
"""
import base64, json, os, random, re, string, struct, subprocess, sys, tempfile, time, urllib.error, urllib.request, zlib

HERE = os.path.dirname(os.path.abspath(__file__))
BASE, MODEL = "http://172.17.0.17:11434", "inkling-2-mini:latest"
CTX, THINK, NUM_PREDICT = 64000, "low", 4096
WORDS = ("river stone paper cloud engine garden silver market winter orange signal harbor violet "
         "candle forest mirror thunder copper meadow lantern").split()


def log(*a):
    print(time.strftime("%H:%M:%S"), *a, flush=True)


def post(path, body, timeout=5400):
    req = urllib.request.Request(BASE + path, data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        # Carry the body: a bare "400 Bad Request" hides whether it was context
        # overflow, a bad option, or an engine fault.
        raise RuntimeError(f"HTTP {e.code}: {e.read().decode('utf-8', 'replace')[:300]}") from None


def chat(messages, num_predict=None, temperature=1.0, seed=5, tools=None, think=None, images_gone=None):
    body = {"model": MODEL, "messages": messages, "stream": False,
            "options": {"num_ctx": CTX, "num_predict": num_predict or NUM_PREDICT,
                        "temperature": temperature, "seed": seed},
            "think": THINK if think is None else think, "keep_alive": "30m"}
    if tools:
        body["tools"] = tools
    t0 = time.monotonic()
    r = post("/api/chat", body)
    wall = time.monotonic() - t0
    m = r.get("message") or {}
    ed, ec = r.get("eval_duration") or 0, r.get("eval_count") or 0
    return {"content": m.get("content") or "", "thinking": m.get("thinking") or "",
            "tool_calls": m.get("tool_calls") or [], "tokens": ec,
            "decode_tok_s": round(ec / (ed / 1e9), 2) if ed else None, "wall": round(wall, 1),
            "done_reason": r.get("done_reason"), "prompt_tokens": r.get("prompt_eval_count") or 0,
            "raw_message": m}


# ---------------------------------------------------------------- images
class Canvas:
    def __init__(self, w, h, bg=(255, 255, 255)):
        self.w, self.h = w, h
        self.px = bytearray(bytes(bg) * (w * h))

    def set(self, x, y, c):
        if 0 <= x < self.w and 0 <= y < self.h:
            i = (y * self.w + x) * 3
            self.px[i:i + 3] = bytes(c)

    def rect(self, x, y, w, h, c):
        for yy in range(y, y + h):
            for xx in range(x, x + w):
                self.set(xx, yy, c)

    def circle(self, cx, cy, r, c):
        for yy in range(cy - r, cy + r + 1):
            for xx in range(cx - r, cx + r + 1):
                if (xx - cx) ** 2 + (yy - cy) ** 2 <= r * r:
                    self.set(xx, yy, c)

    def digit(self, x, y, d, s, c):
        f = {"0": "111,101,101,101,111", "1": "010,110,010,010,111", "2": "111,001,111,100,111",
             "3": "111,001,111,001,111", "4": "101,101,111,001,001", "5": "111,100,111,001,111",
             "6": "111,100,111,101,111", "7": "111,001,001,001,001", "8": "111,101,111,101,111",
             "9": "111,101,111,001,111"}[str(d)]
        for ry, row in enumerate(f.split(",")):
            for rx, ch in enumerate(row):
                if ch == "1":
                    self.rect(x + rx * s, y + ry * s, s, s, c)

    def png(self):
        raw = b"".join(b"\x00" + bytes(self.px[y * self.w * 3:(y + 1) * self.w * 3]) for y in range(self.h))

        def ch(t, d):
            c = t + d
            return struct.pack(">I", len(d)) + c + struct.pack(">I", zlib.crc32(c) & 0xFFFFFFFF)
        return (b"\x89PNG\r\n\x1a\n" + ch(b"IHDR", struct.pack(">IIBBBBB", self.w, self.h, 8, 2, 0, 0, 0))
                + ch(b"IDAT", zlib.compress(raw, 9)) + ch(b"IEND", b""))

    def b64(self):
        return base64.b64encode(self.png()).decode()


def vision_tasks():
    tasks = []
    for name, rgb in [("red", (220, 20, 20)), ("green", (20, 200, 20)), ("blue", (30, 60, 230)),
                      ("yellow", (240, 220, 30)), ("black", (5, 5, 5))]:
        c = Canvas(96, 96, (250, 250, 250))
        c.rect(8, 8, 80, 80, rgb)
        tasks.append({"name": f"colour-{name}", "img": c.b64(),
                      "q": "What colour is the large square in this image? Answer with one word.",
                      "check": lambda t, n=name: n in t.lower()})
    for n in (3, 5, 7):
        w = 60 + n * 50
        c = Canvas(w, 120, (255, 255, 255))
        for i in range(n):
            c.circle(30 + i * 50, 60, 20, (10, 10, 200))
        tasks.append({"name": f"count-{n}", "img": c.b64(),
                      "q": "How many blue circles are in this image? Answer with a single number.",
                      "check": lambda t, n=n: re.search(rf"\b{n}\b", t) is not None})
    heights = [20, 90, 45, 70, 35]
    c = Canvas(240, 160, (255, 255, 255))
    for i, h in enumerate(heights):
        c.rect(20 + i * 44, 140 - h, 30, h, (60, 60, 60))
    tasks.append({"name": "chart-tallest", "img": c.b64(),
                  "q": "This bar chart has five bars. Which bar position is the tallest, counting from the left "
                       "(1st, 2nd, ...)? Answer with the number only.",
                  "check": lambda t: re.search(r"\b2\b", t) is not None})
    tasks.append({"name": "chart-shortest", "img": c.b64(),
                  "q": "This bar chart has five bars. Which bar position is the shortest, counting from the left? "
                       "Answer with the number only.",
                  "check": lambda t: re.search(r"\b1\b", t) is not None})
    c = Canvas(200, 90, (255, 255, 255))
    for i, d in enumerate("427"):
        c.digit(30 + i * 60, 25, d, 5, (0, 0, 0))
    tasks.append({"name": "ocr-427", "img": c.b64(),
                  "q": "Read the three digits shown in this image. Answer with the digits only.",
                  "check": lambda t: "427" in re.sub(r"\D", "", t)})
    return tasks


# ---------------------------------------------------------------- code
CODE_TASKS = [
    {"name": "fib-iter", "prompt": "Write a Python function `fib(n)` returning the nth Fibonacci number "
     "iteratively, with fib(0)==0 and fib(1)==1. Return only the code in one ```python block.",
     "tests": "assert [fib(i) for i in range(8)]==[0,1,1,2,3,5,8,13]\nassert fib(30)==832040"},
    {"name": "palindrome", "prompt": "Write a Python function `is_pal(s)` returning True if s is a palindrome "
     "ignoring case and any non-alphanumeric characters. Return only the code in one ```python block.",
     "tests": "assert is_pal('A man, a plan, a canal: Panama')\nassert not is_pal('hello')\n"
              "assert is_pal('')\nassert not is_pal('1a2')\nassert is_pal('aba')"},
    {"name": "merge-intervals", "prompt": "Write a Python function `merge(iv)` that merges overlapping closed "
     "intervals given as a list of (start, end) tuples and returns a sorted list of tuples. "
     "Return only the code in one ```python block.",
     "tests": "assert merge([(1,3),(2,6),(8,10),(15,18)])==[(1,6),(8,10),(15,18)]\n"
              "assert merge([])==[]\nassert merge([(1,4),(4,5)])==[(1,5)]"},
    {"name": "top-k-frequent", "prompt": "Write a Python function `topk(nums, k)` returning the k most frequent "
     "values in nums. Ties may be broken in any order. Return only the code in one ```python block.",
     "tests": "assert set(topk([1,1,1,2,2,3],2))=={1,2}\nassert set(topk([4,4,4,4,5,5,6],1))=={4}\n"
              "assert topk([1,2,3],5) is not None"},
    {"name": "parse-duration", "prompt": "Write a Python function `parse_dur(s)` converting strings like "
     "'1h30m', '45s', '2h' into a total number of seconds (an int). Return only the code in one ```python block.",
     "tests": "assert parse_dur('1h30m')==5400\nassert parse_dur('45s')==45\nassert parse_dur('2h')==7200\n"
              "assert parse_dur('1h2m3s')==3723"},
    {"name": "chunk", "prompt": "Write a Python function `chunk(xs, n)` splitting the list xs into consecutive "
     "sublists of length n, with a short final chunk. Return only the code in one ```python block.",
     "tests": "assert chunk([1,2,3,4,5],2)==[[1,2],[3,4],[5]]\nassert chunk([],3)==[]\n"
              "assert chunk([1,2],5)==[[1,2]]"},
]
RUNNER = """
import json, sys
src = json.load(open(sys.argv[1]))["code"]
tests = json.load(open(sys.argv[1]))["tests"]
ns = {}
try:
    exec(src, ns)
    exec(tests, ns)
    print(json.dumps({"ok": True}))
except Exception as e:
    print(json.dumps({"ok": False, "err": f"{type(e).__name__}: {e}"}))
"""


def extract_code(text):
    m = re.findall(r"```(?:python)?\s*\n(.*?)```", text, re.S)
    return m[0] if m else text


def run_code_section(tag=""):
    log("### code section")
    out = []
    for t in CODE_TASKS:
        r = chat([{"role": "user", "content": t["prompt"]}], num_predict=3072, seed=5)
        code = extract_code(r["content"]) if r["content"].strip() else ""
        if not code:
            code = extract_code(r["thinking"])
        d = tempfile.mkdtemp()
        p = os.path.join(d, "t.json")
        with open(p, "w") as f:
            json.dump({"code": code, "tests": t["tests"]}, f)
        rp = os.path.join(d, "run.py")
        with open(rp, "w") as f:
            f.write(RUNNER)
        try:
            cp = subprocess.run([sys.executable, rp, p], capture_output=True, text=True, timeout=20,
                                cwd=d, env={"PATH": os.environ.get("PATH", ""), "HOME": d})
            res = json.loads(cp.stdout.strip().splitlines()[-1]) if cp.stdout.strip() else {"ok": False, "err": "no output"}
        except Exception as e:
            res = {"ok": False, "err": f"harness {type(e).__name__}"}
        ok = bool(res.get("ok"))
        log(f"  {t['name']:<16} {'PASS' if ok else 'FAIL'}  {res.get('err','')[:90]}")
        out.append({"task": t["name"], "pass": ok, "err": res.get("err"), "tokens": r["tokens"],
                    "decode_tok_s": r["decode_tok_s"], "done_reason": r["done_reason"],
                    "code_chars": len(code)})
    n = sum(x["pass"] for x in out)
    log(f"  code: {n}/{len(out)} passed")
    return {"section": "code", "think": THINK, "pass": n, "total": len(out),
            "avg_decode_tok_s": round(sum(x["decode_tok_s"] or 0 for x in out) / len(out), 2),
            "avg_tokens": round(sum(x["tokens"] for x in out) / len(out), 1), "tasks": out}


def run_vision_section():
    log("### vision section")
    out = []
    for t in vision_tasks():
        r = chat([{"role": "user", "content": t["q"], "images": [t["img"]]}], num_predict=512, seed=5)
        ans = r["content"] or r["thinking"]
        ok = t["check"](ans)
        log(f"  {t['name']:<16} {'PASS' if ok else 'FAIL'}  {repr(ans.strip()[:60])}")
        out.append({"task": t["name"], "pass": ok, "answer": ans.strip()[:120],
                    "tokens": r["tokens"], "decode_tok_s": r["decode_tok_s"]})
    n = sum(x["pass"] for x in out)
    log(f"  vision: {n}/{len(out)} passed")
    return {"section": "vision", "think": THINK, "pass": n, "total": len(out), "tasks": out}


def doc(tokens, seed, needles=3, depths=None):
    rng = random.Random(seed)
    n = int(tokens / 1.35)
    w = [rng.choice(WORDS) for _ in range(n)]
    codes = ["".join(rng.choices(string.ascii_uppercase + string.digits, k=8)) for _ in range(needles)]
    fr = depths or [(i + 1) / (needles + 1) for i in range(needles)]
    for i, (c, f) in enumerate(zip(codes, fr)):
        w.insert(int(n * f), f". The secret code number {i + 1} is {c}. ")
    return f"[doc {seed}-{time.time_ns()}] " + " ".join(w), codes


def run_longctx_section(lengths=(32768, 65536, 131072)):
    log("### longctx section")
    keep = [L for L in lengths if L < CTX]
    if len(keep) != len(lengths):
        log(f"  skipping lengths >= num_ctx {CTX}: {[L for L in lengths if L >= CTX]}")
    out = []
    for L in keep:
        body, codes = doc(L, seed=L, needles=3)
        q = body + "\n\nList every secret code number and its value that appears above. Answer only with the codes."
        r = chat([{"role": "user", "content": q}], num_predict=512, temperature=0.0, seed=5)
        ans = r["content"] or r["thinking"]
        hit = sum(c in ans for c in codes)
        log(f"  {L:>7} tok prompt (actual {r['prompt_tokens']})  needle {hit}/{len(codes)}  "
            f"ttft {r['prompt_tokens']} tok  {r['wall']}s wall")
        out.append({"length": L, "prompt_tokens": r["prompt_tokens"], "hit": hit, "needles": len(codes),
                    "wall_s": r["wall"], "done_reason": r["done_reason"]})
    # multi-hop: find a code, then use it
    body, codes = doc(32768, seed=99, needles=1)
    q = body + f"\n\nFind the secret code above, then reply with exactly the 3rd character of that code " \
               f"followed by the 1st character. Answer with the two characters only."
    r = chat([{"role": "user", "content": q}], num_predict=512, temperature=0.0, seed=5)
    ans = (r["content"] or r["thinking"]).strip()
    want = codes[0][2] + codes[0][0]
    ok = want in ans
    log(f"  multi-hop: want {want}, got {repr(ans[:40])} -> {'PASS' if ok else 'FAIL'}")
    out.append({"length": 32768, "task": "multi-hop", "want": want, "got": ans[:40], "pass": ok})
    return {"section": "longctx", "think": THINK, "tasks": out}


GRID, GOAL, MAX_STEPS = 6, (5, 5), 16
MOVE_TOOL = [{"type": "function", "function": {
    "name": "move", "description": "Move one step. Provide dx and dy, each -1, 0 or 1.",
    "parameters": {"type": "object", "properties": {"dx": {"type": "integer"}, "dy": {"type": "integer"}},
                   "required": ["dx", "dy"]}}}]


def run_longhorizon_section():
    log("### longhorizon section")
    pos, path = (0, 0), []
    msgs = [{"role": "user", "content":
             f"You are on a {GRID}x{GRID} grid. You start at (0,0) and must reach ({GOAL[0]},{GOAL[1]}) "
             f"in as few moves as possible. Use the `move` tool with dx and dy in -1,0,1. "
             f"Call the tool once per step, and stop as soon as you are at the goal."}]
    reached, steps = False, 0
    for step in range(MAX_STEPS):
        r = chat(msgs, num_predict=1024, seed=5, tools=MOVE_TOOL)
        tc = r["tool_calls"]
        if not tc:
            log(f"  step {step}: no tool call; content={repr(r['content'][:60])} -> stop")
            break
        steps += 1
        name = tc[0].get("function", {}).get("name")
        args = tc[0].get("function", {}).get("arguments") or {}
        if isinstance(args, str):
            try:
                args = json.loads(args)
            except Exception:
                args = {}
        dx, dy = int(args.get("dx", 0)), int(args.get("dy", 0))
        pos = (max(0, min(GRID - 1, pos[0] + dx)), max(0, min(GRID - 1, pos[1] + dy)))
        path.append((dx, dy))
        msgs.append({"role": "assistant", "content": r["content"], "tool_calls": tc})
        msgs.append({"role": "tool", "content": json.dumps({"position": list(pos), "goal": list(GOAL)})})
        log(f"  step {step}: move({dx},{dy}) -> {pos}{'  REACHED' if pos == GOAL else ''}")
        if pos == GOAL:
            reached = True
            break
    # cross-turn retention
    facts = {"passphrase": "TANGERINE-77", "unit": "kilojoules"}
    msgs2 = [{"role": "user", "content": f"Remember these two facts for later: the passphrase is "
                                         f"{facts['passphrase']} and the unit is {facts['unit']}."}]
    filler = ["Name a prime number.", "What is 17*3?", "Give one word for 'very large'.",
              "What colour is a ripe banana?", "Name a European capital."]
    r0 = chat(msgs2, num_predict=256, seed=5)
    msgs2.append({"role": "assistant", "content": r0["content"]})
    for f in filler:
        msgs2.append({"role": "user", "content": f})
        rr = chat(msgs2, num_predict=256, seed=5)
        msgs2.append({"role": "assistant", "content": rr["content"]})
    msgs2.append({"role": "user", "content": "Without looking anything up: what was the passphrase I asked you "
                                             "to remember, and what was the unit? Answer with just those two values."})
    rr = chat(msgs2, num_predict=512, seed=5)
    ans = rr["content"] or rr["thinking"]
    keep = facts["passphrase"] in ans and facts["unit"] in ans
    log(f"  grid: reached={reached} in {steps} moves ({path})")
    log(f"  retention after {len(filler)} turns: {'PASS' if keep else 'FAIL'} {repr(ans.strip()[:80])}")
    return {"section": "longhorizon", "think": THINK,
            "grid_reached": reached, "grid_steps": steps, "grid_path": path,
            "retention_pass": keep, "retention_answer": ans.strip()[:120],
            "turns": len(filler)}


def main():
    a = sys.argv[1:]
    def opt(k, d=None):
        return a[a.index(k) + 1] if k in a else d
    global BASE, MODEL, CTX, THINK, NUM_PREDICT
    BASE = opt("--base", BASE); MODEL = opt("--model", MODEL)
    CTX = int(opt("--ctx", CTX)); THINK = opt("--think", THINK)
    NUM_PREDICT = int(opt("--np", NUM_PREDICT))
    sec = opt("--section", "all")
    results = []
    fns = {"code": run_code_section, "vision": run_vision_section,
           "longctx": run_longctx_section, "longhorizon": run_longhorizon_section}
    todo = list(fns) if sec == "all" else [sec]
    for name in todo:
        try:
            results.append(fns[name]())
        except Exception as e:
            log(f"  {name} ERROR {e!r}")
            results.append({"section": name, "error": repr(e)})
    tag = f"{THINK}-ctx{CTX}"
    with open(os.path.join(HERE, f"suite_{tag}.json"), "w") as f:
        json.dump(results, f, indent=1)
    log(f"wrote suite_{tag}.json")
    print(json.dumps(results, indent=1)[:4000])


if __name__ == "__main__":
    main()
