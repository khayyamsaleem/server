#!/usr/bin/env python3
"""Context-scaling sweep for the Inkling Ollama deployment.

Drives num_ctx entirely through per-request options -- no container or Modelfile change.
For each context: reload, read the real VRAM footprint from /api/ps, measure decode,
prefill at a fixed 16K for comparability, and needle retrieval at a depth inside the window.

  python3 ctx_sweep.py [--base URL] [--model M] [--ctx 8192,32768,...] [--cap-gib 22.5]
"""
import json, os, random, string, subprocess, sys, time, urllib.error, urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
BASE = "http://172.17.0.17:11434"
MODEL = "inkling-2-mini:latest"
WORDS = ("river stone paper cloud engine garden silver market winter orange signal harbor violet "
         "candle forest mirror thunder copper meadow lantern").split()


def log(*a):
    print(time.strftime("%H:%M:%S"), *a, flush=True)


def post(path, body, timeout=7200):
    req = urllib.request.Request(BASE + path, data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read() or b"{}")


def get(path, timeout=15):
    with urllib.request.urlopen(BASE + path, timeout=timeout) as r:
        return json.loads(r.read() or b"{}")


def ollama_ps():
    """The CLI reports the CPU/GPU split, which /api/ps does not."""
    try:
        o = subprocess.run(["docker", "exec", "cherryblossom-ollama-3090-1", "ollama", "ps"],
                           capture_output=True, text=True, timeout=30).stdout.strip().splitlines()
        return o[-1] if len(o) > 1 else ""
    except Exception as e:
        return f"(ps failed: {e})"


def gpu(q):
    try:
        o = subprocess.run(["nvidia-smi", f"--query-gpu={q}", "--format=csv,noheader,nounits"],
                           capture_output=True, text=True, timeout=10).stdout.strip()
        return [x.strip() for x in o.split(",")]
    except Exception:
        return []


def gpu_used_gib():
    try:
        o = subprocess.run(["nvidia-smi", "--query-compute-apps=used_memory",
                            "--format=csv,noheader,nounits"], capture_output=True, text=True, timeout=10).stdout
        return sum(int(x) for x in o.split() if x.strip().isdigit()) / 1024
    except Exception:
        return 0.0


def other_gpu_jobs():
    try:
        o = subprocess.run(["nvidia-smi", "--query-compute-apps=pid,process_name",
                            "--format=csv,noheader"], capture_output=True, text=True, timeout=10).stdout
        return [l for l in o.strip().splitlines() if l.strip() and "ollama" not in l]
    except Exception:
        return []


def unload():
    """Unload, then wait for the VRAM to ACTUALLY come back before the next load.

    /api/ps going empty is not enough: the 20 GB instance releases a beat later, and a
    load that starts in that window fails with HTTP 500 that looks like a capacity limit.
    """
    try:
        post("/api/generate", {"model": MODEL, "keep_alive": 0}, timeout=180)
    except Exception:
        pass
    for _ in range(120):
        if not get("/api/ps").get("models"):
            break
        time.sleep(1)
    # Idle free VRAM on this host is ~22.3 GiB (desktop holds ~1.4 GiB). A 20 GiB
    # instance releasing shows up as free climbing back toward 21000 MiB.
    for _ in range(90):
        if gpu_free_mib() >= 21000:
            return
        time.sleep(1)


def gpu_free_mib():
    try:
        return int(float(gpu("memory.free")[0]))
    except Exception:
        return 0


def doc(tokens, seed, needles=3):
    rng = random.Random(seed)
    n = int(tokens / 1.35)
    w = [rng.choice(WORDS) for _ in range(n)]
    codes = ["".join(rng.choices(string.ascii_uppercase + string.digits, k=8)) for _ in range(needles)]
    for i, c in enumerate(codes):
        w.insert(int(n * (i + 1) / (needles + 1)), f". The secret code number {i + 1} is {c}. ")
    return f"[doc {seed}-{time.time_ns()}] " + " ".join(w) + \
        "\n\nList every secret code number and its value that appears above. Answer only with the codes.", codes


def chat(prompt, num_ctx, num_predict, temperature=0.0, images=None, think="none", timeout=7200):
    msg = {"role": "user", "content": prompt}
    if images:
        msg["images"] = images
    body = {"model": MODEL, "messages": [msg], "stream": False,
            "options": {"num_ctx": num_ctx, "num_predict": num_predict,
                        "temperature": temperature, "seed": 11},
            "think": think, "keep_alive": "30m"}
    t0 = time.monotonic()
    r = post("/api/chat", body, timeout=timeout)
    wall = time.monotonic() - t0
    m = r.get("message") or {}
    pc, pd = r.get("prompt_eval_count") or 0, r.get("prompt_eval_duration") or 0
    ec, ed = r.get("eval_count") or 0, r.get("eval_duration") or 0
    return {"wall": round(wall, 1), "load_s": round((r.get("load_duration") or 0) / 1e9, 1),
            "prompt_tokens": pc, "ttft_s": round(((r.get("load_duration") or 0) + pd) / 1e9, 2),
            "prefill_tok_s": round(pc / (pd / 1e9), 1) if pd else None,
            "completion_tokens": ec, "decode_tok_s": round(ec / (ed / 1e9), 2) if ed else None,
            "content": (m.get("content") or ""), "thinking": (m.get("thinking") or ""),
            "done_reason": r.get("done_reason")}


