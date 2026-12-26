#!/usr/bin/env python3
"""Timeline of a session, with the things that make a chat UX feel bad made explicit:
long silences, tool-call volume, reasoning-token burn, and where it ended."""
import datetime as dt
import json, sqlite3, sys
from collections import Counter

DB = "/home/khayyam/server/cherryblossom/hermes/home/state.db"
sid = sys.argv[1] if len(sys.argv) > 1 else None
db = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
db.row_factory = sqlite3.Row

if not sid:
    r = db.execute("SELECT id FROM sessions WHERE lower(source)='discord' ORDER BY started_at DESC LIMIT 1").fetchone()
    sid = r["id"]

s = db.execute("SELECT * FROM sessions WHERE id=?", (sid,)).fetchone()
print(f"session {sid}")
print(f"  model={s['model']}  started={dt.datetime.fromtimestamp(float(s['started_at']))}  "
      f"msgs={s['message_count']} tools={s['tool_call_count']} end_reason={s['end_reason']}")
print(f"  in={s['input_tokens']} out={s['output_tokens']} reasoning={s['reasoning_tokens']} "
      f"cache_read={s['cache_read_tokens']} api_calls={s['api_call_count']} "
      f"cost={s['estimated_cost_usd']}")
print(f"  compression: fallback_streak={s['compression_fallback_streak']} "
      f"ineffective={s['compression_ineffective_count']} failure={s['compression_failure_error']}")

rows = list(db.execute("""SELECT id, role, content, tool_name, tool_calls, timestamp, token_count,
                                 finish_reason, reasoning_content, display_kind
                          FROM messages WHERE session_id=? ORDER BY id""", (sid,)))
print(f"\n  {len(rows)} messages")

tools = Counter()
for m in rows:
    if m["tool_calls"]:
        try:
            for t in json.loads(m["tool_calls"]):
                tools[(t.get("function") or {}).get("name", "?")] += 1
        except Exception:
            pass
print(f"  tool histogram: {dict(tools.most_common(12))}")

# a user turn that is followed by a long silence is the 'felt slow' signal
print("\n=== silences > 12s (and what was happening) ===")
prev, prev_role = None, None
for m in rows:
    t = float(m["timestamp"] or 0)
    if prev and t - prev > 12:
        print(f"  {t - prev:6.1f}s  after {prev_role:<9} -> {m['role']:<9} "
              f"| {(' '.join((m['content'] or '').split()))[:90]}")
    prev, prev_role = t, m["role"]

print("\n=== reasoning burn per assistant turn (top 8) ===")
for m in sorted([x for x in rows if x["reasoning_content"]], key=lambda x: -len(x["reasoning_content"] or ""))[:8]:
    print(f"  {len(m['reasoning_content']):>6} ch  finish={m['finish_reason']}  "
          f"| {' '.join(m['reasoning_content'].split())[:100]}")

print("\n=== last 12 messages ===")
for m in rows[-12:]:
    t = dt.datetime.fromtimestamp(float(m["timestamp"] or 0)).strftime("%H:%M:%S")
    head = f"  {t} {m['role']:<9}"
    if m["tool_name"]:
        head += f" tool={m['tool_name']}"
    if m["tool_calls"]:
        try:
            head += " calls=" + ",".join((x.get("function") or {}).get("name", "?") for x in json.loads(m["tool_calls"]))
        except Exception:
            head += " calls=?"
    if m["finish_reason"]:
        head += f" finish={m['finish_reason']}"
    print(head)
    c = " ".join((m["content"] or "").split())
    if c:
        print(f"        {c[:300]}")
    elif not m["tool_calls"]:
        print("        <EMPTY CONTENT>")
