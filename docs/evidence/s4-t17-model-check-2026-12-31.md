# S4-T17: a real model finds the link on the saved picture (2026-12-31)

`tests/live/test_e2b_screen_review_live.py -k finds_the_link`, run by the owner with their own key. No machine. The saved picture
of our made-up page is shown with Nexoro's real tool descriptions; the model must ask to click on "Next page" (x 8 to 73, y 256
to 277).

**Passed, 3 of 3**, with Google's `gemini-3.5-flash-lite` (free tier): (39, 264), (38, 265), (40, 265) after the conversion below;
4.3 to 4.9 s and 1,387 + 21 tokens each.

Before it, one question each (diagnosis, 80 s at most):

| Model | Seconds | Answer |
|---|---|---|
| `gemini-helium` | 68.0 | (40, 266), on the link, in pixels. An earlier check of it got no answer in 90 s |
| `gemini-4-hydrogen` | 80.7 | none |
| `gemini-3.5-flash-lite` | 6.1 | (40, 346): the link on a scale of 0 to 1000 |

**Only in the test, not in Nexoro:** `Google`, a small layer around the request. It turns that scale into pixels, and gives Google
its own tool calls back unchanged, with the signature it requires. Nexoro would need both to use Google in the product.

**Limits:** the free tier may use what it receives, so made-up pages only, never a client's screen. This result is for this model
and this page. The free models' speed varied a lot. Not shown: the whole task on a real machine.
