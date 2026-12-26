FROM nousresearch/hermes-agent:latest

# Add hermes user to docker group (GID 968 on carbon) so it can use docker.sock
# for host actions (docker ps/logs/exec). gosu in the entrypoint drops
# supplementary groups, so group_add in compose only reaches PID 1 — hermes
# itself must be a member.
RUN groupadd -g 968 docker && usermod -aG docker hermes

# LAN tooling. The container shares the host's network namespace
# (network_mode: host in docker-compose.yml), so these see the real LAN:
# iproute2 for `ip addr/neigh`, nmap and arp-scan for discovery, dnsutils and
# netcat for the follow-up probes a device hunt needs (PTR lookups, banners).
# ARP and SYN scans want euid 0 while the agent runs as hermes, so those two
# binaries get an explicit NOPASSWD rule and nothing else does.
RUN apt-get update \
 && apt-get install -y --no-install-recommends \
      iproute2 nmap arp-scan dnsutils netcat-openbsd sudo \
 && rm -rf /var/lib/apt/lists/* \
 && printf '%s\n' \
      'hermes ALL=(root) NOPASSWD: /usr/sbin/arp-scan, /usr/bin/nmap' \
      > /etc/sudoers.d/hermes-lan \
 && chmod 0440 /etc/sudoers.d/hermes-lan

# Proxies `nvidia-smi` into the llama.cpp container, which owns the GPU. No
# driver is visible in here, but the agent types the bare command regardless.
COPY nvidia-smi-shim.sh /usr/local/bin/nvidia-smi

# One command that answers "what is on this LAN": interfaces, default route,
# neighbour table, ARP sweep with MACs/vendors, then an nmap ping sweep.
COPY lan-scan.sh /usr/local/bin/lan-scan

RUN chmod +x /usr/local/bin/nvidia-smi /usr/local/bin/lan-scan
