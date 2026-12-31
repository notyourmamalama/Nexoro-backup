# S7-T03: watching a real desktop (live, 2026-12-31)

`tests/live/test_e2b_live_screen_live.py`, started by the owner, who approved raising `MAX_PROVISIONS` from 18 to 19 for it.
One E2B machine (`nexoro-desktop`), 71.5 seconds in all, no model. Ledger 18 to 19. **All ten checks passed**
(`result.json`); the builder opened both pictures: whole screens of 1024 x 768, the first page and then the second.

- **The owner saw the working screen:** 8 of 8 pictures were new; each took 1.1 to 2.9 seconds (average 1.9).
- **Another client could not:** the owner of another workspace got 404 through this workspace and through their own, and the
  worker itself refused a correctly signed question of another workspace. A reader got 403, a signed-out caller 401. No
  picture was taken for any of them.
- Two people were served by one picture. Nothing to see before the start or after the end (409).
- No picture and no key in results, audit or records. The machine was destroyed; the provider lists none for the task.

## Limits

- The repositories were in memory and the sign-in was the test world's: not the hosted worker, API or PostgreSQL. Desktops
  and the screen view are off on staging. The web page was checked in the browser on 2026-12-30 with a scripted desktop.
- Both questions asked while the agent opened the second page got a picture, so "too soon" was seen only offline.
- The page waits 3 seconds after each picture, so a new one comes about every 4 to 6 seconds, not every 3.
- While a picture is taken the agent waits for it: with these times, up to about 3 seconds for a move that comes just then.
