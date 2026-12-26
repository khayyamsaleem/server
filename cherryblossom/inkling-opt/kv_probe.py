#!/usr/bin/env python3
"""Compare Ollama KV-cache types on Ampere, and the compute-buffer/batch trade, without
touching the running deployment.

Why: llama.cpp's fast paths for quantized KV are gated on cc >= 89 and absent on sm_86, and
the vector attention kernel gives every Q head its own block, so a GQA model re-reads and
re-dequantizes the same KV head G times per step. That makes the KV type a live question on
this card rather than a storage-only choice -- q8_0 may cost ~1.9x the bytes of q4_0 on the
same kernel.

Each variant gets a throwaway container on the existing models volume; the production
container is never modified, and every container this script starts is removed at the end.

  python3 kv_probe.py --phase kv      # q8_0 vs q4_0 vs f16
  python3 kv_probe.py --phase batch   # num_batch sweep at the current KV type
"""
import json, os, re, subprocess, sys, time, urllib.error, urllib.request

IMAGE = "ollama/ollama:0.40.19"
VOLUME = "open-claw_ollama-data"
NETWORK = "cherryblossom_default"
PROD = "cherryblossom-ollama-3090-1"
PROD_URL = "http://172.17.0.17:11434"
BASE_ENV = {
    "OLLAMA_MODELS": "/ollama-models/models",
    "OLLAMA_FLASH_ATTENTION": "1",
    "OLLAMA_NUM_PARALLEL": "1",
    "OLLAMA_MAX_LOADED_MODELS": "1",
    "OLLAMA_KEEP_ALIVE": "5m",
    "OLLAMA_NUM_GPU": "999",
    "LLAMA_ARG_FIT_TARGET": "512",
    "OLLAMA_CONTEXT_LENGTH": "131072",
}
MODEL = "inkling-2-mini:latest"


def sh(*a, timeout=300, check=False):
    r = subprocess.run(a, capture_output=True, text=True, timeout=timeout)
    if check and r.returncode:
        raise RuntimeError(f"{' '.join(a)} -> {r.returncode}: {r.stderr[-300:]}")
    return (r.stdout or "") + (r.stderr or "")


def free_mib():
    o = sh("nvidia-smi", "--query-gpu=memory.free", "--format=csv,noheader,nounits").strip()
    return int(o) if o.isdigit() else 0


def busy_harness():
    # pgrep, not a shell: `bash -lc` is a login shell, so the host's colored MOTD banner
    # lands in captured stdout and breaks any attempt to parse the result.
    r = subprocess.run(["pgrep", "-f", "bench_suite.py|verify_tag.py"],
                       capture_output=True, text=True)
    return r.returncode == 0


def harness_free(max_s=2700):
    """Wait for OTHER harnesses only, and never on free VRAM here: our own model is resident,
    so free memory can never reach the threshold until we have asked for the unload -- waiting
    on it first is a deadlock by construction."""
    t0 = time.time()
    while time.time() - t0 < max_s:
        if not busy_harness():
            return True
        time.sleep(5)
    return False


def vram_free(need=21500, max_s=300):
    """After requesting an unload, wait for the allocator to actually hand the memory back."""
    t0 = time.time()
    while time.time() - t0 < max_s:
        if free_mib() >= need:
            return True
        time.sleep(2)
    return False


def post(url, path, body, timeout=3600):
    req = urllib.request.Request(url + path, data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"HTTP {e.code}: {e.read().decode('utf-8', 'replace')[:180]}") from None


def get(url, path, timeout=20):
    with urllib.request.urlopen(url + path, timeout=timeout) as r:
        return json.loads(r.read() or b"{}")


# ---------------------------------------------------------------- containers

def start(kv, tag):
    name = f"inkling-kvprobe-{tag}"
    sh("docker", "rm", "-f", name)
    args = ["docker", "run", "-d", "--name", name, "--gpus", "device=0",
            "--network", NETWORK, "-v", f"{VOLUME}:/ollama-models",
            "-e", f"OLLAMA_KV_CACHE_TYPE={kv}"]
    for k, v in BASE_ENV.items():
        args += ["-e", f"{k}={v}"]
    args += [IMAGE]
    sh(*args, check=True)
    for _ in range(90):
        ip = sh("docker", "inspect", "-f",
                "{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}", name).strip()
        if ip:
            try:
                get(f"http://{ip}:11434", "/api/tags", timeout=5)
                return name, f"http://{ip}:11434"
            except Exception:
                pass
        time.sleep(1)
    raise RuntimeError(f"{name} never became ready")


def stop(name):
    sh("docker", "rm", "-f", name)


def alloc(name):
    """Authoritative allocation straight from the loader, not from /api/ps."""
    out = sh("docker", "logs", name, "--since", "5m", timeout=90)
    pats = {"model_cuda": r"CUDA0 model buffer size =\s*([0-9.]+) MiB",
            "cpu_mapped": r"CPU_Mapped model buffer size =\s*([0-9.]+) MiB",
            "kv_cuda": r"CUDA0 KV buffer size =\s*([0-9.]+) MiB",
            "compute": r"sched_reserve:\s+CUDA0 compute buffer size =\s*([0-9.]+) MiB"}
    got = {}
    for k, p in pats.items():
        m = re.findall(p, out)
        if m:
            got[k] = float(m[-1]) if k != "kv_cuda" else sum(float(x) for x in m[-2:]) if len(m) > 1 else float(m[-1])
    return got


