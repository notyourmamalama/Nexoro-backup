# S10-T04: Notifications, the part without email (DESIGN, 2027-01-02)

**Status: D1 to D5 approved by the owner and built on 2027-01-02. On staging since 2027-01-02. S10-T04 stays open:
its email step needs an own email service.**

## Today
- The bell lists approvals that wait, and requests that finished or failed in the last 7 days. The list is worked out from tasks and approvals
  each time the page reads them.
- Nothing remembers what a person has seen. The dot on the bell is only for waiting approvals, so a failed task is easy to miss.
- Nobody can choose what they get, and Settings says so ("Not available yet").
- A member reads "Needs your approval", although only an owner can approve.
- The list looks only at the newest 200 task records of the workspace, parts given to other agents included, so on a busy day an older result can drop out before its 7 days are over.

## The proposal
1. **Read and unread.** New entries are marked, and the bell shows how many are unread. Opening an entry marks it as read; "Mark all as read"
   marks the whole list, also entries the short menu has no room for. It is the same on every device of that person, and one person's reading changes nothing for another.
2. **A waiting approval stays in the list until it is decided,** also when it was read. The number beside "Approvals" in the menu stays as it is.
3. **Choices in Settings > Notifications,** per person and workspace: "Results that are ready" and "Requests that failed", both on at the start.
   This replaces the last "Not available yet" line, which also completes S9-T02.
4. **Right words for members:** "Waits for an owner's approval". Viewers have no bell, as now.

## How it works
Tasks and approvals are already stored for good, so what happened does not need to be stored a second time. Only what is missing is added:

| Part | How | New? |
|---|---|---|
| What happened | Read from tasks and approvals, as now | no |
| What a person has seen, and their choices | Three columns on the person's own membership, which is already one row per person and workspace: read up to this time, entries opened since then (at most 200), kinds switched off | one migration, `nt1_0001`, after `ac1_0001` |
| Reading and saving it | One call to read it, one to mark entries as read, one to save the choices. Each person reaches only their own row, and only in a workspace they belong to. The database enforces both | three API calls |
| Bell, list and the section in Settings | The existing ones, extended | no new page |

- "Mark all as read" sends the time of the newest entry **in the list on the screen**, not the time of the click. Something that arrives in between stays unread.
- No names, titles or texts are stored there, only ids, kinds and times.
- If it cannot be read, for example before the migration is applied, the bell works as it does today.

**The other way** is a table with one row per person and event, written by the worker. It would make long lists easier, but it changes the code that
runs tasks, needs cleaning up, and can disagree with the tasks it describes. The email step does not need it: that step can read the same
tasks and approvals and must only remember what it has sent.

## What this does not solve
- **The main goal of the task, that a signed-out owner learns of a waiting approval, needs the email step.** It waits for your own email service and a
  domain. Until then S10-T04 cannot be finished, and it is needed before the first client.
- The choice per kind is kept so that the email step can add its own switches beside it.
- The limit on a busy day stays (last point under Today). Older results are on the Tasks page.

## Decisions for the owner
- **D1. Store only what each person has seen and chosen,** and keep reading the events from tasks and approvals? Recommended: yes.
- **D2. Waiting approvals cannot be switched off,** and stay listed until decided? Recommended: yes. Work stands still until someone decides.
- **D3. The number on the bell counts unread entries,** not only waiting approvals? Recommended: yes. The menu still shows how many approvals wait.
- **D4. At the first use,** everything older than that moment counts as read, except waiting approvals? Recommended: yes. Otherwise everybody
  starts with a week of old entries marked as new.
- **D5. Not now:** email (needs the email service), phone notifications, sounds, browser pop-ups, a page with all old notifications, and a notice
  when a task is paused and needs a person. Recommended: yes.

## Tests
- Database: a person cannot read or change another person's row, nor their own in a workspace they left;
  two devices marking at the same moment lose nothing; the 200 limit holds.
- API: viewers are refused; unknown kinds are refused, and a time in the future counts as now; waiting approvals cannot be switched off.
- Screens: new entry, open one, mark all, an entry that arrives in between, a switched-off kind, the member's words, the new row missing.
- Browser here with made-up data, at phone, tablet and computer width.

## Order
1. Build and test here. No paid model call is needed.
2. Commit on your word. The push waits for your phone, like the other commits.
3. On staging: `nt1_0001` after `ac1_0001`, with your own approval.

## Result on this computer (2027-01-02)
- Changed while building: no new table. The marks are three columns on the membership row, reached only through three database functions.
  A removed person's marks stay in their closed membership, out of reach, like their role.
- Real PostgreSQL: 8 new tests pass, and those for people, members and the catalog snapshot, which gained only these columns, two checks and three
  functions. The other PostgreSQL files were not run again. All other server tests: 6,298 pass, 68 skipped (they need a live server, a key or PostgreSQL).
  271 web tests, types, style checks and the build pass.
- Browser with made-up data: at first use yesterday's results counted as read and two waiting approvals as new; new results raised the number;
  opening one lowered it by one; "Mark all as read" cleared it, also after a reload; a switched-off kind disappeared; a choice that could
  not be saved said so and did not change; a member read "Waits for an owner's approval"; without the database change the list still worked.

## Known limits
- The bell counts everything unread, but its list shows the newest 5 results. Opening a result from the Tasks page does not mark it as read.
- What was read on another device shows when the bell is opened or the page is loaded again.
- On staging since 2027-01-02: a choice stays after a reload and the bell opens; a number on the bell was not seen there.
- Not tried: a real phone, a screen reader.
