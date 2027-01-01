# S4-T17: a real model clicks on a real desktop, after the owner's approval (2026-12-31)

`tests/live/test_e2b_screen_review_live.py -k real_click`, started by the owner. **9 of 9 checks passed** (`result.json`).
Model: Google `gemini-3.5-flash-lite`, free tier. One E2B machine, 193 s, deleted; none left at the provider. Limit used: 23 of 23.

1. The model asked for a picture of the real screen (`1-asked.png`), then to click at (40, 121), on "Next page". The link is not
   where it was on the saved picture of the earlier check (y 256 to 277), so the model did read this screen.
2. Nothing was clicked. The owner looked at the screen on the approvals page and approved after 132 s.
3. Exactly that click reached the machine, once. The model asked for a new picture (`2-after.png`) and read
   `NEXORO-SYNTHETIC-SECOND-OK` from it, a text that is not in its instructions.

Four model calls, 1.8 to 2.4 s each.

**Not shown**
- Typing asked for by a real model. On a real machine, text and keys were sent by a person (S7-T06), not by a model.
- The hosted worker, API and database: the records were in memory and the sign-in was a local made-up owner.
- Google in the product: turning its 0 to 1000 scale into pixels and keeping its signatures is done only in this test.
- A real, busy web page; this one is made up and does not move.
