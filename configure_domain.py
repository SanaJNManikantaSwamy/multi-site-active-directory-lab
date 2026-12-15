"""Domain baseline, applied on DC1 and replicated to DC2:
password / lockout policy, OU structure, security groups, users from config/users.csv,
and Group Policy Objects linked to OUs. Re-runnable: existing objects are skipped.
"""
from __future__ import annotations

import csv
import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ENV = {}
for line in (ROOT / "config" / "lab.env").read_text().splitlines():
    if "=" in line and not line.lstrip().startswith("#"):
        k, v = line.split("=", 1)
        ENV[k.strip()] = v.strip().strip("'\"")
STATE = Path(ENV["STATE"])
PY = (STATE / "samba_python").read_text().strip()
BASE = ENV["BASE_DN"]
SAM = str(STATE / "dc1" / "private" / "sam.ldb")
AUTH = ["-U", f"Administrator%{ENV['ADMIN_PASS']}"]


def tool(*args: str, ns: str = "dc1", check: bool = True) -> str:
    r = subprocess.run(["ip", "netns", "exec", ns, PY, "/usr/bin/samba-tool", *args],
                       capture_output=True, text=True)
    if check and r.returncode != 0 and "already exists" not in (r.stderr + r.stdout):
        raise SystemExit(f"samba-tool {' '.join(args)} failed:\n{r.stderr or r.stdout}")
    return r.stdout


OUS = ["OU=Corp", "OU=Dublin,OU=Corp", "OU=Cork,OU=Corp", "OU=Groups,OU=Corp", "OU=Servers,OU=Corp",
       "OU=Workstations,OU=Corp", "OU=Disabled Users,OU=Corp"]
GROUPS = {"GG-Dublin-Staff": "All Dublin HQ users", "GG-Cork-Staff": "All Cork branch users",
          "GG-IT": "IT department", "GG-Network-Admins": "Network administrators",
          "GG-Finance": "Finance", "GG-HR": "HR", "GG-Operations": "Operations", "GG-Sales": "Sales"}
GPOS = [("WS - Screen lock 10 min", "OU=Workstations,OU=Corp"),
        ("Users - Dublin drive maps", "OU=Dublin,OU=Corp"),
        ("Users - Cork drive maps", "OU=Cork,OU=Corp")]


def main() -> None:
    # Password and lockout policy (domain-wide)
    tool("domain", "passwordsettings", "set", "-H", SAM, "--complexity=on", "--min-pwd-length=14",
         "--history-length=24", "--max-pwd-age=90", "--min-pwd-age=1",
         "--account-lockout-threshold=5", "--account-lockout-duration=15", "--reset-account-lockout-after=15")
    print("  password policy: 14+ chars, complexity, 24 history, 90-day max age, lockout 5 / 15 min")

    for ou in OUS:
        tool("ou", "create", f"{ou},{BASE}", "-H", SAM)
    print(f"  OUs: {len(OUS)}")

    for g, desc in GROUPS.items():
        tool("group", "add", g, f"--groupou=OU=Groups,OU=Corp", f"--description={desc}", "-H", SAM)
    tool("group", "addmembers", "GG-Network-Admins", "GG-IT", "-H", SAM)   # nested group
    print(f"  groups: {len(GROUPS)}")

    with (ROOT / "config" / "users.csv").open() as f:
        users = list(csv.DictReader(f))
    for u in users:
        tool("user", "create", u["username"], "Welcome-2026-Change!", f"--given-name={u['first_name']}",
             f"--surname={u['last_name']}", f"--department={u['department']}", f"--job-title={u['title']}",
             f"--userou=OU={u['site']},OU=Corp", "--must-change-at-next-login", "-H", SAM)
        tool("group", "addmembers", f"GG-{u['site']}-Staff", u["username"], "-H", SAM)
        tool("group", "addmembers", f"GG-{u['department']}", u["username"], "-H", SAM)
    # a known password, no forced change, for the authentication tests
    tool("user", "create", "svc.labtest", "Lab-Test-Pass-2026!", "--userou=OU=Corp", "-H", SAM)
    tool("user", "setexpiry", "svc.labtest", "--noexpiry", "-H", SAM)
    print(f"  users: {len(users)} from users.csv (+ svc.labtest for automated tests)")

    # Group Policy: create, link to OUs (needs SMB access to SYSVOL on DC1)
    existing = tool("gpo", "listall", "-H", "ldap://dc1." + ENV["DNS_DOMAIN"], *AUTH)
    for name, ou in GPOS:
        if f"display name : {name}" not in existing:
            out = tool("gpo", "create", name, "-H", "ldap://dc1." + ENV["DNS_DOMAIN"], *AUTH)
            guid = re.search(r"\{[0-9A-Fa-f-]{36}\}", out).group(0)   # "GPO 'x' created as {GUID}"
            tool("gpo", "setlink", f"{ou},{BASE}", guid, "-H", "ldap://dc1." + ENV["DNS_DOMAIN"], *AUTH)
    print(f"  GPOs: {len(GPOS)} created and linked")

    # Push the changes to DC2 now instead of waiting for the inter-site replication schedule
    for nc in (BASE, f"CN=Configuration,{BASE}"):
        tool("drs", "replicate", "dc2", "dc1", nc, *AUTH, ns="dc2")
    print("  replicated to DC2")

    # SYSVOL (GPO files) is not replicated by Samba (no DFS-R): copy it to DC2 and reset its ACLs,
    # the standard Samba approach (in production: a scheduled rsync from the PDC emulator)
    src = STATE / "dc1" / "state" / "sysvol" / ENV["DNS_DOMAIN"] / "Policies"
    dst = STATE / "dc2" / "state" / "sysvol" / ENV["DNS_DOMAIN"] / "Policies"
    subprocess.run(["rsync", "-a", "--delete", f"{src}/", f"{dst}/"], check=True)
    tool("ntacl", "sysvolreset", "-s", str(STATE / "dc2" / "etc" / "smb.conf"), ns="dc2")
    print("  SYSVOL (GPO files) synced to DC2")


if __name__ == "__main__":
    main()
