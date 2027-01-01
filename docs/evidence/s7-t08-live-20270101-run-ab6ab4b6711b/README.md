# S7-T08, live: Stop, the time limit and the emergency stop on real desktops (2027-01-01)

Three E2B machines (`nexoro-desktop`), one after the other, no AI, started by the owner. `result.json` is kept as the run
wrote it: **9 of 10 checks passed.** The tenth failed because the test measured from the wrong moment; see below.

| Case | Machine gone (E2B's own list) | The task |
|---|---|---|
| Stop, sent by a member through the API while the agent was "thinking" | after 5.0 s | cancelled |
| Time limit, set to 90 s for this case | about 3.2 s after the limit (see below) | failed, `session_time_limit` |
| Emergency stop in the middle of a tool call | after 5.3 s; the call got no more answers after 5.5 s | failed, `agent_stopped` |

No stopped task started again. No machine was left at the provider. Ledger: 27 of 27 used.

## The failed check

It says that the machine was gone 15.5 s after its time was over, where at most 10 s are allowed. The product counts a session
from the moment its machine is ready (`SandboxManager`, as designed: "from the moment the machine is made"). The test counted
from the moment the machine was **asked for**. This machine took 12.3 s to be ready (`seconds_until_ready`, second value), so
it was gone 15.5 - 12.3 = about 3.2 s after its real limit.

The 3.2 s are calculated from two numbers of this run, not measured directly, and the corrected test has not run on a real
machine. The offline trial missed the mistake because its slow start (1.5 s) was shorter than the 10 s allowed. It now uses a
start that is longer than the allowed time: it fails with the old test (the same single check) and passes with the corrected
one. No product code was changed.

## Not shown

- The records were in memory: not the hosted worker, API or PostgreSQL, and not on staging.
- The staff stop was the in-memory stand-in. The real one and the block on a person in control are tested on PostgreSQL.
- The 25 minutes of the product were not waited for; the limit was shortened for its case.
