#!/usr/bin/env bash
# Multi-site Active Directory lab: two Samba AD domain controllers in two AD sites, DHCP per site.
#
#   DUBLIN-HQ site 10.10.0.0/24                           CORK-BRANCH site 10.20.0.0/24
#   DC1 .5  (AD DS, DNS, Kerberos, DHCP)                  DC2 .5  (AD DS, DNS, Kerberos, DHCP)
#   hq-pc   (DHCP client)        ── [ WAN router ] ──     cork-pc (DHCP client)
#
# Needs Linux, root and: samba samba-ad-dc krb5-user smbclient ldb-tools dnsutils isc-dhcp-server isc-dhcp-client
#   sudo lab/up.sh && sudo python3 lab/adlab.py verify
set -euo pipefail
cd "$(dirname "$0")/.."
source config/lab.env
[[ $EUID -eq 0 ]] || { echo "run with sudo"; exit 1; }

# Samba's tools are Python: use the interpreter Samba was built for if the default one can't load it
SAMBA_PY=/usr/bin/python3
if ! "$SAMBA_PY" -c 'import ldb' 2>/dev/null; then
    for v in python3.12 python3.11 python3.13; do
        command -v "$v" >/dev/null && "$v" -c 'import ldb' 2>/dev/null && { SAMBA_PY=$(command -v "$v"); break; }
    done
fi
ST="$SAMBA_PY /usr/bin/samba-tool"
log() { echo "[$(date +%H:%M:%S)] $*"; }

lab/down.sh >/dev/null 2>&1 || true
mkdir -p "$STATE"
echo "$SAMBA_PY" > "$STATE/samba_python"

# ------------------------------------------------------------------ network
for ns in rtr dc1 dc2 hq-pc cork-pc; do
    ip netns add "$ns"; ip -n "$ns" link set lo up
    mkdir -p "/etc/netns/$ns"
done
ip netns exec rtr sysctl -qw net.ipv4.ip_forward=1
for site in hq:10.10.0.1 cork:10.20.0.1; do
    ip -n rtr link add "br-${site%%:*}" type bridge
    ip -n rtr addr add "${site#*:}/24" dev "br-${site%%:*}"
    ip -n rtr link set "br-${site%%:*}" up
done
ip netns exec rtr sysctl -qw net.bridge.bridge-nf-call-iptables=0 2>/dev/null || true
attach() {  # attach <ns> <bridge>
    ip link add eth0 netns "$1" type veth peer name "p-$1" netns rtr
    ip -n rtr link set "p-$1" master "$2" up
    ip -n "$1" link set eth0 up
}
attach dc1 br-hq;   attach hq-pc br-hq
attach dc2 br-cork; attach cork-pc br-cork
ip -n dc1 addr add "$DC1_IP/24" dev eth0; ip -n dc1 route add default via "$HQ_GW"
ip -n dc2 addr add "$DC2_IP/24" dev eth0; ip -n dc2 route add default via "$CORK_GW"

# Per-namespace resolver and Kerberos config (ip netns exec bind-mounts /etc/netns/<ns>/*)
krb5() {
    cat > "/etc/netns/$1/krb5.conf" <<EOF
[libdefaults]
    default_realm = $REALM
    dns_lookup_kdc = true
    dns_lookup_realm = false
EOF
}
for ns in dc1 dc2 hq-pc cork-pc; do krb5 "$ns"; done
printf 'search %s\nnameserver %s\n' "$DNS_DOMAIN" "$DC1_IP" > /etc/netns/dc1/resolv.conf
printf 'search %s\nnameserver %s\n' "$DNS_DOMAIN" "$DC1_IP" > /etc/netns/dc2/resolv.conf   # DC1 until DC2 is a DC
: > /etc/netns/hq-pc/resolv.conf; : > /etc/netns/cork-pc/resolv.conf

# Samba options shared by both DCs; point Samba's Python helpers at the right interpreter
py_opts=()
if [[ $SAMBA_PY != /usr/bin/python3 ]]; then
    py_opts=(--option="dns update command = $SAMBA_PY /usr/sbin/samba_dnsupdate"
             --option="spn update command = $SAMBA_PY /usr/sbin/samba_spnupdate"
             --option="samba kcc command = $SAMBA_PY /usr/sbin/samba_kcc")
fi
dc_opts() {  # dc_opts <name> <ip>  -> fills the OPTS array
    OPTS=(--option="interfaces = $2 lo" --option="bind interfaces only = yes"
          --option="pid directory = $STATE/$1/run" --option="log file = $STATE/$1/log.%m")
}

