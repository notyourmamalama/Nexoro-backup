# S9-T01 Front page: design

**Status: D1 to D4 approved by the owner and built on 2027-01-01. Open: the privacy and terms links (lawyer's texts).**

Today every visitor of `/` sees "Phase 0 skeleton", two equal buttons (Master Studio, Client Workspace) and a technical health box.

## The page
One screen in the light blue look of the sign-in page, always light, no video and no opening animation (that stays on the sign-in page).

1. Top: fox logo and "Nexoro"; a small "Sign in" link.
2. Middle: **Your AI team for everyday office work.** "Give a task in plain words. Your Lead Agent plans it, hands it to the
   right agents and shows you the result." One button: **Sign in to your workspace**.
3. Three short points: **Ask once** (one message starts the work) · **See the work** (follow each task and its result) ·
   **You approve** (emails wait for your yes).
4. Bottom: "© Nexoro" and a small "Staff sign-in" link.

The text promises only what works today: no calls, no live screens, no customer numbers.

## How it works
- The client links go to `/app`, the staff link to `/studio`, as today. A signed-in person goes straight in; everybody else lands on
  the right sign-in page.
- Changed: `frontend/src/app/page.tsx`, the page title and description in `layout.tsx`. Removed: `components/health-status.tsx`
  (used nowhere else). Studio keeps its own health page; the `/health` address of the API stays, the hosting needs it.
- No change to the API, the database or sign-in. No new package, no cookies, no tracking.

## Decisions
- **D1 Text:** use the text above? Recommended: yes. It can be changed at any time.
- **D2 Staff link:** keep a small link at the bottom. Recommended: yes. The staff page is protected by password and second step, not
  by being hidden.
- **D3 Search engines:** ask them not to list any page until the first client is live. Recommended: yes, because the present address is the
  staging one. One setting, removed at launch.
- **D4 Privacy and terms:** add the links when the lawyer's texts exist, no empty links before. Recommended: yes. The task stays
  IN PROGRESS until then.

## Left out
Contact form, prices, demo video, more languages, a cookie banner (nothing to ask consent for).

## At launch
Remove the `robots` line in `frontend/src/app/layout.tsx`, so that search engines may list the site (D3).

## Result on this computer (2027-01-01)
246 web tests, types, style checks and the production build pass. In the browser at 1400, 768, 375 and 320 pixels: nothing cut off or scrolling
sideways, light also with a dark system setting, text contrast 6.0 or better, no cookies, no new console error. The client button and the staff
link were tried signed in (`/app`, `/studio`) and signed out, with the keyboard (`/login`, `/login/studio`). Not tried on a real phone or on staging.

## Checks
Web tests, types, style checks and production build. In the browser: computer, tablet and phone width, keyboard only, text contrast, no console
error; each link leads to the right place signed in and signed out.
