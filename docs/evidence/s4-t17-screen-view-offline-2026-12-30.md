# S4-T17: a person sees the agent's screen before it clicks or types (offline, 2026-12-30)

**Scope: offline only.** Real API routes, worker listener, executor and approval records; a scripted model, a scripted
desktop and in-memory records. No E2B machine, no model provider, no cost. S4-T17 stays IMPLEMENTED — UNVERIFIED.

## What was built (design: `docs/S4-T17_APPROVER_SCREEN_DESIGN.md`, D1 to D4)

- **Worker:** `app/sandbox/screen_view.py` answers one signed request, "the screen of this waiting session", with an
  encrypted picture. `SandboxManager.view` takes it: never for a session that resumed, ended or belongs to another
  tenant or task, one look at a time, at most one every 2 seconds.
- **API:** `GET .../approvals/{id}/screen`, for the owner who may decide. The picture is returned only while its SHA-256
  equals the one in the approval.
- **Approval:** a click or text can be approved, and run, only where the screen view is set up. Otherwise it is refused
  as before. Such an approval lives 15 minutes, like the waiting desktop.
- **Desktop driver:** click and text through the page's own input, with the page covering the whole screen; refused when
  picture and page do not line up, for a password field, and for text with invisible or control characters.
- **Page:** the approvals page shows the picture with a red circle, or the text; Approve stays locked until it is shown.

Differences from the design: the card is on the existing approvals page (the task page links to it), not on the task page
itself; the expiry time is shown, not a countdown.

## Checks

| Check | Result |
|---|---|
| `tests/test_screen_view.py`: owner sees it, approves, one click or text runs in the same session | passed |
| Member, viewer, no login, another tenant, the requester | refused; for all but the requester also checked that no picture was taken |
| Forged, expired, repeated, foreign and malformed requests; an old or foreign answer | refused |
| Changed, lost and expired sessions; too many looks | 409, 503 or 410, 429; no picture |
| Looking changes no approval, event or deadline; no picture in the logs | passed |
| Without the settings: nothing shown or approved; a half-set pair stops the start | passed |
| Browser, local page: locked, changed screen refused, shown with the circle on pixel 680, 325, approved, clicked once | passed |

Wider test run: every offline test plus 11 related PostgreSQL files, 6,209 passed, 50 skipped, 1 failed: a test that
still named the old machine limit (15; raised to 18 with S7-T01). It now reads the limit and passes. The other 52 PostgreSQL
files were not run again. Frontend: 233 passed, types, lint and format clean.

## Not shown

- A real browser: the full-screen page, that picture and page line up, and real clicks and text. The image must be built
  again; its build now checks this (`smoke.kiosk_checks`). Built later the same day:
  `s4-t17-desktop-image-2026-12-30.md`.
- How often a real page counts as changed (exact match, D3), and a real vision model.
- Whether Render's free API service can call a private service; nothing is switched on in staging.
- The approver does not see the page's address: there is no address bar. Pages come only from the client's allowed list.
