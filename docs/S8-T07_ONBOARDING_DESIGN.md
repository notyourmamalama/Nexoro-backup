# S8-T07 — Customer onboarding: design note (DRAFT for owner approval, 2026-12-08)

**Status: design only. Nothing here is built, and nothing authorises a new secret or a live action.**
Criterion: "a new client goes from invite to a first completed task without staff running scripts."
Owner decision already taken (2026-12-08): invitations use **Supabase's invite email**.

## What exists
Staff create a client in Studio (S5-T02, `nexoro_admin.create_tenant`) and its Lead Agent is created in the same
transaction (S5-T03). The owner's Supabase user id is TYPED by staff, so the account must already exist. The login
page has password sign-in only. Owners cannot add members. The worker serves only the tenants listed in
`NEXORO_DISPATCH_TARGETS`.

## Proposed path (one staff action, then the client's own steps)
1. **Staff, in Studio:** type the owner's EMAIL (instead of a user id) and create the client.
2. **Backend (staff-only route):** asks Supabase to invite that email (admin invite endpoint), receives the new
   user id, then calls the existing `create_tenant` with that id as owner. One audited staff action.
3. **Client owner:** opens the email, lands on a new `/accept-invite` page, sets a password, then signs in as today.
4. **Owner:** asks the Lead Agent a question. **The worker must already serve this tenant** (gap B below).

## Owner decisions (2026-12-08)
- **A1 approved:** a Supabase service-role key may be held in the backend, under the limits in the table below.
- **A2 approved:** custom SMTP on the Supabase project. The owner chooses the mail vendor and creates the account and sending domain; Nexoro code never holds the SMTP password (it is entered in the Supabase dashboard).
- **B decided: staff-managed table** the worker reads (option 2). It needs a reviewed migration and, if it adds a database role or grant, a hook approval. No migration is written or applied yet; the owner's go-ahead is needed before it is.
- **A3 still open.** It waits on the S8-T04 frontend address.
- Approval is in principle only: the real key is created and entered by the owner, never pasted in chat.

## Needs your approval before any build
| # | Item | Why | Risk or cost |
|---|---|---|---|
| A1 | A Supabase **service-role (admin) key in the backend environment** | The invite endpoint needs it. | It can create, delete and impersonate any auth user. Keep it in ONE server-only module used only by the staff invite route; never in the worker, never in `NEXT_PUBLIC_*`, never logged; a test fails the build if it appears in the frontend. A leak is serious, so rotation is documented before first use. Today no Nexoro code holds it. |
| A2 | **Custom SMTP** on the Supabase project | Supabase documents that email invitations need custom SMTP. The built-in sender is capped at about 2 emails an hour and delivers only to your team's addresses ([test auth flows](https://supabase.com/docs/guides/auth/testing-auth-flows), [custom SMTP](https://supabase.com/docs/guides/auth/auth-smtp)). | A new vendor (a mail-sending service), a sending domain with SPF and DKIM, and a monthly cost. A new custom-SMTP project starts near 30 emails an hour; check the dashboard for the live value. |
| A3 | The invite's redirect URL | The link must return to the hosted frontend's `/accept-invite`. | Needs the S8-T04 frontend address; allow-list only that address in Supabase. |

## Gaps in the criterion, beyond the invite
- **B. Worker discovery (the hard one).** A new client's task is not run until staff add the tenant to the worker's
  environment and restart it. Options: (1) build the database-backed target registry the dispatcher design describes
  (new database roles, which the hook-approval records pin, so a reviewed migration and a new approval); (2) a smaller
  stopgap, a staff-managed table the worker reads, also a migration. Not decided. This is the largest piece of work.
- **C. Owners cannot add members.** Not needed for the criterion (owner only). Defer.
- **D. Re-inviting an existing user** (typo, expired link): the invite endpoint refuses an address that already has an
  account. Plan: staff "resend" uses the same admin API; the exact call is to be checked against Supabase's reference.
- **E. Natural session expiry and a logged-out refresh token** are listed as not shown in S6-T01; out of scope here.

## Tests planned (offline first, throwaway PostgreSQL, a stand-in for the Supabase admin endpoint)
- The invite route is staff-only; a client owner or an anonymous caller is refused.
- The service key never appears in a log line, an error body, a response or the frontend bundle.
- A failed invite creates no tenant; a failed tenant creation after a successful invite is reported and retryable.
- An email address is validated and normalised; one invite per address per minute (abuse limit).
- Full local browser run: Studio creates the client from an email, the stand-in "sends" the link, the owner sets a
  password, signs in, asks the Lead Agent, and the task completes on a worker that discovers the tenant.

## Not proven or not done
No design for B is chosen. No stand-in for the Supabase admin endpoint exists. Nothing hosted can be run before S8-T04,
and the real invite email needs A1, A2 and A3.
