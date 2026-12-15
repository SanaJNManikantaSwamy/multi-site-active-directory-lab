#!/usr/bin/env bash
# Tear down the AD lab: stop samba, dhcpd and dhclient in the lab namespaces, delete them.
[[ $EUID -eq 0 ]] || { echo "run with sudo"; exit 1; }
STATE=/var/lib/adlab
for ns in dc1 dc2 hq-pc cork-pc rtr; do
    for pid in $(ip netns pids "$ns" 2>/dev/null); do kill "$pid" 2>/dev/null; done
done
sleep 1
for ns in dc1 dc2 hq-pc cork-pc rtr; do
    for pid in $(ip netns pids "$ns" 2>/dev/null); do kill -9 "$pid" 2>/dev/null; done
    ip netns del "$ns" 2>/dev/null
    rm -rf "/etc/netns/$ns"
done
rm -rf "$STATE"
echo "Lab down."
