#!/usr/bin/env python3
"""Decompose the agent's actual request payload, because a 5s budget is meaningless until you
know what the prompt costs.

A local model must PREFILL the entire prompt before emitting a single token, so prompt size x
prefill rate IS the floor on time-to-first-token. If the system prompt + tool schemas alone
exceed the budget, no amount of model tuning fixes it.
"""
import glob, json, os, sys

pat = sys.argv[1] if len(sys.argv) > 1 else "/home/khayyam/server/cherryblossom/hermes/home/sessions/request_dump_*.json"
files = sorted(glob.glob(pat), key=os.path.getmtime)
if not files:
    raise SystemExit(f"no request dumps matching {pat}")

for path in files[-3:]:
    print(f"=== {os.path.basename(path)}  ({os.path.getsize(path)} B, "
          f"{__import__('datetime').datetime.fromtimestamp(os.path.getmtime(path)):%m-%d %H:%M}) ===")
    try:
        d = json.load(open(path))
    except Exception as e:
        print(f"  unparseable: {e}")
        continue
    body = d.get("body") if isinstance(d, dict) and "body" in d else d
    msgs = body.get("messages") or []
    tools = body.get("tools") or []
    print(f"  model={body.get('model')}  messages={len(msgs)}  tools={len(tools)}")

    total = 0
    buckets = {}
    for m in msgs:
        c = m.get("content")
        if isinstance(c, list):
            c = " ".join(str(x.get("text", "")) if isinstance(x, dict) else str(x) for x in c)
        n = len(c or "")
        role = m.get("role", "?")
        buckets[role] = buckets.get(role, 0) + n
        total += n
    tchars = len(json.dumps(tools)) if tools else 0
    print(f"  message chars: {total}   tool-schema chars: {tchars}   TOTAL ~{(total + tchars) // 4} tokens (chars/4)")
    print(f"  by role: { {k: v for k, v in sorted(buckets.items(), key=lambda x: -x[1])} }")
    if tools:
        names = [(t.get("function") or {}).get("name", "?") for t in tools]
        print(f"  {len(names)} tools: {', '.join(names[:18])}{' …' if len(names) > 18 else ''}")
    # the single biggest message is usually the system prompt
    if msgs:
        biggest = max(msgs, key=lambda m: len(str(m.get("content") or "")))
        print(f"  biggest message: role={biggest.get('role')} {len(str(biggest.get('content') or ''))} chars")
    print()
