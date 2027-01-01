# S7-T05, live: what the agent did can still be seen after its machine is gone (2027-01-01)

One E2B machine (`nexoro-desktop`), no AI, started by the owner. `result.json` is kept as the run wrote it: **10 of 10 checks
passed.** It was the third try; the first two are below.

A scripted agent opened Nexoro's own test page, looked, and asked to click "Next page". The owner looked at the screen and
approved. The agent clicked, looked again and ended. The machine lived about 70 s and was deleted; only then the finished task was opened.

- **Kept pictures:** `1-asked.png` (the screen the owner was asked about, same fingerprint as in the approval), `2-after.png`
  (after the click: the next page) and `3-seen.png` (the last look, the same page). The machine sent six; three were kept.
- **History:** opened `nexoro-synthetic-test.vercel.app/`, clicked at 40, 123. Nothing more.
- **The built web page** loaded all three pictures with the machine gone. A viewer got 403 and another client 404.

## The first two tries

| Try | What happened | Cause |
|---|---|---|
| 1 (`try-1-result.json`) | The machine started, the agent's first step failed, the task ended as failed. No picture. 108 s. | **Not known.** The first step opens the test page. The test kept no error code. It now keeps the duration and code of every step. |
| 2 (`try-2-result.json`) | The red circle was on "Outside link". The owner was told not to approve; the time ran out, nothing was clicked, the machine was deleted. One picture was kept. | The test used a position from a picture taken before the desktop showed pages without the browser's bar. Corrected and measured on this run's picture. |

No product code was changed between the tries. The opening step took 2.6 s in try 2 and 1.2 s in try 3. Ledger: 30 of 30 used.

## Not shown

- The cause of the first failure. If it comes back, the test now names the step and its code.
- The records were in memory: not the hosted worker, API or PostgreSQL, and not on staging. The database side is tested on a
  local PostgreSQL (`tests/test_pg_evidence.py`).
- "Show pictures" was pressed by the builder in the owner's browser. The test ended the local server about a second after the
  last picture was loaded, so nobody looked at them on that page for longer; the files here are the same pictures.
- Deleting pictures, the 14 days and typed text were not part of this run; they are covered by the offline tests.
