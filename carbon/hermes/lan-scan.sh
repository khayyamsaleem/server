#!/bin/sh
# LAN inventory for the agent, in one shot. Interfaces and the default route
# first (so the subnet is known without guessing), then the neighbour table,
# then an ARP sweep of the local link (MACs and vendors) and an nmap ping
# sweep of the same subnet (hostnames). The container shares carbon's network
# namespace, so this is the real LAN, not a bridge. Raw sockets need root:
# sudo -n is allowed for exactly these two binaries (see the Dockerfile).
set -u

iface=$(ip -4 -o addr show scope global |
	awk '$2 !~ /^(docker|br-|veth|tailscale|lo)/ {print $2; exit}')
cidr=$(ip -4 -o addr show scope global | awk -v i="$iface" '$2 == i {print $4; exit}')

echo "== interfaces"
ip -br -4 addr show scope global
echo "== default route"
ip route show default
echo "== neighbours"
ip neigh show

if [ -z "${cidr:-}" ]; then
	echo "no LAN address found on the host" >&2
	exit 1
fi

echo "== arp sweep ($cidr on $iface)"
sudo -n /usr/sbin/arp-scan --interface="$iface" --ignoredups "$cidr" 2>&1 |
	grep -Ev '^WARNING|^Interface:'

echo "== nmap ping sweep ($cidr)"
sudo -n nmap -sn "$cidr" 2>&1 | grep -E 'Nmap scan report|MAC Address'
