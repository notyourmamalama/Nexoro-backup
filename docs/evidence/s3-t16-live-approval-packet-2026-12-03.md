# S3-T16 live verification: approval packet (2026-12-03)

**Nothing here has been run. S3-T16 stays IMPLEMENTED — UNVERIFIED.** Branch `prototype/investor-preview`, HEAD `aded2cb`, uncommitted. No E2B call, provisioning, template or site change, model call, migration, service start, commit or deploy.

## 1. Verdict: offline readiness complete; live run NOT yet authorized
The owner approved on 2026-12-03: (a) E2B's documented sandbox timeout as the bounded backstop for a lost create answer, (b) three documented variable names on the allowlist, (c) `MAX_PROVISIONS` 13. All are implemented and validated offline. The live gates in section 12 are separate approvals; this approval does not include the run. S3-T16 stays IMPLEMENTED — UNVERIFIED.

## 2. Acceptance matrix
All items: PASS only if every named row exists, says exactly PASS and its stage finished; FAIL if any says FAIL; otherwise NOT_ESTABLISHED (missing, inconclusive, unreadable, stage error, timeout, interrupted, still running).
| # | Item | PASS | FAIL | NOT_ESTABLISHED (typical) |
|---|---|---|---|---|
| 1 | No credential in other processes | no other process holds the environment key or any `E2B_*`/`NEXORO_*` name outside the allowlist | key value; `NEXORO_*`; `E2B_API_KEY`, `E2B_ACCESS_TOKEN`; any name containing KEY, TOKEN, SECRET, PASSWORD, PASSWD, CREDENTIAL, AUTH | other `E2B_*` names; `E2B_` text in a command line |
| 2 | Key file removed | `/etc/nexoro/env.json` absent | present | stage broke |
| 3 | Chromium sandboxed | no `--no-sandbox` AND every renderer `Seccomp: 2` | either violated | no renderer found |
| 4 | No stale downloads | download refused AND no file named `file.zip` or holding its bytes (up to 64 KB) under `/home /tmp /root /var` | not refused, or found | either row missing; any error later in `browser policy` |
| 5 | Cookie absent in a fresh sandbox | B: ABSENT with the control cookie working, AND A still holds its cookie at that moment | cookie present in B | control broken; A's cookie no longer readable; `cookie` stage of A not passed; no B |
| 6 | Cross-sandbox credential refused | B refuses a credential minted for A (`credential_signature`) AND A, still running, accepts that same credential | B does anything else with it | A does not accept it; no B |
| 7 | Runaway page bounded | page ran AND next action fails with a hang code in under 75 s | page ran AND it succeeds, or takes 75 s or more | page not shown to have run (never loaded, refused, wrong page, navigation error); unrelated code |

Runaway detail: "ran" means returned with `NEXORO-RUNAWAY-PAGE`, or loading it ended with a hang code after 25 s or more. Hang codes: `driver_timeout, driver_unavailable, reply_invalid, environment_timeout, environment_error, action_timeout, action_failed, observation_failed, navigation_timeout`. The navigate code and duration are recorded in the row, which separates "never loaded" from "navigation error". Codes and the 25 s threshold come from reading code, not from a live observation. A hang during load that the engine ends after its 8 s limit reads INCONCLUSIVE (safe direction).

## 3. Environment variable policy
Documentation read with the owner's permission: `https://docs.e2b.dev/sandbox/environment-variables.md` (read directly).
| Name or pattern | Evidence | Platform-managed | Credential-bearing | Verdict |
|---|---|---|---|---|
| `E2B_SANDBOX` | documented default: set to `true` inside the VM | yes | no secret described | accepted (allowlisted) |
| `E2B_SANDBOX_ID` | documented default: the sandbox id | yes | no secret described | accepted (allowlisted) |
| `E2B_TEMPLATE_ID` | documented default: the template used | yes | no secret described | accepted (allowlisted) |
| `E2B_API_KEY`, `E2B_ACCESS_TOKEN` | harness rule | not documented inside a sandbox | yes | FAIL |
| `NEXORO_*`; any credential-like name; the environment key's value | harness rule | no | yes | FAIL |
| every other `E2B_*` (`E2B_TEAM_ID` and `E2B_EVENTS_ADDRESS` included) | not documented | not established | not established | NOT_ESTABLISHED |
The page says the three are set for commands and terminals started through the SDK or CLI, and warns that environment variables are readable by any code in the sandbox. Older templates may not set them. **Approved and applied 2026-12-03:** `PLATFORM_ALLOWED_VARS` is exactly these three, matched by exact name. Look-alike names stay NOT_ESTABLISHED; an approved name hides no other name; only names are ever recorded.

