#!/usr/bin/env python3
"""Find and dump the most recent Discord-originated session on cherryblossom, with timings and
tool activity, so a UX complaint can be traced to evidence rather than guessed at."""
import datetime as dt
import json, sqlite3

DB = "/home/khayyam/server/cherryblossom/hermes/home/state.db"
db = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
db.row_factory = sqlite3.Row


def ts(v):
    try:
        return dt.datetime.fromtimestamp(float(v)).strftime("%Y-%m-%d %H:%M:%S")
    except Exception:
        return str(v)


print("=== source distribution ===")
for r in db.execute("SELECT source, COUNT(*) n, MAX(started_at) newest FROM sessions GROUP BY source ORDER BY newest DESC"):
    print(f"  {str(r['source']):<12} n={r['n']:<4} newest={ts(r['newest'])}")

print("\n=== most recent Discord-ish sessions ===")
q = """SELECT id, source, model, started_at, ended_at, end_reason, message_count, tool_call_count,
              input_tokens, output_tokens, reasoning_tokens, chat_id, chat_type, display_name, title
       FROM sessions
       WHERE lower(COALESCE(source,'')) LIKE '%discord%'
          OR lower(COALESCE(chat_type,'')) LIKE '%dm%'
          OR COALESCE(display_name,'') != ''
       ORDER BY started_at DESC LIMIT 8"""
rows = list(db.execute(q))
for r in rows:
    print(f"  {ts(r['started_at'])} -> {ts(r['ended_at'])}  src={r['source']} model={r['model']}")
    print(f"     msgs={r['message_count']} tools={r['tool_call_count']} in={r['input_tokens']} "
          f"out={r['output_tokens']} reason={r['reasoning_tokens']} end={r['end_reason']}")
    print(f"     chat={r['chat_id']} type={r['chat_type']} name={r['display_name']} title={str(r['title'])[:70]}")

if rows:
    sid = rows[0]["id"]
    print(f"\n=== messages of {sid} ===")
    for m in db.execute("""SELECT id, role, content, tool_name, tool_calls, timestamp, token_count,
                                  finish_reason, reasoning_content, display_kind
                           FROM messages WHERE session_id=? ORDER BY id""", (sid,)):
        content = " ".join((m["content"] or "").split())
        line = f"  [{ts(m['timestamp'])}] {m['role']:<9}"
        if m["tool_name"]:
            line += f" tool={m['tool_name']}"
        if m["tool_calls"]:
            try:
                tcs = json.loads(m["tool_calls"])
                line += " calls=" + ",".join((t.get("function") or {}).get("name", "?") for t in tcs)
            except Exception:
                line += " calls=?"
        if m["finish_reason"]:
            line += f" finish={m['finish_reason']}"
        if m["token_count"]:
            line += f" tok={m['token_count']}"
        print(line)
        if content:
            print(f"       {content[:220]}")
        if m["reasoning_content"]:
            print(f"       (reasoning {len(m['reasoning_content'])} chars) {' '.join(m['reasoning_content'].split())[:120]}")
