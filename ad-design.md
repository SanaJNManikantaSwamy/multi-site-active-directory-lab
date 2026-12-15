# Active Directory design: two-office domain (Dublin HQ + Cork branch)

## Forest and domain
| Item | Value | Notes |
|---|---|---|
| Forest / domain | `corp.lab.local` (NetBIOS `CORP`) | Production: a subdomain of a registered domain (e.g. `ad.company.ie`), never `.local` |
| Functional level | Windows Server 2008 R2 (Samba 4.19) | Windows Server 2016+ DCs would run at 2016 level |
| Domain controllers | **DC1** Dublin `10.10.0.5`, **DC2** Cork `10.20.0.5` | Both are DNS servers and Global Catalogs; DC1 holds the FSMO roles |
| Replication | Multi-master; inter-site link DUBLIN-HQ ↔ CORK-BRANCH | Changes can be made at either DC |

## Sites and subnets
| Site | Subnet | DC | Why |
|---|---|---|---|
| DUBLIN-HQ | 10.10.0.0/24 | DC1 | HQ clients log on locally |
| CORK-BRANCH | 10.20.0.0/24 | DC2 | Cork logons don't cross the WAN; Cork keeps working if the VPN to HQ is down |

Clients find their **site's** DC through DNS (`_ldap._tcp.<SITE>._sites.corp.lab.local`). If that DC is down they fall back to the domain-wide records, which list both DCs. Both are tested.

## DNS
- AD-integrated DNS on both DCs (records replicate with the directory).
- Clients get their **local DC first, the other DC second** from DHCP.
- Forwarders on the DCs for internet names.

## DHCP
| Scope | Server | Range | Router | DNS servers |
|---|---|---|---|---|
| 10.10.0.0/24 | DC1 | .100–.200 | 10.10.0.1 | 10.10.0.5, 10.20.0.5 |
| 10.20.0.0/24 | DC2 | .100–.200 | 10.20.0.1 | 10.20.0.5, 10.10.0.5 |
Production on Windows: DHCP failover (load balance or hot standby) between the two servers.

## OU structure, groups and policy
```
Corp
├── Dublin            users at HQ          ← GPO "Users - Dublin drive maps"
├── Cork              users at the branch  ← GPO "Users - Cork drive maps"
├── Groups            GG-<site>-Staff, GG-<department>, GG-Network-Admins (contains GG-IT)
├── Servers
├── Workstations                           ← GPO "WS - Screen lock 10 min"
└── Disabled Users
```
- Password policy: 14+ characters, complexity, 24 remembered, 90-day maximum age, lockout after 5 failures for 15 minutes.
- Users are created from an HR file (`config/users.csv`) with "must change password at next logon".
- **SYSVOL** (GPO files): Samba replicates the directory but not SYSVOL, so it is synced DC1 → DC2 and its ACLs reset (`samba-tool ntacl sysvolreset`). Windows DCs do this automatically with DFS-R.

## Runbook: a domain controller fails
1. **Impact check:** clients fail over to the other DC automatically (tested: HQ logon via Cork DC in ~15 s, the DNS client timeout). Nothing is lost while one DC is up.
2. **Find the cause:** is the server up, is the service running (`samba` / Windows: `Get-Service NTDS, DNS, KDC`), can it reach the other DC, is time in sync (Kerberos allows 5 min skew).
3. **Restore** the service or the server.
4. **Check replication caught up:** `samba-tool drs showrepl` (Windows: `repadmin /showrepl`, `repadmin /replsummary`); force with `samba-tool drs replicate` (Windows: `repadmin /syncall /AdeP`). Tested: a change made at Cork during the outage reaches DC1 after restore.
5. **If the DC is lost for good:** seize FSMO roles to the surviving DC if it held them (`samba-tool fsmo seize` / `Move-ADDirectoryServerOperationMasterRole -Force`), clean up its metadata (`samba-tool domain demote --remove-other-dead-server` / `ntdsutil`), build and promote a replacement.

## Samba ↔ Windows Server equivalents
| Task | Samba (this lab) | Windows Server |
|---|---|---|
| New forest | `samba-tool domain provision` | `Install-ADDSForest` |
| Add a DC | `samba-tool domain join … DC --site=` | `Install-ADDSDomainController -SiteName` |
| Sites / subnets | `samba-tool sites create`, `sites subnet create` | `New-ADReplicationSite`, `New-ADReplicationSubnet` |
| Users / OUs / groups | `samba-tool user create`, `ou create`, `group add` | `New-ADUser`, `New-ADOrganizationalUnit`, `New-ADGroup` |
| Password policy | `samba-tool domain passwordsettings set` | `Set-ADDefaultDomainPasswordPolicy` |
| GPO | `samba-tool gpo create`, `gpo setlink` | `New-GPO`, `New-GPLink` |
| Replication status | `samba-tool drs showrepl` | `repadmin /showrepl` |
| Force replication | `samba-tool drs replicate` | `repadmin /syncall` |
| DC health | `samba-tool dbcheck` | `dcdiag` |
