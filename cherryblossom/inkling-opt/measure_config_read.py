#!/usr/bin/env python3
"""How expensive is the bot's self-check, and is there a cheap equivalent?

The model name is a live fact, so the bot must read it rather than be told it. That means the
READ has to be cheap: the whole point is to keep a tool-using answer inside a 5s budget.
"""
import subprocess, time

C = "cherryblossom-hermes-agent-1"
CASES = [
    ("hermes config get model (what it runs today)", ["/opt/hermes/bin/hermes", "config", "get", "model"]),
    ("hermes config get model.default", ["/opt/hermes/bin/hermes", "config", "get", "model.default"]),
    ("hermes --version (bare CLI boot cost)", ["/opt/hermes/bin/hermes", "--version"]),
    ("grep model: /etc/hermes/config.yaml", ["sh", "-lc", "grep -A3 '^model:' /etc/hermes/config.yaml"]),
    ("grep model: /opt/data/config.yaml", ["sh", "-lc", "grep -A3 '^model:' /opt/data/config.yaml"]),
]
print(f"{'case':<48}{'wall':>8}   output")
for desc, argv in CASES:
    t0 = time.time()
    try:
        r = subprocess.run(["docker", "exec", C] + argv, capture_output=True, text=True, timeout=120)
    except subprocess.TimeoutExpired:
        print(f"{desc:<48}{'>120':>8}   TIMEOUT")
        continue
    wall = time.time() - t0
    out = " ".join((r.stdout or r.stderr or "").split())[:90]
    print(f"{desc:<48}{wall:>7.2f}s   {out}")