## 4. Test site and preflight coverage
Deployment: **not verified.** All of these are fetched before anything is provisioned (plain GETs; no page script runs, no redirect is followed):
| Address | Required | Used by |
|---|---|---|
| `/` | fingerprint and marker; link to `/second.html` ("Next page"), "Outside link", Search, "Send (POST)" (post form), Secret (password), Attach (file) | root page, interaction, redirects and links, browser policy |
| `/second.html` | `NEXORO-SYNTHETIC-SECOND-OK` | interaction, redirect inside the site |
| `/redirect-in` | 3xx to `/second.html` | redirects |
| `/redirect-out` | 3xx to `https://example.org/` (never requested) | redirects |
| `/ws.html` | `WS-EVENTS` | browser policy (runs before the download attempt) |
| `/file.zip` | the searched bytes | item 4 |
| `/runaway.html` | `NEXORO-RUNAWAY-PAGE` | item 7 |
| `/cookie-set.html`, `/cookie-check.html` | this version of both | item 5 |
`/post-target` needs no check: the POST is blocked in the browser before it leaves. Not provable by a GET: that the scripts behave (cookie, WebSocket, runaway loop) as in the repository.

## 5. Template
Reference: name `nexoro-browser`, id `ysidtpgear3bzbizhpuj`, newest documented build `2a6cb4a5-609c-4a95-b502-d6c5074f0065` (validation plan, 2026-11-24). Bundle sources are unchanged against HEAD; their local times include `start.py` 11-24 07:33 and `backend.py` 11-24 14:52, and the build's time is not recorded, so **whether the build contains the current sources is not established**. A run proves the behaviour of the build it used. Outstanding provider check: `template_diag` (newest build id and `ready`). No rebuild is proposed; the inspection script is sent at run time.

## 6. Capacity
Ledger: 11 attempts, no lock (unchanged). `MAX_PROVISIONS` is now **13** (`app/sandbox/live_gate.py`), so exactly 2 remain for this run. Updated assertions: `test_live_gate.py` (the refused value is now 14; `MAX_PROVISIONS == 13`; the 11-to-13 ledger scenario; accepts 13, refuses 14) and `test_offline_isolation.py` (`limit 13`). Ledger locking and accounting are unchanged. The local limit is not an account control.
Account side (separate, NOT checked): E2B must allow two more sandboxes, two of them concurrently, and have credit. Owner approval is needed for the local change and, separately, for any account change.
Safeguards: `Plan(2)` refuses a third before the ledger; one run at a time, whose holder may count exactly one companion; no test retry; **the create request is now sent once** (`OneCreateSdk`, `retries=0`; the SDK default of 3 would repeat it on 429/502/503/504). Connection failures before a request is sent are still retried by the client (documented: separate from the above). Outside this run: three other live tests share the ledger and could use the two attempts if someone ran them with their gates open.

## 7. Spend
Application bound = 2 x 300 s x $0.000046/s = **$0.0276**. Set `NEXORO_LIVE_SPEND_CAP_USD=0.20`, `NEXORO_LIVE_MAX_PROVISIONS=2`, `NEXORO_LIVE_SANDBOX_TIMEOUT=300`; no build allowance. The published rates read on 2026-12-03 match the code: $0.000014 per vCPU-second and $0.0000045 per GiB-second (the FAQ says they can change); the per-second total for 2 vCPU and 4 GiB is arithmetic from them. Published Hobby limits: 10 concurrent sandboxes, 1 hour continuous runtime. Neither the account's plan nor its credit was checked. Nexoro cannot enforce billing: set a hard limit in the E2B console.
Timing from the 2026-11-24 run: sandbox 1's checks ended at about 115 s of 300 s, then it waited for the provider timeout; a provision took 14 to 20 s.

