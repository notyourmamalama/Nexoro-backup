# S8-T09 workflow 1: from a chat goal to an approved email (OPTIONS, 2026-12-25)

Status: **owner chose option 1; built 2026-12-25, not yet run on staging.** Frontend only (`email.ts`, `email-answer.tsx`, a readable
email in Approvals); no backend change and no migration. Agent Identity mailboxes only. The options below are as written before the build.
Later, as its own task: owner-set rules for which emails may go without approval (changes PIB-5; needs a design first).

Criterion: "A customer's goal in chat is delegated, performed (including an email or browser step), approved and shown in history."

## What blocks it
Chat tasks carry no tools (`app/memory/turns.py`, `tool_scope=[]`), and a delegated task never gets more than its parent
(`app/execution/runner.py`, `tool_out_of_scope`). So text typed in chat, or hidden in an attached file, cannot reach a tool.
A browser step is blocked by the same rule, so it is not a way around this.

## What already works and can be reused
- A signed-in person can create a task holding ONE fixed send step (`POST /tasks`, a `tool_call` step, `tool_scope` naming the send tool).
- A send pauses until an owner approves exactly that content, and an approval is used once (`app/connectors/executor.py`, `_approval_gate`).
- The mailbox rule still applies: no `can_send`, no send (`app/comms/service.py`).
- The Replies page cannot be reused: a reply must belong to a stored inbound email (`reply_sql.py`, `event_id NOT NULL`).
- Approvals shows other actions as raw JSON, so an email there needs a readable view.

## Options
| | 1. "Email this answer" button (recommended) | 2. Ask for the email up front | 3. Give chat the send tool |
|---|---|---|---|
| Customer does | Reads the finished answer, presses the button, types the recipient, checks the text | Ticks "email the result to..." with the recipient before sending the goal | Ticks "may send email"; the AI writes and sends |
| Who starts the email | The person | Code, when the goal finishes | The AI |
| Chat's no-tools rule | Unchanged | Unchanged | **Weakened** |
| Who picks the recipient | The person | The person | The AI, unless more code fixes it |
| Owner approves the exact email | Yes | Yes | Yes |
| Build | Small: a form in chat and a readable approval; probably no backend change | Medium: the turn stores the request, the worker creates the send task once, plus the form | Medium, with a security review |
| Main weakness | The email is a second step by the person, not part of the delegated work | More states to get right (failed or partial goals, retries) | See below |

Why not 3: after approval the step runs again and the AI may word the email differently; that is a new message needing a new
approval, so it can loop. A delegated task is also cancelled after 1 hour (`child_deadline_seconds`), even while waiting for approval.
And hidden text in a file could steer what is proposed.

## Recommendation
**Option 1.** It is the smallest, keeps the safety rule whole, and the person sees the result before any email exists.
Its cost is the reading of the criterion: "performed (including an email step)" is met by the workflow as a whole, not by the
delegated agent alone. If the owner wants the email to be part of the original request, choose 2; it reuses everything in 1.

## Option 1 in detail
1. A finished Lead answer gets an **Email this** button, for owners. It opens recipient, subject and text (filled from the answer, editable),
   and the sending mailbox (only agents with `can_send`).
2. Submit creates one task: one send step, that tool only, one attempt, an idempotency key so a double press makes one email.
3. It appears in Approvals as a readable email: from, to, subject, full text. The owner approves or rejects.
4. The result shows in Task history, linked back from the chat.

Already covered by the code: the send task can carry the chat's id without posting into the chat (`_record_reply` only stores a model
step's answer), and a task whose send was already used is refused a second one (`_spent_send`).
To settle when building: how an uncertain send is shown, and plain-text wording of the filled-in answer.

Tests: only owners see it; a double press makes one task; nothing sends without approval or with `can_send` off; an edited text
is what gets approved and sent; another client's agent or mailbox is refused.

## Proving it on staging
Delegation itself has not been run on staging yet. The proof needs one approved model run (several calls: the Lead, the specialist and the
final answer), sending turned on for the test and off again, and one approved email to the owner's own address. The token limit
(50,000 lifetime) may need raising first; that is estimated after the build.
