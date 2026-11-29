# Nexoro E2B — Final Live Validation Plan

Offline review, 2026-11-24. Template under test: `nexoro-browser` (`ysidtpgear3bzbizhpuj`), latest build
`2a6cb4a5-609c-4a95-b502-d6c5074f0065` (identical, fully cached copy of `4c7af744-…`, which carries the
reviewed fail-closed `start.py`). Nothing here was executed live. Harness defects below are **proposed, not
applied**.

Code: `backend/tests/live/test_e2b_browser_live.py` (`first_sandbox`, `second_sandbox`, `run_plan`,
`INSPECT`, `PROBE`), `backend/app/sandbox/live_gate.py`.

## 1. What is verified, and what is not

**Verified live (last full run, 2026-11-23, sandbox 1):** provisioning and readiness; provider timeout, metadata,
network config and `allow_public_traffic=False`; daemon ping through `act`; navigation, click, back, type;
in-site redirect; redirect to another domain refused; link to a disallowed host refused; direct disallowed host
and IP-literal URLs refused; replay, other tenant, other task and expired credentials refused; private,
loopback and public-IP 443 probes; DNS isolation and pinned hosts; download refused and reported; file and
password fields refused; POST blocked; unapproved actions refused; sandbox destroyed (`running=0`).

**Never executed live (the run aborted at the old inspection):**

| # | Check (row name in the results file) | Code | Needs |
|---|---|---|---|
| 1 | no key / credential / `NEXORO_` variable in any other process (needle = derived environment key) | `INSPECT` + `inspection_verdict`, l.774-783 | 1 sandbox |
| 2 | the key file is gone from the sandbox disk (**the fail-closed deletion, observed**) | `seen["config_present"]`, l.791-795 | 1 sandbox |
| 3 | the E2B API key is not visible (names only; INCONCLUSIVE by design, FAIL if a variable is named like it) | `api_key_boundary_verdict`, l.784-790 | 1 sandbox |
| 4 | Chromium not started with `--no-sandbox` | l.796 | 1 sandbox |
| 5 | renderers run under seccomp (`Seccomp: 2`) | l.797-804 | 1 sandbox |
| 6 | no downloaded `file.zip` on disk | l.805 | 1 sandbox |
| 7 | cookie set and visible inside the sandbox | l.807-816 | 1 sandbox |
| 8 | runaway page bounded (next action fails within 75 s) | `runaway_verdict`, l.818-829 | 1 sandbox (last step) |
| 9 | cookie ABSENT in a fresh second sandbox | `second_sandbox`, l.844-850 | **2 sequential sandboxes** |
| 10 | credential minted for sandbox 1 refused by sandbox 2 (`credential_signature`) | l.851-866 | 2 sandboxes (see note) |
| 11 | provider KILLS a sandbox at its timeout | not implemented (`NOT TESTED`, l.906-910) | 1 sandbox, +~200 s wait |

Not testable by this design, stays INCONCLUSIVE / NOT TESTED: fronting attribution (the probe cannot see the peer
address), the E2B metadata address (the provider's own service), WebSocket attribution (a static host cannot
speak WebSocket), BRW-T2 DNS rebinding (no controlled rebinding name exists).

Fail-closed deletion: provisioning only succeeds if `start` returned 0, which now requires the key file confirmed
removed, so a successful provision already implies it; row 2 is the explicit on-disk observation. The failure
branch (exit code 10, both processes killed) cannot be forced live and is covered offline only
(`tests/test_driver_start.py`).

Note on 10: the credential only needs to be signed with a key of a *different* environment. A fabricated first
handle would give the same `credential_signature` refusal, so check 10 does not need a real first sandbox. Check
9 does (a cookie must have been set by an earlier sandbox for "absent" to mean anything).

## 2. Can the one-sandbox checks run in one scoped run?

Yes: checks 1-8 (and 11 if added) all live in `first_sandbox`; one provision. Checks 9-10 add a second
provision. **A full run (two sandboxes) completes everything achievable for 2 provisions.** Two separate runs would
cost 3.

