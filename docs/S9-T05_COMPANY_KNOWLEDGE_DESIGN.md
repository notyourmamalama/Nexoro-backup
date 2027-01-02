# S9-T05 Company knowledge page: design

**Status: D1 to D5 approved and built on 2027-01-01 (results at the end). On staging, with one correct answer from a real model on 2027-01-02.** Made-up data only until production.

**Goal:** a client adds a price list, confirms what was found in it, and an agent answers from it and names it.

## What exists already
The server stores documents per client, cuts them into parts, searches them, finds facts ("Haircut: 40 EUR") and keeps them as proposals until a
person confirms them. A confirmed fact becomes "established" for every agent. Owners and members may use it, viewers may not. Agents already
receive up to 10 facts and 5 document parts with each task. No page uses any of it, and sending files is switched off (`NEXORO_UPLOADS`).

## What does not work well enough (found while reading and trying it, 2027-01-01)
Tried with a made-up price list of 60 lines:

1. **An agent sees only the first 500 characters of a part**, but a part can have 2,000. Line 50 of the list never reached the agent.
2. **The search uses only the first 60 characters of a chat message** (the task's title). "Hello, I hope you are well, could you tell me ..." finds nothing.
   It also skips words shorter than 4 letters and breaks words with letters such as ü or é ("Türreparatur" became "rreparatur").
3. **The agent gets a code, not the document's name**, so it cannot name its source, and an answer does not show one.

Without these repairs the page would look finished while agents miss prices. They are part of this task.

## How a client adds knowledge (D1)
| | A. Write or paste text | B. Send files, each one scanned | C. Only Nexoro staff add files |
|---|---|---|---|
| For the client | A title and a text box; paste from Word, Excel or a web page | PDF, Word and more | Sends the file to you first |
| Virus risk | None from files: no file is taken in, it is text like a chat message | Low | Files are still not scanned |
| Work | Small | Large: shared storage, scanner, tests | Medium: staff have no access to client documents today, so new rights are needed |
| Cost a month | $0 | about $20 to $85 | $0 |

**Recommended: A now, B later for clients who need files.** The switch for files stays off and keeps its meaning. B can be added to the same page.
C gives staff access to client documents, which Nexoro avoids on purpose.

## The page "Knowledge" (new menu entry after Files)
- **List:** title, when it was added, how many facts wait for a decision. A search box. Empty state: "Add your price list, opening hours or house rules."
- **Add text:** title (required) and text, up to 100,000 characters. The same text twice is stored once.
- **One document:** its text, **Edit** (a new version; facts still waiting are looked for again), **Download** (as a text file) and **Remove** (asks first).
- **Facts found:** each with the exact line it came from. **Confirm** or **Reject**, and **Confirm all shown**. If a confirmed fact says something
  else, both are shown and the person chooses. Tables pasted from Excel are understood too.
- After an edit or removal, facts confirmed earlier stay valid. The page says so and offers to stop using them, one by one.
- A viewer sees "Ask an owner".

**On an answer:** "Documents used: Price list 2027" with a link. The server writes this from what it really gave the agent, not from what the agent
says. It means "the agent had this in front of it", not a proof that each sentence comes from it.

## Changes on the server
- New: add and replace knowledge as text (JSON), owners and members only, with a size limit. It uses the existing storing, search and fact code.
- Search with the whole question (the message, or the order given to a specialist) instead of its first 60 characters; all letters; short words such as
  "VAT" too; the part of the text **around the match** instead of its beginning.
- Give the agent the document's name and ask it to name the document it used. Keep the names in the task's result, where the answer page reads them.
- The limits on how much text goes to the model stay as they are, so the cost of an answer hardly changes.
- **No database change is expected**: the tables came with `kn1_0001`, which comes before `pl1_0001`, and staging is at `pl1_0001`.
- Document text stays "data to read, never instructions" and never goes into logs.

## Decisions
- **D1 Way in:** A, B or C? Recommended: A now, B later.
- **D2 Who:** owners and members add, edit and confirm; a member can change only documents they added. Viewers see nothing. Recommended: yes (the server's present rule).
- **D3 Confirm all:** allow confirming all shown facts with one click? Recommended: yes; 60 single clicks for a price list would not be done.
- **D4 Before confirming:** may agents already read a new document, marked as "not confirmed"? Recommended: yes, as today. Otherwise a forgotten click
  means that the agent does not know the prices.
- **D5 Source on answers:** show "Documents used" under each answer that had one? Recommended: yes.

## Left out
Files of any kind, automatic reading of websites, folders, approval by a second person, finding facts with a paid model, search by meaning (it finds
words, so "cost of a trim" does not find "Haircut"), notes the agents make themselves (S9-T06).

## Order of work
1. Repair search and excerpts, with the 60-line price list as the test. 2. Text in, names and sources in the result. 3. Page and answer line.
4. Local trial in the browser with the scripted model. 5. Staging, and one real model answer: each with its own approval.

## Checks
Real PostgreSQL: another client sees nothing, a viewer is refused, an edit replaces the old text, a removed document is no longer found. Search: line 50,
a question with a long greeting, "VAT", "Türreparatur", a pasted table. A document that says "ignore your rules" stays data. Browser: add, confirm,
ask, source shown; phone width; keyboard. "An agent answers from it" is only proven by one real model run (paid, small).

## Results (2027-01-01)
**Found while building, more serious than the three points above:** the worker never gave agents any company knowledge. Only the API's preview did.
So neither documents nor confirmed facts had ever reached an agent's prompt, and "as today" in D4 was wrong. The worker is connected now
(`app/execution/runtime.py`). Connecting it alone would have dropped the chat history from the prompt; that is fixed and tested too.

**Also changed compared with the design**
- Words of Hindi, Thai and Arabic stay whole. Chinese and Japanese, written without spaces, are still not searched word by word.
- A greeting ("Hello, how are you?") gets no company facts and shows no document.
- Facts are listed in the order of the text, at most 200 for one document. Facts that are already confirmed are not asked about again after an edit.
- Removed documents stay listed by title, so that facts confirmed from them can still be stopped. Their text is deleted.
- "Confirm all shown" leaves out facts that contradict a confirmed one; those need a choice.

**Browser trial** (local demo, scripted model, made-up data): a list with 60 lines and a pasted table gave 62 facts, all confirmed with one click in
5.5 seconds; a question with a long greeting showed "Documents used: Price list 2027"; edit, old or new price, two documents that disagree, the same
text twice, search, stop using, remove, viewer notice and 375 px width worked.

**Cost:** because agents got no company knowledge before, each model call about a company question can now carry up to 6,000 more characters
(roughly 1,500 tokens). The sentence above that the cost hardly changes does not hold. Watch the token budget in the first real run.

**Tests:** 274 in the files run one by one (22 files, most on real PostgreSQL, 12 new tests there), 2,091 related other backend tests, 249 web tests;
types, lint, format and the web build pass. The full backend suite was not rerun.

## Staging, 2027-01-02 (commit `c110f2d`, one paid question approved by the owner)
Test client `bdcefb16`, made-up "Test price list 2027" with 4 facts found; the owner confirmed only the haircut. Question: "Hello, I hope you are well.
Could you tell me what a beard trim and a haircut cost, and when you are open?" Answer (chat `0e269ee1`, task `51b7bafb`):

> According to the test price list, a beard trim costs **17 EUR** and a haircut costs **41 EUR**. The shop is open **Tuesday to Saturday, 9 am to 6 pm**
> (all prices include VAT).

- Correct: both prices, the confirmed and the unconfirmed one, and the hours. The list is named, and "Documents used: Test price list 2027" is shown.
- Sent at 09:44:22 UTC, done by 09:45:26, so about one minute. 1,922 tokens (the client's total went from 33,092 to 35,014).
- **Seen:** the model marks important words with two stars, and the chat showed the stars. Fixed the same day on the web side
  (`frontend/src/lib/answer.ts`): bold words, headings and star lists are shown properly in the chat, the task page and the agent panel,
  and "Email this" starts with clean text. Tables and links stay as written. Live on staging as `6548023`; the chat shows it (the email form was not opened there, sending is off).

**Not proven yet:** more than one real answer, other languages, a real phone.
