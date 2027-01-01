# S7-T04, live: a real model clicks and types on a real desktop (2027-01-01)

One E2B machine (`nexoro-desktop`), the free Google model `gemini-3.5-flash-lite`, Nexoro's own made-up test page. The owner
started the run and decided both approvals in the real approvals page on their computer. All 10 checks passed
(`result.json`).

| Step | What happened |
|---|---|
| 1 | The model asked for one picture, the only one it asked for. |
| 2 | It asked to click at (143, 326). The owner saw the red circle in the Search box and approved (`1-asked.png`). |
| 3 | With the new picture in front of it, it asked to type "lantern". The owner saw the selected box and approved (`2-asked.png`). |
| 4 | With the next new picture, it answered "lantern". The word is in the box (`after.png`). |

Four model calls of 1 to 3 s. Machine 207 s, of which 158 s waiting for the owner; deleted, none left at the provider.
Ledger: 24 of 24 used.

Before it: the same code with a pretend model and machine in the real approvals page (10 of 10), and a free check of the
model on a saved picture (3 of 3).

## Not shown

- The model knew the word it typed, so its answer alone does not prove that it read the box. The picture did reach it: that
  is checked separately, and `after.png` shows the word.
- The records were in memory and the sign-in was the test's: not the hosted worker, API or PostgreSQL. Not on staging.
- Google's scale (0 to 1000) is turned into pixels by the test only. Google is not a provider of the product.
