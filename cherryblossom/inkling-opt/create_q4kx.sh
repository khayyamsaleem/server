#!/bin/sh
# Build inkling-2-mini:q4kx from the upstream UD-Q4_K_XL gguf.
#
# `ollama create` is a CLIENT command: it talks to a daemon, and the daemon (not the client)
# resolves the Modelfile's FROM paths. Those paths are /gguf/... (the host gguf) and
# /ollama-models/... (the existing mmproj blob), so the daemon has to see both. Pointing the
# client at the production daemon cannot work -- that daemon has no /gguf mount.
#
# So: run a throwaway daemon in a container that mounts the host gguf (ro) and the shared
# models volume (rw), create the tag into that shared volume, and stop. The tag then appears
# to the production daemon, which reads the same store. The production container is untouched.
set -eu
cd "$(dirname "$0")"

[ -f models/Inkling-2-Mini-UD-Q4_K_XL.gguf ] || { echo "gguf missing" >&2; exit 1; }
[ -f Modelfile.q4kx ] || { echo "Modelfile.q4kx missing" >&2; exit 1; }

echo "== building inkling-2-mini:q4kx =="
echo "gguf: $(ls -l models/Inkling-2-Mini-UD-Q4_K_XL.gguf | awk '{print $5}') bytes"
echo "modelfile:"; sed 's/^/  /' Modelfile.q4kx; echo

docker run --rm \
    -v "$PWD/models:/gguf:ro" \
    -v open-claw_ollama-data:/ollama-models \
    -v "$PWD/Modelfile.q4kx:/Modelfile:ro" \
    -e OLLAMA_MODELS=/ollama-models/models \
    --entrypoint /bin/sh \
    ollama/ollama:0.40.19 -c '
    ollama serve >/tmp/serve.log 2>&1 &
    i=0
    while [ "$i" -lt 90 ]; do
        ollama list >/dev/null 2>&1 && break
        i=$((i+1)); sleep 1
    done
    if ! ollama list >/dev/null 2>&1; then
        echo "throwaway daemon never came up:"; tail -20 /tmp/serve.log; exit 1
    fi
    echo "throwaway daemon ready after ${i}s"
    ollama create inkling-2-mini:q4kx -f /Modelfile
    rc=$?
    kill %1 2>/dev/null || true
    exit $rc
'

echo
echo "== result (read back through the production daemon) =="
docker exec cherryblossom-ollama-3090-1 ollama list | grep -E "q4kx|NAME" || echo "  q4kx NOT present"
echo "--- detail ---"
docker exec cherryblossom-ollama-3090-1 ollama show inkling-2-mini:q4kx 2>&1 | head -20
