# S7-T04: the agent sees the screen after each action (design, proposed 2027-01-01)

**Status: D1 to D4 approved by the owner on 2027-01-01; built, and shown live on one real
machine the same day (`docs/evidence/s7-t04-live-20270101-run-1cec2f5d9d35/`). Not on staging.**

**As built, different from the proposal:** the limit is **9 actions in a whole task**, not 10 per step. Each approval uses one of
the 10 starts a task may have, a limit fixed in the database; pauses and retries use the same starts. At the last start nobody is
asked any more (`action_limit`), so an owner never approves an action that could not run. After an approval the worker no longer
takes two looks before acting, only the last one, right before the action.

## Goal

After every click or typed text, the model gets a new picture of its screen without asking, and can go on from there.

## What the code does today

1. **The model must ask for every picture.** In the live run of 2026-12-31 it made four calls; one of them only asked for the
   picture after the click.
2. **Only one action per step.** The executor refuses a second click or text with `one_action_per_step`. So an agent can click a
   search field but not type into it afterwards. A picture "after each action" would come once and lead nowhere.
   Reason for the rule: an approval ended the conversation, and the step began again without knowing what it had done. It could
   have repeated a click.
3. **The reason can go.** Since S7-T07 the conversation is kept with the machine while a *person* has paused the agent. An
   *approval* does not use that yet.

## Decisions

| # | Decision | Recommendation | Why |
|---|---|---|---|
| D1 | When a picture is sent | **After each successful `computer.click` and `computer.type`**, together with that action's result. | One model call less per action. A picture is about 1,250 input tokens (live run), and only the newest one stays in the conversation, as today. Actions on a web page by name (`browser.*`) already return the new page as text and stay as they are. |
| D2 | More than one action per step | **Up to 10 per step, each with its own approval**, as long as the same conversation goes on. | Without it an agent cannot fill in a search. Every action is still shown to the owner on the exact screen. If the conversation is lost (crash, retry), a step that has already acted may not act again, as today. |
| D3 | If the picture fails | **The action still counts as done;** the model is told that there is no picture and may ask for one. | The click did happen. Reporting it as failed would invite a second one. |
| D4 | Live proof | **One real machine, the free Google model:** click the search field, type a word, read it on the new picture. Two approvals by the owner. | Proves this task and typing by a real model, the gap left in S4-T17. About 3 cents, limit 23 to 24. **Own approval when the offline build is done.** |

**What D2 means for people:** a search of two actions asks the owner twice. One approval for several actions, or rules for what
needs none, is a separate idea (the approval rules for later) and not part of this.

## Flow

1. The model asks to click. The owner sees the screen and approves, as today. Meanwhile the conversation is kept with the
   machine, in the worker's memory only, without pictures.
2. The worker looks again. If the screen is still the approved one, it performs exactly the approved action, once. If not, the
   model is told and must look again.
3. **New:** the worker takes a picture and gives the model the action's result with it. The model sees its whole conversation so far.
4. The model answers, or asks for the next action. That one needs a new approval, bound to the screen of step 3.
5. If one answer names several actions, the first one waits for approval and the others are not done; the model is told.

## Rules that stay

- No click or text without an approval of exactly that action on exactly that screen, used once.
- If the screen differs, nothing happens and the model must look again. This also covers a page that was still loading when
  the picture of step 3 was taken.
- The picture is taken through the same checked path as any other, and counts in the task's limit of tool calls. It is marked as
  outside content, never as instructions. It reaches the model only: no picture or typed text in a log, event or database.
- The machine refuses a picture of a page outside the client's list. Then D3 applies.
- A rejection still ends the task. An unanswered approval still ends after 15 minutes.

## Changes

| Where | Change |
|---|---|
| `backend/app/execution/runner.py` | the picture after an action; an approval keeps the conversation the way a pause does |
| `backend/app/connectors/executor.py` | the one-action rule becomes: only if this conversation did all the earlier ones; no new request at the last start |
| the session's context in `backend/app/sandbox/` | a count of the actions done, in memory; it is gone with the machine |
| `backend/tests/` | the tests that expect `one_action_per_step` change to the new rule; new tests below |

No migration, no new desktop image, no new setting, no new dependency, no change to the web page or the frozen files.

## Tests (offline, free)

- A picture follows each click and each text, and older pictures leave the conversation.
- Click, approve, type, approve: both run once, in order, and the model sees both results.
- A retry or a lost machine never repeats an action.
- The tenth action of a task is refused without asking anybody.
- A failed picture leaves the action done once.
- A screen that changed after the picture stops the next action.
- Two actions in one answer: only the first waits; the second is not done.
- No picture and no typed text in logs, events or records, also in the kept conversation's records.

## Not included

- Stored pictures for later review: S7-T05.
- Staging: desktops are off there. Switching them on is the separate step listed under S7-T06.
- Keys, scrolling, sending forms and password fields for the agent.
