#!/usr/bin/env python3
"""The TTFT price of the num_batch lever, per arm.

num_batch buys context by shrinking the CUDA compute buffer, which scales with batch x context,
so at high context a smaller batch frees GiB. The bill arrives at prefill: fewer tokens per
forward pass means more passes over a long prompt. This measures that bill directly at a 16K
prompt, so the context gain can be weighed against the TTFT loss instead of assumed free.

Note also which fields move: batch affects prefill throughput and the compute buffer, while the
KV cache tracks context and neither of the other two. Reading the loader's own split keeps them
from being conflated.

  python3 prefill_vs_batch.py --ctx 131072 --batches 512,256,128,64
"""
import json, os, re, subprocess, sys, time, urllib.error, urllib.request

BASE = "http://172.17.0.17:11434"
CT = "cherryblossom-ollama-3090-1"
MODELS = (("Q3 :latest", "inkling-2-mini:latest"), ("Q4 q4kx", "inkling-2-mini:q4kx"))


def sh(*a, timeout=300):
    r = subprocess.run(a, capture_output=True, text=True, timeout=timeout)
    return (r.stdout or "") + (r.stderr or "")


def free_mib():
    o = sh("nvidia-smi", "--query-gpu=memory.free", "--format=csv,noheader,nounits").strip()
    return int(o) if o.isdigit() else 0


def other_harness():
    r = subprocess.run(["pgrep", "-af", "bench_suite.py|verify_tag.py|kv_probe.py|thinking_probe.py"],
                       capture_output=True, text=True)
    me = str(os.getpid())
    for line in r.stdout.splitlines():
        pid, _, cmd = line.partition(" ")
        if pid == me:
            continue
        if cmd.strip().startswith(("python3 ", "/usr/bin/python3 ")):
            return True
    return False


def post(path, body, timeout=2400):
    req = urllib.request.Request(BASE + path, data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"HTTP {e.code}: {e.read().decode('utf-8', 'replace')[:160]}") from None


def get(path, timeout=20):
    with urllib.request.urlopen(BASE + path, timeout=timeout) as r:
        return json.loads(r.read() or b"{}")


def unload(model):
    try:
        post("/api/generate", {"model": model, "keep_alive": 0}, timeout=180)
    except Exception:
        pass
    for _ in range(150):
        if not get("/api/ps").get("models"):
            return
        time.sleep(1)


def alloc():
    out = sh("docker", "logs", CT, "--since", "4m", timeout=90)
    kv = [float(x) for x in re.findall(r"CUDA0 KV buffer size =\s*([0-9.]+) MiB", out)]
    return {"compute": _last(out, r"sched_reserve:\s+CUDA0 compute buffer size =\s*([0-9.]+) MiB"),
            "kv_total": sum(kv[-2:]) if kv else None,
            "model_cuda": _last(out, r"CUDA0 model buffer size =\s*([0-9.]+) MiB")}


def _last(t, p):
    m = re.findall(p, t)
    return float(m[-1]) if m else None


def measure(a, ctx, nb, prompt_tokens=16384):
    unload(a["model"])
    t0 = time.time()
    while free_mib() < 21500 and time.time() - t0 < 240:
        time.sleep(2)
    opts = {"num_ctx": ctx, "num_predict": 1, "temperature": 0.0, "seed": 3, "num_batch": nb}
    body = {"model": a["model"], "stream": False, "think": "low", "keep_alive": "10m",
            "messages": [{"role": "user", "content": "word " * prompt_tokens + "\nReply: ok"}],
            "options": opts}
    try:
        r = post("/api/chat", body)
    except RuntimeError as e:
        return {"status": f"FAILED: {e}"}
    pd, pc = r.get("prompt_eval_duration") or 0, r.get("prompt_eval_count") or 0
    line = sh("docker", "exec", CT, "ollama", "ps", timeout=40).strip().splitlines()
    line = line[-1] if len(line) > 1 else ""
    return {"status": "ok", "prompt_tokens": pc,
            "prefill_tok_s": round(pc / (pd / 1e9), 1) if pd else None,
            "ttft_s": round(pd / 1e9, 2) if pd else None,
            "full_gpu": "100% GPU" in line, **alloc()}


def main():
    a = sys.argv[1:]
    def opt(k, d):
        return a[a.index(k) + 1] if k in a else d
    ctx = int(opt("--ctx", "131072"))
    batches = [int(x) for x in opt("--batches", "512,256,128,64").split(",")]

    while other_harness():
        time.sleep(5)

    rows = []
    for label, model in MODELS:
        print(f"== {label}  ({model}) at ctx {ctx} ==")
        print(f"  {'num_batch':>9} {'prefill tok/s':>13} {'TTFT s':>7} {'kv MiB':>8} "
              f"{'compute MiB':>12}  placement")
        for nb in batches:
            r = measure({"label": label, "model": model}, ctx, nb)
            rows.append({"label": label, "model": model, "ctx": ctx, "num_batch": nb, **r})
            if r.get("status") != "ok":
                print(f"  {nb:>9} {'-':>13} {'-':>7} {'-':>8} {'-':>12}  {r['status']}")
                continue
            print(f"  {nb:>9} {str(r['prefill_tok_s']):>13} {str(r['ttft_s']):>7} "
                  f"{str(r['kv_total']):>8} {str(r['compute']):>12}  "
                  f"{'100% GPU' if r['full_gpu'] else 'OFFLOADED'}")
        print()
    unload(MODELS[0][1])
    with open("prefill_vs_batch.json", "a") as f:
        f.write(json.dumps({"ctx": ctx, "rows": rows}) + "\n")


if __name__ == "__main__":
    main()
