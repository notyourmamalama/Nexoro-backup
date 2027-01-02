# S9-T02 One look and no dead ends: result of the check

**Status: checked on 2027-01-02 on this computer with made-up data. The owner approved D1 to D4 the same day; all 15 are fixed, see Result.**

## What was checked
18 workspace pages at 375, 768 and 1280 px (54 views) with the accessibility checker axe, and by eye at computer size. Also the front page,
sign-in, new password, invitation and "connect an account" pages, wrong addresses, the keyboard, and every workspace page with the server off.

## What is good already
- Nothing is cut off and nothing scrolls sideways at any size.
- axe found no lasting problem on the workspace pages. One text was too pale only while it was fading in.
- Keyboard: every link and button can be reached and shows where you are. Menu, search and the agent panel open with Enter or Ctrl+K, close with
  Escape, and return to where you were.
- "Less motion" is handled in the code (read, not tried).

## Must be fixed before the first client
| # | Problem | Fix |
|---|---|---|
| 1 | With the server or the internet gone, 15 of 18 pages show the browser's raw text "Failed to fetch". A server fault shows "Request failed (500)." | One place in the code: "Nexoro cannot be reached. Check your internet connection." and "Something went wrong on our side." |
| 2 | No page offers a way to try again. Only some pages read again by themselves | One shared error message with a "Try again" button |
| 3 | With the server off, Team members is empty without any message, and Settings says "No name yet" although the name was only not read | Say that it could not be read |
| 4 | **The invitation page, the first page a new client sees**, is plain and black on a computer set to dark, and an expired link leads nowhere | The look of the sign-in page, and a link to sign in |
| 5 | A wrong address shows a black "404" without a link. There is no page of our own for a crash (read in the code, not provoked) | Two small pages in Nexoro's look with a link back |
| 6 | The address of a workspace you cannot open shows an empty office with "That could not be found." four times | One message with a link to your workspaces |

## Should be fixed
| # | Problem | Fix |
|---|---|---|
| 7 | All workspace pages have the same title "Nexoro" in the browser tab and history | "Tasks · Nexoro" and so on |
| 8 | A new chat is completely blank | One line that says what to write |
| 9 | Files, Usage, Replies and Approvals say "none yet" without a next step | One sentence each: how something gets there |
| 10 | Technical text for clients: thread, task and connection numbers on Replies; "Built-in capabilities (implemented)", how permissions are checked, and error codes on an agent's page | Plain words, or removed (D3) |
| 11 | Two "Not available yet" lists, and "Connecting this from the app is not available yet" on Integrations | D2 |
| 12 | Tasks and Replies have a "back" link, the other menu pages do not. It is called "Your workspace" in one place and "Workspace" in another | Back links only on pages below a menu page |
| 13 | A missing task, document, reply or agent page has no heading | Heading "Not found" |
| 14 | On a phone, Confirm and Reject for a found fact are 20 px high and close together | Larger buttons |

## Security, found on the way
15. **Another website could show Nexoro inside its own page** and trick an owner into pressing "Approve" there (clickjacking): the web server
    sends no rule against it. An outsider's page would still need the owner to be signed in there, and the sign-in is kept per tab, which makes it
    hard. The fix is one setting that forbids it. Checked on this computer only, not on staging.

## Decisions
- **D1 Scope:** fix all of 1 to 15 now? Recommended: yes. They are web page changes only: no database change and no model call.
- **D2 "Not available yet":** remove the list on the agent's page and the logo line in Settings; keep the line about notifications until S10-T04 is
  built; on Integrations say "Ask Nexoro to connect this for you"? Recommended: yes.
- **D3 Technical text:** remove it from the client's pages and keep only the workspace id in Settings, for support? Recommended: yes. Staff
  find the rest in Studio and the logs.
- **D4 Second check:** after the fixes, look at what this check did not cover (below) and fix what it shows in the same task? Recommended: yes.

## Result
All 15 problems are fixed, in the web pages only. "Try again" reads everything again without leaving the page.

The second check (D4) used running, failed, paused and waiting tasks, a reply to review, very long words, and the member and viewer roles. It found:
- **16. One very long word** (a customer's email subject or address) made five pages up to five times wider than a phone. Fixed for all
  workspace pages with one style rule.
- **17. A viewer saw almost only errors**, because the server lets a viewer read the agents but no tasks, conversations, approvals,
  connections or usage. Now the menu shows a viewer only what opens, every other page says so once, and the invitation form says "Can only see
  the agents". No permission was changed.

Tried in the browser on this computer: every menu page at 375, 768 and 1280 px with long words; owner, member and viewer; the connection
cut and restored; wrong addresses; the invitation page, valid and expired, without setting a password. axe finds nothing on the changed pages
it was run on (document, missing task, approvals, wrong address, invitation).

## Open
- **Decision: what may a viewer see?** To let a viewer look at tasks and results, the server's permissions must change (its own task).
- **A lost connection can sign a person out.** When the sign-in must be renewed while the internet is gone, the browser forgets it
  (`frontend/src/lib/auth/session.ts`, `validAccessToken`). With a token life of 15 minutes this will happen more often. Found by reading the
  code; not changed, because it is sign-in code and was not part of D1.
- The notifications line in Settings goes when S10-T04 is built. Until then the "Not available yet" list is not empty, so this task is not done.

## Not checked
A real phone; a screen reader; the crash page (not provoked); a desktop task with its picture; staging. Master Studio is not part of this task.
