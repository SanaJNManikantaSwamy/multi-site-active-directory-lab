#!/bin/sh
# dhclient script for the lab clients: apply the lease and record the DHCP options we test
# (DNS servers, domain name) instead of letting dhclient rewrite the host's /etc/resolv.conf.
# dhclient clears the environment, so work out which lab namespace we are in
NS=$(ip netns identify $$)
LEASE_OUT=/var/lib/adlab/$NS.lease
case "$reason" in
  BOUND|RENEW|REBIND|REBOOT)
    ip addr flush dev "$interface" scope global
    ip addr add "$new_ip_address/$new_subnet_mask" dev "$interface"
    ip route replace default via "$new_routers"
    {
      echo "ip=$new_ip_address"
      echo "router=$new_routers"
      echo "dns=$new_domain_name_servers"
      echo "domain=$new_domain_name"
    } > "$LEASE_OUT"
    # resolver for this client (ip netns exec bind-mounts /etc/netns/<ns>/resolv.conf)
    {
      echo "search $new_domain_name"
      for s in $new_domain_name_servers; do echo "nameserver $s"; done
    } > "/etc/netns/$NS/resolv.conf"
    ;;
esac
exit 0
