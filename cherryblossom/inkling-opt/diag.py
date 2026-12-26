#!/usr/bin/env python3
"""Diagnose the Inkling Ollama response shape: thinking on/off, raw fields, stop reason."""
import json, sys, time, urllib.request

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://172.17.0.17:11434"
MODEL = sys.argv[2] if len(sys.argv) > 2 else "inkling-2-mini:latest"


def call(prompt, think=None, num_predict=64, extra=None):
    body = {"model": MODEL, "messages": [{"role": "user", "content": prompt}],
            "stream": False, "options": {"num_predict": num_predict, "temperature": 0.0, "seed": 42},
            "keep_alive": "15m"}
    if think is not None:
        body["think"] = think
    if extra:
        body.update(extra)
    req = urllib.request.Request(BASE + "/api/chat", data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    t0 = time.monotonic()
    with urllib.request.urlopen(req, timeout=600) as r:
        d = json.loads(r.read())
    d.pop("model", None)
    msg = d.get("message") or {}
    print("=" * 70)
    print(f"think={think} num_predict={num_predict} wall={time.monotonic()-t0:.1f}s")
    print("keys:", sorted(d.keys()))
    print("done_reason:", d.get("done_reason"), "| eval_count:", d.get("eval_count"),
          "| prompt_eval_count:", d.get("prompt_eval_count"))
    print("message keys:", sorted(msg.keys()))
    print("content:", repr((msg.get("content") or "")[:400]))
    print("thinking:", repr((msg.get("thinking") or "")[:400]))
    print("tool_calls:", msg.get("tool_calls"))
    ed, ec = d.get("eval_duration") or 0, d.get("eval_count") or 0
    if ed and ec:
        print("decode tok/s:", round(ec / (ed / 1e9), 2))


P = "Write a Python function that returns the nth Fibonacci number iteratively, with a docstring."
for think in (None, False, True):
    try:
        call(P, think=think, num_predict=96)
    except Exception as e:
        print("=" * 70); print(f"think={think} ERROR:", repr(e))
