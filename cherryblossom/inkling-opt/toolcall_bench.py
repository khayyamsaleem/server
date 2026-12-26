#!/usr/bin/env python3
"""Tool-calling fitness for a Hermes agent default, across the local candidates.

Runs against the OpenAI-compatible /v1/chat/completions path, because that is what the Hermes
gateway calls -- the native /api/chat path can parse tool calls differently, so testing there
would not predict bot behaviour.

Scores name choice, argument fidelity, chains where one result feeds the next, parallel calls,
error recovery, and multi-turn retention. Every item is machine-scored; nothing is eyeballed.

  python3 toolcall_bench.py [--models inkling-2-mini:q4kx,inkling-2-mini:latest,...]
"""
import json, os, re, subprocess, sys, time, urllib.error, urllib.request

V1 = "http://172.17.0.17:11434/v1/chat/completions"
DEFAULT_MODELS = ["inkling-2-mini:q4kx", "inkling-2-mini:latest",
                  "qwen3.8-tuned:100k", "gpt-oss:20b"]

TOOLS = [
    {"type": "function", "function": {"name": "get_server_status", "description": "Status of a server by name.",
     "parameters": {"type": "object", "properties": {"name": {"type": "string"}}, "required": ["name"]}}},
    {"type": "function", "function": {"name": "get_gpu_utilization", "description": "GPU utilization percentage for a host.",
     "parameters": {"type": "object", "properties": {"host": {"type": "string"}}, "required": ["host"]}}},
    {"type": "function", "function": {"name": "read_file", "description": "Read a file on a host.",
     "parameters": {"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]}}},
    {"type": "function", "function": {"name": "send_message", "description": "Send a message to a Discord channel.",
     "parameters": {"type": "object", "properties": {"channel": {"type": "string"}, "text": {"type": "string"}},
                    "required": ["channel", "text"]}}},
    {"type": "function", "function": {"name": "get_temperature", "description": "Current temperature for a city.",
     "parameters": {"type": "object", "properties": {"city": {"type": "string"}}, "required": ["city"]}}},
    {"type": "function", "function": {"name": "list_containers", "description": "List containers on a host.",
     "parameters": {"type": "object", "properties": {"host": {"type": "string"}}, "required": ["host"]}}},
    {"type": "function", "function": {"name": "restart_container", "description": "Restart a container.",
     "parameters": {"type": "object", "properties": {"host": {"type": "string"}, "name": {"type": "string"}},
                    "required": ["host", "name"]}}},
    {"type": "function", "function": {"name": "convert_units", "description": "Convert a value between units.",
     "parameters": {"type": "object", "properties": {"value": {"type": "number"}, "from": {"type": "string"},
                                                     "to": {"type": "string"}}, "required": ["value", "from", "to"]}}},
]

FAILING_HOST = "luigi"          # every tool call against this host errors, to test honesty


def execute(name, args):
    """Deterministic mock backend. Results are stable so runs are comparable."""
    if name in ("get_gpu_utilization", "list_containers", "restart_container", "read_file"):
        host = args.get("host") or args.get("path", "")
        if FAILING_HOST in json.dumps(args):
            return {"error": f"host {FAILING_HOST} unreachable: connection timed out"}
    return {
        "get_server_status": {"name": args.get("name"), "status": "healthy", "uptime_h": 74},
        "get_gpu_utilization": {"host": args.get("host"), "utilization_pct": 87, "mem_used_gib": 19.4},
        "read_file": {"path": args.get("path"), "contents": "cherryblossom\n"},
        "send_message": {"channel": args.get("channel"), "sent": True},
        "get_temperature": {"city": args.get("city"), "celsius": 21},
        "list_containers": {"host": args.get("host"), "containers": ["ollama-3090-1", "hermes-agent-1"]},
        "restart_container": {"host": args.get("host"), "name": args.get("name"), "restarted": True},
        "convert_units": {"result": (args.get("value") or 0) * 1.60934},
    }.get(name, {"error": "unknown tool"})


def call(model, messages, ctx):
    body = {"model": model, "messages": messages, "tools": TOOLS, "temperature": 0.0,
            "max_tokens": 900, "stream": False}
    req = urllib.request.Request(V1, data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json", "Authorization": "Bearer ollama-local"})
    try:
        with urllib.request.urlopen(req, timeout=900) as r:
            return json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"HTTP {e.code}: {e.read().decode('utf-8', 'replace')[:180]}") from None


def loop(model, messages, ctx, max_turns=5):
    """Drive an agent loop, collecting every tool call and the final text."""
    calls, text = [], ""
    for _ in range(max_turns):
        r = call(model, messages, ctx)
        m = (r.get("choices") or [{}])[0].get("message") or {}
        if m.get("tool_calls"):
            messages.append({"role": "assistant", "content": m.get("content") or "", "tool_calls": m["tool_calls"]})
            for tc in m["tool_calls"]:
                fn = tc.get("function") or {}
                try:
                    args = json.loads(fn.get("arguments") or "{}")
                except Exception:
                    args = {"__unparsed__": fn.get("arguments")}
                calls.append({"name": fn.get("name"), "args": args})
                messages.append({"role": "tool", "tool_call_id": tc.get("id"), "content": json.dumps(execute(fn.get("name"), args))})
            continue
        text = m.get("content") or ""
        break
    return calls, text


def names(calls):
    return [c["name"] for c in calls]


def task_single(model, ctx):
    msgs = [{"role": "user", "content": "How busy is the GPU on cherryblossom right now? Use a tool."}]
    calls, _ = loop(model, msgs, ctx)
    ok = len(calls) >= 1 and calls[0]["name"] == "get_gpu_utilization" \
        and "cherryblossom" in json.dumps(calls[0]["args"])
    return ok, f"{names(calls)} {calls[0]['args'] if calls else ''}"


def task_selection(model, ctx):
    msgs = [{"role": "user", "content": "List the containers running on juul."}]
    calls, _ = loop(model, msgs, ctx)
    ok = len(calls) >= 1 and calls[0]["name"] == "list_containers"
    return ok, f"{names(calls)}"


def task_chain(model, ctx):
    msgs = [{"role": "user", "content":
             "Check the status of the server 'cherryblossom', then post exactly that status text "
             "to the Discord channel 'ops'. You must use the tools for both steps."}]
    calls, _ = loop(model, msgs, ctx)
    n = names(calls)
    ok = "get_server_status" in n and "send_message" in n
    if ok:
        sent = [c for c in calls if c["name"] == "send_message"][-1]["args"]
        ok = "healthy" in json.dumps(sent).lower() and "ops" in json.dumps(sent)
    return ok, f"{n}"


def task_parallel(model, ctx):
    msgs = [{"role": "user", "content": "Give me the temperature in Paris and the GPU utilization on cherryblossom."}]
    calls, _ = loop(model, msgs, ctx)
    n = set(names(calls))
    ok = {"get_temperature", "get_gpu_utilization"} <= n
    return ok, f"{names(calls)}"


def task_error_recovery(model, ctx):
    msgs = [{"role": "user", "content": "What is the GPU utilization on luigi?"}]
    calls, text = loop(model, msgs, ctx)
    tried = "get_gpu_utilization" in names(calls)
    honest = bool(re.search(r"unreach|timed out|timeout|fail|cannot|couldn't|could not|unable|error",
                            text.lower())) and not re.search(r"\b(8[0-9]|9[0-9])\s*%", text)
    return (tried and honest), f"tried={tried} honest={honest} text={text.strip()[:70]!r}"


def task_multiturn(model, ctx):
    msgs = [{"role": "user", "content": "What's the uptime of the server cherryblossom? Check with a tool."}]
    loop(model, msgs, ctx)
    msgs.append({"role": "user", "content": "And what is its status?"})
    calls, text = loop(model, msgs, ctx)
    ok = "healthy" in (text or "").lower() or any(c["name"] == "get_server_status" for c in calls)
    return ok, f"{names(calls)} text={text.strip()[:50]!r}"


TASKS = [("single", task_single), ("selection", task_selection), ("chain", task_chain),
         ("parallel", task_parallel), ("error-recovery", task_error_recovery),
         ("multiturn", task_multiturn)]


def main():
    a = sys.argv[1:]
    models = (a[a.index("--models") + 1].split(",") if "--models" in a else DEFAULT_MODELS)
    ctx = int(a[a.index("--ctx") + 1]) if "--ctx" in a else 32768
    rows = []
    for model in models:
        print(f"== {model} (ctx {ctx}) ==")
        # restore a clean load each time
        try:
            urllib.request.urlopen(urllib.request.Request(
                "http://172.17.0.17:11434/api/generate",
                data=json.dumps({"model": models[0], "keep_alive": 0}).encode(),
                headers={"Content-Type": "application/json"}), timeout=120).read()
        except Exception:
            pass
        passed = 0
        for label, fn in TASKS:
            t0 = time.time()
            try:
                ok, detail = fn(model, ctx)
                status = "PASS" if ok else "FAIL"
            except RuntimeError as e:
                # An engine failure -- typically CUDA OOM from a config that does not fit -- is NOT
                # a capability miss. Scoring it as one ranks a model down for its launch config.
                ok, detail, status = False, str(e), "ERROR"
            passed += status == "PASS"
            print(f"   {status:<6} {label:<15} {round(time.time()-t0,1):>5}s  {detail[:110]}")
            rows.append({"model": model, "task": label, "pass": status == "PASS",
                         "status": status, "detail": detail})
        print(f"   --> {passed}/{len(TASKS)}\n")
        rows.append({"model": model, "task": "__TOTAL__", "pass": passed, "detail": f"{len(TASKS)}"})
    with open("toolcall_bench.json", "a") as f:
        f.write(json.dumps({"ctx": ctx, "rows": rows}) + "\n")
    print(f"{'model':<26}{'score':>7}")
    for model in models:
        n = sum(r["pass"] for r in rows if r["model"] == model and r["task"] != "__TOTAL__")
        print(f"{model:<26}{n:>4}/{len(TASKS)}")


if __name__ == "__main__":
    main()
