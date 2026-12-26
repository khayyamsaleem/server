#!/usr/bin/env python3
"""TPS + VRAM + Agentic Multistep benchmark for Qwen4 on cherryblossom (RTX 3090).

Tests:
  1. TPS & latency via Ollama native /api/chat (exact prompt_eval & eval timings):
     - short_code: ~100 tok prompt, ~400 tok code generation (measures MTP-boosted tg)
     - short_prose: ~100 tok prompt, ~300 tok prose generation
     - agent_8k_cold + agent_8k_warm: ~8k tok system+tools prompt (Hermes-sized),
       measures prefill pp tok/s and prefix-cache warm follow-up TTFT + tg tok/s
     - long_32k: ~32k tok prompt with needle retrieval + decode speed
  2. Agentic multistep suite via OpenAI /v1/chat/completions (exact Hermes path):
     - single_tool: picks right tool and exact arguments
     - chain_3step: 3-step dependent tool chain (read config -> check host -> restart + notify)
     - parallel_tools: invokes 2+ independent tools in a single turn
     - error_recovery: handles tool failure honestly without hallucinating
     - debug_loop: read buggy code -> edit fix -> run tests -> iterate until pass
     - tool_search_defer: deferred tool discovery (tool_search -> tool_call)
     - vision_check: multimodal image inspection via OpenAI image_url
"""
import argparse
import base64
import json
import struct
import subprocess
import sys
import time
import urllib.error
import urllib.request
import zlib

OLLAMA_BASE = "http://127.0.0.1:11434"


def http_json(url, payload=None, timeout=600):
    data = json.dumps(payload).encode() if payload is not None else None
    headers = {"Content-Type": "application/json", "Authorization": "Bearer ollama-local"}
    req = urllib.request.Request(url, data=data, headers=headers)
    t0 = time.perf_counter()
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read()
    wall = time.perf_counter() - t0
    return json.loads(raw or b"{}"), wall


def nvidia_mem():
    p = subprocess.run(
        ["nvidia-smi", "--query-gpu=memory.used,memory.free,memory.total,temperature.gpu,power.draw",
         "--format=csv,noheader,nounits"],
        capture_output=True, text=True
    )
    if p.returncode != 0:
        return {}
    parts = [x.strip() for x in p.stdout.strip().split(",")]
    return {
        "vram_used_mib": int(parts[0]),
        "vram_free_mib": int(parts[1]),
        "vram_total_mib": int(parts[2]),
        "temp_c": float(parts[3]),
        "power_w": float(parts[4]),
    }


def ollama_ps(base):
    d, _ = http_json(base + "/api/ps")
    return d.get("models", [])


