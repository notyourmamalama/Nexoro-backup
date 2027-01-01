# Stages 9 and 10: finish the base before the job workers (approved 2027-01-01)

**Status: approved by the owner on 2027-01-01 and in the tracker (`PROJECT_STAGES.md`, 17 tasks); nothing built, each task needs its own go-ahead.** Owner's wish (2027-01-01): complete Nexoro's interface and functions first, then
add agents for jobs. Stage 11 and later (Inbox Worker, voice, more jobs) stay in `VISION_ROADMAP.md`.
Checked against the code at `914bc9c`: everything listed here is missing or unfinished today. What works already is not repeated.
"First client" says whether I would want it finished before a real client starts.

## Before or beside these: what is left of stage 8
S8-T01 and S8-T03 (staging changes are prepared), S8-T06 (security items), S8-T10 (backups). S4-T19a/b and S4-T20 (calls, Slack) stay paused.

## Stage 9: complete interface (7 tasks)

### S9-T01 Front page · first client: yes
Today the public front page still says "Phase 0 skeleton".
1. Short page: what Nexoro is, one sign-in button for clients, a small link for staff.
2. Remove the technical health box from the public page.
3. Links to the privacy text and terms (texts from the lawyer).
- **Done when:** a visitor understands the product and reaches sign-in on a phone and a computer.

### S9-T02 One look and no dead ends · first client: yes
1. Walk through all 15 client pages on phone, tablet and computer; list what differs or breaks.
2. Same empty, loading and error messages everywhere, each with a next step.
3. Keyboard use, readable contrast, reduced motion.
4. Remove the two "Not available yet" lists as the functions below arrive.
- **Done when:** the list from step 1 is empty.

### S9-T03 First steps for a new owner · first client: yes · needs S9-T05, S10-T01
1. A short checklist on the overview: name the workspace, add a document, ask the Lead Agent, approve a first email.
2. Each line ticks itself from real data; the owner can hide it.
- **Done when:** a person who has never seen Nexoro finishes it without help.

### S9-T04 Chats in order · first client: no
1. One list of all chats with search.
2. Rename and delete (delete exists in the API only; asks once).
3. Clear names instead of untitled chats.
- **Done when:** an old chat is found again in a few seconds.

### S9-T05 Company knowledge page · first client: yes · the Inbox Worker needs it
The backend can store documents, take facts from them, search them and ask a person to confirm a fact. No page uses it.
1. List of documents with their state; open and download.
2. Upload (**owner decision needed:** uploads are off on staging until files are checked for viruses, or only staff add files).
3. Facts found in a document: approve or reject.
4. Show on an answer which document it came from.
- **Done when:** a made-up price list is uploaded, confirmed, and an agent answers from it and names it.

### S9-T06 What agents remember · first client: no
The backend keeps notes ("memories"). No page shows them.
1. List and search; see where a note came from.
2. Add a note; archive a wrong one.
- **Done when:** a wrong note is archived and agents stop using it.

### S9-T07 Client list in Studio · first client: yes · needs S10-T01 for names
Studio lists only clients opened in the same browser. A design and tested draft exist (`STUDIO_WORKSPACE_LIST_DESIGN.md`).
1. Add the database function and its endpoint, each read audited.
2. Turn on the screen that is already built; add the name.
- **Done when:** a second staff browser shows every client and its state.

## Stage 10: core functions (10 tasks)

### S10-T01 Workspace name · first client: yes
Clients see a long id instead of their company name.
1. Store a name; the owner and staff can change it, each change audited.
2. Show it in the menu, the workspace chooser, Studio and invites. A logo comes later.
- **Done when:** the id is no longer needed to recognise a client.

### S10-T02 Team members · first client: yes
The roles owner, member and viewer exist, but only Nexoro staff can add a person.
1. Design: who may invite whom, the last owner cannot be removed.
2. Members page: people, roles, open invites.
3. Invite, change role, remove; removal ends access at once; all audited.
4. Checks that a member or viewer cannot do any of this.
- **Done when:** an owner adds, changes and removes a made-up colleague without staff.

### S10-T03 My account · first client: yes
1. Own name, shown on approvals and in the history.
2. Change password while signed in; sign out everywhere.
3. Two-step sign-in for owners (exists for staff).
- **Done when:** each works with a test account on staging.

### S10-T04 Notifications · first client: yes (steps 1 to 3)
The bell is worked out fresh each time: nothing can be marked as read, and nothing reaches a person who is away.
1. Stored notifications with read and unread.
2. An email when an approval waits or a task fails. No private content in it, only a link. Needs an own email service (custom SMTP, still open from S8-T07).
3. Choose which ones to get.
4. Phone notification with an approve button (decision V4): its own security design, later.
- **Done when:** an owner who is signed out learns of a waiting approval within a few minutes.

### S10-T05 Approval rules · first client: no
The owner's idea: important topics ask first, harmless ones run alone.
1. Options and limits: which actions may ever run alone. Sending to strangers, paying and deleting always ask.
2. Owner's page with a few clear choices per agent; "always ask" is the default.
3. Enforced by the server, every automatic action recorded, one switch back to "ask for everything".
- **Done when:** a rule lets one harmless action run alone and stops a similar one outside the rule.

### S10-T06 Repeating work · first client: no
1. "Every day, week or month at this time", in the client's time zone.
2. List, pause, edit, delete; the next run is shown.
3. No double run after a restart; limits and the token budget apply.
- **Done when:** a made-up daily report runs three days in a row, once each.

### S10-T07 Answer speed · first client: yes
Plan: `SPEED_PLAN.md`.
1. Read the times staging already has.
2. Compare two models, if the AI is the slow part (own approval, billable).
3. Measure again on production.
- **Done when:** the owner accepts a measured time.

### S10-T08 Agents' computers on the hosted system · first client: no
Live view, pause, takeover, stop and pictures worked in live tests, never on staging.
1. Worker as a private service; switch desktops on for staging only.
2. Test with the hosted worker and database (billable, own approval).
3. Staff view only with the client's permission (decision V1): design, then build.
- **Done when:** an owner watches, takes over and stops an agent on staging.

### S10-T09 Your data: download and close · first client: ask the lawyer
1. Owner downloads chats, tasks, files and history.
2. Close a workspace: waiting time, then deletion, with what must be kept by law.
- **Done when:** a made-up client is downloaded, closed and gone.

### S10-T10 Acceptance of the base · last
1. Full test suite; complete walk with a new made-up client on staging, from invite to approved email.
2. A person who has not seen Nexoro tries it; fix what stops them.
3. The owner decides that the base is finished.

## Suggested order
| Block | Tasks | Why then |
|---|---|---|
| 1 | Stage 8 staging changes, S10-T01, S9-T01, S9-T07 | Small, visible, and names are used everywhere later |
| 2 | S9-T05, S10-T02, S10-T03 | What a real company needs on day one |
| 3 | S10-T04, S10-T07, S9-T02, S9-T03 | Makes it pleasant and quick to use |
| 4 | S10-T10 for the first client | The gate before real data, together with S8-T06 and S8-T10 |
| 5 | S9-T04, S9-T06, S10-T05, S10-T06, S10-T08, S10-T09 | Useful, but a first client can start without them |
| then | S10-T10 again, then stage 11: the Inbox Worker | |

## Rules
Each task gets a short design when it touches the database or rights, tests, and its own approval for staging. The frozen sign-in
contract (`identity.py`, `contracts.py`) is not changed: names and members get their own endpoints, or a written amendment first.
