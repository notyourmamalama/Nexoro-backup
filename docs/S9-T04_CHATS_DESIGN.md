# S9-T04: Chats in order (DESIGN, 2027-01-02)

**Status: D1 to D6 approved on 2027-01-02. Built and tested on this computer. Not on staging: `ch1_0001` needs its own approval there.**

## Today
- The only list of chats is a small box at the bottom of Overview. It shows the newest 50 by the day they were **started**, so an old chat that is
  used every day sinks, and chat 51 cannot be reached at all.
- There is no search, and a chat cannot be renamed. The server can delete one (owners only), but no page offers it.
- A chat is named after the first 60 characters of its first message, often cut in the middle of a word. A chat opened with the speech-bubble
  button is called "New conversation" for ever, and stays in the list even when nothing was written.
- An open chat shows its last 50 messages. Older ones cannot be reached.
- Every chat page says "Lead Agent" at the top, also when the chat is with another agent.

## The proposal: a page "Chats" in the menu
1. **One list**, the last used first: name, agent, and when it was last used. 50 at a time, with "Show more", as on the Tasks page.
2. **Search** by the name and by words in the messages. Chats found only through a message say so.
3. **Rename** on the chat page, for owners and members.
4. **Delete** on the chat page, for owners. It asks once and says exactly what goes (D3).
5. **Clear names:** the first line of the first message, cut at a whole word. An empty chat gets its name when the first message is sent. Empty chats
   are left out of the list. A name a person typed is never replaced.
6. **The chat page** shows the chat's own name and the right agent, and "Show older messages" at the top.

The box on Overview shows the 5 last used and a link to the page. Ctrl+K finds the page "Chats" too.

## How it works
| Part | How | New? |
|---|---|---|
| List, order, pages | The list call gets search, "before this one" and the order by last use | changed |
| Search in messages | The index for words in messages exists; agents use it today | reused |
| Rename | One new call; the name is checked like a workspace's name, without hidden characters | new |
| Names for new chats | Given by the server when the first message arrives, so every way to start a chat gets the same rule | changed |
| The chat panel of an agent | It continues the chat last used with that agent, as the list is now in that order | follows |
| Older messages | The call already supports it | reused |

**One very small database change,** `ch1_0001`: today the application may set a chat's name only when the chat is created; it gets the right to change
that one column. Without it the list, search and delete work, and only naming an empty chat and renaming do not. No model is asked to invent names,
so a name costs nothing and is there at once.

## What deleting a chat does
- **Gone for good:** its messages, its summary and its files. Safety copies of the database keep the text until the copies expire.
- **A mistake in today's server call is fixed with it:** it removes the record of a file but leaves the stored file itself behind, where nobody can
  find it again. Now the stored files go first. If one cannot be removed, the chat stays and the page says so. File uploads are switched off
  for clients today, so this concerns files made by agents.
- **Stays:** tasks that came from it, with their results, and emails already sent. They are records of work that was done. Their link to
  the chat disappears. Notes (S9-T06) stay too; agents do not write notes
  from chats by themselves today.
- **While an agent is still working on a request from this chat,** deleting is refused: "Wait until the work is finished, or stop it first."
  Otherwise the answer would have nowhere to go.

## Weak points
- Everybody in the workspace except viewers sees every chat, as today. Search makes that easier to notice. Private chats would be a task of their own.
- Search finds whole words as they are written: "invoice" does not find "invoices". Names are also found by a part of a word.

## Decisions for the owner
- **D1. A page "Chats" in the menu,** after AI Workforce, with the small box on Overview cut to 5? Recommended: yes.
- **D2. Search in names and in messages?** Recommended: yes. People remember what was said, not what the chat was called.
- **D3. Only owners may delete a chat,** as the server has it today, with tasks and results kept? Recommended: yes. Members can rename.
- **D4. Names come from the first message,** without asking a model? Recommended: yes. Existing chats keep their names.
- **D5. "Show older messages" and the right agent's name** in the same task? Recommended: yes. Finding an old chat is of little use when its beginning
  cannot be read.
- **D6. Not now:** folders, pinned chats, private chats, an archive, sharing or exporting a chat, "started by". Recommended: yes.

## Tests
- Database: order by last use, pages without gaps or doubles, search by name and by message, nothing from another workspace, no empty chats, delete
  refused while work is running, tasks kept after deleting.
- API: viewers refused, members may rename but not delete, unusable names refused.
- Names: whole words, a very long word, only spaces or line breaks, a typed name kept.
- Delete: the stored file is gone too; a file that cannot be removed keeps the chat.
- Browser here with about 120 made-up chats: an old one is found in a few seconds, at phone and computer width.

## Order
1. Build and test here. No paid call is needed.
2. Commit on your word. The push waits for your phone, like the other commits.
3. On staging: `ch1_0001` after `nt1_0001`, with your own approval.

## Result on this computer
- **Found while building and fixed:** a part that another agent works on does not carry the chat itself, so a chat could have been deleted in the
  middle of the work. All handed-on parts now count as unfinished work of the chat.
- **Found while building and fixed:** a first message with an emoji exactly at character 60 could be refused, because the old name cut it in half.
- **Real PostgreSQL:** `test_pg_chats` 4 pass: order, pages without gaps or doubles, search, no empty chats, other workspaces shut out, names, stored
  files gone, a file that cannot be removed keeps the chat, refused while work or a handed-on part is open, tasks kept. The reviewed database
  catalog changes by one line: the application may change `title`.
- **Browser with 120 made-up chats:** 50, 100, 120 with "Show more"; an old chat found by its name and another by a word in a message; a chat with 120
  messages read back to the first one without the text jumping; renamed, a hidden character refused, deleted; an empty chat named by its first
  message; deleting refused while a task was paused. Phone and computer width.
- **All offline server tests:** 6,328 pass, 50 skipped (they need a live server, a key or PostgreSQL). On PostgreSQL also the files about
  chats, messages, documents, delegation and the catalog; the other PostgreSQL files were not run again. 275 web tests, types, style
  checks and the build pass.

## Known limits
- Chats named before this change keep their names, also "New conversation".
- Files are stored on the disk of the server that wrote them. Before uploads are switched on, both servers need one shared store; otherwise a
  delete cannot reach a file the other server wrote.
- Not tried: staging, a real phone, a screen reader.