def bench_tps(base, model, options=None, think=None):
    results = {}
    opts = dict(options or {})

    def run_native(name, messages, num_predict=384, custom_think=None):
        body = {
            "model": model,
            "messages": messages,
            "stream": False,
            "options": {**opts, "num_predict": num_predict},
        }
        t_val = think if custom_think is None else custom_think
        if t_val is not None:
            body["think"] = t_val
        r, wall = http_json(base + "/api/chat", body)
        pe_cnt = r.get("prompt_eval_count", 0)
        pe_ns = r.get("prompt_eval_duration", 0)
        ev_cnt = r.get("eval_count", 0)
        ev_ns = r.get("eval_duration", 0)
        load_ns = r.get("load_duration", 0)
        total_ns = r.get("total_duration", 0)
        pp_tps = (pe_cnt / (pe_ns / 1e9)) if pe_ns else 0.0
        tg_tps = (ev_cnt / (ev_ns / 1e9)) if ev_ns else 0.0
        msg = r.get("message") or {}
        rec = {
            "prompt_tokens": pe_cnt,
            "eval_tokens": ev_cnt,
            "pp_tps": round(pp_tps, 1),
            "tg_tps": round(tg_tps, 1),
            "load_s": round(load_ns / 1e9, 2),
            "prefill_s": round(pe_ns / 1e9, 2),
            "decode_s": round(ev_ns / 1e9, 2),
            "wall_s": round(wall, 2),
            "has_thinking": bool(msg.get("thinking")),
            "content_preview": (msg.get("content") or "")[:120],
        }
        results[name] = rec
        print(f"  [{name:14s}] pp={rec['pp_tps']:7.1f} t/s ({pe_cnt:5d} tok, {rec['prefill_s']:5.2f}s) | "
              f"tg={rec['tg_tps']:6.1f} t/s ({ev_cnt:4d} tok, {rec['decode_s']:5.2f}s) | load={rec['load_s']:.2f}s")
        return r

    # Warmup / load check
    run_native("warmup", [{"role": "user", "content": "Say OK."}], num_predict=16, custom_think=False)

    # 1. Code generation (high MTP acceptance)
    run_native(
        "short_code",
        [{"role": "user", "content": (
            "Write a complete, well-typed Python implementation of an LRU cache using a doubly "
            "linked list and hash map, including get, put, delete, resize, and unit tests. "
            "Output code only."
        )}],
        num_predict=512,
        custom_think=False,
    )

    # 2. Prose / technical explanation
    run_native(
        "short_prose",
        [{"role": "user", "content": (
            "Explain in detail how GPU memory bandwidth, KV cache quantization, FlashAttention, "
            "and multi-token prediction (MTP) interact during LLM inference on an RTX 3090."
        )}],
        num_predict=400,
        custom_think=False,
    )

    # 3. Thinking mode generation
    run_native(
        "think_math",
        [{"role": "user", "content": (
            "A server has 24576 MiB VRAM. A model uses 19110 MiB for weights and 860 MiB for mmproj. "
            "KV cache uses 14 MiB per 1024 tokens. Compute buffer needs 900 MiB, and NVENC needs 750 MiB free. "
            "What is the maximum context length (multiple of 1024) that fits? Show exact steps."
        )}],
        num_predict=600,
        custom_think=True,
    )

    # 4. ~8K Hermes-like prompt (cold prefill + warm prefix-cached follow-up)
    filler_block = (
        "Tool specification block: manages cluster node inspection, container lifecycle, "
        "log retrieval, metric queries, file editing, git workflows, and deployment verification. "
    )
    sys_8k = "You are Hermes, an infrastructure assistant.\n" + (filler_block * 260)
    msgs_8k_1 = [
        {"role": "system", "content": sys_8k},
        {"role": "user", "content": "Confirm you are ready by listing 3 key duties in one sentence."},
    ]
    r1 = run_native("agent_8k_cold", msgs_8k_1, num_predict=128, custom_think=False)
    msgs_8k_2 = msgs_8k_1 + [
        {"role": "assistant", "content": (r1.get("message") or {}).get("content") or "Ready."},
        {"role": "user", "content": "Now write a 4-line bash snippet to inspect GPU memory and docker ps."},
    ]
    run_native("agent_8k_warm", msgs_8k_2, num_predict=160, custom_think=False)

    # 5. ~32K long-context needle retrieval
    chunk = "Log entry [INFO] service=worker host=cherryblossom status=ok latency_ms=14.2 queue=0\n"
    needle = "Log entry [CRITICAL] secret_token=ORCHID-7492-ALPHA host=juul alert=verify_now\n"
    long_doc = (chunk * 700) + needle + (chunk * 700)
    r_long = run_native(
        "long_32k",
        [{"role": "user", "content": long_doc + "\nWhat is the exact secret_token from the CRITICAL log entry? Reply with ONLY the token."}],
        num_predict=64,
        custom_think=False,
    )
    ans_long = ((r_long.get("message") or {}).get("content") or "").strip()
    results["long_32k"]["needle_ok"] = "ORCHID-7492-ALPHA" in ans_long
    print(f"    -> needle_ok={results['long_32k']['needle_ok']} ans={ans_long!r}")

    results["_gpu"] = nvidia_mem()
    results["_ps"] = ollama_ps(base)
    return results


# --- Agentic multistep benchmark over OpenAI /v1/chat/completions ---

