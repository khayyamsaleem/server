#!/usr/bin/env python3
"""Find the agent's message list inside a request dump (whatever the envelope looks like) and
decompose it, because the fixed prompt cost is the floor on a local model's TTFT."""
import glob, json, os, sys

D = "/home/khayyam/server/cherryblossom/hermes/home/sessions"
files = sorted(glob.glob(os.path.join(D, "request_dump_*.json")), key=os.path.getmtime)
if not files:
    raise SystemExit("no request dumps")
path = files[-1]
print(f"newest dump: {os.path.basename(path)} ({os.path.getsize(path)} B)")
d = json.load(open(path))
print(f"top-level type: {type(d).__name__}")
if isinstance(d, dict):
    print(f"top-level keys: {list(d.keys())}")


def find_messages(o, path=""):
    """Yield (path, list) for any list whose items look like chat messages."""
    if isinstance(o, dict):
        for k, v in o.items():
            yield from find_messages(v, f"{path}.{k}")
    elif isinstance(o, list) and o and all(isinstance(x, dict) for x in o[:3]) \
            and any("role" in x for x in o[:3]):
        yield path, o


best = max(find_messages(d), key=lambda pv: len(pv[1]), default=None)
if not best:
    print("no message list found; dumping structure:")
    print(json.dumps(d, indent=1)[:1500])
    sys.exit(0)

where, msgs = best
print(f"\nmessages found at: {where}  ({len(msgs)} messages)")
total = 0
by_role = {}
for m in msgs:
    c = m.get("content")
    if isinstance(c, list):
        c = " ".join(str(x.get("text", "")) if isinstance(x, dict) else str(x) for x in c)
    n = len(c or "") + len(json.dumps(m.get("tool_calls"))) if m.get("tool_calls") else len(c or "")
    total += n
    by_role[m.get("role", "?")] = by_role.get(m.get("role", "?"), 0) + n
print(f"  chars={total}  ~tokens(chars/4)={total // 4}")
print(f"  by role: {dict(sorted(by_role.items(), key=lambda x: -x[1]))}")
biggest = max(msgs, key=lambda m: len(str(m.get("content") or "")))
print(f"  biggest: role={biggest.get('role')} {len(str(biggest.get('content') or ''))} chars")
print(f"  biggest head: {' '.join(str(biggest.get('content') or '')[:300].split())}")

# tools live somewhere else in the envelope
def find_tools(o, path=""):
    if isinstance(o, dict):
        for k, v in o.items():
            if k in ("tools", "functions") and isinstance(v, list) and v:
                yield f"{path}.{k}", v
            yield from find_tools(v, f"{path}.{k}")
    elif isinstance(o, list):
        for i, v in enumerate(o):
            yield from find_tools(v, f"{path}[{i}]")


for where, tools in find_tools(d):
    names = [(t.get("function") or {}).get("name", "?") if isinstance(t, dict) else "?" for t in tools]
    print(f"\ntools at {where}: {len(tools)}  schema chars={len(json.dumps(tools))} "
          f"(~{len(json.dumps(tools)) // 4} tokens)")
    print(f"  {', '.join(names[:30])}{' …' if len(names) > 30 else ''}")
