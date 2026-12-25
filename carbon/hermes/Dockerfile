FROM nousresearch/hermes-agent:latest

# Add hermes user to docker group (GID 968 on carbon) so it can use docker.sock
# for host actions (docker ps/logs/exec). gosu in the entrypoint drops
# supplementary groups, so group_add in compose only reaches PID 1 — hermes
# itself must be a member.
RUN groupadd -g 968 docker && usermod -aG docker hermes

# Proxies `nvidia-smi` into the llama.cpp container, which owns the GPU. No
# driver is visible in here, but the agent types the bare command regardless.
COPY nvidia-smi-shim.sh /usr/local/bin/nvidia-smi
RUN chmod +x /usr/local/bin/nvidia-smi
