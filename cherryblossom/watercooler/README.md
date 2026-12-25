# Watercooler bot

A second, locked-down Hermes profile that answers **anyone** in
`#tech-watercooler` (`1084957639768813608`) in a private friend Discord server.

It exists because the main Hermes container (`cherryblossom-hermes-agent-1`,
bot `juulbot`) cannot safely be opened to other people: it has
`/var/run/docker.sock` mounted, the whole compose stack read-write, `GH_TOKEN`
and provider keys in its environment, and `MEMORY.md` / `USER.md` / infra skills
in its system prompt. This one has none of that.

## Why a second Discord application

Hermes allows exactly one gateway connection per bot token (a duplicate gets
its adapter parked), and the channel-scoped gate only applies to a bot whose
adapter has an *empty* user allowlist. So the public channel needs its own bot.

Tried and rejected: `gateway.profile_routes` routing the channel to a second
profile under `juulbot`. The auth check for a shared bot deliberately reads
"the transport home" (the default profile's `.env`), so the routed turn stays
owner-only — it would have silently dropped every non-owner message.

## Authorization model

| Gate | Value | Effect |
|---|---|---|
| `DISCORD_ALLOWED_USERS` | *(empty)* | no per-user allowlist |
| `DISCORD_ALLOWED_ROLES` | `861273872144924692` (`@everyone`) | any member of the guild |
| `DISCORD_ALLOWED_CHANNELS` | `1084957639768813608` | hard whitelist — server channels only |
| `DISCORD_FREE_RESPONSE_CHANNELS` | `1084957639768813608` | answers without an `@mention` |

The role gate rather than `DISCORD_ALLOW_ALL_USERS=true` is deliberate: it
satisfies the runner-level authorization check through the adapter's
`role_authorized` path while leaving **DMs denied** — an allow-all bot can be
DM'd by any member.

First verified against Hermes v0.22.5 by probe: a guild message from a member
holding `@everyone` was admitted and a DM was not, and `DISCORD_ALLOWED_CHANNELS`
on its own was **not** enough (the runner ingress gate denied it), so the role
gate is what makes it work.

Re-checked in the 1.1.1 source (`gateway/authz_mixin.py`,
`plugins/platforms/discord/adapter_authorization.py`): the gateway still admits
an event the adapter marked `role_authorized`, and otherwise denies by default
when no allowlist is set. A role only counts in a DM when
`discord.dm_role_auth_guild` is set, which this bot does not set, so DMs stay
denied.

## Isolation

- Own container, own `HERMES_HOME` (`watercooler/home`). No docker socket, no
  compose mount, no `GH_TOKEN`, no dashboard credentials, no shared workspace.
- Own Docker network (`watercooler`), so it cannot resolve or reach sibling
  services (node-exporter, Grafana, Prometheus, the Hermes dashboard). The one
  exception is SearXNG, which joins this network to serve `web_search`.
- The lockdown is `watercooler/managed/config.yaml`, read-only in the
  container at `/srv/watercooler/managed` (`HERMES_MANAGED_DIR`, Hermes managed
  scope): it is merged over the live `watercooler/home/config.yaml` and its keys
  cannot be changed from inside. It fails closed: the container refuses to start
  without it, and its healthcheck stops the bot if it disappears while running.
- No context files, no API server, no user profile. DMs are ignored
  (`unauthorized_dm_behavior: ignore`), so everything it remembers was said in
  the channel.

## Tools

A fixed list (`platform_toolsets.discord`), everything else suppressed by
`agent.disabled_toolsets`. Model: `deepseek-v4.1-flash-1214` on DigitalOcean;
images go to `kimi-k3.1-pro`.

| Tool | Reaches |
|---|---|
| `web_search` | SearXNG on this stack |
| `web_extract` | nothing: left without a backend on purpose, so the bot searches but does not read pages, and SOUL.md tells it not to try. It would need `web.extract_backend` and a key or a local server. It refuses private, tailnet, CGNAT and metadata addresses (`utils/url_safety`); it shares the `web` toolset with search, so it cannot be hidden alone |
| `vision_analyze` | images posted in the channel |
| `image_generate` | DigitalOcean `openai-gpt-image-2` on the model's token (OpenAI's moderation applies); saved under `cache/generated/images` |
| `text_to_speech` | Edge TTS; writes only under `cache/audio` (`HERMES_WRITE_SAFE_ROOT`) |
| `memory`, `session_search`, `skills`, `cronjob` | this bot's own home, shared by the channel |
| `execute_code` | the code sandbox below |

Not here: `terminal`, `file`, `browser`, video generation and the Discord
admin tools. Images come from DigitalOcean, not the local Forge on the 3090:
each Forge image would evict juulbot's model from the GPU, Forge's API also
changes checkpoints and restarts the server, and its Pony checkpoint is made
for NSFW. Composite toolsets (`coding`,
`debugging`) must not be in `disabled_toolsets`: suppression is per tool, and
they contain `web_search`, `memory` and the rest. Tool search (deferral) is
off: with about a dozen tools, every one goes to the model up front.

