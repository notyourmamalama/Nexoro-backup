# S7-T04: a new picture after each action (offline, 2027-01-01)

Scripted model and desktop. **No call to E2B or to a model provider.** Design: `docs/S7-T04_OBSERVATION_DESIGN.md`, D1 to D4
approved by the owner.

## What works

- After each click or text the model gets the new picture with the result, marked as outside content. Older pictures leave
  the conversation.
- An approval keeps the conversation with the machine. An agent clicks a field, then types into it: two approvals, each used once,
  four model calls in all, none of them only to ask for a picture.
- The same action again needs a new approval. After a crash or retry the step may not act again (`already_acted`).
- No picture: the action counts as done, once, and the agent must look before it acts again.
- A screen that changed stops the next action, before or after the approval.
- Two actions in one answer: the first is asked for, the second is reported as not done.
- At most 9 actions in a task; the tenth is refused without asking anybody (`action_limit`).
- A person who pauses the agent just before an approved action stops it. Afterwards the agent looks again and may use the same
  approval, if the screen is the same.
- No picture and no typed text in logs, events or step records.

## Checks

- New: `tests/test_computer_observation.py` (10) and one test in `tests/test_takeover.py`. Written first; 9 of the 10 failed
  before the change.
- All test files that touch this path, real PostgreSQL 17 included: 1,353 passed and 1 skipped (an old, unrelated one) in the
  first round; 3 failed. Those three scripts repeated the click after its approval, which now rightly asks again. Corrected;
  both files pass.
- ruff, format and mypy (285 files) clean.
- Changed for the new rule: six more tests that expected "one action per step" or the model's own extra look. One of them was removed: it
  tested a second look before the action that no longer exists.

## Not shown

A real model and a real machine with this change (D4, own approval); staging; the full backend suite.
