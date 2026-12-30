# S4-T17: the desktop image with click and text, built at E2B (2026-12-30)

Three builds of `nexoro-desktop` (`vnvrcz4eoflghd7qgje6`), each started and approved by the owner with their own key.
Code: uncommitted over `e92b7a8`. No model, no agent task, no provision from the ledger.

| Build | Result | Cause, from the log and the source of the shipped browser (159.0.8154.6) |
|---|---|---|
| `4469f52e-30c1-4e4e-a1bb-702e67aa8b89` | failed, the page did not fill the screen | Chromium makes a window of exactly the screen's size one pixel smaller and leaves full screen to a window manager; the desktop has none. The window is now one row taller |
| `897dae1c-ce4a-48d9-8995-509acd304d31` | failed, page 1024 x 713 instead of 769 | the 56 pixels are the height of the "only for automated testing" bar of Chrome for Testing. Switched off by policy |
| `8fa45e53-1bf9-4631-b3a5-466c4d7b2902` | **ready**, 55.9 s | |

**Shown by the third build** (`nexoro-smoke-ok` twice: without a screen, then on the virtual screen; the build fails
otherwise):

- the browser follows our policy: it refuses to open a local file (both runs);
- on the real screen the page covers all of 1024 x 768 and is not shifted by a pixel (ten points, corners included);
- a waiting page with the cursor in a text field gives the same picture six times in a row;
- a click at a point of the screen reaches the link there.

**Finding: our browser policy was most likely never in force before** (from the browser's source, not measured). It was written to `/etc/chromium/policies/managed`; Chrome for
Testing reads `/etc/opt/chrome_for_testing/policies/managed`. So downloads, file dialogs, pop-ups and local files were not
blocked by policy, in the earlier desktop image and in `nexoro-browser`. The network firewall, the allowed hosts and the
driver's own refusals do not depend on it. Fixed for new builds and checked by each build; **`nexoro-browser` still has
to be built again** (needs its own approval).

**Not shown:** typing text on the real desktop; a real page of someone else staying the same picture; the approver's view
from a real machine; a vision model; the price (see the E2B console).
