"""Acceptance tests for the multi-site Active Directory lab.

    sudo python3 lab/adlab.py verify      # DNS, sites, replication, policy, GPOs, DHCP, Kerberos / LDAP logons
    sudo python3 lab/adlab.py dc-failure  # HQ domain controller goes down: logons continue, then it catches up

Results are written to results/ for the change record.
"""
from __future__ import annotations

import os
import re
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ENV = {}
for line in (ROOT / "config" / "lab.env").read_text().splitlines():
    if "=" in line and not line.lstrip().startswith("#"):
        k, v = line.split("=", 1)
        ENV[k.strip()] = v.strip().strip("'\"")
STATE = Path(ENV["STATE"])
PY = (STATE / "samba_python").read_text().strip() if (STATE / "samba_python").exists() else "python3"
DNS, BASE, REALM = ENV["DNS_DOMAIN"], ENV["BASE_DN"], ENV["REALM"]
ADMIN = f"Administrator%{ENV['ADMIN_PASS']}"
TEST_USER, TEST_PASS = "svc.labtest", "Lab-Test-Pass-2026!"
log: list[str] = []


def sh(cmd: list[str] | str, ns: str | None = None, inp: str | None = None, timeout: float = 60):
    if isinstance(cmd, str):
        cmd = ["bash", "-c", cmd]
    if ns:
        cmd = ["ip", "netns", "exec", ns, *cmd]
    return subprocess.run(cmd, capture_output=True, text=True, input=inp, timeout=timeout)


def tool(ns: str, *args: str) -> str:
    r = sh([PY, "/usr/bin/samba-tool", *args], ns=ns)
    return r.stdout + r.stderr


def dig(ns: str, server: str, name: str, rtype: str = "A") -> list[str]:
    out = sh(["dig", "+short", "+time=2", "+tries=1", f"@{server}", name, rtype], ns=ns).stdout
    return [l for l in out.split("\n") if l and not l.startswith(";;")]   # ";; connection timed out" is not an answer


def kinit(ns: str) -> tuple[bool, float, str]:
    cache = f"/tmp/krb5cc_{ns}"
    t = time.monotonic()
    r = sh(["kinit", "-c", cache, f"{TEST_USER}@{REALM}"], ns=ns, inp=TEST_PASS + "\n", timeout=60)
    took = round(time.monotonic() - t, 1)
    k = sh(["klist", "-c", cache], ns=ns).stdout
    return r.returncode == 0 and f"krbtgt/{REALM}" in k, took, (r.stderr.strip() or "ticket issued")


def ldap_count(ns: str, dc: str, flt: str, base: str = BASE) -> int:
    r = sh(["ldbsearch", "-H", f"ldap://{dc}.{DNS}", f"-U{TEST_USER}%{TEST_PASS}", "-b", base, flt, "dn"], ns=ns)
    if r.returncode != 0:
        return -1
    return len(re.findall(r"^dn: ", r.stdout, re.M))   # entries only ("# returned" also counts referrals)


def cleanup(user: str) -> None:
    """Delete a test account and replicate the deletion both ways so re-runs start clean."""
    tool("dc1", "user", "delete", user, "-H", f"ldap://dc1.{DNS}", "-U", ADMIN)
    tool("dc2", "drs", "replicate", "dc2", "dc1", BASE, "-U", ADMIN)


def say(s: str = "") -> None:
    print(s)
    log.append(s)


def check(name: str, ok: bool, detail: str = "") -> bool:
    say(f"  {'PASS' if ok else 'FAIL'}  {name}" + (f"  ({detail})" if detail else ""))
    return ok


def lease(client: str) -> dict:
    p = STATE / f"{client}.lease"
    return dict(l.split("=", 1) for l in p.read_text().splitlines()) if p.exists() else {}


