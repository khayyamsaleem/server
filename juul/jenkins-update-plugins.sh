#!/usr/bin/env bash
# Check and update active Jenkins plugins inside the running jenkins container
# using its built-in jenkins-plugin-cli. Emits JENKINS_PLUGINS_UPDATED=1 when
# updates are downloaded so CI can schedule a clean detached restart.
set -euo pipefail

CONTAINER="${JENKINS_CONTAINER:-juul-jenkins-1}"
PLUGIN_DIR="/var/jenkins_home/plugins"

if ! docker inspect -f '{{.State.Running}}' "$CONTAINER" 2>/dev/null | grep -q true; then
    echo "Container $CONTAINER is not running — skipping plugin update."
    exit 0
fi

# Build name:version list for active (non-disabled) plugins
INSTALLED=$(docker exec "$CONTAINER" sh -c '
    for jpi in /var/jenkins_home/plugins/*.jpi; do
        [ -f "$jpi" ] || continue
        [ -f "${jpi}.disabled" ] && continue
        name=$(basename "$jpi" .jpi)
        mf="/var/jenkins_home/plugins/${name}/META-INF/MANIFEST.MF"
        [ -f "$mf" ] || continue
        ver=$(grep -m1 "^Plugin-Version:" "$mf" | cut -d: -f2- | tr -d " \r")
        [ -n "$ver" ] && echo "${name}:${ver}"
    done
' | tr '\n' ' ')

if [ -z "${INSTALLED// }" ]; then
    echo "No active Jenkins plugins found."
    exit 0
fi

# Query available updates without downloading
UPDATES_RAW=$(docker exec "$CONTAINER" jenkins-plugin-cli \
    -d "$PLUGIN_DIR" \
    --no-download \
    --available-updates \
    --plugins $INSTALLED 2>&1)

TO_UPDATE=$(echo "$UPDATES_RAW" | awk '/ has an available update:/ {print $1}' | tr '\n' ' ')

if [ -z "${TO_UPDATE// }" ]; then
    echo "All Jenkins plugins are up to date."
    exit 0
fi

COUNT=$(echo "$TO_UPDATE" | wc -w)
echo "Updating $COUNT outdated Jenkins plugin(s)..."

# Backup existing .jpi archives on the host before overwriting
HOST_JHOME=$(docker inspect "$CONTAINER" --format '{{range .Mounts}}{{if eq .Destination "/var/jenkins_home"}}{{.Source}}{{end}}{{end}}')
if [ -n "$HOST_JHOME" ] && [ -d "$HOST_JHOME/plugins" ]; then
    BACKUP="/tmp/jenkins-plugins-backup-$(date +%Y%m%d-%H%M%S).tgz"
    (cd "$HOST_JHOME/plugins" && tar -czf "$BACKUP" *.jpi) 2>/dev/null || true
    echo "Backed up current plugin archives to $BACKUP"
fi

# Download latest compatible versions + dependencies directly as the jenkins user
docker exec "$CONTAINER" jenkins-plugin-cli \
    -d "$PLUGIN_DIR" \
    --latest true \
    --skip-failed-plugins \
    --plugins $TO_UPDATE

echo "JENKINS_PLUGINS_UPDATED=1"
