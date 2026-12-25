# server

Docker Compose configurations for three homelab nodes connected via [Tailscale](https://tailscale.com/).

## Nodes

### juul

DigitalOcean VPS (Ubuntu). Public-facing edge and centralized monitoring hub.

**Stacks:**
- **networking** — Tailscale, Traefik (reverse proxy + Let's Encrypt via Cloudflare DNS), Watchtower
- **ci** — Jenkins, OTel Collector (pushes Jenkins metrics to VictoriaMetrics via OTLP)
- **monitoring** — VictoriaMetrics, Grafana, node-exporter, cAdvisor
- **logging** — Loki, Promtail

**Exposed services:**
| Domain | Backend |
|---|---|
| `p.k5m.sh` | Traefik dashboard |
| `ci.k5m.sh` | Jenkins |
| `g.k5m.sh` | Grafana |
| `jf.k5m.sh` | Jellyfin (on cherryblossom) |
| `t.k5m.sh` | Transmission (on cherryblossom) |
| `gpu.k5m.sh` | Open WebUI (on cherryblossom) |

### cherryblossom

On-prem server (Arch Linux) with NVIDIA GPU and attached storage.

**Stacks:**
- **media** — Jellyfin, jellyfin-exporter
- **torrenting** — Gluetun (NordVPN WireGuard), Transmission (Flood UI)
- **ai** — Ollama (GPU), PicoClaw gateway, Open WebUI, Envoy (Ollama metrics proxy)
- **monitoring** — node-exporter, cAdvisor, Promtail (ships logs to Loki on juul)
- **infra** — Watchtower

### carbon

Arch-based workstation (Omarchy) with a GTX 1080 Ti on a Thunderbolt eGPU. It runs a
llama.cpp server outside this repo (`~/Projects/llama-server`, host port 8080, started by
`llama-egpu.service` only while the eGPU is attached).

**Stack** (`carbon/`):
- **hermes-agent** — Hermes gateway + Webapp on :9119, using the local llama.cpp model
  (`hermes/managed/config.yaml`); host Docker via the socket, `nvidia-smi` proxied into the
  llama container
- **tailscale** — sidecar `carbon-docker` serving `svc:hermes-carbon` ->
  `https://hermes-carbon.<tailnet>.ts.net`

Jenkins deploys it like the other nodes, but an unreachable carbon only marks the build
unstable. carbon uses OpenSSH (Tailscale SSH off), with Jenkins' deploy key in
`~/.ssh/authorized_keys`, like cherryblossom.

## Setup

### Prerequisites

- Docker and Docker Compose v2
- Tailscale installed and authenticated on every node
- NVIDIA Container Toolkit on cherryblossom and carbon (for GPU access)

### Deployment

Each node has its own directory. From the node's directory:

```bash
# Copy and fill in the env file
cp .env.sample .env
vi .env

# Start all services
docker compose up -d
```

**juul** additionally requires `jul-jsonformatter.jar` in the directory (Jenkins JSON log formatter; not committed).

**cherryblossom** additionally requires:
- PicoClaw source at `/home/khayyam/dev/pico-claw` (built locally)
- Jellyfin media drive mounted at `/mnt/jellydrive-01`

**carbon** additionally requires:
- The llama.cpp server running on host port 8080 (`~/Projects/llama-server`)
- A logged-in `carbon_tailscale-state` volume (see the comment on `TS_AUTHKEY` in
  `carbon/docker-compose.yml`)

### Architecture

```
                                 Internet
                                    |
                        Cloudflare (proxied DNS)
                                    |
                                    v
+--------------------------- juul (DigitalOcean VPS) ---------------------------+
|                                                                               |
|  Traefik (TLS: Let's Encrypt via Cloudflare DNS challenge)                    |
|    +-- p.k5m.sh    Traefik dashboard                                          |
|    +-- ci.k5m.sh   Jenkins --> OTel Collector --+                             |
|    +-- g.k5m.sh    Grafana                      |                             |
|    +-- jf  t  gpu  code  forge                  v                             |
|        seerr  books  shelf  .k5m.sh      VictoriaMetrics        Loki          |
|                |                           |        ^            ^            |
|  Tailscale sidecar (juul-docker): Traefik egress; serves :8428 VM, :3100 Loki |
+----------------|---------------------------|--------|------------|------------+
                 | proxy                     | scrape | OTLP       | push
                 |                           |        |            |
                 |   Tailscale (tailnet: mango-hawksbill.ts.net)   |
                 |                           |        |            |
+----------------|---------------------------|--------|------------|------------+
|                v                           v        |            |            |
|  Tailscale sidecar (cherryblossom-docker) exporters  OTel Coll.  Promtail     |
|    TCP forward per service + svc:hermes -> https://hermes.<tailnet>.ts.net    |
|                                                                               |
|  media       Jellyfin (NVENC), Jellyseerr, Radarr, Sonarr, Cleanuparr         |
|  torrenting  Gluetun (AirVPN WireGuard)                                       |
|                +-- Transmission (Flood UI), Prowlarr, FlareSolverr, Shelfmark |
|  books       Calibre-Web Automated                                            |
|  ai          Envoy gateway --> Ollama (RTX 3090), Forge, ComfyUI              |
|                +-- Open WebUI, Hermes agent, OpenCode, Jupyter, SearXNG       |
|              gpu-yield                                                        |
|  monitoring  node-exporter, cAdvisor, DCGM, Jellyfin/Transmission/network     |
|              exporters, OTel Collector, Promtail                              |
|  infra       Watchtower                                                       |
|                                                                               |
+----------------------- cherryblossom (on-prem, RTX 3090) ---------------------+
```