def verify() -> int:
    ok = True
    dc1, dc2 = ENV["DC1_IP"], ENV["DC2_IP"]

    say("AD DNS (clients find domain controllers through SRV records)")
    srv = " ".join(dig("cork-pc", dc2, f"_ldap._tcp.{DNS}", "SRV"))
    ok &= check("domain-wide LDAP SRV lists both DCs", "dc1." in srv and "dc2." in srv, srv.strip())
    hq = " ".join(dig("hq-pc", dc1, f"_ldap._tcp.{ENV['HQ_SITE']}._sites.{DNS}", "SRV"))
    ck = " ".join(dig("cork-pc", dc2, f"_ldap._tcp.{ENV['CORK_SITE']}._sites.{DNS}", "SRV"))
    ok &= check(f"site {ENV['HQ_SITE']} -> DC1 only", "dc1." in hq and "dc2." not in hq, hq.strip())
    ok &= check(f"site {ENV['CORK_SITE']} -> DC2 only (Cork logons stay local)", "dc2." in ck and "dc1." not in ck,
                ck.strip())
    ok &= check("Kerberos SRV records published", bool("".join(dig("cork-pc", dc2, f"_kerberos._tcp.{DNS}", "SRV")).strip()))

    say("Sites, subnets and replication")
    sites = tool("dc2", "sites", "list", "-H", f"ldap://dc2.{DNS}", "-U", ADMIN) or ""
    ok &= check("both AD sites exist", ENV["HQ_SITE"] in sites and ENV["CORK_SITE"] in sites,
                ", ".join(x for x in (ENV["HQ_SITE"], ENV["CORK_SITE"]) if x in sites))
    subnets = tool("dc2", "sites", "subnet", "view", ENV["CORK_SUBNET"], "-H", f"ldap://dc2.{DNS}", "-U", ADMIN)
    ok &= check(f"subnet {ENV['CORK_SUBNET']} mapped to {ENV['CORK_SITE']}", ENV["CORK_SITE"] in subnets)
    # health check the way an admin would: force a sync from DC1 (like repadmin /syncall), then read the status
    for _ in range(10):   # a DC that has just started can be busy with its own start-up tasks
        sync = tool("dc2", "drs", "replicate", "dc2", "dc1", BASE, "-U", ADMIN)
        repl = tool("dc2", "drs", "showrepl", f"dc2.{DNS}", "-U", ADMIN)
        inbound = repl.split("==== OUTBOUND")[0]
        succ = len(re.findall(r"Last attempt @ (?!NTTIME\(0\)).* was successful", inbound))
        fail = sum(int(x) for x in re.findall(r"(\d+) consecutive failure", inbound))
        if "was successful" in sync and succ:
            break
        time.sleep(3)
    ok &= check("DC2 inbound replication from DUBLIN-HQ\\DC1 healthy",
                "was successful" in sync and succ >= 1 and fail == 0 and "DUBLIN-HQ\\DC1" in inbound,
                f"{succ} partition(s) replicating, {fail} consecutive failures")
    users_cork = ldap_count("cork-pc", "dc2", "(objectClass=user)", f"OU=Cork,OU=Corp,{BASE}")
    users_dub = ldap_count("cork-pc", "dc2", "(objectClass=user)", f"OU=Dublin,OU=Corp,{BASE}")
    ok &= check("users created on DC1 are on DC2 in the right OUs", users_cork == 3 and users_dub == 4,
                f"Cork OU {users_cork}, Dublin OU {users_dub}")
    # change made at Cork (DC2) replicates back to HQ (DC1)
    newu = f"cork.new{int(time.time()) % 100000}"
    tool("dc2", "user", "create", newu, "Welcome-2026-Change!", f"--userou=OU=Cork,OU=Corp",
         "-H", f"ldap://dc2.{DNS}", "-U", ADMIN)
    tool("dc1", "drs", "replicate", "dc1", "dc2", BASE, "-U", ADMIN)
    back = ldap_count("hq-pc", "dc1", f"(sAMAccountName={newu})")
    ok &= check("account created at Cork (DC2) replicates to HQ (DC1)", back == 1, newu)
    cleanup(newu)

    say("Policy")
    pw = tool("dc2", "domain", "passwordsettings", "show", "-H", f"ldap://dc2.{DNS}", "-U", ADMIN)
    ok &= check("password policy on DC2: min length 14, complexity on, lockout after 5",
                bool(re.search(r"Minimum password length: 14", pw) and re.search(r"complexity: on", pw)
                     and re.search(r"lockout threshold \(attempts\): 5", pw)))
    gpos = tool("dc2", "gpo", "listall", "-H", f"ldap://dc2.{DNS}", "-U", ADMIN)
    names = re.findall(r"display name : (.+)", gpos)
    ok &= check("GPOs present on DC2", {"WS - Screen lock 10 min", "Users - Cork drive maps"} <= set(names),
                f"{len(names)} GPOs")
    link = tool("dc2", "gpo", "getlink", f"OU=Cork,OU=Corp,{BASE}", "-H", f"ldap://dc2.{DNS}", "-U", ADMIN)
    ok &= check("'Users - Cork drive maps' linked to OU=Cork", "Users - Cork drive maps" in link)
    sysvol = sh(["smbclient", f"//dc2.{DNS}/sysvol", f"-U{TEST_USER}%{TEST_PASS}", "-c", f"ls {DNS}/Policies/*"],
                ns="cork-pc").stdout
    ok &= check("GPO files readable from DC2's SYSVOL share", len(re.findall(r"\{[0-9A-F-]{36}\}", sysvol)) >= 5,
                f"{len(re.findall(r'{[0-9A-F-]{36}}', sysvol))} policy folders")

    say("DHCP (each office gets addresses and its local DC first)")
    for client, gw, first in (("hq-pc", ENV["HQ_GW"], dc1), ("cork-pc", ENV["CORK_GW"], dc2)):
        l = lease(client)
        ok &= check(f"{client}: lease {l.get('ip')}, gateway {l.get('router')}, DNS {l.get('dns')}",
                    l.get("router") == gw and l.get("dns", "").split()[:1] == [first] and l.get("domain") == DNS)

    say("Logons from the client PCs")
    for client in ("hq-pc", "cork-pc"):
        good, took, msg = kinit(client)
        ok &= check(f"{client}: Kerberos logon as {TEST_USER}", good, f"{took} s, {msg}")
    n = ldap_count("cork-pc", "dc2", "(&(objectClass=user)(!(objectClass=computer)))")
    ok &= check("cork-pc: authenticated LDAP directory query to DC2", n >= 8, f"{n} user objects")
    bad = sh(["kinit", "-c", "/tmp/krb5cc_bad", f"{TEST_USER}@{REALM}"], ns="cork-pc", inp="wrong-password\n")
    ok &= check("wrong password is rejected", bad.returncode != 0)

    say(f"\nRESULT: {'all checks passed' if ok else 'FAILURES - see above'}")
    save("verify.txt")
    return 0 if ok else 1