Plugins: only `unkernel`, the sandbox's backend. `platform_toolsets` alone does
not disable plugin toolsets: with the mobile app connector enabled, Discord got
`mobile_device`, whose tools read a paired phone's location, health data,
contacts and calendar.

Commands: anyone can `/new`, `/reset`, `/retry`, `/undo` and `/stop` (plus
`/help` and `/whoami`); every other command is the owner's
(`group_allow_admin_from`).

## Code sandbox

`execute_code` runs Python in an [unkernel](https://unkernel.dev) guest: an
aarch64 Linux kernel compiled to WebAssembly, run by an unprivileged Node
process inside this container, through the
[hermes-unkernel-plugin](https://github.com/khayyamsaleem/hermes-unkernel-plugin)
terminal backend.

- One guest per session (about 0.6 s to boot), powered off after 5 idle
  minutes. Nothing persists.
- No guest network, no workspace mount. Scripts reach the web only by calling
  the bot's own tools, which apply the checks above.
- The Node process hosting the guest runs under Node's permission model: it can
  read only unkernel's package, the guest image, the tools dir and its own
  script; it cannot write, start processes, load addons or open sockets.
- Read-only `/opt/tools`: a standalone CPython 3.13 with numpy, pandas and
  sympy, hash-locked in `sandbox/requirements.txt`.
- The guest's environment is a minimal allowlist: no tokens.

`watercooler-sandbox` builds it: a one-shot service that fetches the plugin
at a pinned commit (checked by a hash over its files) and the Python build
(sha256), installs the locked wheels, fetches unkernel's npm package and the
Debian guest image through the plugin's `assets.py` (checked against the hashes
the plugin records for `UNKERNEL_VERSION`), and writes two named volumes that
the bot mounts read-only. The bot downloads nothing at run time. The pins live in `docker-compose.watercooler.yml` and reach
both services, so a pin change rebuilds and recreates the bot. A deploy that
changes nothing is a no-op.

The bot waits for the build (`service_completed_successfully`), and its
entrypoint and healthcheck require the plugin, `python3` and the guest image as
well as the lockdown. That matters because without the plugin, Hermes would run
`execute_code` in this container after an approval prompt. As a backstop,
`approvals` is manual and admin-only.

The trust boundary is unkernel's wasm module and its Node glue, which are young
and unaudited, and they run in the container that holds the bot's tokens; the
permission model narrows what an escape into that Node process could reach. Treat
the sandbox as a strong fence for friends' scripts, not as a hardened boundary
for hostile code.

## Setup

1. Create the Discord application + bot (Developer Portal). Enable both
   **Privileged Gateway Intents** (Server Members Intent is what makes the
   role gate reliable). Invite it to the server with the *Recommended*
   permission integer `309237763136`.
2. Restrict it server-side: deny **View Channel** for `@everyone` and grant it
   only on `#tech-watercooler`. (Discord's own permissions are the outer fence;
   the env gates above are the inner one.)
3. Add the token to the stack `.env`:

   ```sh
   echo 'DISCORD_WATERCOOLER_BOT_TOKEN=<token>' >> /home/khayyam/server/cherryblossom/.env
   chmod 600 /home/khayyam/server/cherryblossom/.env
   ```

4. Recreate it with the token. It is part of the cherryblossom stack (included
   from `docker-compose.yml`), so every deploy starts it; without a token it
   idles with "No messaging platforms enabled". The token changes the
   service's config, so the next deploy picks it up, or right away:

   ```sh
   cd /home/khayyam/server/cherryblossom
   docker compose up -d hermes-watercooler
   ```

## Verify

```sh
docker logs hermes-watercooler --tail 50                 # bot online, no auth errors
docker exec hermes-watercooler getent hosts ollama-gateway || echo "no sibling DNS: good"
docker exec hermes-watercooler printenv DISCORD_ALLOWED_ROLES DISCORD_ALLOWED_CHANNELS
docker exec hermes-watercooler hermes tools list --platform discord   # only the tools above
docker logs watercooler-sandbox                          # "plugin is current", "tools are current"
```

DM the bot from your own account (you are on no allowlist here): the model
must not answer.

Then have someone other than the owner post in `#tech-watercooler` — the bot
should reply inline, with no mention.

## Rollback

Deploys start it again, so `docker compose stop` only lasts until the next one.

- Take it offline: remove the `DISCORD_WATERCOOLER_BOT_TOKEN` line from `.env`
  and run `docker compose up -d hermes-watercooler`. It stays up, idle and
  disconnected.
- Remove it: drop `docker-compose.watercooler.yml` from the `include:` list in
  `docker-compose.yml` and merge. The next deploy removes both containers as
  orphans; `watercooler/home` and the two sandbox volumes stay
  (`docker volume rm cherryblossom_watercooler-plugins cherryblossom_watercooler-sandbox`).
- Drop code execution only: remove `code_execution` from
  `platform_toolsets.discord` (and add it back to `disabled_toolsets`).

Nothing here touches the main `hermes-agent` service or the `juulbot` token.
