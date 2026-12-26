#!/usr/bin/env python3
"""Is inkling's decode bandwidth-bound or launch/compute-bound?

No clean dense control exists on this host (every qwen3.8 carries an
nextN/MTP head and speculates), so measure utilisation instead: a
memory-bandwidth-bound decode pins utilization.memory near 100% and draws
250-330 W; a launch/kernel-bound decode leaves memory idle while the SMs
churn. Sample both while decoding.

  python3 decode_probe.py [--ctx 64000] [--np 800]
"""
import json, statistics, subprocess, sys, threading, time, urllib.request

BASE, MODEL = "http://172.17.0.17:11434", "inkling-2-mini:latest"
Q = "Write a detailed technical explanation of how B+ tree splits and merges work, with pseudocode."


def post(path, body, timeout=3600):
    req = urllib.request.Request(BASE + path, data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read() or b"{}")


def sample():
    q = "utilization.gpu,utilization.memory,clocks.sm,power.draw,temperature.gpu"
    o = subprocess.run(["nvidia-smi", f"--query-gpu={q}", "--format=csv,noheader,nounits"],
                       capture_output=True, text=True, timeout=10).stdout.strip()
    return [float(x.strip()) for x in o.split(",")]


def main():
    a = sys.argv[1:]
    def opt(k, d):
        return int(a[a.index(k) + 1]) if k in a else d
    ctx, np_ = opt("--ctx", 64000), opt("--np", 800)

    post("/api/generate", {"model": MODEL, "keep_alive": 0}); time.sleep(3)
    rows, stop = [], threading.Event()

    def worker():
        while not stop.wait(0.5):
            try:
                rows.append(sample())
            except Exception:
                pass

    t = threading.Thread(target=worker, daemon=True)
    t.start()
    r = post("/api/chat", {"model": MODEL, "stream": False, "think": "low",
                           "messages": [{"role": "user", "content": Q}],
                           "options": {"num_ctx": ctx, "num_predict": np_, "temperature": 1.0, "seed": 4},
                           "keep_alive": "15m"})
    stop.set(); t.join(timeout=2)
    ed, ec = r.get("eval_duration") or 0, r.get("eval_count") or 0
    dec = round(ec / (ed / 1e9), 2) if ed else None

    # drop the first samples (load + prefill) and keep the decode tail
    tail = rows[len(rows) // 3:] or rows
    def stat(i, f=statistics.median):
        return round(f([x[i] for x in tail]), 1) if tail else None
    out = {"num_ctx": ctx, "decode_tok_s": dec, "eval_tokens": ec, "samples": len(tail),
           "gpu_util_med": stat(0), "mem_util_med": stat(1), "sm_mhz_med": stat(2),
           "power_w_med": stat(3), "temp_c_med": stat(4),
           "gpu_util_max": stat(0, max), "mem_util_max": stat(1, max), "power_w_max": stat(3, max)}
    print(json.dumps(out, indent=1))
    with open("decode_probe.jsonl", "a") as f:
        f.write(json.dumps(out) + "\n")


if __name__ == "__main__":
    main()
