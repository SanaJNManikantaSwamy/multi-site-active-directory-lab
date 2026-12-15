# Multi-Site Active Directory Lab

Two **Active Directory domain controllers** for a two-office company: **DC1 at Dublin HQ** and **DC2 at the Cork branch**, in two AD sites. They provide AD-integrated **DNS**, **Kerberos** logons and **DHCP** for each office, with OUs, groups, a password policy and Group Policy, and **multi-master replication** between the sites. Automated tests prove it works, including a drill where the HQ domain controller fails.

**Stack:** Samba 4 Active Directory DC (AD DS, AD DNS, Kerberos KDC, LDAP, SYSVOL) · ISC DHCP · Linux network namespaces · Python · Bash · GitHub Actions

```
   DUBLIN-HQ site  10.10.0.0/24                         CORK-BRANCH site  10.20.0.0/24
   DC1 .5   AD DS · DNS · Kerberos · DHCP               DC2 .5   AD DS · DNS · Kerberos · DHCP
   hq-pc    (DHCP client)        ──── WAN router ────   cork-pc  (DHCP client)
                    <═══════ AD replication (multi-master, inter-site) ═══════>
```

## What `lab/up.sh` builds (about 50 seconds)
1. **DC1:** new forest `corp.lab.local` in site DUBLIN-HQ.
2. **AD sites and subnets:** DUBLIN-HQ = 10.10.0.0/24, CORK-BRANCH = 10.20.0.0/24.
3. **DC2:** joins the domain as a second domain controller in CORK-BRANCH.
4. **Domain baseline** ([`lab/configure_domain.py`](lab/configure_domain.py)):
   - a password and lockout policy;
   - an OU tree, with an OU per office;
   - 8 security groups, including nested groups;
   - users created from an HR file ([`config/users.csv`](config/users.csv));
   - 3 GPOs linked to OUs;
   - replication to DC2, and SYSVOL synced to DC2.
5. **DHCP on each DC** for its own office: local DC first in the DNS list, the other DC second.
6. **A PC at each office** that gets its address by DHCP.

## Results ([`results/`](results/))
`sudo python3 lab/adlab.py verify`: **21 / 21 checks passed**
```
AD DNS (clients find domain controllers through SRV records)
  PASS  domain-wide LDAP SRV lists both DCs
  PASS  site DUBLIN-HQ -> DC1 only
  PASS  site CORK-BRANCH -> DC2 only (Cork logons stay local)
  PASS  Kerberos SRV records published
Sites, subnets and replication
  PASS  both AD sites exist  (DUBLIN-HQ, CORK-BRANCH)
  PASS  subnet 10.20.0.0/24 mapped to CORK-BRANCH
  PASS  DC2 inbound replication from DUBLIN-HQ\DC1 healthy  (0 consecutive failures)
  PASS  users created on DC1 are on DC2 in the right OUs  (Cork OU 3, Dublin OU 4)
  PASS  account created at Cork (DC2) replicates to HQ (DC1)
Policy
  PASS  password policy on DC2: min length 14, complexity on, lockout after 5
  PASS  GPOs present on DC2  (5 GPOs)
  PASS  'Users - Cork drive maps' linked to OU=Cork
  PASS  GPO files readable from DC2's SYSVOL share  (5 policy folders)
DHCP (each office gets addresses and its local DC first)
  PASS  hq-pc: lease 10.10.0.100, gateway 10.10.0.1, DNS 10.10.0.5 10.20.0.5
  PASS  cork-pc: lease 10.20.0.100, gateway 10.20.0.1, DNS 10.20.0.5 10.10.0.5
Logons from the client PCs
  PASS  hq-pc: Kerberos logon as svc.labtest
  PASS  cork-pc: Kerberos logon as svc.labtest
  PASS  cork-pc: authenticated LDAP directory query to DC2
  PASS  wrong password is rejected
```
`sudo python3 lab/adlab.py dc-failure`: the HQ domain controller goes down
```
  PASS  DC1 no longer answers DNS
  PASS  HQ PC can still log on (fails over to DC2 in Cork)  (15.0 s)
  PASS  Cork PC logons unaffected
  change made during the outage: new account created on DC2
  RESTORE: DC1 started again - back and replicating after 1.4 s
  PASS  DC1 caught up: account created during the outage is now on DC1
  PASS  HQ logons back on DC1
```
The 15 s is the PC's DNS timeout on the dead DC before it tries the Cork DC, the same behaviour you see on Windows clients.

## Documentation
[`docs/ad-design.md`](docs/ad-design.md) covers:
- forest, sites and subnets, DNS, DHCP and OU / GPO design;
- a **DC failure runbook** (impact, diagnosis, replication check, FSMO seizure and metadata clean-up);
- a **Samba ↔ Windows Server command map** (`samba-tool` vs `Install-ADDSForest`, `New-ADUser`, `repadmin`, `dcdiag`).

## Run it
Linux with root, plus:
`apt install samba samba-ad-dc krb5-user winbind smbclient ldb-tools dnsutils isc-dhcp-server isc-dhcp-client rsync`
```bash
sudo lab/up.sh
sudo python3 lab/adlab.py verify
sudo python3 lab/adlab.py dc-failure
sudo lab/down.sh
```
Everything runs in network namespaces on one machine, with no VMs. GitHub Actions builds the lab and runs both test suites on every push.

> The Windows Server version of this domain build (PowerShell: `Install-ADDSForest`, DHCP role, GPOs, user lifecycle) is in [windows-server-ad-automation](https://github.com/SanaJNManikantaSwamy/windows-server-ad-automation).
