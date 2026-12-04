# S3-T16: OFFLINE PREPARATION ONLY, not verification (2026-12-03)

**No sandbox was provisioned or used, no template built, no provider, model, service, database or deployment touched. S3-T16 stays IMPLEMENTED — UNVERIFIED.**
Branch `prototype/investor-preview`, HEAD `aded2cb` (uncommitted).

## Criterion (tracker)
"No credential in other processes; key file removed; Chromium sandboxed; no stale downloads; cookies absent in a fresh sandbox; cross-sandbox credential refused; runaway page bounded." Evidence required: live E2B run.
Network and DNS restrictions and browser policy are NOT in this criterion (they are S3-T15's, VERIFIED). Their harness stages and by-design INCONCLUSIVE rows (SNI to another IP, the provider's metadata address, WebSocket attribution) were left as they are.

## What the 2026-11-24 live run still shows
Only its event log survives (copied now to `docs/evidence/e2b-run-11400ae72734-events.jsonl`; it was in a temp folder). It records one status per stage: cookie, runaway page and both second-sandbox stages PASS; `process inspection` INCONCLUSIVE. Its row-level results file was not found, so the verdicts of the key, key-file, Chromium and download rows from that run are NOT KNOWN.

## Gaps found and what changed (`backend/tests/live/test_e2b_browser_live.py`)
| Gap | Change |
|---|---|
| No verdict per criterion item: a stage is INCONCLUSIVE if any row is, and the API-key-by-name row (not in the criterion) can never pass | `s3_t16` in the results: seven items, each PASS only if all its rows exist and passed; FAIL if any failed; otherwise NOT_ESTABLISHED |
| "No stale downloads" searched only for a file named `file.zip`; a browser stores a download under a random name, so it could pass with the bytes on disk | the inspection also reports any file up to 64 KB holding the fixture's bytes; the item also requires that the download was actually attempted and refused |
| Nothing checked that the deployed `file.zip` holds those bytes (otherwise the search can never match) | `verify_download_fixture` runs before any sandbox exists, with the cookie fixture check |
| A later or offline run overwrote the results file | each run's results are also kept as `nexoro-live-results-<run id>.json` (the temp folder is still not durable: copy them into `docs/evidence` after a run, D4) |

Process cleanup, network and policy code, the sandbox backend, the driver and the template are unchanged. The inspection script is sent at run time, so no template rebuild is needed.
Existing tests changed: `test_live_modes.py` stubs the new fixture check and expects the new report key.

## Offline results
`tests/test_s3_t16_offline.py` (7 PASSED): the seven items and their row names; only all-passing rows pass an item, silence never does; rows outside the criterion do not decide it; the real inspection script over a fake disk finds a randomly named download by its bytes and reports a clean disk as clean; the fixture check; per-run results are not overwritten.
With `test_live_modes`, `test_live_diagnostics`, `test_live_gate`, `test_e2b_backend`, `test_e2b_wiring`, `test_e2b_worker_stack`, `test_browser_driver`: **339 passed**. The live test itself: 1 skipped (gate closed). Ruff check and format clean on the three files; mypy clean (241 files).
Not shown offline: the script on a real sandbox filesystem, as root, within its 45 s limit.

## Still needs a live run, separately approved
All seven items as one run's evidence (two sandboxes). Cookies, cross-sandbox credential and runaway page passed on 2026-11-24 but predate later edits to `e2b_backend.py` and `service.py`.

## Readiness for that run: NOT ready to execute today
1. E2B capacity: ledger 11 attempts, limit 11. Two sandboxes need `MAX_PROVISIONS` raised to at least 13 (owner decision, a code constant and its pinning tests).
2. Owner approvals and settings listed in the live test's header (spending cap, key in the owner's shell, synthetic target confirmed); the template's newest build confirmed `ready`; the synthetic site serving the cookie pages and `file.zip` (checked automatically before provisioning).
3. Decision to make first: if the provider sets its own `E2B_*` variables in sandbox processes, "no credential in other processes" ends NOT_ESTABLISHED by design. Whether specific provider variable names are acceptable as non-credentials is the owner's call; nothing was relaxed.

## Verdict completion (offline, same day; S3-T16 status unchanged)
- The runaway-page row can now be PASS, FAIL or INCONCLUSIVE (the item reads NOT_ESTABLISHED). PASS: the page is known to have run and the next action failed with a hang-type code in under 75 s. FAIL: it succeeded, or took 75 s or more. INCONCLUSIVE: the page is not known to have run (not returned with its `NEXORO-RUNAWAY-PAGE` marker, and loading it did not wedge the daemon for 25 s or more), or the failure code has nothing to do with a hang. Before, it could never FAIL and passed any quick error, a refused credential included.
- Item verdicts: only the exact string PASS passes; one unreadable entry spoils every PASS; a stage that ended ERROR or TIMEOUT, never ran or is still running cannot carry a PASS (so the results file of a killed process reads NOT_ESTABLISHED).
- Consequence: "no stale downloads" takes one row from the `browser policy` stage, so an error anywhere later in that stage also leaves the item NOT_ESTABLISHED.
- The hang-code list and the 25 s threshold come from reading the driver, client and backend code; they have not been observed live.
- No network, DNS or browser-policy check was added; the two-sandbox requirements and cleanup are unchanged.
- Checks: `test_s3_t16_offline`, `test_live_diagnostics`, `test_live_modes`, `test_live_gate`, `test_synthetic_site`, `test_driver_runtime`: 327 passed; the live test skipped (gate closed); Ruff, format clean; mypy clean (243 files). `tests/test_live_diagnostics.py`: the runaway expectations were replaced (`no_fault` and 75.0 s are now FAIL).
