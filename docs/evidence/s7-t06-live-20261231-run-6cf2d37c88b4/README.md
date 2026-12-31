# S7-T06, S7-T07, S7-T09: a person on a real machine (2026-12-31): the checks passed, one defect found

One E2B machine (attempt 20 of 20), image build `30ac32c8`, local web app, API and listener, records in memory, scripted agent,
no AI. Started by the owner. 440.8 s. `result.json`: all 8 checks PASS; the machine is deleted.

**Who did what.** The owner signed in, paused, took control and did the first six actions (click, text, scroll, key, scroll, key).
Their text did not reach a field: the Search box was empty and the text still in the page's own box. Most likely the click missed
the box; the code of that refusal was not kept. With about two minutes left, the builder did the last three actions (click on
Search, "hello", Enter) and the hand-back in the owner's session, and told the owner so. The history therefore names the owner for
all nine actions; it knows the account, not whose hand it was.

**Shown:** pause, control by one owner (member, viewer and outsider refused), click, text, key and scroll on the real machine,
the agent goes on in the same machine and sees the page the person opened. Each action took 1.9 to 3.1 seconds.

**Defect: Enter opened the page, but the person was told "That did not work".** The checks did not notice it.

- Cause: after an action the driver reads the page to judge its address. The next page opened during that reading and broke it.
  Reproduced in a local browser (Edge, Playwright): 60 of 60. The live refusal code was not kept, so the link is an inference.
- Found with it: right after the change the browser can still report the OLD address with the NEW page's text. The allowed-sites
  check judges that address. No forbidden page was seen: requests to other sites are refused separately, before they are sent.
- Fix: the page is read again until its address is the same before and after (at most 5 times). The same procedure in the local
  browser: 60 of 60 read, none mixed. In `engine.py`, so also for the agent's own clicks.
- The build of the image now opens a page with Enter through the engine and reads it at once. The live run now fails on such a
  refusal and keeps its code.

**Afterwards: the image with the fix.** Build `8a0e400a-23cd-40b1-958d-240cabd9cdc2`, started and approved by the owner. Its own check
opened a page with Enter through the fixed engine on the real virtual screen and read it at once (`nexoro-smoke-ok` twice).

**Not shown:** a person using a machine with the fix, staging, PostgreSQL, a real model.
