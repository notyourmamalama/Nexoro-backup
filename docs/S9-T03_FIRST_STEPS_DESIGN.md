# S9-T03 First steps for a new owner: design

**Status: D1 to D5 approved and built on 2027-01-02 (results at the end). Not on staging. The real test with a new person (D5) is still open.**

**Goal:** a person who has never seen Nexoro names the workspace, adds a document, asks the Lead Agent and approves a first email, without help.

## What a new owner sees today
The overview shows the agents, a box to ask the Lead Agent with two example questions, and empty lists. Nothing says what to do first. The
name is under Settings, documents are under Knowledge, and emails wait under Approvals.

## The problem with the email step
An owner cannot finish this step alone. An agent needs a mailbox, a skill that sends email, and sending switched on. No client page switches
sending on; Nexoro's staff do it in Studio. Without it the owner reads "No agent can send email yet" and the list could never be finished.

## The checklist
A small card on the overview, above the agents: "First steps, 1 of 4 done".

| Line | Opens | Ticked when |
|---|---|---|
| Name your workspace | Settings | the workspace has a name |
| Add your price list or opening hours | Knowledge | at least one document is there |
| Ask the Lead Agent something | the question box on the same page | a chat has at least one message |
| Approve a first email | Approvals | an approved email was carried out (a reply, or one written with "Email this") |

- Each tick is read from what the workspace really holds, not from a click on the list. What a colleague did counts too.
- If staff already gave the workspace a name, the first line is ticked from the start.
- **While email is not set up**, the last line says "Nexoro is setting up your mailbox" and has no link (D2).
- When all lines are ticked the card says "You are ready" until it is closed. If email is set up before that, the email line opens.
- The email line leads to the approval that waits, or else to the chat whose answer can be emailed.
- If a fact cannot be read, its line stays open without an error; the page itself works as before.
- Usable by keyboard and screen reader, and fits a phone. Ticks are text as well as colour.

## How it is built
Web pages only. The server already answers all of this, so there is no new route, no database change and no model call. One small function
decides the ticks and has its own tests. The extra questions to the server are asked only while the card is shown.

## Decisions
- **D1 Who sees it:** owners only? Recommended: yes. Members cannot name the workspace, and viewers can do none of the steps.
- **D2 Email line:** show it as "Nexoro is setting up your mailbox" until an agent can send, and let the list finish without it?
  Recommended: yes. Otherwise the card stays open for every client without email.
- **D3 Hiding:** remember "hide" in this browser only? Recommended: yes. It needs no database change; on another computer the card appears
  once more. "Show first steps" in Settings brings it back.
- **D4 Not now:** pop-up tours, videos, example data and reminder emails. Recommended: yes, leave them out.
- **D5 The real test:** you ask one person who has never seen Nexoro to do the steps on staging while you only watch, with made-up data?
  Recommended: yes. I can test the ticks, but not whether a new person understands them. It needs sign-in and a few paid model answers,
  so it waits for your phone and gets its own approval.

## Tests
Each tick with and without its fact; email set up and not set up; failed reading; hide and show again; owner, member and viewer. Then a trial in
the browser on this computer from an empty workspace to "You are ready", also at 375 px.

## Limits
- It shows that a step was done, not that it was done well: a document with one word counts, and so does an approved email that the provider
  then refused.
- Ticks are refreshed every 30 seconds. They look at the newest 50 chats and the newest 100 carried out approvals.
- Someone who closed "You are ready" before email was set up is not told about email by this card.
- Setting up a client's mailbox stays work for Nexoro's staff.

## Result on this computer (2027-01-02)
- Browser, made-up owner, empty workspace, scripted model and a stand-in mailbox: each line was done through its own link and ticked. Without
  email the card showed "0 of 3" and could finish. After sending was switched on it showed "3 of 4" and led to the answer, then to the
  waiting approval; after the approval it said "You are ready". Hiding lasted over a reload, and the link in Settings led back to the card.
  At 375 px nothing is cut off.
- 9 new tests for the ticks, failed readings and hiding. All 263 web tests, types, style checks and the build pass. The server was not changed.
- **Not tried:** a member's or viewer's view in the browser (the card asks for the owner role), a real model, a real mailbox, staging.