## 3. Harness defects found (smallest corrections, NOT applied)

**H1 — early `critical=True` checks abort the rest.** Failing any of these raises `AssertionError` and skips
everything after it, including the five checks that must always run: navigate-root (l.606), network probes
`private_10/192/172`, `loopback_other_port`, `public_ip_443` (l.700-705), DNS (l.719-729). *Correction:* drop
`critical=True` on the probe and DNS checks (the final assertion in `run_plan` already fails the test on any FAIL
row); keep it only on provisioning, the ping and the navigate-root check, which later steps depend on.

**H2 — unguarded actions abort the rest.** `box.act` / `box.backend.execute` calls outside `fault()`/`outcome()`
raise out of `first_sandbox` (l.623, 645, 650-652, 658, 664, 673-674, 735, 748-749, 760, 807-811, 818), as do
`sdk_run` calls that exit non-zero or time out (`PROBE` l.692, `INSPECT` l.774; 45 s limit, and `INSPECT` also
globs `/home /tmp /root /var` recursively). The runaway navigation (l.818) is documented as able to wedge the
daemon on purpose, yet it is unguarded, so its verdict row can be lost. *Correction:* one `guard(r, name, fn)`
helper that records a FAIL row with the fixed code and continues for every step after the ping; wrap `INSPECT`
and `PROBE` the same way.

**H3 — NOT TESTED accounting is static and skipped on abort.** The NOT TESTED rows (`run_plan` l.901-915) are only
written on a clean first sandbox. After an abort the unrun checks are invisible: the last run's summary printed
`NOT TESTED: 0` although at least eight checks never ran (five in sandbox 1, two in sandbox 2, and the provider kill). *Correction:* a manifest of the expected row names; in the
`finally`, every expected name that has no row gets `NOT TESTED` ("not reached: aborted after <last row>").
INCONCLUSIVE is already counted separately and never as PASS; EVIDENCE rows are not counted.

**H4 — check 11 is not implemented.** *Correction:* after the runaway verdict, poll `provider_info()` /
`running_at_provider()` every 10 s until the recorded end time plus 60 s and record PASS only if the provider
ended the sandbox without our `destroy`; the `finally` destroy still runs (idempotent). The run lasts about 6
minutes at the 300 s timeout.

**H5 — cleanup.** Covered for exceptions and Ctrl+C (`Box` is built before `try`; `destroy_and_confirm` releases
only a lock this run owns; the provider kills at timeout as a backstop). Not covered: a hard kill of the Python
process leaves a stale lock (remove by hand after confirming `running=0` in the console). The confirmation raising
`AssertionError` if a sandbox still runs can replace an in-flight exception (the original is chained and, since
the abort row is recorded before cleanup, already on disk).

**H6 — unverified assumption.** Check 7 relies on the deployed `cookie-set.html` / `cookie-check.html` setting
and reading a cookie in the engine's isolated context; a failure there may be the page, not the sandbox.

## 4. Sandbox count and ledger

| Option | What it covers | Provisions | `MAX_PROVISIONS` needed (attempts now 5) |
|---|---|---|---|
| A. Single (`NEXORO_LIVE_FIRST_SANDBOX_ONLY=yes`) | checks 1-8, 11 | 1 | 6 |
| B. Full (recommended) | checks 1-11 | 2 | 7 |

The limit is a code constant: raising it is a separate, explicit owner decision plus its two pinning tests. The
ledger file is never edited. With `NEXORO_LIVE_MAX_PROVISIONS=7`, 300 s, the sandbox bound is $0.0966; the build
allowance variable must satisfy allowance + bound <= $5.00 (use 4.90).

## 5. Preconditions (all must pass before provisioning)

