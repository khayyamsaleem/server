#!/usr/bin/env python3
"""Hardware ground truth for cherryblossom's RTX 3090: memory bandwidth + GEMM throughput.
Run inside a CUDA torch container. Prints JSON. Do NOT run while a model is loaded."""
import json, subprocess, time, torch

dev = "cuda"
torch.backends.cuda.matmul.allow_tf32 = True
torch.backends.cudnn.allow_tf32 = True
torch.cuda.init()
props = torch.cuda.get_device_properties(0)
out = {"name": props.name, "total_gib": round(props.total_memory / 2**30, 2),
       "sm_count": props.multi_processor_count, "cc": f"{props.major}.{props.minor}",
       "torch": torch.__version__, "cuda": torch.version.cuda}

def bw(nbytes_mb, iters=50):
    n = int(nbytes_mb * 2**20) // 4
    a = torch.empty(n, dtype=torch.float32, device=dev)
    b = torch.empty(n, dtype=torch.float32, device=dev)
    for _ in range(5):
        b.copy_(a)
    torch.cuda.synchronize()
    t0 = time.perf_counter()
    for _ in range(iters):
        b.copy_(a)
    torch.cuda.synchronize()
    dt = time.perf_counter() - t0
    return 2 * n * 4 * iters / dt / 1e9   # read+write

out["bw_copy_gbs_512mb"] = round(bw(512), 1)
out["bw_copy_gbs_2048mb"] = round(bw(2048, 20), 1)

def gemm(n, dtype, iters=20):
    a = torch.randn(n, n, dtype=dtype, device=dev)
    b = torch.randn(n, n, dtype=dtype, device=dev)
    for _ in range(3):
        torch.mm(a, b)
    torch.cuda.synchronize()
    ev0, ev1 = torch.cuda.Event(True), torch.cuda.Event(True)
    ev0.record()
    for _ in range(iters):
        torch.mm(a, b)
    ev1.record(); torch.cuda.synchronize()
    ms = ev0.elapsed_time(ev1) / iters
    return 2 * n**3 / (ms / 1000) / 1e12

for n in (4096, 8192):
    out[f"gemm_fp16_{n}_tflops"] = round(gemm(n, torch.float16), 1)
    out[f"gemm_bf16_{n}_tflops"] = round(gemm(n, torch.bfloat16), 1)

torch.backends.cuda.matmul.allow_tf32 = True
out["gemm_fp32_4096_tf32_tflops"] = round(gemm(4096, torch.float32, 10), 1)
torch.backends.cuda.matmul.allow_tf32 = False
out["gemm_fp32_4096_fp32_tflops"] = round(gemm(4096, torch.float32, 10), 1)

# clocks under load
try:
    q = "clocks.sm,clocks.mem,power.draw,temperature.gpu,utilization.gpu"
    out["clocks_under_load"] = subprocess.run(
        ["nvidia-smi", f"--query-gpu={q}", "--format=csv,noheader"],
        capture_output=True, text=True, timeout=10).stdout.strip()
except Exception as e:
    out["clocks_under_load"] = repr(e)

print(json.dumps(out, indent=1))
