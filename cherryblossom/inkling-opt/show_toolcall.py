#!/usr/bin/env python3
"""Print per-task tool-call results for one model, so a failure can be diagnosed
rather than merely scored."""
import json, sys

want = sys.argv[1] if len(sys.argv) > 1 else "inkling-2-mini:q4kx"
for line in open("toolcall_bench.json"):
    line = line.strip()
    if not line:
        continue
    d = json.loads(line)
    for r in d.get("rows", []):
        if r["model"] != want:
            continue
        print(f"  {'PASS' if r['pass'] else 'FAIL'}  {r['task']:<15} {r['detail'][:300]}")
