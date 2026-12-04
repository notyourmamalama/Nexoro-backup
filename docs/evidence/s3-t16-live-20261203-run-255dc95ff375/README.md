# S3-T16 live run 255dc95ff375 (2026-12-03): FAIL. S3-T16 stays IMPLEMENTED — UNVERIFIED.

Run by the owner in their own shell, once, two sandboxes, 16:32:50 to 16:38:01 UTC (312.92 s). Template `nexoro-browser`, synthetic site. Files here: results JSON, event log, console output (UTF-16); no key-shaped string in the results or console output.

| Item | Verdict |
|---|---|
| no credential in other processes | **FAIL** |
| key file removed; Chromium sandboxed; no stale downloads; cookies absent in a fresh sandbox; cross-sandbox credential refused; runaway page bounded | PASS |

Both sandboxes destroyed and confirmed gone (`running=0`); the provider also ended sandbox A at its timeout. Ledger after the run: 13 of 13, no lock.

## Cause of the FAIL
Eight processes (`systemd-journal`, `systemd-network`, six `agetty`) have a variable NAMED `CREDENTIALS_DIRECTORY`; the harness failed every credential-like name. No process was flagged for holding the environment key. What that folder held was NOT examined, so this run does not show it was harmless: the FAIL stands.
`E2B_EVENTS_ADDRESS` was also seen (in the list of all names), and whether it was in another process or only in the inspector's launch chain is unknown, because a failing verdict dropped the lesser findings.

## Offline fix made afterwards (not run live)
- The inspection counts what the folder named by `CREDENTIALS_DIRECTORY` holds, through that process's own mount view (`/proc/<pid>/root`). Empty or absent: not a credential. Anything in it: FAIL. Unreadable or odd path: NOT_ESTABLISHED. Only a count leaves the sandbox, never a name, a path or contents. Any other credential-like name still fails.
- A failing verdict now also lists every lesser finding.
- `E2B_EVENTS_ADDRESS` was NOT added to the allowlist: nothing read so far documents it. If another process has it, a rerun ends NOT_ESTABLISHED.
- Not verified: the meaning of `CREDENTIALS_DIRECTORY` (a systemd variable, from general knowledge); what the folder holds in this template; the counting on a real sandbox.
- Offline: `test_s3_t16_offline` 106 passed; focused set 566 passed, 6 skipped; live test skipped (gate closed); Ruff, format, mypy clean.

## A rerun needs
A decision on `E2B_EVENTS_ADDRESS`; new capacity (`MAX_PROVISIONS` 13 to 15 with its assertions; account side unchanged by that); a fresh approval for the live run.

## Documentation check (2026-12-03, read-only, with the owner's permission)
- `CREDENTIALS_DIRECTORY` (https://systemd.io/CREDENTIALS/ and https://man7.org/linux/man-pages/man5/systemd.exec.5.html): an absolute path to a directory holding one file per credential passed to the service; credentials may be sensitive; access is restricted to the service's user (and root). `ImportCredential=` forwards credentials the system itself received, for example from a hypervisor. So the folder may be empty or hold platform-provided material: unknown for this template until a run counts it. Counting it (the offline fix) fits the documentation.
- `E2B_EVENTS_ADDRESS`: does not appear anywhere in E2B's full documentation (https://docs.e2b.dev/llms-full.txt). Unverified; not allowlisted. Whether another process holds it is unknown.
- `E2B_WORKLOAD_JWT`: documented identity token present in a sandbox that has workload identity configured. Nexoro's create call configures none. The name rule had no `JWT` pattern (it would have read NOT_ESTABLISHED, never PASS); `JWT` was added afterwards with the owner's approval, offline, so such a name now FAILS.
- Not read: the systemd manual page on freedesktop.org rendered blank; the man7 copy was used. No source code of E2B's services was read.

## Rerun approval (owner, 2026-12-03)
Approved: raise `MAX_PROVISIONS` 13 to 15 (made offline), one new two-sandbox run, and accepting that item 1 may read NOT_ESTABLISHED if another process holds the undocumented `E2B_EVENTS_ADDRESS` (still not allowlisted). The run is the owner's to start.
