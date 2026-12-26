#!/usr/bin/env python3
"""Find the most recent Discord turn and break its wall-clock down, so a latency budget can be
attributed to a cause instead of guessed at.

Sorts sessions by last_activity_at (NOT started_at -- a long-running session keeps its original
start time, so ordering by started_at hides the newest activity entirely).
"""
import datetime as dt
import json, sqlite3

DB = "/home/khayyam/server/cherryblossom/hermes/home/state.db"
db = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
db.row_factory = sqlite3.Row


def ts(v):
    try:
        return dt.datetime.fromtimestamp(float(v)).strftime("%m-%d %H:%M:%S")
    except Exception:
        return str(v)


print("=== newest sessions by last activity ===")
for r in db.execute("""SELECT id, source, model, started_at, last_activity_at, message_count,
                              tool_call_count, last_activity_description
                       FROM sessions WHERE last_activity_at IS NOT NULL
                       ORDER BY last_activity_at DESC LIMIT 8"""):
    print(f"  {ts(r['last_activity_at'])}  {str(r['source']):<9} {str(r['model'])[:26]:<26} "
          f"msgs={r['message_count']:<4} tools={r['tool_call_count']:<4} {str(r['last_activity_description'])[:40]}")
    print(f"      id={r['id']}")

sid = db.execute("""SELECT id FROM sessions WHERE lower(COALESCE(source,''))='discord'
                    ORDER BY COALESCE(last_activity_at, started_at) DESC LIMIT 1""").fetchone()
if not sid:
    raise SystemExit("\nno discord session found")
sid = sid["id"]
print(f"\n=== last 20 messages of discord session {sid} ===")
rows = list(db.execute("""SELECT id, role, content, tool_name, tool_calls, timestamp, token_count,
                                 finish_reason, reasoning_content
                          FROM messages WHERE session_id=? ORDER BY id DESC LIMIT 20""", (sid,)))
rows.reverse()
prev = None
for m in rows:
    t = float(m["timestamp"] or 0)
    d = f"+{t - prev:6.1f}s" if prev else "        "
    prev = t
    head = f"  {ts(t)} {d} {m['role']:<9}"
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
    c = " ".join((m["content"] or "").split())
    if c:
        print(f"        {c[:250]}")
    if m["reasoning_content"]:
        print(f"        [reasoning {len(m['reasoning_content'])} ch]")
