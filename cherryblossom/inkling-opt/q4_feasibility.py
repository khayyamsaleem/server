#!/usr/bin/env python3
"""Can the Q4_K_XL arm run at 100% GPU, and does num_batch buy the room?

The loader's own allocation split is the measurement: model / KV / compute. At Q3 the compute
buffer measured ~7.4 GiB -- larger than the entire KV cache -- and it is sized by the BATCH, not
the context. With 16.4 GiB of Q4 weights that buffer is what makes the arm unplaceable, so the
question is whether shrinking the batch shrinks it.

  python3 q4_feasibility.py --phase batch    # does num_batch move the compute buffer?
  python3 q4_feasibility.py --phase ctx      # how much context fits once it does?
"""
import json, os, re, subprocess, sys, time, urllib.error, urllib.request

BASE = "http://172.17.0.17:11434"
CT = "cherryblossom-ollama-3090-1"


def sh(*a, timeout=300):
    r = subprocess.run(a, capture_output=True, text=True, timeout=timeout)
    return (r.stdout or "") + (r.stderr or "")


def free_mib():
    o = sh("nvidia-smi", "--query-gpu=memory.free", "--format=csv,noheader,nounits").strip()
    return int(o) if o.isdigit() else 0


def other_harness_running():
    """Interpreter-anchored: a wrapper shell running a chain carries every script name in its
    own command line, so a bare name match would see the wrapper and wait on itself forever."""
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


def harness_free(max_s=2700):
    t0 = time.time()
    while time.time() - t0 < max_s:
        if not other_harness_running():
            return True
        time.sleep(5)
    return False


def vram_free(need=21500, max_s=240):
    t0 = time.time()
    while time.time() - t0 < max_s:
        if free_mib() >= need:
            return True
        time.sleep(2)
    return False


def post(path, body, timeout=1800):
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
    got = {
        "model_cuda": _last(out, r"CUDA0 model buffer size =\s*([0-9.]+) MiB"),
        "cpu_mapped": _last(out, r"CPU_Mapped model buffer size =\s*([0-9.]+) MiB"),
        "compute": _last(out, r"sched_reserve:\s+CUDA0 compute buffer size =\s*([0-9.]+) MiB"),
        "kv_total": sum(kv[-2:]) if kv else None,
    }
    return got


def _last(text, pat):
    m = re.findall(pat, text)
    return float(m[-1]) if m else None


def ps_info():
    m = (get("/api/ps").get("models") or [{}])[0]
    return {"vram_gib": round((m.get("size_vram") or 0) / 2**30, 2),
            "context_length": m.get("context_length"),
            "size_gib": round((m.get("size") or 0) / 2**30, 2)}


def ps_line():
    o = sh("docker", "exec", CT, "ollama", "ps", timeout=40).strip().splitlines()
    return o[-1] if len(o) > 1 else "(none loaded)"


def run(model, ctx, nb=None, np_=160):
    """Load at (ctx, num_batch) and read back the loader's split. Returns placement verdict."""
    unload(model)
    if not vram_free():
        return {"status": "vram never returned"}
    opts = {"num_ctx": ctx, "num_predict": np_, "temperature": 0.0, "seed": 3}
    if nb:
        opts["num_batch"] = nb
    t0 = time.time()
    try:
        r = post("/api/chat", {"model": model, "stream": False, "think": "low", "keep_alive": "10m",
                               "messages": [{"role": "user", "content": "Count from 1 to 30."}],
                               "options": opts})
    except RuntimeError as e:
        return {"status": f"FAILED: {e}"}
    ed, ec = r.get("eval_duration") or 0, r.get("eval_count") or 0
    line = ps_line()
    a = alloc()
    return {"status": "ok", "load_s": round(time.time() - t0, 1),
            "decode_tok_s": round(ec / (ed / 1e9), 2) if ed else None,
            "full_gpu": "100% GPU" in line, "ps": line, **ps_info(), **a}


def main():
    a = sys.argv[1:]
    def opt(k, d):
        return a[a.index(k) + 1] if k in a else d
    phase = opt("--phase", "batch")
    model = opt("--model", "inkling-2-mini:q4kx")

    if not harness_free():
        print("another harness never finished; aborting"); sys.exit(1)

    rows = []
    if phase == "batch":
        print(f"== does num_batch move the compute buffer? ({model}, ctx 8192) ==")
        print(f"  {'num_batch':>9} {'decode':>7} {'vram GiB':>9} {'model MiB':>10} "
              f"{'kv MiB':>8} {'compute MiB':>12} {'cpuMapped':>10}  placement")
        for nb in (None, 1024, 512, 256, 128, 32):
            r = run(model, 8192, nb)
            rows.append({"num_batch": nb, **r})
            if r.get("status") != "ok":
                print(f"  {str(nb):>9} {'-':>7} {'-':>9} {'-':>10} {'-':>8} {'-':>12} {'-':>10}  {r['status']}")
                continue
            print(f"  {str(nb):>9} {str(r['decode_tok_s']):>7} {r['vram_gib']:>9} "
                  f"{str(r['model_cuda']):>10} {str(r['kv_total']):>8} {str(r['compute']):>12} "
                  f"{str(r['cpu_mapped']):>10}  {'100% GPU' if r['full_gpu'] else 'OFFLOADED'}")
    else:
        best = int(opt("--num-batch", "128"))
        ctxs = [int(x) for x in opt("--ctxs", "8192,32768,65536,100000").split(",")]
        print(f"== how much context fits at num_batch {best}? ({model}) ==")
        print(f"  {'ctx':>8} {'decode':>7} {'vram GiB':>9} {'model MiB':>10} {'kv MiB':>8} "
              f"{'compute MiB':>12} {'cpuMapped':>10}  placement")
        for ctx in ctxs:
            r = run(model, ctx, best)
            rows.append({"ctx": ctx, "num_batch": best, **r})
            if r.get("status") != "ok":
                print(f"  {ctx:>8} {'-':>7} {'-':>9} {'-':>10} {'-':>8} {'-':>12} {'-':>10}  {r['status']}")
                continue
            print(f"  {ctx:>8} {str(r['decode_tok_s']):>7} {r['vram_gib']:>9} "
                  f"{str(r['model_cuda']):>10} {str(r['kv_total']):>8} {str(r['compute']):>12} "
                  f"{str(r['cpu_mapped']):>10}  {'100% GPU' if r['full_gpu'] else 'OFFLOADED'}")

    unload(model)
    with open(f"q4_feasibility_{phase}.json", "a") as f:
        f.write(json.dumps({"phase": phase, "model": model, "rows": rows}) + "\n")


if __name__ == "__main__":
    main()