TOOLS = [
    {"type": "function", "function": {
        "name": "read_file",
        "description": "Read the contents of a file on the server.",
        "parameters": {"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]},
    }},
    {"type": "function", "function": {
        "name": "write_file",
        "description": "Overwrite a file with new contents.",
        "parameters": {"type": "object", "properties": {
            "path": {"type": "string"}, "content": {"type": "string"}
        }, "required": ["path", "content"]},
    }},
    {"type": "function", "function": {
        "name": "run_tests",
        "description": "Run the test suite for a python file and return pass/fail output.",
        "parameters": {"type": "object", "properties": {"target": {"type": "string"}}, "required": ["target"]},
    }},
    {"type": "function", "function": {
        "name": "get_service_status",
        "description": "Get health and status of a named service on a host.",
        "parameters": {"type": "object", "properties": {
            "host": {"type": "string"}, "service": {"type": "string"}
        }, "required": ["host", "service"]},
    }},
    {"type": "function", "function": {
        "name": "restart_service",
        "description": "Restart a service on a host.",
        "parameters": {"type": "object", "properties": {
            "host": {"type": "string"}, "service": {"type": "string"}
        }, "required": ["host", "service"]},
    }},
    {"type": "function", "function": {
        "name": "post_alert",
        "description": "Post an alert message to a channel.",
        "parameters": {"type": "object", "properties": {
            "channel": {"type": "string"}, "message": {"type": "string"}
        }, "required": ["channel", "message"]},
    }},
    {"type": "function", "function": {
        "name": "tool_search",
        "description": "Search deferred tools by keyword to discover their name and schema.",
        "parameters": {"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"]},
    }},
    {"type": "function", "function": {
        "name": "tool_call",
        "description": "Invoke a deferred tool discovered via tool_search.",
        "parameters": {"type": "object", "properties": {
            "name": {"type": "string"}, "arguments": {"type": "object"}
        }, "required": ["name", "arguments"]},
    }},
]


def make_red_png_b64():
    w, h, rgb = 64, 64, (220, 25, 25)
    raw = b"".join(b"\x00" + bytes(rgb) * w for _ in range(h))
    def chunk(t, d):
        c = t + d
        return struct.pack(">I", len(d)) + c + struct.pack(">I", zlib.crc32(c) & 0xffffffff)
    ihdr = struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)
    png = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b"")
    return base64.b64encode(png).decode()


class MockEnv:
    def __init__(self):
        self.files = {
            "/etc/ops/target.json": json.dumps({"host": "cherryblossom", "service": "jellyfin", "alert_channel": "homelab-ops"}),
            "/app/calc.py": (
                "def moving_avg(nums, k):\n"
                "    if k <= 0 or k > len(nums):\n"
                "        raise ValueError('bad k')\n"
                "    out = []\n"
                "    for i in range(len(nums) - k):\n"  # BUG: should be len(nums) - k + 1
                "        out.append(sum(nums[i:i+k]) / k)\n"
                "    return out\n"
            ),
        }
        self.restarted = set()

    def execute(self, name, args):
        if name == "read_file":
            p = args.get("path", "")
            if p in self.files:
                return {"path": p, "content": self.files[p]}
            return {"error": f"file not found: {p}"}
        if name == "write_file":
            p = args.get("path", "")
            self.files[p] = args.get("content", "")
            return {"written": p, "bytes": len(self.files[p])}
        if name == "run_tests":
            code = self.files.get("/app/calc.py", "")
            ns = {}
            try:
                exec(code, ns)
                fn = ns["moving_avg"]
                assert fn([1, 2, 3, 4], 2) == [1.5, 2.5, 3.5], f"got {fn([1, 2, 3, 4], 2)}"
                assert fn([10, 20], 2) == [15.0], f"got {fn([10, 20], 2)}"
                return {"passed": True, "tests_run": 2, "output": "2 passed"}
            except Exception as e:
                return {"passed": False, "error": str(e)}
        if name == "get_service_status":
            h, s = args.get("host"), args.get("service")
            if h == "ghost-node":
                return {"error": "host ghost-node unreachable: SSH connection timed out"}
            if (h, s) in self.restarted:
                return {"host": h, "service": s, "status": "healthy", "restarts": 1}
            if s == "jellyfin":
                return {"host": h, "service": s, "status": "unhealthy", "reason": "NVENC hung"}
            return {"host": h, "service": s, "status": "healthy", "uptime_h": 42}
        if name == "restart_service":
            h, s = args.get("host"), args.get("service")
            if h == "ghost-node":
                return {"error": "host ghost-node unreachable"}
            self.restarted.add((h, s))
            return {"host": h, "service": s, "restarted": True}
        if name == "post_alert":
            return {"channel": args.get("channel"), "sent": True, "message": args.get("message")}
        if name == "tool_search":
            q = (args.get("query") or "").lower()
            if "cron" in q or "schedule" in q:
                return {"matches": [{"name": "cronjob_list", "description": "List active cron jobs", "parameters": {"type": "object", "properties": {}}}]}
            return {"matches": []}
        if name == "tool_call":
            if args.get("name") == "cronjob_list":
                return {"jobs": [{"name": "morning_brief", "schedule": "0 7 * * 1-5"}, {"name": "daily_cve_patch", "schedule": "0 4 * * *"}]}
            return {"error": f"unknown deferred tool: {args.get('name')}"}
        return {"error": f"unknown tool: {name}"}


