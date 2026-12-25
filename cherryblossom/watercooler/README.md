# Watercooler bot

A second, deliberately inert Hermes profile that answers **anyone** in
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
  services — node-exporter, Grafana, Prometheus, the Hermes dashboard.
- **Zero tools** (`platform_toolsets.discord: []` plus an
  `agent.disabled_toolsets` suppression list). `web` is excluded on purpose:
  the web tools have no private-IP guard, so with them this container could
  fetch internal service URLs and read host metrics.
- **No plugins** (`plugins.enabled: []`). `platform_toolsets.discord: []` does
  not disable plugin toolsets: with the mobile app connector enabled, Discord
  got `mobile_device`, whose tools read a paired phone's location, health data,
  contacts and calendar. Bundled platform adapters such as Discord still load.
- The lockdown is `watercooler/managed/config.yaml`, read-only in the
  container at `/srv/watercooler/managed` (`HERMES_MANAGED_DIR`, Hermes managed
  scope): it is merged over the live `watercooler/home/config.yaml` and its keys
  cannot be changed from inside. It fails closed: the container refuses to start
  without it, and its healthcheck stops the bot if it disappears while running.
- No memory, no context files, no skills. It only knows what is typed in the
  channel.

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
docker exec hermes-watercooler hermes tools list --platform discord   # nothing "✓ enabled"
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
  `docker-compose.yml` and merge. The next deploy removes the container as an
  orphan; `watercooler/home` stays on disk.

Nothing here touches the main `hermes-agent` service or the `juulbot` token.
