#!/usr/bin/env python3
"""Print the decode measurements on record, oldest first, so a before/after claim can be
checked against the artefacts instead of memory."""
import glob, json, os, sys

WANT = ("model", "num_ctx", "ctx", "decode_tok_s", "median_decode_tok_s", "samples",
        "prefill_16k_tok_s", "prefill_tok_s", "size_vram_gib", "status", "tok_s",
        "pct_of_ceiling", "effective_gbs", "bytes_on_disk", "ts", "timestamp")


def rows(o):
    if isinstance(o, dict):
        if any(k in o for k in ("decode_tok_s", "median_decode_tok_s", "tok_s")):
            yield o
        for v in o.values():
            yield from rows(v)
    elif isinstance(o, list):
        for v in o:
            yield from rows(v)


for path in sorted(glob.glob("*.jsonl")) + sorted(glob.glob("*.json")):
    if os.path.basename(path).startswith("kv_probe"):
        continue
    try:
        txt = open(path).read().strip()
    except Exception as e:
        print(f"{path}: unreadable ({e})")
        continue
    if not txt:
        continue
    print(f"=== {path} ({os.path.getsize(path)} B) ===")
    objs = []
    for line in txt.splitlines():
        try:
            objs.append(json.loads(line))
        except Exception:
            pass
    if not objs and txt.startswith(("{", "[")):
        try:
            objs = [json.loads(txt)]
        except Exception:
            pass
    for o in objs:
        for r in rows(o):
            keep = {k: r[k] for k in WANT if k in r and r[k] is not None}
            if keep:
                print("  ", json.dumps(keep, default=str)[:220])
    print()

# summary of the suite file
try:
    d = json.load(open("suite_low-ctx76000.json"))

    def summarize(o):
        if isinstance(o, dict):
            for k, v in o.items():
                if k in ("code", "vision", "longctx", "longhorizon"):
                    print(f"  [{k}]")
                    for kk, vv in (v.items() if isinstance(v, dict) else []):
                        if any(s in kk for s in ("pass", "tok_s", "count", "hit", "wall", "rate", "total")):
                            print(f"      {kk} = {vv}")
                else:
                    summarize(v)
    print("=== suite_low-ctx76000.json summary ===")
    summarize(d)
except Exception as e:
    print("suite summary failed:", e)
