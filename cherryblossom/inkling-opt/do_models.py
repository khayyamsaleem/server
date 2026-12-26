#!/usr/bin/env python3
"""List the models the DigitalOcean inference endpoint actually serves.

The config names `openai-gpt-oss-20b` for auxiliary compression and web_extract, and that call
404s ('model not found'), so the auxiliary path silently degrades to the local model. This reads
the key from the config in-process and prints only model IDs, never the credential.
"""
import json, re, urllib.request

CFG = "/home/khayyam/server/cherryblossom/hermes/managed/config.yaml"
txt = open(CFG).read()

# api_key lives under providers.digitalocean; it may be a literal or a ${VAR} reference
m = re.search(r"^  digitalocean:\n(?:.*\n)*?^\s+api_key:\s*(\S+)", txt, re.M)
if not m:
    raise SystemExit("could not locate digitalocean api_key")
key = m.group(1).strip().strip('"\'')
ref = re.fullmatch(r"\$\{(\w+)\}", key) or re.fullmatch(r"\$(\w+)", key)
if ref:
    import subprocess
    key = subprocess.run(["docker", "exec", "cherryblossom-hermes-agent-1", "printenv", ref.group(1)],
                         capture_output=True, text=True).stdout.strip()
print(f"key source: {'env ref ' + ref.group(1) if ref else 'literal'} (len {len(key)})")

req = urllib.request.Request("https://inference.do-ai.run/v1/models",
                            headers={"Authorization": f"Bearer {key}"})
try:
    d = json.loads(urllib.request.urlopen(req, timeout=40).read())
except Exception as e:
    raise SystemExit(f"model list failed: {e}")

items = d.get("data") or d.get("models") or []
ids = sorted(str(x.get("id") if isinstance(x, dict) else x) for x in items)
print(f"\n{len(ids)} models served:")
for i in ids:
    flag = "  <-- configured for auxiliary" if i in ("openai-gpt-oss-20b",) else ""
    print(f"  {i}{flag}")

cfg_names = re.findall(r"^\s{6}([\w.:-]+):\s*$", txt, re.M)
have = set(ids)
print("\nconfigured-but-absent (would 404):")
for n in sorted(set(cfg_names)):
    if n not in have and not n.startswith(("anthropic", "openai", "kimi", "deepseek", "glm", "qwen")):
        print(f"  {n}")
