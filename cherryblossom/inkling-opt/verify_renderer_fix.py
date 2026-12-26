#!/usr/bin/env python3
"""Verify the proposed inkling2 renderer fix by driving the exact rendered prompt
through /api/generate with raw=true (bypasses Ollama's renderer).

  A (current): prompt ends at <|end_message|>  -> model must emit its own frames
  B (fix)    : prompt additionally opens <|message_model|><|content_text|>

If B answers in ~1-2 tokens where A burns ~40+, the 40+ tokens are the discarded
effort-0 thinking frame the parser throws away when thinking is off.
"""
import json, re, statistics, sys, urllib.request

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://172.17.0.17:11434"
MODEL = sys.argv[2] if len(sys.argv) > 2 else "inkling-2-mini:latest"

SYS = "<|message_system|><|content_text|>Thinking effort level: 0<|end_message|>"
Q = "What is 13*4? Answer with just the number."
USER = f"<|message_user|><|content_text|>{Q}<|end_message|>"
OPEN = "<|message_model|><|content_text|>"


def gen(prompt, num_predict=256, temperature=0.0, seed=9):
    body = {"model": MODEL, "prompt": prompt, "raw": True, "stream": False,
            "options": {"num_ctx": 64000, "num_predict": num_predict,
                        "temperature": temperature, "seed": seed},
            "keep_alive": "15m"}
    req = urllib.request.Request(BASE + "/api/generate", data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=600) as r:
        d = json.loads(r.read())
    out = d.get("response") or ""
    return {"tokens": d.get("eval_count"), "done": d.get("done_reason"),
            "response": out, "n_digits": len(re.sub(r"\D", "", out))}


print("=== A: prompt ends at <|end_message|> (what the renderer produces today) ===")
a = []
for i in range(3):
    r = gen(SYS + USER)
    a.append(r["tokens"])
    print(f"  run{i}: eval={r['tokens']:>4} done={r['done']:>7} response={r['response'][:60]!r}")
print(f"  median tokens = {statistics.median(a)}")

print("\n=== B: prompt also opens <|message_model|><|content_text|> (proposed fix) ===")
b = []
for i in range(3):
    r = gen(SYS + USER + OPEN)
    b.append(r["tokens"])
    print(f"  run{i}: eval={r['tokens']:>4} done={r['done']:>7} response={r['response'][:60]!r}")
print(f"  median tokens = {statistics.median(b)}")

print(f"\nsaved per request: {statistics.median(a) - statistics.median(b):.0f} tokens "
      f"({100 * (statistics.median(a) - statistics.median(b)) / statistics.median(a):.0f}%)")
