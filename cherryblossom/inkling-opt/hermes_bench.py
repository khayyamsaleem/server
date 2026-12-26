#!/usr/bin/env python3
"""Benchmark inkling-2-mini:131k as the Hermes model ON cherryblossom.

Runs real turns through the agent (docker exec hermes chat -q ...) and reads the
evidence back from state.db: which tools fired, api_call_count, prompt size,
wall time. Tests the deferred-tool path (tool_search -> tool_call) explicitly,
since tool_search.listing was just set to "off".

Usage: python3 hermes_bench.py [--only plain,tool_search,...]
"""
import json, os, subprocess, sys, time

CT = "cherryblossom-hermes-agent-1"
DB = "/opt/data/state.db"
IMAGE = "/opt/data/hermes-bench-red.png"
OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "hermes_bench.json")


def in_container(code, timeout=120):
    """Run python inside the agent container without nested-quote pain."""
    p = subprocess.run(["docker", "exec", "-e", "PYCODE=" + code, CT,
                        "python3", "-c", "import os;exec(os.environ['PYCODE'])"],
                       capture_output=True, text=True, timeout=timeout)
    return (p.stdout or "").strip(), (p.stderr or "").strip()


def make_image():
    """Solid red PNG, written from /opt/data so the container can read it."""
    code = '''
import struct, zlib, base64, os
def png(w,h,rgb):
    raw=b"".join(b"\\x00"+bytes(rgb)*w for _ in range(h))
    def chunk(t,d):
        c=t+d
        return struct.pack(">I",len(d))+c+struct.pack(">I",zlib.crc32(c)&0xffffffff)
    ihdr=struct.pack(">IIBBBBB",w,h,8,2,0,0,0)
    return (b"\\x89PNG\\r\\n\\x1a\\n"+chunk(b"IHDR",ihdr)
            +chunk(b"IDAT",zlib.compress(raw,9))+chunk(b"IEND",b""))
open(r"''' + IMAGE + '''","wb").write(png(96,96,(220,30,30)))
print("wrote", r"''' + IMAGE + '''", os.path.getsize(r"''' + IMAGE + '''"))
'''
    return in_container(code)


def newest_session(before_id=None):
    q = ("select id, model, tool_call_count, tool_names, input_tokens, output_tokens,"
         " cache_read_tokens, api_call_count, started_at, ended_at"
         " from sessions order by started_at desc limit 1")
    out, err = in_container(
        "import sqlite3,json;c=sqlite3.connect(r'%s');"
        "r=c.execute(%r).fetchone();print(json.dumps(r))" % (DB, q))
    if not out:
        return None, err
    r = json.loads(out)
    return dict(zip(["id", "model", "tool_call_count", "tool_names", "input_tokens",
                     "output_tokens", "cache_read", "api_calls", "started", "ended"], r)), ""


def session_messages(sid, limit=40):
    q = ("select role, tool_name, substr(coalesce(content,''),1,600),"
         " substr(coalesce(tool_calls,''),1,400) from messages"
         " where session_id=%r order by id" % sid)
    out, err = in_container(
        "import sqlite3,json;c=sqlite3.connect(r'%s');"
        "print(json.dumps([list(x) for x in c.execute(%r)]))" % (DB, q))
    if not out:
        return []
    return json.loads(out)


TESTS = [
    dict(name="plain", prompt="Reply with exactly: PONG",
         want_tools=0, expect="PONG",
         why="baseline: no tools, measures the fixed prompt + decode"),
    dict(name="tool_basic", prompt=(
        "Use a tool to find the free space available on the root filesystem of this "
        "machine. Reply with just the number and the unit, nothing else."),
         want_tools=1, why="can it reach for a tool unprompted"),
    dict(name="tool_search", prompt=(
        "Find the tool that lists your scheduled cron jobs, then use it. Reply with "
        "just the number of scheduled jobs and their names."),
         want_tools=2, why="THE deferred path: tool_search -> tool_call with listing off"),
    dict(name="multi", prompt=(
        "Report two things using tools: (1) today's date, (2) the free space on the root "
        "filesystem. Reply with both values on one line."),
         want_tools=2, why="serial multi-tool use in one turn"),
    dict(name="vision", prompt=(
        "Use the vision_analyze tool on the image file %s and tell me the dominant "
        "colour. Reply with just the colour name." % IMAGE),
         want_tools=1, expect_any=["red", "crimson", "scarlet"],
         why="the vision path (auxiliary.vision is pinned to qwen3.8-tuned:64k)"),
]


def run_one(t):
    t0 = time.time()
    p = subprocess.run(
        ["docker", "exec", CT, "hermes", "chat", "-q", t["prompt"], "-Q"],
        capture_output=True, text=True, timeout=900)
    wall = time.time() - t0
    answer = (p.stdout or "").strip()
    err = (p.stderr or "").strip()

    sess, serr = newest_session()
    msgs = session_messages(sess["id"]) if sess else []
    tools = [m[1] for m in msgs if m[1]]

    res = dict(name=t["name"], why=t["why"], wall_s=round(wall, 1), rc=p.returncode,
               answer=answer[-400:], stderr=err[-300:], n_tools=len(tools),
               tools=tools, want_tools=t["want_tools"], session=(sess or {}).get("id"))
    if sess:
        res.update(model=sess["model"], api_calls=sess["api_calls"],
                   input_tokens=sess["input_tokens"], cache_read=sess["cache_read"],
                   output_tokens=sess["output_tokens"])
    # gate
    ok = True
    if t.get("want_tools"):
        ok = res["n_tools"] >= t["want_tools"]
    if t.get("expect"):
        ok = ok and t["expect"].lower() in answer.lower()
    if t.get("expect_any"):
        ok = ok and any(w in answer.lower() for w in t["expect_any"])
    res["pass"] = ok
    return res


def main():
    only = None
    if "--only" in sys.argv:
        only = sys.argv[sys.argv.index("--only") + 1].split(",")
    print("== image for the vision test ==")
    print(make_image())
    results = []
    for t in TESTS:
        if only and t["name"] not in only:
            continue
        print("\n== %s ==" % t["name"])
        try:
            r = run_one(t)
        except subprocess.TimeoutExpired:
            r = dict(name=t["name"], error="TIMEOUT 900s")
            r["pass"] = False
        results.append(r)
        print(json.dumps({k: v for k, v in r.items()
                          if k in ("pass", "wall_s", "n_tools", "tools", "api_calls",
                                   "input_tokens", "cache_read", "model")}, indent=1))
        print("answer:", (r.get("answer") or "")[:200])
        if r.get("stderr"):
            print("stderr:", r["stderr"][:200])
    with open(OUT, "w") as f:
        json.dump(results, f, indent=1)
    print("\n=== %d/%d pass -> %s ===" % (sum(1 for r in results if r.get("pass")),
                                          len(results), OUT))


if __name__ == "__main__":
    main()
