#!/usr/bin/env python3
"""Dump recorded benchmark results so an explanation cites artefacts, not recollection."""
import json, os

def rows(path):
    try:
        txt = open(path).read().strip()
    except Exception:
        return None
    if not txt:
        return None
    out = []
    for line in txt.splitlines():
        try:
            out.append(json.loads(line))
        except Exception:
            pass
    return out or None


def show(path, fn):
    print(f"=== {path} ===")
    d = rows(path)
    if d is None:
        print("  (missing or empty)\n")
        return
    for o in d:
        fn(o)
    print()


def suite(o):
    def walk(x, p=""):
        if isinstance(x, dict):
            for k, v in x.items():
                if isinstance(v, (dict, list)):
                    walk(v, f"{p}.{k}" if p else k)
                elif k in ("pass", "passed", "total", "hit", "needles", "prompt_tokens",
                           "wall_s", "length", "task", "want", "got", "moves", "avg_tok_s",
                           "tok_s", "avg_tokens"):
                    print(f"  {p}.{k} = {v}")
    walk(o)


def gates(o):
    print(f"  {o.get('model')} @ ctx {o.get('ctx')}: ok={o.get('ok')}")
    for name, ok in (o.get("gates") or []):
        print(f"     {'PASS' if ok else 'FAIL'}  {name}")


def tcb(o):
    tally = {}
    for r in o.get("rows", []):
        if r["task"] == "__TOTAL__":
            tally[r["model"]] = r["pass"]
    if tally:
        print(f"  ctx {o.get('ctx')}: {tally}")


def pl(o):
    for r in o.get("rows", []):
        print(f"  {r.get('model'):<24} prefill={r.get('prefill_tok_s')} TTFT={r.get('ttft_s')} "
              f"full_gpu={r.get('full_gpu')} status={r.get('status')}")


def feas(o):
    print(f"  phase={o.get('phase')} model={o.get('model')}")
    for r in o.get("rows", []):
        print(f"   ctx={r.get('ctx')} batch={r.get('num_batch')} decode={r.get('decode_tok_s')} "
              f"vram={r.get('vram_gib')} model_cuda={r.get('model_cuda')} kv={r.get('kv_total')} "
              f"compute={r.get('compute')} full_gpu={r.get('full_gpu')} {r.get('status','')}")


show("suite_low-ctx76000.json", suite)
show("verify_tag.jsonl", gates)
show("toolcall_bench.json", tcb)
show("placement_check.json", pl)
show("q4_feasibility_batch.json", feas)
show("q4_feasibility_ctx.json", feas)
show("prefill_vs_batch.json", feas)