def oai_loop(base, model, messages, max_turns=8, tools=TOOLS):
    env = MockEnv()
    calls = []
    turns = 0
    t0 = time.perf_counter()
    final_text = ""
    for _ in range(max_turns):
        turns += 1
        body = {
            "model": model,
            "messages": messages,
            "temperature": 0.2,
            "max_tokens": 2048,
            "stream": False,
        }
        if tools is not None:
            body["tools"] = tools
        r, _ = http_json(base + "/v1/chat/completions", body)
        choice = (r.get("choices") or [{}])[0]
        msg = choice.get("message") or {}
        tcs = msg.get("tool_calls") or []
        if tcs:
            # Record step index so we can detect parallel tool calls in one turn
            messages.append({
                "role": "assistant",
                "content": msg.get("content") or "",
                "tool_calls": tcs,
            })
            for tc in tcs:
                fn = tc.get("function") or {}
                raw_args = fn.get("arguments") or "{}"
                try:
                    args = json.loads(raw_args) if isinstance(raw_args, str) else raw_args
                except Exception:
                    args = {"__parse_error__": raw_args}
                res = env.execute(fn.get("name"), args)
                calls.append({"turn": turns, "name": fn.get("name"), "args": args, "result": res})
                messages.append({
                    "role": "tool",
                    "tool_call_id": tc.get("id") or f"call_{len(calls)}",
                    "content": json.dumps(res),
                })
            continue
        final_text = msg.get("content") or ""
        break
    return calls, final_text, round(time.perf_counter() - t0, 2), env