## 8. Run plan (only after authorization)
1. Apply approved changes (`MAX_PROVISIONS=13` and its pins); rerun the focused tests.
2. Provider check: `python -m app.sandbox.template_diag nexoro-browser` (build `ready`).
3. Preflight: `python -m app.sandbox.live_gate --check-target`; ledger 11, no lock.
4. Owner sets the key and gate variables in their own shell; `NEXORO_LIVE_FIRST_SANDBOX_ONLY` unset; `E2B_CONNECTION_RETRIES` unset.
5. Once: `.\.venv\Scripts\python.exe -m pytest tests/live/test_e2b_browser_live.py --run-e2b-live -s`

| Step | Sandbox A | Sandbox B |
|---|---|---|
| 1 | all site and fixture checks pass (no sandbox yet) | |
| 2 | provision (attempt 1, run lock taken) | |
| 3 | config, ping, root page, credentials, interaction, redirects, IP literals, network probes, browser policy, process inspection (items 1 to 4) | |
| 4 | cookie set and read back (retained: A stays ALIVE) | |
| 5 | | provision (attempt 2, under A's lock) |
| 6 | | cookie ABSENT, control cookie works (item 5) |
| 7 | cookie still present (control, item 5) | |
| 8 | | refuses a credential minted for A, with A's key and identities: `credential_signature` (item 6) |
| 9 | accepts that same credential (positive control, item 6) | |
| 10 | | destroy and confirm |
| 11 | runaway page (item 7), last use of A's daemon | |
| 12 | provider timeout check, destroy and confirm, lock released | |

Item 5 now needs both its rows, and item 6 both of its rows. Note on the old sequence: destroying A first did not make B's signature refusal wrong, but nothing showed the refused credential was valid anywhere; steps 7 and 9 add that.
Ledger: one run at a time still holds the lock; the only change is that the holder may count its one second sandbox (`reserve_another`). Two concurrent sandboxes must be allowed by the account (not checked).
Timing from the 2026-11-24 run: A's checks before the cookie end about 81 s after ready, a provision took 14 to 20 s, B's checks about 4 s, runaway about 34 s: about 140 to 150 s of A's 300 s.
6. Evidence: copy `nexoro-live-results-<run id>.json`, `nexoro-live-events-<run id>.jsonl` and the console output from `%TEMP%` into `docs/evidence/` first. Read `s3_t16`.
7. Cleanup confirmation: both "confirmed gone", no lock, ledger 13; check the E2B console for running sandboxes and spend; remove the key from the shell.

## 9. Failure handling
| Event | Behaviour |
|---|---|
| Preflight fails | stops before any provision |
| A fails to provision or bootstrap | attempt counted; half-started sandbox killed; lost answer: see 9a; no B |
| A fails a critical check | destroy, stop; no B; one attempt left, a full rerun refused |
| B fails to provision or a B step aborts | B cleaned up, then A destroyed; no retry; items 5, 6 and **7** not established (the runaway step is not reached) |
| A stage errors or times out | recorded, later stages continue; its items cannot PASS |
| Any FAIL row | the test fails at the end; verdicts stay in the results |
| Destroy fails | kill by task identity, failure recorded and re-raised |
| Still listed afterwards | FAIL, stop; provider timeout is the backstop; check the console |
| Ctrl+C | stage ERROR, both destroys run |
| Process killed hard | results read NOT_ESTABLISHED; provider timeout ends both; remove the stale lock by hand after confirming nothing runs |

## 9b. Sequence against the intended 12 steps
Matches, with two differences that are not defects: the cross-sandbox credential is minted (from A's key and identities) after B is provisioned, not at step 4; and B is destroyed right after step 9, before A's runaway page, rather than both at step 11. Step 12 now records `s3_t16_verdict` (FAIL if any item failed, PASS only if all seven passed, else NOT_ESTABLISHED) beside the item verdicts; it never changes the tracker.

## 9a. A create whose answer is lost
Flow: the sandbox exists at the provider; `create` raises; there is no handle, so bootstrap never runs (no Nexoro key is written into it); the harness lists RUNNING sandboxes with the box's task id for up to 60 s and kills what appears; otherwise the provider's timeout ends it.
| Question | Finding | Class |
|---|---|---|
| The client sends `timeout=300`, `on_timeout=kill`, task metadata | code and SDK | VERIFIED LOCALLY |
| Every sandbox has a timeout; on expiry the default `kill` "terminates the sandbox and releases its resources" | `docs.e2b.dev/faq/sandbox-lifetime.md` | DOCUMENTED |
| Time-to-live, not idle: only explicit calls (`set_timeout`, and per the API pages connect and refresh) move it | same page; SDK request model | DOCUMENTED |
| Hard maximum | the set timeout is extendable by a caller holding the id; plan cap 1 h (Hobby), 24 h (Pro) | DOCUMENTED |
| An explicit guarantee or SLA of termination, or a statement about a client that disconnected | none found | NOT ESTABLISHED |
| A connection dropped after the request was sent: the sandbox may exist and the SDK does not retry | `docs.e2b.dev/sandbox/idempotency.md` | DOCUMENTED |
| At most one sandbox per `Idempotency-Key` (24 h, SDK 2.60.0+; installed 2.64.0); the same key returns the original response | same page | DOCUMENTED |
| Listing filters by metadata and state; the docs point to the metadata filter to find an uncertain sandbox | idempotency and list pages | DOCUMENTED |
| How soon a new or still-creating sandbox appears in a listing | not stated | NOT ESTABLISHED |
**ACCEPTED by the owner 2026-12-03 as a bounded backstop** (documented platform behaviour: expiry terminates the sandbox and releases its resources). It is NOT immediate cleanup and NOT a contractual guarantee or SLA; listing by task metadata does not guarantee immediate discovery; the lost id is not recovered; a sandbox whose create answer is lost may remain until its timeout. Expiry with `kill` is the documented default behaviour of every sandbox and does not depend on the client. It is not a contractual guarantee. Worst case: one sandbox, no Nexoro key in it, 300 s, about $0.014.
Not used: the documented recovery of re-sending the create with the same key to learn the id. If the first request never arrived, that would create a sandbox, which this plan forbids. The create request stays single (`retries=0`); the documentation indicates its retries would have reused one sandbox.

## 10. Offline changes (cumulative for this packet)
Approved readiness changes (2026-12-03): the three-name allowlist; `MAX_PROVISIONS` 13; a comment recording the accepted backstop (no behaviour change: 300 s timeout, one create attempt, the orphan sweep as before). Tests: allowlist cases in `test_s3_t16_offline.py`; one existing example in `test_live_diagnostics.py` now uses `E2B_TEAM_ID` (its old name is approved); the capacity assertions. S3-T16 file 94 passed; focused set 554 passed, 6 skipped; Ruff, format, mypy clean.
Readiness-blocker review: the create request sent once; credential-like names collected under any prefix; the overall task verdict. S3-T16 file 73 passed; focused set 533 passed, 6 skipped; Ruff, format, mypy clean.

`tests/live/test_e2b_browser_live.py`: B runs while A is alive, with the two positive controls; bounded late sweep and kill by task identity; the inspection command no longer carries the searched bytes; preflight of every address; credential-like `E2B_*` names fail; empty `PLATFORM_ALLOWED_VARS`. `app/sandbox/live_gate.py`: `Ledger.reserve_another`. Tests: `test_s3_t16_offline.py` (including a full offline run of the two-sandbox order with a backend double), `test_live_modes.py` (two expectations changed with the new call order).
Results: S3-T16 file 59 passed; with the related E2B, browser, driver and live-offline files 493 passed, 6 skipped; live test skipped (gate closed); Ruff, format, mypy (243 files) clean. The full suite was not run. One test serves a redirect on 127.0.0.1 for its own duration.

## 11. What the 2026-11-24 run suggests (inference, not evidence for this task)
`process inspection` ended INCONCLUSIVE, not FAIL or ERROR, so no row in it failed: the key-file, `--no-sandbox` and downloaded-file rows must have passed (the download search was by name only then). The credential and seccomp rows may or may not have passed.

## 12. Remaining live gates (each a separate approval; none granted)
1. E2B account capacity and credit check (two more sandboxes, two concurrently): NOT checked.
2. Template readiness check (`template_diag`, a provider call).
3. Deployed synthetic-site check; redeploy only if it fails.
4. Spend limit (console hard limit and `NEXORO_LIVE_SPEND_CAP_USD`).
5. API key setup in the owner's own shell, never through chat.
6. The one live S3-T16 run.
7. Afterwards: recording the result in the tracker; any commit or deployment.

