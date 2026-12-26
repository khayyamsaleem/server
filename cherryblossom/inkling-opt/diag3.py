#!/usr/bin/env python3
"""Pin the inkling thinking-off mechanism: where do the tokens go on each API path."""
import json, sys, urllib.request

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://172.17.0.17:11434"
MODEL = sys.argv[2] if len(sys.argv) > 2 else "inkling-2-mini:latest"
P = "What is 2+2? Answer with one number."


def native(num_predict, **kw):
    body = {"model": MODEL, "messages": [{"role": "user", "content": P}], "stream": False,
            "options": {"num_predict": num_predict, "temperature": 0.0, "seed": 7}, "keep_alive": "15m"}
    body.update(kw)
    req = urllib.request.Request(BASE + "/api/chat", data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=600) as r:
        d = json.loads(r.read())
    m = d.get("message") or {}
    return d, m


print("== native /api/chat : think=False over increasing num_predict ==")
for np_ in (4, 16, 32, 64, 128, 256, 512):
    d, m = native(np_, think=False)
    print(f"  num_predict={np_:>4} done={d.get('done_reason'):>7} eval={d.get('eval_count'):>4} "
          f"thinking={len(m.get('thinking') or ''):>5} content={len(m.get('content') or ''):>4} "
          f"{repr((m.get('content') or '')[:40])}")

print("\n== native /api/chat : think variants at num_predict=256 ==")
for t in (False, "none", "minimal", True, None):
    try:
        d, m = native(256, think=t)
        print(f"  think={str(t):>8} eval={d.get('eval_count'):>4} thinking={len(m.get('thinking') or ''):>4} "
              f"content={len(m.get('content') or ''):>4} {repr((m.get('content') or '')[:40])}")
    except Exception as e:
        print(f"  think={str(t):>8} ERR {e!r}")

print("\n== /v1/chat/completions (what Hermes uses) ==")
for effort in (None, "none", "low", "high"):
    body = {"model": MODEL, "messages": [{"role": "user", "content": P}], "stream": False,
            "max_tokens": 256, "temperature": 0.0}
    if effort:
        body["reasoning_effort"] = effort
    req = urllib.request.Request(BASE + "/v1/chat/completions", data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=600) as r:
            d = json.loads(r.read())
        ch = (d.get("choices") or [{}])[0]
        msg = ch.get("message") or {}
        u = d.get("usage") or {}
        print(f"  reasoning_effort={str(effort):>6} finish={ch.get('finish_reason')} "
              f"completion_tokens={u.get('completion_tokens')} "
              f"reasoning={len(msg.get('reasoning') or msg.get('reasoning_content') or ''):>4} "
              f"content={len(msg.get('content') or ''):>4} {repr((msg.get('content') or '')[:40])}")
    except Exception as e:
        print(f"  reasoning_effort={str(effort):>6} ERR {e!r}")
