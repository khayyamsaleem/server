#!/usr/bin/env python3
"""Exact per-category byte accounting from a GGUF tensor table.

Sizes come from consecutive tensor offsets (format-agnostic, so mixed-quant
dynamic GGUFs need no type table); each tensor is padded to `general.alignment`,
so the residual error is <32 bytes per tensor.

  python3 gguf_accounting.py /path/to/model.gguf
"""
import collections, os, struct, sys

TYPE_NAMES = {
    0: "F32", 1: "F16", 2: "Q4_0", 3: "Q4_1", 6: "Q5_0", 7: "Q5_1", 8: "Q8_0", 9: "Q8_1",
    10: "Q2_K", 11: "Q3_K", 12: "Q4_K", 13: "Q5_K", 14: "Q6_K", 15: "Q8_K",
    16: "IQ2_XXS", 17: "IQ2_XS", 18: "IQ3_XXS", 19: "IQ1_S", 20: "IQ4_NL", 21: "IQ3_S",
    22: "IQ2_S", 23: "IQ4_XS", 24: "I8", 25: "I16", 26: "I32", 27: "I64", 28: "F64",
    29: "IQ1_M", 30: "BF16", 31: "Q4_0_4_4", 32: "Q4_0_4_8", 33: "Q4_0_8_8",
    34: "TQ1_0", 35: "TQ2_0", 36: "IQ4_NL_4_4", 37: "IQ4_NL_4_8", 38: "IQ4_NL_8_8",
    39: "MXFP4", 40: "NVFP4", 41: "Q1_0",
}


def rd(f, fmt):
    return struct.unpack(fmt, f.read(struct.calcsize(fmt)))[0]


def read_str(f):
    return f.read(struct.unpack("<Q", f.read(8))[0]).decode("utf-8", "replace")


SCALARS = {0: "<I", 2: "<H", 3: "<h", 4: "<I", 5: "<i", 6: "<f", 7: "<?", 10: "<Q", 11: "<q", 12: "<d"}


def read_val(f, t):
    if t == 8:
        return read_str(f)
    if t == 9:
        et = rd(f, "<I")
        return [read_val(f, et) for _ in range(struct.unpack("<Q", f.read(8))[0])]
    return rd(f, SCALARS[t])


def classify(name):
    # Unsloth dynamic quants name the expert banks `ffn_gate_exps` / `ffn_down_exps`,
    # so the expert test has to come before the plain-ffn one.
    if "exps" in name or "expert" in name:
        return "experts"
    if "token_embd" in name:
        return "token_embd"
    if name.startswith("output") or "lm_head" in name:
        return "lm_head"
    if "ffn" in name:
        return "dense_ffn"
    if "attn" in name:
        return "attn"
    return "other"


def main(path):
    size = os.path.getsize(path)
    f = open(path, "rb")
    assert f.read(4) == b"GGUF"
    ver = rd(f, "<I")
    n_tensors, n_kv = struct.unpack("<QQ", f.read(16))
    meta = {read_str(f): read_val(f, rd(f, "<I")) for _ in range(n_kv)}
    align = meta.get("general.alignment", 32) or 32
    infos = []
    for _ in range(n_tensors):
        name = read_str(f)
        nd = rd(f, "<I")
        dims = [struct.unpack("<Q", f.read(8))[0] for _ in range(nd)]
        tt = rd(f, "<I")
        off = struct.unpack("<Q", f.read(8))[0]
        infos.append((name, tt, off, dims))
    data_start = (f.tell() + align - 1) // align * align
    data_len = size - data_start
    infos.sort(key=lambda x: x[2])
    cat, types = collections.defaultdict(int), collections.Counter()
    for i, (name, tt, off, dims) in enumerate(infos):
        nxt = infos[i + 1][2] if i + 1 < len(infos) else data_len
        cat[classify(name)] += nxt - off
        types[TYPE_NAMES.get(tt, f"type{tt}")] += nxt - off
    total = sum(cat.values())
    print(f"file {os.path.basename(path)}  gguf_v{ver}  tensors={n_tensors}  align={align}")
    print(f"  on disk {size/1e9:.3f} GB   tensor data {data_len/1e9:.3f} GB   accounted {total/1e9:.3f} GB")
    print("\n  by category:")
    for k in ("token_embd", "attn", "dense_ffn", "experts", "lm_head", "other"):
        if cat.get(k):
            print(f"    {k:<11} {cat[k]/1e9:9.3f} GB  {100*cat[k]/total:5.1f}%")
    print("\n  by quant type:")
    for t, b in types.most_common():
        print(f"    {t:<12} {b/1e9:9.3f} GB  {100*b/total:5.1f}%")
    print("\n  by category x quant (GB):")
    cross = collections.defaultdict(lambda: collections.defaultdict(int))
    for i, (name, tt, off, dims) in enumerate(infos):
        nxt = infos[i + 1][2] if i + 1 < len(infos) else data_len
        cross[classify(name)][TYPE_NAMES.get(tt, f"type{tt}")] += nxt - off
    for c in ("experts", "attn", "token_embd", "dense_ffn", "lm_head", "other"):
        if cross.get(c):
            parts = sorted(cross[c].items(), key=lambda kv: -kv[1])
            print(f"    {c:<11} " + "  ".join(f"{t}={b/1e9:.2f}" for t, b in parts))
    print("\n  sample tensor names per category:")
    seen = collections.defaultdict(list)
    for name, tt, off, dims in infos:
        c = classify(name)
        if len(seen[c]) < 3:
            seen[c].append(name)
    for c in ("token_embd", "attn", "dense_ffn", "experts", "lm_head", "other"):
        if seen.get(c):
            print(f"    {c:<11} {', '.join(seen[c])}")
    n_experts = meta.get("inkling2_loop.expert_count")
    print("\n  metadata:")
    for k in ("general.parameter_count", "inkling2_loop.expert_count",
              "inkling2_loop.expert_weights_scale", "inkling2_loop.block_count",
              "inkling2_loop.loop.count", "inkling2_loop.loop.start", "inkling2_loop.loop.end"):
        if k in meta:
            print(f"    {k} = {meta[k]}")
    if n_experts:
        fixed = total - cat.get("experts", 0) - cat.get("lm_head", 0)
        bank, head = cat.get("experts", 0), cat.get("lm_head", 0)
        print(f"\n  bytes/token and decode ceiling (845 GB/s measured):")
        print(f"    fixed(dense+embd) {fixed/1e9:.3f} GB | expert bank {bank/1e9:.3f} GB | lm_head {head/1e9:.3f} GB")
        print(f"    {'top_k':>6} {'experts GB':>11} {'bytes/token GB':>15} {'ceiling tok/s':>14} {'59.7 tok/s is':>14}")
        for tk in (2, 4, 8, 12, 16, n_experts):
            eb = bank * tk / n_experts
            bt = (fixed + eb + head) / 1e9
            print(f"    {tk:>6} {eb:>11.3f} {bt:>15.3f} {845/bt:>14.0f} {100*59.7/(845/bt):>13.0f}%")


if __name__ == "__main__":
    main(sys.argv[1])
