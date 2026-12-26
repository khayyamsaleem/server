#!/usr/bin/env python3
"""Inspect the most recent Hermes session on cherryblossom: what was asked, which model ran,
what tools fired, and what went wrong.

Reads state.db read-only so it cannot disturb the running gateway.
"""
import json, sqlite3, sys

DB = "/home/khayyam/server/cherryblossom/hermes/home/state.db"
db = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
db.row_factory = sqlite3.Row


def cols(t):
    return [r[1] for r in db.execute(f"PRAGMA table_info({t})")]


print("=== schema ===")
for t in ("sessions", "messages", "session_model_usage"):
    print(f"  {t}: {cols(t)}")

sc = cols("sessions")
order = next((c for c in ("last_active", "updated_at", "created_at", "started_at") if c in sc), "rowid")
print(f"\n=== 8 most recent sessions (by {order}) ===")
for r in db.execute(f"SELECT * FROM sessions ORDER BY {order} DESC LIMIT 8"):
    d = dict(r)
    keep = {k: (str(v)[:70] if v is not None else None) for k, v in d.items()
            if k not in ("system_prompt", "prompt", "raw", "metadata") and v is not None}
    print("  " + json.dumps(keep, ensure_ascii=False, default=str)[:500])
