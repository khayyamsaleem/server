#!/usr/bin/env python3
"""Cold vs warm time-to-first-token on the serving config.

The agent re-sends a ~17.6K-token fixed prompt (system + tool schemas) on EVERY call. A local
model must prefill all of it before the first token, so whether a 5s budget is reachable at all
depends on whether Ollama's prefix cache serves that fixed part on subsequent calls.

  cold = first request after a load
  warm = same prefix again, one message later (what a follow-up turn looks like)
"""
import json, subprocess, sys, time, urllib.error, urllib.request

BASE = "http://172.17.0.17:11434"
CT = "cherryblossom-ollama-3090-1"
MODEL = "inkling-2-mini:131k"
CTX = 131072


def post(path, body, timeout=1800):
    req = urllib.request.Request(BASE + path, data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"HTTP {e.code}: {e.read().decode('utf-8','replace')[:160]}") from None


def get(path, timeout=20):
    with urllib.request.urlopen(BASE + path, timeout=timeout) as r:
        return json.loads(r.read() or b"{}")


def unload():
    try:
        post("/api/generate", {"model": MODEL, "keep_alive": 0}, timeout=180)
    except Exception:
        pass
    for _ in range(180):
        if not get("/api/ps").get("models"):
            return
        time.sleep(1)


# ~17.6K tokens of filler approximating the real fixed prompt. "word " is ~1.3 tokens.
FILLER = "word " * 13500
SYS = "You are a terse assistant. Answer in one short sentence.\n"


def call(extra, label, np_=12):
    msgs = [{"role": "system", "content": SYS + FILLER}]
    msgs += extra
    msgs.append({"role": "user", "content": "Reply with OK."})
    t0 = time.monotonic()
    r = post("/api/chat", {"model": MODEL, "stream": False, "think": "low", "keep_alive": "30m",
                           "messages": msgs,
                           "options": {"num_ctx": CTX, "num_predict": np_, "temperature": 0.0}})
    wall = time.monotonic() - t0
    pd, pc = r.get("prompt_eval_duration") or 0, r.get("prompt_eval_count") or 0
    ed, ec = r.get("eval_duration") or 0, r.get("eval_count") or 0
    cached = r.get("prompt_eval_cached_count")
    out = {"label": label, "wall_s": round(wall, 2), "prompt_tokens": pc,
           "ttft_s": round(pd / 1e9, 2), "prefill_tok_s": round(pc / (pd / 1e9), 1) if pd else None,
           "cached_tokens": cached, "decode_tok_s": round(ec / (ed / 1e9), 1) if ed else None}
    print(f"  {label:<34} wall={out['wall_s']:>6}s  TTFT={out['ttft_s']:>6}s  "
          f"prompt={pc:>6} tok  prefill={out['prefill_tok_s']} tok/s  cached={cached}")
    return out


def main():
    print(f"== cold vs warm TTFT, model={MODEL} ctx={CTX} ==")
    print("  (filler prompt ~17.6K tokens, mimicking the agent's fixed system+tools cost)")
    rows = []
    unload()
    rows.append(call([], "1. cold (after unload)"))
    rows.append(call([{"role": "user", "content": "hi"}, {"role": "assistant", "content": "OK."}],
                     "2. warm (same prefix +1 turn)"))
    rows.append(call([{"role": "user", "content": "hi"}, {"role": "assistant", "content": "OK."},
                      {"role": "user", "content": "ok"}, {"role": "assistant", "content": "OK."}],
                     "3. warm, one turn deeper"))
    unload()
    with open("cache_probe.json", "a") as f:
        f.write(json.dumps({"model": MODEL, "rows": rows}) + "\n")
    c = rows[0]["ttft_s"]
    w = [r["ttft_s"] for r in rows[1:]]
    print(f"\n  cold TTFT {c}s  ->  warm {w}s   (speedup {round(c / max(w), 1)}x)")


if __name__ == "__main__":
    main()
