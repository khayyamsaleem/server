#!/usr/bin/env python3
"""Dense-control decode benchmark: is the engine bandwidth-efficient?

If a dense model of known byte size decodes near its bandwidth ceiling on this card,
then inkling's 64 tok/s (21% of the active-expert ceiling) means the inkling CUDA path
is kernel/launch bound, not bandwidth bound -- i.e. there is real headroom that Ollama's
config surface cannot reach.

  python3 dense_control.py [--base URL] [--models a,b] [--reps 5]
"""
import json, os, statistics, sys, time, urllib.request

BASE = "http://172.17.0.17:11434"
# name -> bytes on disk (checkpoint size, which is what decode must read)
MODELS = {
    "qwen3.8:27b-mtp-q4_K_M": 17741872135,   # 27.3B dense Q4_K_M -- HAS AN MTP HEAD, so this
                                             # decodes with speculation and is NOT a bandwidth probe
    "qwen3.8-heretic:64k":    17738321689,   # same 27.3B/Q4_K_M size class, no MTP in the name
    "gpt-oss:20b":            None,           # 20.9B MoE MXFP4 - second control
}
BW_GBS = 845.0
PROMPTS = [
    "Write a Python implementation of an LRU cache with O(1) get and put, with docstrings and tests.",
    "Explain, step by step, how TCP congestion control works, including slow start and fast recovery.",
    "Write a short story (about 600 words) about a lighthouse keeper who finds a message in a bottle.",
]


def log(*a):
    print(time.strftime("%H:%M:%S"), *a, flush=True)


def post(path, body, timeout=3600):
    req = urllib.request.Request(BASE + path, data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read() or b"{}")


def get(path, timeout=15):
    with urllib.request.urlopen(BASE + path, timeout=timeout) as r:
        return json.loads(r.read() or b"{}")


def chat(model, prompt, num_predict=512, think=None, num_ctx=32768):
    body = {"model": model, "messages": [{"role": "user", "content": prompt}], "stream": False,
            "options": {"num_ctx": num_ctx, "num_predict": num_predict, "temperature": 1.0, "seed": 3},
            "keep_alive": "10m"}
    if think is not None:
        body["think"] = think
    r = post("/api/chat", body)
    ed, ec = r.get("eval_duration") or 0, r.get("eval_count") or 0
    return round(ec / (ed / 1e9), 2) if ed else None, ec


def main():
    a = sys.argv[1:]
    def opt(k, d=None):
        return a[a.index(k) + 1] if k in a else d
    global BASE
    BASE = opt("--base", BASE)
    reps = int(opt("--reps", 5))
    names = (opt("--models") or ",".join(MODELS)).split(",")

    log("evicting any loaded model")
    for m in MODELS:
        try:
            post("/api/generate", {"model": m, "keep_alive": 0}, timeout=120)
        except Exception:
            pass
    time.sleep(3)

    rows = []
    for model in names:
        try:
            chat(model, "Say hello.", 16, think=False)   # warm
        except Exception as e:
            log(f"{model}: warm-up failed {e!r}")
            continue
        ps = (get("/api/ps").get("models") or [{}])[0]
        size_vram = ps.get("size_vram")
        decodes = [d for d, _ in (chat(model, PROMPTS[i % len(PROMPTS)], 512) for i in range(reps)) if d]
        med = round(statistics.median(decodes), 2) if decodes else None
        tob = MODELS.get(model)
        ceil = round(BW_GBS / (tob / 1e9), 1) if tob else None
        eff = round(med * tob / 1e9, 1) if (tob and med) else None
        pct = round(100 * med / ceil, 1) if ceil else None
        log(f"{model}: median decode {med} tok/s | vram {round((size_vram or 0)/2**30,2)} GiB"
            + (f" | bytes/token {round(tob/1e9,2)} GB -> ceiling {ceil} tok/s -> {pct}% of ceiling, "
               f"effective {eff} GB/s" if ceil else ""))
        log(f"   samples {decodes}")
        rows.append({"model": model, "median_decode_tok_s": med, "samples": decodes,
                     "bytes_on_disk": tob, "ceiling_tok_s": ceil, "pct_of_ceiling": pct,
                     "effective_gbs": eff, "size_vram_gib": round((size_vram or 0) / 2**30, 2)})
    with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "dense_control.jsonl"), "a") as f:
        for r in rows:
            f.write(json.dumps(r) + "\n")
    print(json.dumps(rows, indent=1))


if __name__ == "__main__":
    main()
