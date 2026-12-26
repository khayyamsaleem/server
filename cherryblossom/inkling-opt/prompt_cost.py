#!/usr/bin/env python3
"""Measure the fixed cost of every single request: the system prompt and the tool schemas.

These are re-sent on every API call and must be prefilled before the first token, so they set a
hard floor on time-to-first-token for a LOCAL model. If their size divided by the prefill rate
already exceeds the 5s budget, no amount of model or context tuning reaches it.
"""
import json, sqlite3

DB = "/home/khayyam/server/cherryblossom/hermes/home/state.db"
db = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
db.row_factory = sqlite3.Row

print(f"{'session':<46}{'prompt chars':>13}{'~tokens':>9}{'tools':>7}  model")
for r in db.execute("""SELECT id, length(COALESCE(system_prompt,'')) sc, tool_names, model, source,
                              started_at FROM sessions
                       WHERE system_prompt IS NOT NULL
                       ORDER BY COALESCE(last_activity_at, started_at) DESC LIMIT 10"""):
    names = []
    try:
        names = json.loads(r["tool_names"] or "[]")
    except Exception:
        pass
    print(f"{r['id'][:44]:<46}{r['sc']:>13}{r['sc'] // 4:>9}{len(names):>7}  {str(r['model'])[:24]}")

# the discord session specifically
r = db.execute("""SELECT id, system_prompt, tool_names, model FROM sessions
                  WHERE lower(COALESCE(source,''))='discord'
                  ORDER BY COALESCE(last_activity_at, started_at) DESC LIMIT 1""").fetchone()
if r:
    try:
        names = json.loads(r["tool_names"] or "[]")
    except Exception:
        names = []
    sp = r["system_prompt"] or ""
    print(f"\n=== discord session {r['id']} ===")
    print(f"  system prompt: {len(sp)} chars  (~{len(sp)//4} tokens)")
    print(f"  tools: {len(names)} -> {', '.join(names[:25])}{' …' if len(names) > 25 else ''}")
    print(f"  model recorded: {r['model']}")
    # what dominates the system prompt?
    print("\n  system-prompt head:")
    print("   " + " ".join(sp[:400].split()))
