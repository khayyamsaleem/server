#!/usr/bin/env python3
"""Rank the per-request fixed cost by component, so cuts are aimed at actual bytes.

Two budgets:
  - tool schemas: core built-ins are NEVER deferrable by tool_search (only MCP/plugin tools are),
    so the only lever is disabling toolsets. Rank by schema size to pick them.
  - system prompt: find which injected sections contribute, and whether eagerly-injected skill
    files are present that skill_view could load on demand instead.
"""
import glob, json, os, re

D = "/home/khayyam/server/cherryblossom/hermes/home/sessions"
files = sorted(glob.glob(os.path.join(D, "request_dump_*.json")), key=os.path.getmtime)
d = json.load(open(files[-1]))
body = d["request"]["body"]
tools = body.get("tools") or []
msgs = body.get("messages") or []

print(f"=== tool schemas by size ({len(tools)} tools, {len(json.dumps(tools))} chars) ===")
ranked = sorted(((len(json.dumps(t)), (t.get("function") or {}).get("name", "?")) for t in tools), reverse=True)
tot = sum(s for s, _ in ranked)
run = 0
for size, name in ranked:
    run += size
    print(f"  {size:>6} ch  ~{size//4:>5} tok  cumulative ~{run//4:>5} tok   {name}")
print(f"  TOTAL ~{tot//4} tokens")

sys_msg = next((m for m in msgs if m.get("role") == "system"), None)
sp = sys_msg.get("content") if sys_msg else ""
if isinstance(sp, list):
    sp = " ".join(str(x.get("text", "")) if isinstance(x, dict) else str(x) for x in sp)
sp = sp or ""
print(f"\n=== system prompt: {len(sp)} chars, ~{len(sp)//4} tokens ===")

# look for the markers of each injected section
markers = {
    "SOUL.md": r"SOUL\.md", "USER.md": r"USER\.md", "MEMORY.md": r"MEMORY\.md",
    "skills/INDEX": r"skills/INDEX", "check-gpu": r"check-gpu", "host-inspect": r"host-inspect",
    "switch-model": r"switch-model", "log-run": r"log-run", "create-pr": r"create-pr",
    "sync-repo": r"sync-repo", "morning-brief-format": r"morning-brief-format",
    "gog": r"\bgog\b", "runtime identity": r"(runtime|Current time|environment)",
}
for label, pat in markers.items():
    hits = [m.start() for m in re.finditer(pat, sp, re.I)]
    print(f"  {label:<24} {len(hits):>3} refs" + (f"  first@{hits[0]}" if hits else ""))

print("\n  system-prompt sections (lines > 200 chars are likely injected files):")
for i, line in enumerate(sp.splitlines()):
    if len(line) > 200:
        print(f"    line {i:>4}  {len(line):>6} ch  {line[:90]}")
