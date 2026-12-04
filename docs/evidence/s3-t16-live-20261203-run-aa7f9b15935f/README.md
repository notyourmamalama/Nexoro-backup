# S3-T16 live run aa7f9b15935f (2026-12-03): `s3_t16_verdict` = PASS

Run by the owner in their own shell, once, two sandboxes, 17:01:12 to 17:06:25 UTC (313.45 s, pytest 1 passed). Template `nexoro-browser`, synthetic site. Code: uncommitted working tree over `aded2cb`.
This note does not change the tracker; recording S3-T16 as verified is the owner's decision.

| Item | Verdict |
|---|---|
| no credential in other processes | PASS |
| key file removed | PASS |
| Chromium sandboxed | PASS |
| no stale downloads | PASS |
| cookies absent in a fresh sandbox | PASS |
| cross-sandbox credential refused | PASS |
| runaway page bounded | PASS |

58 rows, no FAIL, ERROR or TIMEOUT; 14 planned checks: 10 PASS, 3 INCONCLUSIVE, 1 SKIPPED (DNS rebinding: no controlled name). The inconclusive rows (SNI to another address, the provider's metadata address, WebSocket attribution, API key by name only) are not among S3-T16's seven items.
Cleanup: both sandboxes confirmed gone (`running=0`); the provider ended sandbox A at its timeout by itself. Local ledger 15 of 15, no lock. No key-shaped string in the results or console output.

## Limits
- One run, one template build (`2a6cb4a…f0065`, which may predate the latest change to `app/sandbox/backend.py`).
- Item 1 passed under the rules approved that day: the three documented `E2B_*` names accepted; `CREDENTIALS_DIRECTORY` accepted because the folder it names was empty or absent for each process (a passing row records neither which, nor how many processes). `E2B_EVENTS_ADDRESS` (undocumented) was seen only outside "other processes", that is in the inspector's own launch chain, otherwise the item could not have passed.
- The search for the environment key covers the derived key's value; a credential under an unrelated variable name or in a file is not detected. Absence of the E2B API key is not established.
- Run 255dc95ff375 the same day FAILED item 1 (see its folder); the rule was changed between the two runs.

SHA-256 prefixes: results `73934ab6b3b4a619`, events `7518fb54b1075b26`, console `a0764bc889a5512f`.
