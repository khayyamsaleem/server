#!/usr/bin/env python3
"""Native-API hill-climb harness for the cherryblossom Inkling Ollama deployment.

Uses Ollama's native /api/chat so token counts and stage timings come from the server
(prompt_eval_count / eval_count / *_duration), never from streamed chunks.
Methodology mirrors the inference-optimisation skill: fixed prompt panel, median of N,
cold unique prefill prompts, needle retrieval, loop flag, memory probe, ledger.

  python3 bench_native.py sanity  [--base URL] [--model M]
  python3 bench_native.py run     configs/NAME.json [--reps 6] [--long N] [--skip-cN]
  python3 bench_native.py unload  [--base URL] [--model M]
  python3 bench_native.py show    [ledger.jsonl]
  python3 bench_native.py ps      [--base URL]
"""
import json, os, random, statistics, string, subprocess, sys, threading, time, urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_BASE = "http://172.17.0.17:11434"
DEFAULT_MODEL = "inkling-2-mini:latest"

PROMPTS = [
    "Write a Python implementation of an LRU cache with O(1) get and put, with docstrings and tests.",
    "Explain, step by step, how TCP congestion control works, including slow start and fast recovery.",
    "Write a short story (about 600 words) about a lighthouse keeper who finds a message in a bottle.",
    "Compare B-trees and LSM-trees for a write-heavy database workload. Use a table and give a recommendation.",
    "Write a bash script that backs up a directory to a timestamped tar.gz and keeps only the last 7 backups.",
    "Summarise the causes and consequences of the 1929 stock market crash in five paragraphs.",
]
WORDS = ("river stone paper cloud engine garden silver market winter orange signal harbor violet "
         "candle forest mirror thunder copper meadow lantern").split()


def log(*a):
    print(time.strftime("%H:%M:%S"), *a, flush=True)


