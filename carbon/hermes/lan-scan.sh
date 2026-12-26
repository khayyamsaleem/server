#!/bin/sh
# LAN inventory for the agent, in one shot. The host's interfaces and default
# route first (so the subnet comes from the machine, not a guess), then a single
# merged device table: arp-scan supplies one row per live host with its MAC and
# OUI vendor, the nmap ping sweep supplies hostnames.
#
# One table, one line per device, already merged. An earlier version printed the
# two sweeps separately and the local model rebuilt the table itself, pairing
# MACs with the wrong IPs. Keep this output copyable as-is.
#
# The container shares carbon's network namespace, so this is the real LAN and
# not a bridge. Raw sockets need root: sudo -n is allowed for exactly these two
# binaries (see the Dockerfile).
set -u
tmpd=$(mktemp -d)
trap 'rm -rf "$tmpd"' EXIT

iface=$(ip -4 -o addr show scope global |
	awk '$2 !~ /^(docker|br-|veth|tailscale|lo)/ {print $2; exit}')
cidr=$(ip -4 -o addr show scope global | awk -v i="$iface" '$2 == i {print $4; exit}')

echo "== interfaces"
ip -br -4 addr show scope global
echo "== default route"
ip route show default

if [ -z "${cidr:-}" ]; then
	echo "no LAN address found on the host" >&2
	exit 1
fi

sudo -n /usr/sbin/arp-scan --interface="$iface" --ignoredups "$cidr" 2>/dev/null |
	awk -F'\t' '$1 ~ /^[0-9]+\./ { printf "%s\t%s\t%s\n", $1, $2, $3 }' \
		> "$tmpd/devices"

sudo -n nmap -sn "$cidr" 2>/dev/null | awk '
	/^Nmap scan report for/ {
		line = $0
		sub(/^Nmap scan report for /, "", line)
		if (match(line, /\(([0-9.]+)\)$/)) {
			printf "%s\t%s\n", substr(line, RSTART + 1, RLENGTH - 2), substr(line, 1, RSTART - 2)
		} else {
			printf "%s\t%s\n", line, "-"
		}
	}' > "$tmpd/names"

echo "== devices (report these lines verbatim, one per device)"
awk -F'\t' -v names="$tmpd/names" '
	BEGIN { while ((getline l < names) > 0) { split(l, f, "\t"); host[f[1]] = f[2] } }
	{ printf "%s\t%s\t%s\t%s\n", $1, $2, $3, (host[$1] == "" ? "-" : host[$1]) }
' "$tmpd/devices" | sort -t. -k1,1n -k2,2n -k3,3n -k4,4n |
	awk -F'\t' '{ printf "%-15s  %-17s  %-32s  %s\n", $1, $2, $3, $4 }'
