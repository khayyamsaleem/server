#!/usr/bin/env python3
"""Measure the agent's real per-request prompt size after the prompt cuts.

Runs one trivial CLI turn through the same config the bot uses, then reads the session's own
token accounting. Baseline before the cuts was ~19,888 input tokens for an identical one-shot.
"""
import json, sqlite3, subprocess, time

C = "cherryblossom-hermes-agent-1"
DB = "file:/home/khayyam/server/cherryblossom/hermes/home/state.db?mode=ro"

before = None
db = sqlite3.connect(DB, uri=True)
db.row_factory = sqlite3.Row
row = db.execute("SELECT id, input_tokens, cache_read_tokens, api_call_count FROM sessions "
                 "WHERE model='inkling-2-mini:131k' ORDER BY started_at DESC LIMIT 1").fetchone()
if row:
    before = row["input_tokens"]
    print(f"most recent existing 131k session: in={row['input_tokens']} "
          f"cache_read={row['cache_read_tokens']} api_calls={row['api_call_count']}")

print("\nrunning one trivial turn ...")
t0 = time.time()
out = subprocess.run(["docker", "exec", C, "/opt/hermes/bin/hermes", "--yolo",
                      "-z", "Reply with exactly OK."], capture_output=True, text=True, timeout=900)
print(f"  wall={time.time() - t0:.1f}s  rc={out.returncode}  {out.stdout.strip()[-120:]!r}")

time.sleep(2)
db2 = sqlite3.connect(DB, uri=True)
db2.row_factory = sqlite3.Row
r = db2.execute("SELECT * FROM sessions WHERE model LIKE 'inkling-2-mini:131k%' "
                "ORDER BY started_at DESC LIMIT 1").fetchone()
if not r:
    raise SystemExit("no session recorded")
print(f"\nnewest 131k session: {r['id']}")
print(f"  input_tokens={r['input_tokens']}  output_tokens={r['output_tokens']}  "
      f"cache_read={r['cache_read_tokens']}  api_calls={r['api_call_count']}  msgs={r['message_count']}")
try:
    mc = json.loads(r["model_config"] or "{}")
    print(f"  usage_anchor={mc.get('_usage_anchor')}")
except Exception:
    pass
if before:
    print(f"\n  input_tokens {before} -> {r['input_tokens']}  (delta {r['input_tokens'] - before:+})")
