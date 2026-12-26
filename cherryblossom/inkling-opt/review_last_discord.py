#!/usr/bin/env python3
"""Dump the most recent `source='discord'` session in full, with per-message timings, so a
complaint about the experience can be traced to the actual exchange."""
import datetime as dt
import json, sqlite3, sys

DB = "/home/khayyam/server/cherryblossom/hermes/home/state.db"
db = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
db.row_factory = sqlite3.Row


def ts(v):
    try:
        return dt.datetime.fromtimestamp(float(v)).strftime("%m-%d %H:%M:%S")
    except Exception:
        return str(v)


rows = list(db.execute("""SELECT id, source, model, started_at, ended_at, end_reason, message_count,
                                 tool_call_count, input_tokens, output_tokens, reasoning_tokens,
                                 estimated_cost_usd, chat_id, chat_type, display_name, title,
                                 last_activity_description
                          FROM sessions WHERE lower(source)='discord' ORDER BY started_at DESC LIMIT 5"""))
print(f"=== last {len(rows)} discord sessions ===")
for r in rows:
    print(f"  {ts(r['started_at'])} -> {ts(r['ended_at'])}  {r['model']}")
    print(f"     msgs={r['message_count']} tools={r['tool_call_count']} in={r['input_tokens']} "
          f"out={r['output_tokens']} reason={r['reasoning_tokens']} end={r['end_reason']}")
    print(f"     chat={r['chat_id']} type={r['chat_type']} name={r['display_name']} "
          f"title={str(r['title'])[:60]}")

if not rows:
    sys.exit(0)

sid = rows[0]["id"]
print(f"\n=== full transcript: {sid} ===")
prev = None
for m in db.execute("""SELECT id, role, content, tool_name, tool_calls, timestamp, token_count,
                              finish_reason, reasoning_content
                       FROM messages WHERE session_id=? ORDER BY id""", (sid,)):
    t = float(m["timestamp"] or 0)
    delta = f"+{t - prev:5.1f}s" if prev else "     "
    prev = t
    head = f"  {ts(t)} {delta} {m['role']:<9}"
    if m["tool_name"]:
        head += f" tool={m['tool_name']}"
    if m["finish_reason"]:
        head += f" finish={m['finish_reason']}"
    if m["token_count"]:
        head += f" tok={m['token_count']}"
    if m["tool_calls"]:
        try:
            tcs = json.loads(m["tool_calls"])
            head += " calls=" + ",".join((x.get("function") or {}).get("name", "?") for x in tcs)
        except Exception:
            head += " calls=?"
    print(head)
    if m["reasoning_content"]:
        print(f"        [reasoning {len(m['reasoning_content'])} ch] "
              f"{' '.join(m['reasoning_content'].split())[:150]}")
    c = " ".join((m["content"] or "").split())
    if c:
        print(f"        {c[:400]}")
    elif not m["tool_calls"] and not m["reasoning_content"]:
        print("        <EMPTY>")
