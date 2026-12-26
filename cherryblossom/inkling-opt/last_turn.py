#!/usr/bin/env python3
"""Print the messages of one session after a cutoff time, with latency, so the final turn's
actual UX can be measured instead of inferred."""
import datetime as dt
import json, sqlite3, sys

DB = "/home/khayyam/server/cherryblossom/hermes/home/state.db"
sid = sys.argv[1]
since = float(sys.argv[2]) if len(sys.argv) > 2 else 0
db = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
db.row_factory = sqlite3.Row

rows = list(db.execute("""SELECT id, role, content, tool_name, tool_calls, timestamp, token_count,
                                 finish_reason, reasoning_content
                          FROM messages WHERE session_id=? AND timestamp > ? ORDER BY id""", (sid, since)))
print(f"{len(rows)} messages after {dt.datetime.fromtimestamp(since) if since else 'start'}")
prev = None
for m in rows:
    t = float(m["timestamp"] or 0)
    d = f"+{t - prev:6.1f}s" if prev else "       "
    prev = t
    head = f"  {dt.datetime.fromtimestamp(t).strftime('%H:%M:%S')} {d} {m['role']:<9}"
    if m["tool_name"]:
        head += f" tool={m['tool_name']}"
    if m["tool_calls"]:
        try:
            head += " calls=" + ",".join((x.get("function") or {}).get("name", "?") for x in json.loads(m["tool_calls"]))
        except Exception:
            head += " calls=?"
    if m["finish_reason"]:
        head += f" finish={m['finish_reason']}"
    if m["token_count"]:
        head += f" tok={m['token_count']}"
    print(head)
    if m["reasoning_content"]:
        print(f"        [reasoning {len(m['reasoning_content'])} ch] {' '.join(m['reasoning_content'].split())[:160]}")
    c = " ".join((m["content"] or "").split())
    if c:
        print(f"        {c[:400]}")
    elif not m["tool_calls"]:
        print("        <EMPTY CONTENT>")
