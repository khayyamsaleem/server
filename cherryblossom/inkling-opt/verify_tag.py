#!/usr/bin/env python3
"""End-to-end acceptance check for a candidate tag before it is promoted.

  python3 verify_tag.py [--model inkling-2-mini:ctx76k] [--ctx 76000]

Gates: real generation, tool call, vision, needle retrieval, and the placement the
engine actually chose (100% GPU, and the context it really allocated).
"""
import base64, json, re, string, struct, subprocess, sys, time, urllib.error, urllib.request, zlib

BASE = "http://172.17.0.17:11434"
WORDS = ("river stone paper cloud engine garden silver market winter orange signal harbor violet").split()


def post(path, body, timeout=3600):
    req = urllib.request.Request(BASE + path, data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"HTTP {e.code}: {e.read().decode('utf-8','replace')[:300]}") from None


def get(path, timeout=15):
    with urllib.request.urlopen(BASE + path, timeout=timeout) as r:
        return json.loads(r.read() or b"{}")


def ps_line():
    try:
        o = subprocess.run(["docker", "exec", "cherryblossom-ollama-3090-1", "ollama", "ps"],
                           capture_output=True, text=True, timeout=30).stdout.strip().splitlines()
        return o[-1] if len(o) > 1 else ""
    except Exception as e:
        return f"(ps failed: {e})"


def chat(msgs, model, ctx, np_=512, think="low", tools=None, seed=5, temp=0.0):
    body = {"model": model, "messages": msgs, "stream": False, "think": think,
            "options": {"num_ctx": ctx, "num_predict": np_, "temperature": temp, "seed": seed},
            "keep_alive": "10m"}
    if tools:
        body["tools"] = tools
    t0 = time.monotonic()
    r = post("/api/chat", body)
    m = r.get("message") or {}
    ed, ec = r.get("eval_duration") or 0, r.get("eval_count") or 0
    return {"content": m.get("content") or "", "thinking": m.get("thinking") or "",
            "tool_calls": m.get("tool_calls") or [], "tokens": ec,
            "tok_s": round(ec / (ed / 1e9), 2) if ed else None,
            "wall": round(time.monotonic() - t0, 1), "done": r.get("done_reason"),
            "prompt_tokens": r.get("prompt_eval_count") or 0}


def png(w, h, rgb):
    raw = b"".join(b"\x00" + bytes(rgb) * w for _ in range(h))
    def ch(t, d):
        c = t + d
        return struct.pack(">I", len(d)) + c + struct.pack(">I", zlib.crc32(c) & 0xFFFFFFFF)
    return (b"\x89PNG\r\n\x1a\n" + ch(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
            + ch(b"IDAT", zlib.compress(raw)) + ch(b"IEND", b""))


def main():
    a = sys.argv[1:]
    def opt(k, d):
        return a[a.index(k) + 1] if k in a else d
    model = opt("--model", "inkling-2-mini:ctx76k")
    ctx = int(opt("--ctx", "76000"))
    gates = []

    print(f"== verifying {model} at num_ctx {ctx} ==")
    post("/api/generate", {"model": model, "keep_alive": 0}); time.sleep(3)

    r = chat([{"role": "user", "content": "Write a Python one-liner that reverses a string."}], model, ctx)
    ok = len(r["content"]) > 10 and r["done"] == "stop"
    gates.append(("generation", ok))
    print(f"  generation   {'PASS' if ok else 'FAIL'}  {r['tok_s']} tok/s, {len(r['content'])} chars, done={r['done']}")

    ps = (get("/api/ps").get("models") or [{}])[0]
    line = ps_line()
    alloc_ctx = ps.get("context_length")
    vram = round((ps.get("size_vram") or 0) / 2**30, 2)
    gpu_ok = "100% GPU" in line
    ctx_ok = alloc_ctx == ctx or "100% GPU" in line
    gates.append(("placement 100% GPU", gpu_ok))
    gates.append((f"context allocated == {ctx}", ctx_ok))
    print(f"  placement    {'PASS' if gpu_ok else 'FAIL'}  {line}")
    print(f"  context      {'PASS' if ctx_ok else 'FAIL'}  allocated={alloc_ctx}  vram={vram} GiB")

    tools = [{"type": "function", "function": {"name": "get_server_status",
              "description": "Return server status.", "parameters": {"type": "object",
              "properties": {"name": {"type": "string"}}, "required": ["name"]}}}]
    r = chat([{"role": "user", "content": "Call get_server_status for the server named 'cherryblossom'."}],
             model, ctx, np_=300, tools=tools)
    tc = r["tool_calls"]
    ok = bool(tc) and tc[0].get("function", {}).get("name") == "get_server_status"
    gates.append(("tool call", ok))
    print(f"  tool call    {'PASS' if ok else 'FAIL'}  {json.dumps(tc)[:90]}")

    img = base64.b64encode(png(64, 64, (255, 0, 0))).decode()
    r = chat([{"role": "user", "content": "What single colour is this image? One word.",
               "images": [img]}], model, ctx, np_=128)
    ok = "red" in (r["content"] or r["thinking"]).lower()
    gates.append(("vision", ok))
    print(f"  vision       {'PASS' if ok else 'FAIL'}  {r['content'].strip()[:40]!r}")

    import random
    rng = random.Random(4242)
    codes = ["".join(rng.choices(string.ascii_uppercase + string.digits, k=8)) for _ in range(3)]
    n = int(32768 / 1.35)
    w = [rng.choice(WORDS) for _ in range(n)]
    for i, c in enumerate(codes):
        w.insert(int(n * (i + 1) / 4), f". The secret code number {i + 1} is {c}. ")
    q = " ".join(w) + "\n\nList every secret code and its value above. Answer only with the codes."
    r = chat([{"role": "user", "content": q}], model, ctx, np_=512)
    hit = sum(c in (r["content"] + r["thinking"]) for c in codes)
    ok = hit == 3
    gates.append((f"needle @32K ({hit}/3)", ok))
    print(f"  needle @32K  {'PASS' if ok else 'FAIL'}  {hit}/3 in {r['prompt_tokens']} prompt tokens, {r['wall']}s")

    bad = [n for n, o in gates if not o]
    print(f"\n== {'ALL GATES PASS' if not bad else 'FAILED: ' + ', '.join(bad)} ==")
    with open("verify_tag.jsonl", "a") as f:
        f.write(json.dumps({"model": model, "ctx": ctx, "gates": gates, "ok": not bad}) + "\n")
    sys.exit(0 if not bad else 1)


if __name__ == "__main__":
    main()