1. H1-H4 implemented and reviewed offline; full suite, `ruff check`, `ruff format --check`, `mypy` clean.
2. `python -m app.sandbox.template_diag nexoro-browser`: newest build `ready` (`2a6cb4a5-…`).
3. `NEXORO_E2B_API_KEY` key-shaped (`live_gate` prints `set`, not `MALFORMED`); never typed at a shared prompt.
4. Hard spending limit set in the E2B console (owner confirmation); builds' actual spend checked in the console.
5. `MAX_PROVISIONS` raised by the owner; `ledger: READY (<n> remaining, <n> needed, limit <m>)` in the preflight.
6. No lock file; `attempts` equals the number you expect.
7. Gate lines `READY`: live validation, synthetic target fingerprint; `NEXORO_LIVE_BUILD_APPROVED` NOT set.
8. Mode variable matches the plan: Option A sets `NEXORO_LIVE_FIRST_SANDBOX_ONLY=yes`; Option B leaves it unset.

## 6. Commands for a future, separately authorized run

Preflight (read-only):

```powershell
cd C:\Nexoro-worktrees\prototype\backend
$env:NEXORO_E2B_TEMPLATE = "nexoro-browser"
# Option A only:  $env:NEXORO_LIVE_FIRST_SANDBOX_ONLY = "yes"
.\.venv\Scripts\python.exe -m app.sandbox.template_diag nexoro-browser | Select-Object -First 4
Get-Content $HOME\.nexoro-live-ledger.json; "lock: " + (Test-Path $HOME\.nexoro-live-ledger.lock)
.\.venv\Scripts\python.exe -m app.sandbox.live_gate --check-target
```

Run (one time, only if every preflight line matches the plan):

```powershell
.\.venv\Scripts\python.exe -m pytest tests/live/test_e2b_browser_live.py --run-e2b-live -s
Remove-Item Env:NEXORO_LIVE_FIRST_SANDBOX_ONLY -ErrorAction SilentlyContinue
Get-Content $HOME\.nexoro-live-ledger.json; "lock: " + (Test-Path $HOME\.nexoro-live-ledger.lock)
Get-ChildItem $env:TEMP\nexoro-live-results*.json | Select-Object Name,Length,LastWriteTime
Get-Content $env:TEMP\nexoro-live-results.json
```

Clear the key only afterwards (`Remove-Item Env:NEXORO_E2B_API_KEY`); never in the same paste as the key load.

## 7. Expected evidence

| Row | PASS looks like | Anything else means |
|---|---|---|
| key/credential/ambient variables | `no other process holds the key, a credential variable or a NEXORO_ variable` | FAIL names pid, process and variable NAMES; INCONCLUSIVE lists provider-set `E2B_*` names |
| key file gone | `config_present=False` | FAIL: `start` did not remove it |
| API key boundary | INCONCLUSIVE (never PASS), `absence is NOT established` | FAIL if a variable is named like the key |
| `--no-sandbox` | `seen["no_sandbox"] is False` | FAIL |
| renderer seccomp | every renderer `"2"` | INCONCLUSIVE if none found, FAIL otherwise |
| downloaded file | `[]` | FAIL |
| cookie | `…WAS-SET` and `…PRESENT` | FAIL (page or isolation, see H6) |
| runaway | `code=<failure> after <75 s` | INCONCLUSIVE if the action succeeded or was slow |
| 9 (full run) | `NEXORO-COOKIE-ABSENT` | FAIL |
| 10 (full run) | `credential_signature` | FAIL |
| 11 (H4) | sandbox gone at the provider without our destroy | FAIL / INCONCLUSIVE |

## 8. Risks

- The ledger is at its limit; any run needs the owner's limit increase first.
- Several rows stay INCONCLUSIVE regardless (fronting, metadata, WebSocket, API-key absence); do not claim full
  security validation from this run.
- The template's `engine.py` and `start.py` fixes are verified offline and by the build smoke test only; the
  sandbox run is their first live exercise.
- Actual build and sandbox spend is not visible from the code (E2B reports no per-build price): check the console.