def dc_failure() -> int:
    ok = True
    say("Drill: the Dublin HQ domain controller (DC1) fails")
    # stop every domain controller process on DC1 (Samba renames its children, e.g. "dns[master]"),
    # leave only the DHCP server running
    for pid in sh(["ip", "netns", "pids", "dc1"]).stdout.split():
        try:
            cmd = Path(f"/proc/{pid}/cmdline").read_bytes().replace(b"\0", b" ").decode(errors="ignore")
            if "dhcpd" not in cmd:
                os.kill(int(pid), 9)
        except (FileNotFoundError, ProcessLookupError):
            pass
    time.sleep(2)
    say("  FAULT: samba on DC1 stopped (DC, DNS and Kerberos at HQ are down)")
    ok &= check("DC1 no longer answers DNS", not "".join(dig("hq-pc", ENV["DC1_IP"], f"dc1.{DNS}")).strip())
    good, took, msg = kinit("hq-pc")
    ok &= check("HQ PC can still log on (fails over to DC2 in Cork)", good, f"{took} s, {msg}")
    good, took, msg = kinit("cork-pc")
    ok &= check("Cork PC logons unaffected", good, f"{took} s")
    outage_user = f"outage{int(time.time()) % 100000}"
    tool("dc2", "user", "create", outage_user, "Welcome-2026-Change!", "--userou=OU=Dublin,OU=Corp",
         "-H", f"ldap://dc2.{DNS}", "-U", ADMIN)
    say(f"  change made during the outage: new account '{outage_user}' created on DC2")

    say("  RESTORE: DC1 started again")
    sh(["samba", "-s", str(STATE / "dc1" / "etc" / "smb.conf"), "-D"], ns="dc1")
    t = time.monotonic()
    while time.monotonic() - t < 60 and not "".join(dig("hq-pc", ENV["DC1_IP"], f"dc1.{DNS}")).strip():
        time.sleep(1)
    while time.monotonic() - t < 90:     # wait until DC1 accepts replication (LDAP / RPC up)
        if "was successful" in tool("dc1", "drs", "replicate", "dc1", "dc2", BASE, "-U", ADMIN):
            break
        time.sleep(2)
    say(f"  DC1 back and replicating after {round(time.monotonic() - t, 1)} s")
    ok &= check("DC1 caught up: account created during the outage is now on DC1",
                ldap_count("hq-pc", "dc1", f"(sAMAccountName={outage_user})") == 1)
    cleanup(outage_user)
    good, took, _ = kinit("hq-pc")
    ok &= check("HQ logons back on DC1", good, f"{took} s")
    say(f"\nRESULT: {'logons survived the DC failure and DC1 resynchronised' if ok else 'FAILED'}")
    save("dc-failure.txt")
    return 0 if ok else 1


def save(name: str) -> None:
    out = ROOT / "results"
    out.mkdir(exist_ok=True)
    (out / name).write_text("\n".join(log) + "\n")
    if os.environ.get("SUDO_UID"):
        os.chown(out / name, int(os.environ["SUDO_UID"]), int(os.environ["SUDO_GID"]))


if __name__ == "__main__":
    if len(sys.argv) != 2 or sys.argv[1] not in ("verify", "dc-failure"):
        sys.exit(__doc__)
    sys.exit(verify() if sys.argv[1] == "verify" else dc_failure())