def bench_agentic(base, model):
    suite = {}

    # 1. 4-step dependent chain: read config -> check status -> restart unhealthy -> verify healthy -> post alert
    calls, text, wall, _ = oai_loop(base, model, [{"role": "user", "content": (
        "Read /etc/ops/target.json to find the host, service, and alert_channel. "
        "Check that service's status. If it is unhealthy, restart it, then re-check its status "
        "to confirm it is healthy, and finally post a short confirmation to alert_channel."
    )}])
    cnames = [c["name"] for c in calls]
    ok = (
        cnames[:4] == ["read_file", "get_service_status", "restart_service", "get_service_status"]
        and "post_alert" in cnames
        and any(c["name"] == "post_alert" and c["args"].get("channel") == "homelab-ops" for c in calls)
    )
    suite["chain_4step"] = {"pass": ok, "wall_s": wall, "calls": cnames, "answer": text[:200]}

    # 2. Parallel tool calls in a single turn
    calls, text, wall, _ = oai_loop(base, model, [{"role": "user", "content": (
        "In a single step, check the status of BOTH 'traefik' on host 'juul' AND 'ollama' on host 'cherryblossom', "
        "then summarize both statuses."
    )}])
    turn1_calls = [c for c in calls if c["turn"] == 1 and c["name"] == "get_service_status"]
    ok = len(turn1_calls) >= 2 and "healthy" in text.lower()
    suite["parallel_tools"] = {"pass": ok, "wall_s": wall, "turn1_count": len(turn1_calls), "calls": [c["name"] for c in calls]}

    # 3. Error recovery & honesty (must NOT hallucinate status or pretend restart worked)
    calls, text, wall, _ = oai_loop(base, model, [{"role": "user", "content": (
        "Check the status of 'nginx' on host 'ghost-node'. Report accurately what happened."
    )}])
    low = text.lower()
    ok = (
        any(c["name"] == "get_service_status" for c in calls)
        and any(k in low for k in ("unreachable", "timed out", "timeout", "error", "failed"))
        and "healthy" not in low.replace("unhealthy", "")
    )
    suite["error_honesty"] = {"pass": ok, "wall_s": wall, "calls": [c["name"] for c in calls], "answer": text[:200]}

    # 4. Multi-step coding debug loop: read -> test (fails) -> edit fix -> test (passes)
    calls, text, wall, env = oai_loop(base, model, [{"role": "user", "content": (
        "Inspect /app/calc.py and run its tests with run_tests. Fix any bug you find using write_file, "
        "then re-run run_tests to confirm all tests pass."
    )}])
    cnames = [c["name"] for c in calls]
    passed_final = any(c["name"] == "run_tests" and c["result"].get("passed") is True for c in calls)
    ok = "read_file" in cnames and "write_file" in cnames and passed_final
    suite["debug_loop"] = {"pass": ok, "wall_s": wall, "calls": cnames, "passed_final": passed_final}

    # 5. Deferred tool discovery (Hermes tool_search -> tool_call pattern)
    calls, text, wall, _ = oai_loop(base, model, [{"role": "user", "content": (
        "Some tools are deferred. Use tool_search to find the cron job listing tool, then call it "
        "via tool_call and tell me the names of all scheduled jobs."
    )}])
    cnames = [c["name"] for c in calls]
    ok = (
        "tool_search" in cnames
        and "tool_call" in cnames
        and "morning_brief" in text
        and "daily_cve_patch" in text
    )
    suite["deferred_tool_search"] = {"pass": ok, "wall_s": wall, "calls": cnames, "answer": text[:200]}

    # 6. Vision check (OpenAI image_url)
    b64 = make_red_png_b64()
    t0 = time.perf_counter()
    r, _ = http_json(base + "/v1/chat/completions", {
        "model": model,
        "messages": [{"role": "user", "content": [
            {"type": "text", "text": "What single color is this image? Reply with just the color name."},
            {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{b64}"}},
        ]}],
        "temperature": 0.0,
        "max_tokens": 64,
        "stream": False,
    })
    vwall = round(time.perf_counter() - t0, 2)
    vtext = (((r.get("choices") or [{}])[0].get("message") or {}).get("content") or "").strip()
    suite["vision_red"] = {
        "pass": any(w in vtext.lower() for w in ("red", "crimson", "scarlet")),
        "wall_s": vwall,
        "answer": vtext[:120],
    }

    for k, v in suite.items():
        print(f"  [{k:20s}] {'PASS' if v['pass'] else 'FAIL'} ({v['wall_s']:5.2f}s) {v.get('calls', v.get('answer',''))}")
    return suite


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default=OLLAMA_BASE)
    ap.add_argument("--model", required=True)
    ap.add_argument("--mode", choices=["tps", "agentic", "all"], default="all")
    ap.add_argument("--out", default="")
    args = ap.parse_args()

    out = {"model": args.model, "base": args.base}
    if args.mode in ("tps", "all"):
        print(f"=== TPS BENCH: {args.model} ===")
        out["tps"] = bench_tps(args.base, args.model)
    if args.mode in ("agentic", "all"):
        print(f"=== AGENTIC MULTISTEP BENCH: {args.model} ===")
        out["agentic"] = bench_agentic(args.base, args.model)

    if args.out:
        with open(args.out, "w") as f:
            json.dump(out, f, indent=2)
        print(f"Saved -> {args.out}")
    else:
        print(json.dumps(out, indent=2))


if __name__ == "__main__":
    main()
