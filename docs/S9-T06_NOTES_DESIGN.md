# S9-T06 What agents remember: design
**Status: D1 to D6 approved on 2027-01-02. Built and tested on this computer, not tried on staging.** Date: 2027-01-02.

**Done when:** a wrong note is stopped and agents no longer use it.

## What exists today (read in the code, not tried)
- The server stores notes ("memories") with their origin and a date. Rules for adding, correcting, stopping and deleting a note exist and are
  tested. No page lists them all: a document's page shows only the confirmed facts of that document.
- **Agents do not write notes by themselves.** Notes come from a confirmed document fact, from a person through the API, or from text that was
  sent along with a task (marked as not confirmed; no page sends it). So nothing is remembered from a chat today.
- An agent gets at most 10 notes per question, confirmed ones first, and only notes that share a word with the question.
- A stopped note is never given to an agent again. But the agent can still read the same words in two other places: in the **document** the note
  came from, and in the **older messages of the same chat**.
- The list on the server has no search and no pages. The note rules have no check for passwords.

## Decisions
**D1. Where: a second tab "Notes" on the Knowledge page.** "Documents" stays the first tab. No new menu entry. Same people as today: owners and
members; viewers are asked to contact an owner.

**D2. The list.** Notes in use, newest first, 50 at a time, with search. Each one shows its text, its date and where it came from: the document
(as a link), "Added by hand", or "From a task, not confirmed". A switch shows the stopped notes.

**D3. Add a note.** One text field, up to 500 characters. It counts as confirmed, because a person wrote it. Text that looks like a password or a
key is refused. The form says what a note is for: a fact, such as "We are closed on 24 December". It is not for a rule such as "always answer in
German", because an agent sees a note only when the question shares a word with it. Such rules belong in the agent's instructions.

**D4. Correct and stop.** "Correct" stores the new text and keeps the old one under the stopped notes. "Stop using" takes effect with the next
answer that an agent starts. For a note from a document the page adds: "The document may still say this. Change it there too", with the link.
After either action it also says that an open chat can still contain the old answer, and that a new chat is the safe way to ask again.

**D5. Delete for good: owners only, and only a stopped note,** with one question before it. This is for personal data and mistakes that must not
stay stored. *Changed while building:* not for a note that came from a document, see the results.

**D6. Not now:** agents writing notes by themselves, notes about one customer, an end date for a note, the name of the person who added it,
bringing a stopped note back with one button (add it again instead), and search by meaning instead of words.

## What gets built
- **Server:** search and paging for the list; the password check for every note that is added or corrected. Deleting
  already exists; the page offers it only for stopped notes. No database change, so nothing has to be applied on staging.
- **Web:** the tab, the list, the form and the three actions, built from the parts the Knowledge page already has.

## How it is tested
- Server rules in the normal tests. Real PostgreSQL: search, pages without gaps or doubles, other workspaces shut out.
- **The goal itself:** a note is in what the agent is given for a question; after "Stop using" it is not. Checked without a paid model call.
- Browser with made-up notes: add, find, correct, stop, delete; phone and computer width.
- An answer from a real model on staging costs money and needs its own approval.

## Result on this computer
- **The goal:** a note is in what the agent is given for a question; after "Stop using" it is not, and after "Correct" only the new text is.
  Checked on the part that collects the facts for an agent, not with a real model.
- **Found while trying it:** a note from a document could not be deleted, and the page blamed another person for it. The confirmed fact in the
  document's records names the note, and the application has no right to remove that record. So "Delete" is not offered for these notes, and the
  server now answers "conflict" instead of "not found". The note stays under the stopped notes and no agent gets it.
- **Browser, 120 made-up notes:** 50, 100, 120 with "Show more", no doubles; found by part of the text and by single words; a password refused and
  the typed text kept; added, corrected, stopped, deleted; the link to the document; phone and computer width.
- **All offline server tests:** 6,333 pass, 50 skipped (they need a live server, a key or PostgreSQL). On PostgreSQL the files about notes,
  knowledge, chats and the catalog pass; the other PostgreSQL files were not run again. 279 web tests, types, style checks and the build pass.

## Known limits
- **A fact from a document cannot be deleted for good,** not by removing the document either: its text stays in the stopped note and in the record
  of the decision. This matters when a client asks for personal data to be removed. It needs one new database right and its own approval.
- The password check knows common forms only, such as "password: ..." or well-known key formats. It does not run on facts confirmed in a document.
- Not tried: staging, a real model's answer, a real phone, a screen reader.
