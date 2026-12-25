#!/bin/sh
# nvidia-smi shim for the hermes container (same idea as cherryblossom's).
#
# This container has no NVIDIA driver and no /dev/nvidia* devices. The GTX 1080
# Ti belongs to the llama.cpp container (~/Projects/llama-server), which only
# runs while the eGPU is attached, so proxy the call into it. Arguments pass
# through unchanged.
GPU_CONTAINER="${GPU_CONTAINER:-llama-qwen35-4b-uncensored}"

if ! docker inspect -f '{{.State.Running}}' "$GPU_CONTAINER" 2>/dev/null | grep -qx true; then
    echo "nvidia-smi shim: GPU container '$GPU_CONTAINER' is not running." >&2
    echo "The GPU is a Thunderbolt eGPU; llama-egpu.service starts that container" >&2
    echo "only when the eGPU is attached. Check 'docker ps -a'." >&2
    exit 1
fi

exec docker exec "$GPU_CONTAINER" nvidia-smi "$@"
