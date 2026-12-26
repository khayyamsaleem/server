#!/usr/bin/env python3
"""Sweep draft_num_predict (MTP depth) and num_batch on cherryblossom's RTX 3090."""
import json, subprocess, sys, time, urllib.request

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://172.17.0.22:11434"
MODEL = "qwen4:35b-a3b-iq4xs"

CODE_PROMPT = (
    "Write a complete, well-typed Python implementation of an LRU cache using a doubly "
    "linked list and hash map, including get, put, delete, resize, and unit tests. "
    "Output code only."
)
PROSE_PROMPT = (
    "Explain in detail how GPU memory bandwidth, KV cache quantization, FlashAttention, "
    "and multi-token prediction (MTP) interact during LLM inference on an RTX 3090."
)
THINK_PROMPT = (
    "A server has 24576 MiB VRAM. A model uses 19110 MiB for weights and 860 MiB for mmproj. "
    "KV cache uses 14 MiB per 1024 tokens. Compute buffer needs 900 MiB, and NVENC needs 750 MiB free. "
    "What is the maximum context length (multiple of 1024) that fits? Show exact steps."
)
FILLER = (
    "Tool specification block: manages cluster node inspection, container lifecycle, "
    "log retrieval, metric queries, file editing, git workflows, and deployment verification. "
)
SYS_8K = "You are Hermes, an infrastructure assistant.\n" + (FILLER * 260)


def chat(messages, options, think=False, num_predict=400):
    body = {
        "model": MODEL,
        "messages": messages,
        "stream": False,
        "think": think,
        "options": {**options, "num_predict": num_predict, "seed": 42},
    }
    req = urllib.request.Request(
        BASE + "/api/chat",
        data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=600) as r:
        d = json.loads(r.read())
    pe_c, pe_ns = d.get("prompt_eval_count", 0), d.get("prompt_eval_duration", 0)
    ev_c, ev_ns = d.get("eval_count", 0), d.get("eval_duration", 0)
    return {
        "load_s": round(d.get("load_duration", 0) / 1e9, 2),
        "pp_tps": round(pe_c / (pe_ns / 1e9), 1) if pe_ns else 0.0,
        "tg_tps": round(ev_c / (ev_ns / 1e9), 1) if ev_ns else 0.0,
        "pe_c": pe_c,
        "ev_c": ev_c,
    }


def vram_free():
    p = subprocess.run(
        ["nvidia-smi", "--query-gpu=memory.used,memory.free", "--format=csv,noheader,nounits"],
        capture_output=True, text=True,
    )
    u, f = [int(x.strip()) for x in p.stdout.strip().split(",")]
    return u, f


def check_spill():
    p = subprocess.run(
        ["docker", "logs", "--tail", "80", "cherryblossom-ollama-3090-1"],
        capture_output=True, text=True,
    )
    txt = p.stdout + p.stderr
    cuda_buf = [l for l in txt.splitlines() if "CUDA0 model buffer size" in l]
    spec_stat = [l for l in txt.splitlines() if "spec common_specu: statistics" in l]
    return (cuda_buf[-1].strip() if cuda_buf else ""), (spec_stat[-1].strip() if spec_stat else "")


CONFIGS = [
    ("d0_b512",  {"draft_num_predict": 0, "num_batch": 512}),
    ("d1_b512",  {"draft_num_predict": 1, "num_batch": 512}),
    ("d2_b512",  {"draft_num_predict": 2, "num_batch": 512}),
    ("d3_b512",  {"draft_num_predict": 3, "num_batch": 512}),
    ("d4_b512",  {"draft_num_predict": 4, "num_batch": 512}),
    ("d3_b1024", {"draft_num_predict": 3, "num_batch": 1024}),
    ("d3_b2048", {"draft_num_predict": 3, "num_batch": 2048}),
]

results = []
for name, opts in CONFIGS:
    print(f"\n=== CONFIG {name}: {opts} ===", flush=True)
    # Warmup (absorbs load + graph capture)
    w = chat([{"role": "user", "content": "Reply OK."}], opts, think=False, num_predict=16)
    print(f"  warmup: load={w['load_s']}s", flush=True)
    c = chat([{"role": "user", "content": CODE_PROMPT}], opts, think=False, num_predict=512)
    p = chat([{"role": "user", "content": PROSE_PROMPT}], opts, think=False, num_predict=400)
    t = chat([{"role": "user", "content": THINK_PROMPT}], opts, think=True, num_predict=512)
    a = chat([{"role": "system", "content": SYS_8K}, {"role": "user", "content": "List 3 duties briefly."}], opts, think=False, num_predict=128)
    used, free = vram_free()
    cuda_buf, spec_stat = check_spill()
    rec = {
        "name": name, "opts": opts, "load_s": w["load_s"],
        "code_tg": c["tg_tps"], "prose_tg": p["tg_tps"], "think_tg": t["tg_tps"],
        "agent8k_pp": a["pp_tps"], "agent8k_tg": a["tg_tps"],
        "vram_used_mib": used, "vram_free_mib": free,
        "cuda_buf": cuda_buf, "spec_stat": spec_stat,
    }
    results.append(rec)
    print(f"  code={c['tg_tps']:5.1f} t/s | prose={p['tg_tps']:5.1f} t/s | think={t['tg_tps']:5.1f} t/s | "
          f"8k_pp={a['pp_tps']:6.1f} t/s | 8k_tg={a['tg_tps']:5.1f} t/s | VRAM={used}/{used+free} (free {free} MiB)", flush=True)
    if spec_stat:
        print(f"  {spec_stat}", flush=True)

out_path = "/home/khayyam/server/cherryblossom/qwen4-opt/sweep_results.json"
with open(out_path, "w") as f:
    json.dump(results, f, indent=2)
print("\n=== SUMMARY ===")
for r in results:
    avg_tg = round((r["code_tg"] + r["prose_tg"] + r["think_tg"] + r["agent8k_tg"]) / 4, 1)
    print(f"{r['name']:10s} | avg_tg={avg_tg:5.1f} | code={r['code_tg']:5.1f} prose={r['prose_tg']:5.1f} "
          f"think={r['think_tg']:5.1f} 8k_tg={r['agent8k_tg']:5.1f} | 8k_pp={r['agent8k_pp']:6.1f} | free_vram={r['vram_free_mib']} MiB")
