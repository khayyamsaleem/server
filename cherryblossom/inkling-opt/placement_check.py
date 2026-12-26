#!/usr/bin/env python3
"""Placement + prefill check with a REALISTIC prompt.

The earlier context sweeps used a one-line prompt, which does not exercise the prefill working
set -- that is why a tag could report "100% GPU" and then OOM on an 8K-token prompt. This sends
a real prompt so the placement verdict means something.

  python3 placement_check.py --models inkling-2-mini:q4kx,inkling-2-mini:latest --ctx 64000
"""
import json, subprocess, sys, time, urllib.error, urllib.request

BASE = "http://172.17.0.17:11434"
CT = "cherryblossom-ollama-3090-1"


def sh(*a, timeout=300):
    r = subprocess.run(a, capture_output=True, text=True, timeout=timeout)
    return (r.stdout or "") + (r.stderr or "")


def free_mib():
    o = sh("nvidia-smi", "--query-gpu=memory.free", "--format=csv,noheader,nounits").strip()
    return int(o) if o.isdigit() else 0


def post(path, body, timeout=900):
    req = urllib.request.Request(BASE + path, data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"HTTP {e.code}: {e.read().decode('utf-8', 'replace')[:140]}") from None


def unload(model):
    try:
        post("/api/generate", {"model": model, "keep_alive": 0}, timeout=180)
    except Exception:
        pass
    t0 = time.time()
    while time.time() - t0 < 180:
        if free_mib() >= 21500:
            return True
        time.sleep(2)
    return free_mib() >= 21500


def ps_line():
    lines = sh("docker", "exec", CT, "ollama", "ps", timeout=40).strip().splitlines()
    return lines[-1] if len(lines) > 1 else "(none loaded)"


def check(model, ctx, prompt_words=8000, np_=6):
    unload(model)
    body = {"model": model, "stream": False, "think": "low", "keep_alive": "10m",
            "messages": [{"role": "user", "content": "word " * prompt_words + "\nReply ok"}],
            "options": {"num_ctx": ctx, "num_predict": np_, "temperature": 0.0}}
    try:
        r = post("/api/chat", body)
    except RuntimeError as e:
        return {"status": str(e)}
    pd, pc = r.get("prompt_eval_duration") or 0, r.get("prompt_eval_count") or 0
    line = ps_line()
    return {"status": "ok", "prompt_tokens": pc,
            "prefill_tok_s": round(pc / (pd / 1e9), 1) if pd else None,
            "ttft_s": round(pd / 1e9, 2) if pd else None,
            "placement": line, "full_gpu": "100% GPU" in line}


def main():
    a = sys.argv[1:]
    def opt(k, d):
        return a[a.index(k) + 1] if k in a else d
    models = opt("--models", "inkling-2-mini:q4kx,inkling-2-mini:latest").split(",")
    ctx = int(opt("--ctx", "64000"))
    words = int(opt("--words", "8000"))
    rows = []
    print(f"{'model':<26}{'prefill tok/s':>14}{'TTFT s':>8}  placement")
    for m in models:
        r = check(m, ctx, prompt_words=words)
        rows.append({"model": m, "ctx": ctx, **r})
        if r.get("status") != "ok":
            print(f"{m:<26}{'-':>14}{'-':>8}  {r['status']}")
            continue
        print(f"{m:<26}{str(r['prefill_tok_s']):>14}{str(r['ttft_s']):>8}  {r['placement']}")
    unload(models[0])
    with open("placement_check.json", "a") as f:
        f.write(json.dumps({"ctx": ctx, "rows": rows}) + "\n")


if __name__ == "__main__":
    main()