# ------------------------------------------------------------------ DC1: new forest
log "DC1: provisioning forest $REALM in site $HQ_SITE"
mkdir -p "$STATE/dc1/run"
dc_opts dc1 "$DC1_IP"
ip netns exec dc1 $ST domain provision --targetdir="$STATE/dc1" --realm="$REALM" --domain="$DOMAIN" \
    --server-role=dc --dns-backend=SAMBA_INTERNAL --adminpass="$ADMIN_PASS" --host-name=DC1 \
    --host-ip="$DC1_IP" --site="$HQ_SITE" "${OPTS[@]}" "${py_opts[@]}" \
    > "$STATE/dc1/provision.log" 2>&1
ip netns exec dc1 samba -s "$STATE/dc1/etc/smb.conf" -D
wait_dc() {  # wait_dc <ns> <ip>
    for _ in $(seq 60); do
        ip netns exec "$1" dig +short +time=1 +tries=1 @"$2" "_ldap._tcp.$DNS_DOMAIN" SRV | grep -q . && return 0
        sleep 1
    done
    echo "DC in $1 did not come up"; exit 1
}
wait_dc dc1 "$DC1_IP"
log "DC1 up"

SAM1="$STATE/dc1/private/sam.ldb"
log "AD sites and subnets"
ip netns exec dc1 $ST sites create "$CORK_SITE" -H "$SAM1" >/dev/null
ip netns exec dc1 $ST sites subnet create "$HQ_SUBNET" "$HQ_SITE" -H "$SAM1" >/dev/null
ip netns exec dc1 $ST sites subnet create "$CORK_SUBNET" "$CORK_SITE" -H "$SAM1" >/dev/null

# ------------------------------------------------------------------ DC2: join as an additional DC
log "DC2: joining $REALM as a domain controller in site $CORK_SITE"
mkdir -p "$STATE/dc2/run" "$STATE/dc2/etc"
dc_opts dc2 "$DC2_IP"
ip netns exec dc2 $ST domain join "$DNS_DOMAIN" DC --site="$CORK_SITE" --server="dc1.$DNS_DOMAIN" \
    -U Administrator --password="$ADMIN_PASS" --dns-backend=SAMBA_INTERNAL --targetdir="$STATE/dc2" \
    --option="netbios name = DC2" "${OPTS[@]}" "${py_opts[@]}" \
    > "$STATE/dc2/join.log" 2>&1 || { tail -20 "$STATE/dc2/join.log"; exit 1; }
printf 'search %s\nnameserver %s\nnameserver %s\n' "$DNS_DOMAIN" "$DC2_IP" "$DC1_IP" > /etc/netns/dc2/resolv.conf
ip netns exec dc2 samba -s "$STATE/dc2/etc/smb.conf" -D
wait_dc dc2 "$DC2_IP"
log "DC2 up"

# ------------------------------------------------------------------ directory content
log "Domain baseline: password policy, OUs, groups, users, GPO"
python3 lab/configure_domain.py

# ------------------------------------------------------------------ DHCP per site
dhcp_conf() {  # dhcp_conf <name> <subnet-base> <gw> <dns list>
    cat > "$STATE/$1/dhcpd.conf" <<EOF
authoritative;
default-lease-time 3600;
max-lease-time 86400;
option domain-name "$DNS_DOMAIN";
subnet $2.0 netmask 255.255.255.0 {
    range $2.100 $2.200;
    option routers $3;
    option domain-name-servers $4;
}
EOF
    touch "$STATE/$1/dhcpd.leases"
}
dhcp_conf dc1 10.10.0 "$HQ_GW" "$DC1_IP, $DC2_IP"      # HQ clients: local DC first
dhcp_conf dc2 10.20.0 "$CORK_GW" "$DC2_IP, $DC1_IP"    # Cork clients: local DC first
for dc in dc1 dc2; do
    ip netns exec "$dc" dhcpd -4 -q -cf "$STATE/$dc/dhcpd.conf" -lf "$STATE/$dc/dhcpd.leases" \
        -pf "$STATE/$dc/run/dhcpd.pid" eth0
done
log "DHCP servers running on DC1 (HQ) and DC2 (Cork)"

for c in hq-pc cork-pc; do
    ip netns exec "$c" dhclient -1 -4 -sf "$PWD/lab/dhclient-hook.sh" \
        -lf "$STATE/$c.dhclient.leases" -pf "$STATE/$c.dhclient.pid" eth0
done
log "Clients have leases: $(grep -h ip= "$STATE"/*.lease | tr '\n' ' ')"
log "Lab up - run: sudo python3 lab/adlab.py verify"
