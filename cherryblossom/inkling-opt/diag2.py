#!/usr/bin/env python3
"""Validate Inkling's capability surface on Ollama: thinking levels, tool calls, vision."""
import base64, json, struct, sys, time, urllib.request, zlib

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://172.17.0.17:11434"
MODEL = sys.argv[2] if len(sys.argv) > 2 else "inkling-2-mini:latest"


def png(w, h, rgb):
    raw = b"".join(b"\x00" + bytes(rgb) * w for _ in range(h))

    def chunk(t, d):
        c = t + d
        return struct.pack(">I", len(d)) + c + struct.pack(">I", zlib.crc32(c) & 0xFFFFFFFF)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))


def call(msgs, think="none", num_predict=512, tools=None, extra=None, seed=42):
    body = {"model": MODEL, "messages": msgs, "stream": False,
            "options": {"num_predict": num_predict, "temperature": 0.0, "seed": seed},
            "keep_alive": "15m"}
    if think is not None:
        body["think"] = think
    if tools:
        body["tools"] = tools
    if extra:
        body.update(extra)
    req = urllib.request.Request(BASE + "/api/chat", data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    t0 = time.monotonic()
    with urllib.request.urlopen(req, timeout=1200) as r:
        return json.loads(r.read()), time.monotonic() - t0


def summarize(tag, d, wall):
    m = d.get("message") or {}
    ec, ed = d.get("eval_count") or 0, d.get("eval_duration") or 0
    print(f"--- {tag}: done={d.get('done_reason')} eval={ec} dec={round(ec/(ed/1e9),2) if ed else '-'} tok/s "
          f"wall={wall:.1f}s think_chars={len(m.get('thinking') or '')} content_chars={len(m.get('content') or '')}")
    print("    content:", repr((m.get("content") or "")[:220]))
    if m.get("tool_calls"):
        print("    tool_calls:", json.dumps(m["tool_calls"])[:300])


P = "Write a Python function that returns the nth Fibonacci number iteratively, with a docstring."
print("### thinking levels")
for t in ("none", "minimal", "low", "high", True, False):
    try:
        d, w = call([{"role": "user", "content": P}], think=t, num_predict=700)
        summarize(f"think={t!r}", d, w)
    except Exception as e:
        print(f"--- think={t!r} ERROR {e!r}")

print("\n### tool call")
TOOLS = [{"type": "function", "function": {"name": "get_server_status",
          "description": "Return the status of a named server.",
          "parameters": {"type": "object", "properties": {"name": {"type": "string"}}, "required": ["name"]}}}]
try:
    d, w = call([{"role": "user", "content": "Use the get_server_status tool to check the server named 'cherryblossom'. Call it now."}],
                think="none", num_predict=300, tools=TOOLS)
    summarize("tool", d, w)
except Exception as e:
    print("tool ERROR", repr(e))

print("\n### vision (solid red 64x64)")
img = base64.b64encode(png(64, 64, (255, 0, 0))).decode()
try:
    d, w = call([{"role": "user", "content": "What single colour is this image? Answer with one word.",
                  "images": [img]}], think="none", num_predict=200)
    summarize("vision-red", d, w)
except Exception as e:
    print("vision ERROR", repr(e))

print("\n### vision (green 128x128)")
img = base64.b64encode(png(128, 128, (0, 255, 0))).decode()
try:
    d, w = call([{"role": "user", "content": "What single colour is this image? Answer with one word.",
                  "images": [img]}], think="none", num_predict=200)
    summarize("vision-green", d, w)
except Exception as e:
    print("vision ERROR", repr(e))
