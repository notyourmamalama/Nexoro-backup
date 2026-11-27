# Targeted security mutation testing

`run.py` re-introduces specific, named security flaws (one per mutation) into a **temporary copy** of
`backend/` and runs only the tests that are supposed to catch each one. The repository is never
modified. Specifications: `stage_1_1.py`, `stage_1_2a.py`, `stage_1_2b.py`, `stage_1_2c.py` (data only; 1.2c covers the T9 hook gate, unfilled-record validation and the definition fingerprint). `stage_1_2d.py` covers migration `bg2_0001` (the platform token counters) and runs against a real local PostgreSQL: set `NEXORO_IT_PG_BIN`.

```
python tools/mutation/run.py                 # all stages
python tools/mutation/run.py --stage 1.2c    # one stage
python tools/mutation/run.py --only "M-1"    # label prefix
```

It is **not** part of the default test run (it takes several minutes). `tests/test_mutation_runner.py`
checks the classifier and that every specified pattern still exists in the current code.

## Verdicts

| Verdict | Meaning |
|---|---|
| CAUGHT | Tests executed and at least one failed on an assertion (`assert`, `AssertionError`, pytest `Failed`). `[fail-closed import]` mutations: the mutated module refused to import with the expected safety message. |
| SURVIVED | Tests executed and all passed: the flaw was not detected. |
| INVALID | Collection or import error, a test *error*, or a failure caused by an unexpected exception: no test judged the mutation. |
| TIMEOUT / INFRASTRUCTURE / NOT APPLIED | Run exceeded 600 s; pytest internal/usage error, no tests collected or no report; the pattern was missing or the edit could not be confirmed. |

## Why a small custom runner (evaluation, Stage 1.2 review finding L-5)

Requirements: (1) **targeted** mutations that express a specific security invariant, often across a
precise code location (e.g. "negative probes no longer set `require_auth`"); (2) classification
from the **JUnit report** that separates assertion failures from import, collection, test-error,
timeout and infrastructure failures; (3) runs on Windows; (4) no new dependency without director
approval.

| Tool | Targeted invariants | JUnit-based classification | Infrastructure failures | Windows | Dependency |
|---|---|---|---|---|---|
| mutmut | No: generates operator mutants automatically from the source | No: exit-code based (killed / survived / timeout / suspicious) | Not distinguished from kills | Version 3 relies on process forking; native Windows support doubtful | New |
| cosmic-ray | Only via custom operator plugins; still per-operator code changes | No: exit-code based; errors become "incompetent" | Partly ("incompetent") | Yes | New (plus a session database) |
| pytest-mutagen | Yes (hand-written mutants in test code) | No | No | Yes | New; unmaintained for years |
| This runner | Yes (explicit edits per mutation) | Yes | Yes | Yes | None (standard library) |

The comparison is based on the tools' documented behaviour; none was installed or run, because the
evaluation was done offline. General mutation tools remain useful for **broad** coverage and can be
evaluated later as a separate, approved dependency; they do not replace these targeted checks.