# ---------------------------------------------------------------- measurement

def unload(url, model=MODEL):
    try:
        post(url, "/api/generate", {"model": model, "keep_alive": 0}, timeout=180)
    except Exception:
        pass
    for _ in range(120):
        if not get(url, "/api/ps").get("models"):
            break
        time.sleep(1)


def sample(url, ctx, np_=220, nb=None, prefill=None):
    """One decode sample at `ctx`; optionally one prefill sample of `prefill` tokens."""
    opts = {"num_ctx": ctx, "num_predict": np_, "temperature": 0.0, "seed": 3}
    if nb:
        opts["num_batch"] = nb
    r = post(url, "/api/chat", {"model": MODEL, "stream": False, "think": "low",
                                "messages": [{"role": "user", "content": "Count from 1 to 60."}],
                                "options": opts, "keep_alive": "10m"})
    ed, ec = r.get("eval_duration") or 0, r.get("eval_count") or 0
    out = {"decode_tok_s": round(ec / (ed / 1e9), 2) if ed else None, "tokens": ec}
    if prefill:
        body = {"model": MODEL, "stream": False, "think": "low", "keep_alive": "10m",
                "options": {"num_ctx": ctx, "num_predict": 1, "temperature": 0.0, "seed": 3},
                "messages": [{"role": "user", "content": "word " * prefill + "\nReply: ok"}]}
        r2 = post(url, "/api/chat", body)
        pd, pc = r2.get("prompt_eval_duration") or 0, r2.get("prompt_eval_count") or 0
        out["prefill_tok_s"] = round(pc / (pd / 1e9), 1) if pd else None
        out["prefill_tokens"] = pc
    ps = (get(url, "/api/ps").get("models") or [{}])[0]
    out["size_vram_gib"] = round((ps.get("size_vram") or 0) / 2**30, 2)
    return out


def probe(name, url, ctxs, nb=None, prefill=None):
    rows = []
    for ctx in ctxs:
        # Wait for the card BEFORE unloading: an unload issued while another harness is
        # mid-request yanks the model out from under it.
        if not harness_free():
            rows.append({"ctx": ctx, "status": "another harness never finished"})
            print(f"    ctx={ctx}  SKIP (harness busy)")
            continue
        unload(url)
        if not vram_free():
            rows.append({"ctx": ctx, "status": "vram never returned after unload"})
            print(f"    ctx={ctx}  SKIP (vram not released)")
            continue
        try:
            row = sample(url, ctx, nb=nb, prefill=prefill)
            a = alloc(name)
            row.update({"ctx": ctx, "status": "ok", **a})
            print(f"    ctx={ctx:>6}  decode={row['decode_tok_s']:>6}  "
                  f"vram={row['size_vram_gib']:>5} GiB  kv={a.get('kv_cuda')} MiB  "
                  f"compute={a.get('compute')} MiB  "
                  + (f"prefill16K={row.get('prefill_tok_s')}" if prefill else ""))
        except RuntimeError as e:
            row = {"ctx": ctx, "status": f"FAILED: {e}"}
            print(f"    ctx={ctx:>6}  FAILED  {e}")
        rows.append(row)
    return rows


def main():
    a = sys.argv[1:]
    def opt(k, d):
        return a[a.index(k) + 1] if k in a else d
    phase = opt("--phase", "kv")
    ctxs = [int(x) for x in opt("--ctxs", "76000,114688,131072").split(",")]
    results = []

    if phase == "kv":
        probe(PROD, PROD_URL, [76000], prefill=16384)  # reference point, production container
        print(f"  production (OLLAMA_KV_CACHE_TYPE=q8_0) reference done")
        for kv, tag in (("q4_0", "q40"), ("f16", "f16")):
            print(f"  -- throwaway container: KV={kv} --")
            name = url = None
            try:
                name, url = start(kv, tag)
                rows = probe(name, url, ctxs, prefill=16384 if kv == "q4_0" else None)
                results.append({"kv": kv, "rows": rows})
            except Exception as e:
                print(f"    container failed: {e}")
                results.append({"kv": kv, "error": str(e)})
            finally:
                if name:
                    unload(url)
                    stop(name)
                    print(f"    removed {name}")

    elif phase == "batch":
        for nb in [int(x) for x in opt("--batches", "2048,512,128").split(",")]:
            print(f"  -- num_batch={nb} (production container, per-request option) --")
            rows = probe("prod", PROD_URL, [int(opt("--ctx", "76000"))], nb=nb)
            results.append({"num_batch": nb, "rows": rows})

    with open(f"kv_probe_{phase}.json", "a") as f:
        f.write(json.dumps({"phase": phase, "results": results}) + "\n")
    left = [l.strip() for l in sh("docker", "ps", "-a", "--format", "{{.Names}}").splitlines()
            if "inkling-kvprobe" in l]
    print("leftover probe containers:", left or "none")


if __name__ == "__main__":
    main()
