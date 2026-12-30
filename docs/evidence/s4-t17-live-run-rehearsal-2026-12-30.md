# S4-T17: the live run, prepared and rehearsed offline (2026-12-30)

Scripted model, scripted desktop, in-memory records. **No call to E2B or to a model provider.** This proves the test and
the approval path, not a real model or a real machine.

## A fault found while preparing it

After an approval the task started its step again and asked the model again. The approval counts only for exactly the
approved point, so a model that named another pixel would have needed another approval, again and again. Now the worker
looks at the screen once more and, if it is exactly the approved one, performs the approved action itself. Test first:
`test_the_approved_action_runs_even_if_the_model_would_now_choose_another_point` failed before the change.

Six older tests had a scripted model repeat the click. They now test the same rules in the new order: runs once; another
action is refused (`one_action_per_step`); a screen that changes between the last look and the click stops it.

## The live test: `backend/tests/live/test_e2b_screen_review_live.py`

1. `finds_the_link`: no machine. A real saved picture of our synthetic page is shown to the model three times; each answer
   must be a click on "Next page" (x 8 to 73, y 256 to 277). An answer on a 0 to 1000 scale would miss it.
2. `real_click`: one machine, no retry, at most 10 model calls. The owner decides on the local approvals page.

## Rehearsal

- `backend/tests/test_screen_review_live_offline.py`, 6 passed: the whole run; a click beside the link; a rejection; nobody
  answers; no machine left in the limit; the model check itself.
- Once by hand in the browser: "Approve" stayed locked until the screen was shown, the red circle was on the link, and all
  nine checks passed after the approval.

## Not known yet

- Whether the chosen model accepts tools together with pictures on NVIDIA's hosted service, and which scale it answers in.
  Its published request format does not list tools. Step 1 answers both before a machine is paid for.
- How often a real page counts as changed (D3). The run's `result.json` records it.
