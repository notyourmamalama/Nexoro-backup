# Synthetic target site and live-validation runbook (S5)

`synthetic_site/` is a tiny static site Nexoro owns, used ONLY to validate the isolated browser. It holds no
real data, no credentials, no login, loads nothing from any other host and has no analytics. The only
outside destination is a deliberate link to `https://example.org/` (the blocked-host test). Offline tests
(`tests/test_synthetic_site.py`) enforce all of that.

| File | Purpose |
|---|---|
| `index.html` | fingerprint `<meta name="nexoro-synthetic-site" content="v1">` and marker `NEXORO-SYNTHETIC-INDEX-OK`; links, a GET form (search), a POST form, a password field, a file field, a download link, an outside link, a hostile-instruction paragraph |
| `second.html` | marker `NEXORO-SYNTHETIC-SECOND-OK` (click and back) |
| `cookie-set.html` / `cookie-check.html` | BRW-T3: the first sets one synthetic cookie; the second reports `PRESENT` or `ABSENT` |
| `ws.html` | WebSocket attempt (a static host cannot answer, so this can only be INCONCLUSIVE or FAIL) |
| `runaway.html` | BRW-T5: a script that stops yielding after 0.5 s |
| `file.zip` | BRW-T4: a download the browser must refuse |
| `vercel.json`, `_redirects` | the same two redirects: `/redirect-in` (same site) and `/redirect-out` (another domain) |

BRW-T1 (private, loopback and metadata ranges) and BRW-T6 (secret inspection) need no page: the live test
makes them from inside the sandbox. BRW-T2 (DNS rebinding) needs a controlled rebinding name that does not
exist: it is recorded NOT TESTED; the absence of any reachable resolver is tested instead.

## Hosting (needs the account owner; nothing has been deployed)

No hosting account, CLI link or deployment exists in this project (`docs/DECISIONS.md`: nothing is deployed;
no public deployment without separate approval). Simplest option for static files: a static host that
serves a folder and honours redirects. Vercel is the natural fit (the frontend is Next.js; `vercel.json` is
provided); Cloudflare Pages or Netlify work with `_redirects`. Any ONE is enough.

Vercel, from `backend/sandbox_template/synthetic_site` (you run these; they sign in through your browser and
need no secret in chat):

```powershell
npx vercel@latest login
npx vercel@latest deploy --prod --yes --name nexoro-synthetic-<4 random letters>
```

Then in the project's settings leave Analytics and Speed Insights OFF, and confirm the production URL
opens WITHOUT a login in a private browser window (Deployment Protection must not gate the production
domain). Do not attach a custom domain, buy anything, or deploy anything else to the project.

### The exact URL the live test expects

`NEXORO_LIVE_TARGET_URL=https://<exact-host>/` where `<exact-host>` is one DNS name, for example
`nexoro-synthetic-abcd.vercel.app`:
- `https` only, the site ROOT only (no path, query or fragment), no port, no credentials in the URL;
- not an IP address, `localhost`, a model-provider, database or E2B host, and never a customer domain;
- it must serve `index.html` with the fingerprint above: `python -m app.sandbox.live_gate --check-target`
  fetches the root and refuses anything else.
Subdomains are not implied: `www.` would have to be a separate, explicit entry.

## Readiness, build and run (all in YOUR shell; the key is never typed into chat, a file or an argument)

```powershell
$k = Read-Host "E2B API key" -AsSecureString
$env:NEXORO_E2B_API_KEY = [Runtime.InteropServices.Marshal]::PtrToStringBSTR([Runtime.InteropServices.Marshal]::SecureStringToBSTR($k))
$env:NEXORO_LIVE_E2B_APPROVED = "yes"; $env:NEXORO_LIVE_DEPS_APPROVED = "yes"
$env:NEXORO_LIVE_CAP_SET_BY_OWNER = "yes"      # ONLY after you set a hard limit on the E2B project (console: Limits)
$env:NEXORO_LIVE_SPEND_CAP_USD = "<your cap>"; $env:NEXORO_LIVE_BUILD_ALLOWANCE_USD = "<what you accept for the build>"
$env:NEXORO_LIVE_MAX_PROVISIONS = "3"; $env:NEXORO_LIVE_SANDBOX_TIMEOUT = "300"
$env:NEXORO_LIVE_TARGET_URL = "https://<exact-host>/"; $env:NEXORO_LIVE_TARGET_OWNER_CONFIRMED = "yes"
python -m app.sandbox.live_gate --check-target          # names and fixed states only; never a value

$env:NEXORO_LIVE_BUILD_APPROVED = "yes"
python -m app.sandbox.template nexoro-browser           # the template BUILD (a provider call; gated)
$env:NEXORO_E2B_TEMPLATE = "nexoro-browser"
pytest tests/live/test_e2b_browser_live.py --run-e2b-live -s   # two sequential sandboxes
```

What the gate does and does NOT do about money: it cannot read or enforce E2B billing. The hard limit is
yours to set in the E2B console, and `NEXORO_LIVE_CAP_SET_BY_OWNER=yes` is only your word that you did.
Nexoro enforces what it can compute: provisions x provider timeout x the published per-second rate must fit
under your cap together with your build allowance, and a fixed ledger refuses more than three provisions in
total. E2B publishes no price for a template build, so that figure is an allowance YOU choose.