def post(base, path, body, timeout=7200, raw=False):
    req = urllib.request.Request(base.rstrip("/") + path, data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        b = r.read()
        return b if raw else json.loads(b or b"{}")


def get(base, path, timeout=10):
    with urllib.request.urlopen(base.rstrip("/") + path, timeout=timeout) as r:
        return json.loads(r.read() or b"{}")


def chat(cfg, prompt, num_predict, temperature=None, seed=None, think=None, timeout=7200, images=None,
         prefill_only=False):
    """One native /api/chat call. Returns server-reported timings and tok/s."""
    base, model = cfg["base_url"], cfg["model"]
    opts = dict(cfg.get("options", {}))
    opts["num_predict"] = 1 if prefill_only else num_predict
    if temperature is not None:
        opts["temperature"] = temperature
    if seed is not None:
        opts["seed"] = seed
    msg = {"role": "user", "content": prompt}
    if images:
        msg["images"] = images
    body = {"model": model, "messages": [msg], "stream": False, "options": opts}
    t = cfg.get("think") if think is None else think
    if t is not None:
        body["think"] = t
    if cfg.get("keep_alive") is not None:
        body["keep_alive"] = cfg["keep_alive"]
    t0 = time.monotonic()
    r = post(base, "/api/chat", body, timeout=timeout)
    wall = time.monotonic() - t0
    pd = r.get("prompt_eval_duration") or 0
    ed = r.get("eval_duration") or 0
    pc = r.get("prompt_eval_count") or 0
    ec = r.get("eval_count") or 0
    ld = r.get("load_duration") or 0
    content = (r.get("message") or {}).get("content") or ""
    return {
        "wall": round(wall, 3), "load_s": round(ld / 1e9, 2),
        "ttft_s": round((ld + pd) / 1e9, 3),
        "prompt_tokens": pc, "completion_tokens": ec,
        "prefill_tok_s": round(pc / (pd / 1e9), 1) if pd else None,
        "decode_tok_s": round(ec / (ed / 1e9), 2) if ed else None,
        "done_reason": r.get("done_reason"), "think": r.get("thinking"),
        "text": content, "raw": r,
    }


def looping(text, n=8, thresh=0.5):
    w = text.split()
    grams = [tuple(w[i:i + n]) for i in range(max(0, len(w) - n))]
    return len(grams) > 50 and 1 - len(set(grams)) / len(grams) > thresh


def document(tokens, seed, needles=3):
    rng = random.Random(seed)
    n_words = int(tokens / 1.35)
    words = [rng.choice(WORDS) for _ in range(n_words)]
    codes = ["".join(rng.choices(string.ascii_uppercase + string.digits, k=8)) for _ in range(needles)]
    for i, c in enumerate(codes):
        pos = int(n_words * (i + 1) / (needles + 1))
        words.insert(pos, f". The secret code number {i + 1} is {c}. ")
    head = f"[doc {seed}-{time.time_ns()}] "
    q = "\n\nList every secret code number and its value that appears in the document above. Answer only with the codes."
    return head + " ".join(words) + q, codes


def gpu_mem():
    try:
        o = subprocess.run(["nvidia-smi", "--query-compute-apps=used_memory",
                            "--format=csv,noheader,nounits"], capture_output=True, text=True, timeout=10).stdout
        return sum(int(x) for x in o.split() if x.strip().isdigit()) * 2**20
    except Exception:
        return 0


def gpu_stat():
    """Return (used_memory_bytes, sm_clock, mem_clock, power_w, util_pct) or zeros."""
    try:
        o = subprocess.run(["nvidia-smi",
                            "--query-compute-apps=used_memory", "--format=csv,noheader,nounits"],
                           capture_output=True, text=True, timeout=10).stdout
        used = sum(int(x) for x in o.split() if x.strip().isdigit()) * 2**20
        q = subprocess.run(["nvidia-smi", "--query-gpu=clocks.sm,clocks.mem,power.draw,utilization.gpu",
                            "--format=csv,noheader,nounits"], capture_output=True, text=True, timeout=10).stdout.strip()
        parts = [p.strip() for p in q.split(",")]
        return used, int(parts[0]), int(parts[1]), float(parts[2]), int(parts[3])
    except Exception:
        return 0, 0, 0, 0.0, 0


def gpu_mem():
    return gpu_stat()[0]


class MemWatch(threading.Thread):
    def __init__(self, cap_gib, interval=2):
        super().__init__(daemon=True)
        self.cap, self.interval, self.peak, self.tripped = cap_gib * 2**30, interval, 0, False
        self.sm_max, self.mem_max, self.pwr_max, self.util_max = 0, 0, 0.0, 0
        self.samples = 0
        self._stop = threading.Event()

    def run(self):
        while not self._stop.wait(self.interval):
            b, sm, mem, pw, ut = gpu_stat()
            self.peak = max(self.peak, b)
            self.sm_max, self.mem_max = max(self.sm_max, sm), max(self.mem_max, mem)
            self.pwr_max, self.util_max = max(self.pwr_max, pw), max(self.util_max, ut)
            self.samples += 1
            if self.cap and b > self.cap and not self.tripped:
                self.tripped = True
                log(f"MEM CAP: {b/2**30:.1f} > {self.cap/2**30:.1f} GiB")


def unload(base=DEFAULT_BASE, model=DEFAULT_MODEL):
    try:
        post(base, "/api/generate", {"model": model, "keep_alive": 0}, timeout=120)
    except Exception as e:
        log("unload warn:", e)
    for _ in range(60):
        if not get(base, "/api/ps").get("models"):
            return True
        time.sleep(1)
    return False


def sanity(cfg):
    print(json.dumps(get(cfg["base_url"], "/api/ps"), indent=1))
    r = chat(cfg, "Reply with the single word: ready", 8, temperature=0.0, think=False)
    log("sanity", r["decode_tok_s"], "tok/s | ttft", r["ttft_s"], "s | load", r["load_s"], "s")
    log("text:", repr(r["text"][:120]))
    return r


def run(cfg_path, long_ctx=None, skip_cn=False, reps=6):
    cfg = json.load(open(cfg_path))
    res = {"name": cfg["name"], "time": time.strftime("%Y-%m-%dT%H:%M:%S"), "cfg": cfg}
    flags = []
    watch = MemWatch(cfg.get("mem_cap_gib", 23)) if cfg.get("mem_cap_gib") else None
    if watch:
        watch.start()
    try:
        if cfg.get("reload"):
            unload(cfg["base_url"], cfg["model"])
        warm = chat(cfg, "Say hello.", 16, temperature=0.0, think=False)
        log("warm load", warm["load_s"], "s")
        if warm["load_s"] and warm["load_s"] > 5:
            log("NOTE: cold load happened; warming once more")
            chat(cfg, "Say hello.", 16, temperature=0.0, think=False)
        r = chat(cfg, "Reply with the single word: ready", 8, temperature=0.0, think=False)
        res["ttft_short_ms"] = round(r["ttft_s"] * 1000, 1)

        c1, dec_all = [], []
        for i in range(reps):
            r = chat(cfg, PROMPTS[i % len(PROMPTS)], 512)
            if r["decode_tok_s"]:
                c1.append(r["decode_tok_s"])
            dec_all.append(r["decode_tok_s"])
            if looping(r["text"]):
                flags.append("LOOP")
        res["c1_decode"] = round(statistics.median(c1), 2) if c1 else None
        res["c1_all"] = c1
        log("c1 median", res["c1_decode"], c1)

        n = int(cfg.get("concurrency", 1))
        if n > 1 and not skip_cn:
            import concurrent.futures as cf
            t0 = time.monotonic()
            with cf.ThreadPoolExecutor(n) as ex:
                rs = list(ex.map(lambda i: chat(cfg, PROMPTS[i % len(PROMPTS)], 512), range(n)))
            wall = time.monotonic() - t0
            toks = sum((x["completion_tokens"] or 0) for x in rs)
            res[f"c{n}_aggregate"] = round(toks / wall, 2)
            res[f"c{n}_per_stream"] = [x["decode_tok_s"] for x in rs]
            log(f"c{n} aggregate", res[f"c{n}_aggregate"], res[f"c{n}_per_stream"])

        for L in cfg.get("prefill_lengths", [4096, 32768]):
            prompt, _ = document(L, seed=L)
            r = chat(cfg, prompt, 1, temperature=0.0, think=False, prefill_only=True)
            res[f"prefill_{L}"] = r["prefill_tok_s"]
            res[f"prefill_{L}_tokens"] = r["prompt_tokens"]
            log(f"prefill ~{L}", r["prefill_tok_s"], "tok/s over", r["prompt_tokens"], "tokens")

        for L in cfg.get("long_lengths", []):
            prompt, codes = document(L, seed=7)
            r = chat(cfg, prompt, 256, temperature=0.0, think=False)
            hit = f"{sum(c in r['text'] for c in codes)}/{len(codes)}"
            res[f"long_{L}"] = {"prompt_tokens": r["prompt_tokens"], "ttft_s": r["ttft_s"],
                                "prefill_tok_s": r["prefill_tok_s"], "decode_tok_s": r["decode_tok_s"],
                                "retrieval": hit, "codes": codes}
            log(f"long ~{L}", r["prompt_tokens"], "tok | prefill", r["prefill_tok_s"],
                "| ttft", r["ttft_s"], "s | retrieval", hit)
            if hit.split("/")[0] != hit.split("/")[1]:
                flags.append(f"NEEDLE_FAIL_{L}")
        res["ok"] = True
    except Exception as e:
        res.update(ok=False, error=repr(e))
        flags.append("REQ_FAIL")
    if watch:
        watch._stop.set()
        res["gpu_peak_gib"] = round(watch.peak / 2**30, 2)
        res["gpu_sm_max_mhz"] = watch.sm_max
        res["gpu_mem_max_mhz"] = watch.mem_max
        res["gpu_pwr_max_w"] = round(watch.pwr_max, 1)
        res["gpu_util_max_pct"] = watch.util_max
        if watch.tripped:
            flags.append("MEM_CAP")
    res["flags"] = sorted(set(flags))
    with open(os.path.join(HERE, "ledger.jsonl"), "a") as f:
        f.write(json.dumps({k: v for k, v in res.items() if k != "cfg"}) + "\n")
    print(json.dumps({k: v for k, v in res.items() if k != "cfg"}, indent=1))
    return res


def show(path=None):
    path = path or os.path.join(HERE, "ledger.jsonl")
    rows = [json.loads(l) for l in open(path) if l.strip()]
    keys = ["c1_decode", "prefill_4096", "prefill_32768", "ttft_short_ms", "gpu_peak_gib"]
    keys += sorted({k for d in rows for k in d if k.startswith("prefill_") and k[8:].isdigit() and k not in keys},
                   key=lambda k: int(k[8:]))
    print("name".ljust(26) + "".join(k[:14].rjust(15) for k in keys) + "  flags")
    for d in rows:
        print(str(d["name"])[:26].ljust(26) + "".join(str(d.get(k, "-"))[:14].rjust(15) for k in keys)
              + "  " + ",".join(d.get("flags", [])))


if __name__ == "__main__":
    a = sys.argv[1:]
    def opt(k, d=None):
        return a[a.index(k) + 1] if k in a else d
    if not a:
        sys.exit(__doc__)
    base = opt("--base", DEFAULT_BASE)
    model = opt("--model", DEFAULT_MODEL)
    if a[0] == "sanity":
        sanity({"base_url": base, "model": model})
    elif a[0] == "ps":
        print(json.dumps(get(base, "/api/ps"), indent=1))
    elif a[0] == "unload":
        print("unloaded" if unload(base, model) else "still loaded")
    elif a[0] == "show":
        show(opt("--file"))
    elif a[0] == "run":
        run(a[1], long_ctx=int(opt("--long")) if opt("--long") else None,
            skip_cn="--skip-cN" in a, reps=int(opt("--reps", 6)))
    else:
        sys.exit(__doc__)