def main():
    a = sys.argv[1:]
    def opt(k, d=None):
        return a[a.index(k) + 1] if k in a else d
    global BASE, MODEL
    BASE = opt("--base", BASE)
    MODEL = opt("--model", MODEL)
    ctxs = [int(x) for x in (opt("--ctx", "8192,32768,64000,131072,262144,524288,1048576")).split(",")]
    cap = float(opt("--cap-gib", 22.5))

    jobs = other_gpu_jobs()
    if jobs:
        log("WARNING other GPU processes:", jobs)
    log("free VRAM before:", gpu("memory.free"), "MiB")

    rows = []
    for ctx in ctxs:
        log(f"===== num_ctx = {ctx} =====")
        unload()
        log(f"  free VRAM before load: {gpu_free_mib()} MiB")
        try:
            # short decode first: this allocates the KV for `ctx`
            r = chat("Write a haiku about the sea.", ctx, 128)
        except urllib.error.HTTPError as e:
            body = e.read().decode("utf-8", "replace")[:400]
            log(f"  ctx={ctx} FAILED to load: HTTP {e.code} {body}")
            rows.append({"ctx": ctx, "error": f"HTTP {e.code}: {body}",
                         "free_vram_mib": gpu_free_mib()})
            with open(os.path.join(HERE, "ctx_sweep.jsonl"), "a") as f:
                f.write(json.dumps(rows[-1]) + "\n")
            continue
        except Exception as e:
            log(f"  ctx={ctx} FAILED to load: {e!r}")
            rows.append({"ctx": ctx, "error": repr(e), "free_vram_mib": gpu_free_mib()})
            with open(os.path.join(HERE, "ctx_sweep.jsonl"), "a") as f:
                f.write(json.dumps(rows[-1]) + "\n")
            continue
        ps = get("/api/ps").get("models") or [{}]
        used = ps[0].get("size_vram")
        used_gib = round((used or 0) / 2**30, 2)
        psline = ollama_ps()
        log(f"  size_vram={used_gib} GiB  load={r['load_s']}s  decode={r['decode_tok_s']} tok/s")
        log(f"  ollama ps: {psline}")
        if used_gib > cap:
            log(f"  exceeds cap {cap} GiB; stopping")
            rows.append({"ctx": ctx, "size_vram_gib": used_gib, "capped": True})
            break

        pre = chat("Summarise this in one sentence: " + " ".join(WORDS * 40), ctx, 32, temperature=0.0)
        if opt("--quick"):
            sm, mem, pwr, util = (gpu("clocks.sm,clocks.mem,power.draw,utilization.gpu") + ["", "", "", ""])[:4]
            log(f"  prefill(16K)={pre['prefill_tok_s']} tok/s | sm {sm} MHz, {pwr} W (quick: needle skipped)")
            rows.append({"ctx": ctx, "size_vram_gib": used_gib, "load_s": r["load_s"],
                         "decode_tok_s": r["decode_tok_s"], "prefill_16k_tok_s": pre["prefill_tok_s"],
                         "ollama_ps": psline, "sm_mhz": sm, "power_w": pwr, "util_pct": util})
            with open(os.path.join(HERE, "ctx_sweep.jsonl"), "a") as f:
                f.write(json.dumps(rows[-1]) + "\n")
            continue
        dep = min(ctx // 2, int(opt("--needle-cap", 65536)))
        d, codes = doc(dep, seed=ctx)
        nr = chat(d, ctx, 400, temperature=0.0)
        hit = sum(c in nr["content"] + nr["thinking"] for c in codes)
        sm, mem, pwr, util = (gpu("clocks.sm,clocks.mem,power.draw,utilization.gpu") + ["", "", "", ""])[:4]
        log(f"  prefill(16K)={pre['prefill_tok_s']} tok/s | needle depth ~{dep}: {hit}/{len(codes)} "
            f"(prompt {nr['prompt_tokens']} tok, ttft {nr['ttft_s']}s) | sm {sm} MHz, {pwr} W")
        rows.append({"ctx": ctx, "size_vram_gib": used_gib, "load_s": r["load_s"],
                     "decode_tok_s": r["decode_tok_s"], "prefill_16k_tok_s": pre["prefill_tok_s"],
                     "ollama_ps": psline,
                     "needle_depth": dep, "needle_hit": f"{hit}/{len(codes)}",
                     "needle_prompt_tokens": nr["prompt_tokens"], "needle_ttft_s": nr["ttft_s"],
                     "needle_prefill_tok_s": nr["prefill_tok_s"],
                     "sm_mhz": sm, "power_w": pwr, "util_pct": util})
        with open(os.path.join(HERE, "ctx_sweep.jsonl"), "a") as f:
            f.write(json.dumps(rows[-1]) + "\n")

    log("---- summary ----")
    print(f"{'ctx':>9} {'VRAM GiB':>9} {'free MiB':>9} {'load s':>7} {'decode':>8} {'prefill16K':>11} {'needle':>8} {'status':>10}")
    for r in rows:
        if r.get("error") or r.get("capped"):
            print(f"{r['ctx']:>9} {str(r.get('size_vram_gib', '-')):>9} {str(r.get('free_vram_mib', '-')):>9} "
                  f"{'-':>7} {'-':>8} {'-':>11} {'-':>8} "
                  f"{'FAILED' if r.get('error') else 'CAPPED':>10}")
            continue
        print(f"{r['ctx']:>9} {r.get('size_vram_gib', '-'):>9} {str(r.get('free_vram_mib', '-')):>9} "
              f"{r.get('load_s', '-'):>7} {str(r.get('decode_tok_s', '-')):>8} "
              f"{str(r.get('prefill_16k_tok_s', '-')):>11} {str(r.get('needle_hit', '-')):>8} {'ok':>10}")
    unload()


if __name__ == "__main__":
    main()
