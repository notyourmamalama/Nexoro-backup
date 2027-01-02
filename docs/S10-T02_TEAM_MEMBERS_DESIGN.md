# S10-T02 Team members (design, 2027-01-02)

**Status: D1 to D6 approved by the owner and built on 2027-01-02. On staging since 2027-01-02.** Only made-up data until production.

## Today
- The database has the roles owner, member and viewer. Only two staff functions can add a person: creating a client (its owner) and adding
  the client's worker. Nothing can change a role or remove a person.
- Every request asks the database again for the person's role, so a removed person is refused on their next click. The live screen too: it
  asks for each picture.
- Nexoro stores no email address. Only Supabase, the sign-in service, knows it.
- The worker of each client is a hidden "member" in the same table. It must never be listed, changed or removed: without it no agent works.

## What an owner gets
A page **Settings > Team members**, for owners only:
- Each person: email, role, and "Invited" or "Active".
- **Invite:** email and role. The person gets the invitation email, chooses a password and is in the workspace.
- **Send again** for an open invitation, **Change role**, and **Remove**, which asks once.
- A short history: who added, changed or removed whom, and when.

| Role | Can do today |
|---|---|
| Owner | Everything, including approvals, email connections, and the team |
| Member | Work with agents and tasks; no approvals |
| Viewer | Look only |

## Decisions for the owner
| | Question | Proposal | Why |
|---|---|---|---|
| D1 | Who manages people? | Owners only. Members and viewers do not see the page. | One clear place of responsibility. |
| D2 | May a client have several owners? | Yes. A new person starts as member or viewer and can be made owner **after** they have signed in once. The last owner can be neither removed nor changed. | A typing mistake in an email address can then never create an owner, and a client cannot lock itself out. |
| D3 | What happens when a person is removed? | Access ends on their next click. Their tasks, files, documents and the mailboxes they connected stay with the company and keep working. They can be invited again. | The work belongs to the company. |
| D4 | Where does the email address live? | Only in Supabase, as today. The page asks for it when it is opened. | Less personal data to store, back up and delete. The history then shows a removed person by their email only while their sign-in account exists. |
| D5 | The address already has a Nexoro account (for example with another client)? | Add the person directly. They get no email, and the page tells the owner to inform them. Nexoro staff accounts are refused. | Supabase sends no invitation to an existing account. The cost: an owner can learn that an address has a Nexoro account, but not where. |
| D6 | Limits against misuse | 20 invitations per workspace in 24 hours, resends included, and 50 people per workspace. | A taken-over owner account could otherwise send email in Nexoro's name. |

## How it is built
**Database, one migration `tm1_0001` after `wn1_0001`:**
- New table `nexoro.member_events`: workspace, person, what (invited, added, role changed, removed), role, by whom, when. Rows are only added.
  It is the history and also counts the invitations for D6. No email address in it.
- Four functions; the application gets no direct right to change memberships:
  `list_members`, `record_invite` (checks the limits before any email is sent), `add_member`, `change_member` (role or removal).
- Each takes the workspace and the caller from the signed context only, and asks the database whether the caller is an active owner.
- Each skips or refuses service accounts. The build showed there are two kinds: the worker (a member) and the account for incoming email (a
  viewer). The rule covers both: a member or viewer whom no owner added has no history row, and is neither listed nor changed. Staff accounts
  cannot be added. Changes in one workspace run one after another, so two owners cannot
  remove each other at the same moment and leave nobody.
- They belong to the existing role `nexoro_admin_definer`, so **no new database role** is planned. Its new rights cover the signed workspace's
  rows only. If the build shows that a new role or hook approval is needed, I stop and ask.
- Rollback refuses while the history holds a row.

**API** (the frozen sign-in contract is not changed):
- `GET` and `POST /api/v1/client/tenants/{id}/members`, `PUT` and `DELETE .../members/{user}`, `POST .../members/{user}/resend`.
- The existing invite module gets two more calls: read one account by its id, and find one account by its exact address. It stays the only
  code that reads the Supabase service key, on the API only. No answer to the browser contains more than email, role and state.
- Order for an invitation: check and count, send, add. If the last step fails, the person has an account without access, and inviting again
  repairs it.
- Without the service key the list still works, with short ids instead of emails, and inviting says it is not configured.

**Web:** the page, and "Ask Nexoro staff" on the expired invitation page becomes "Ask the person who invited you".

## Risks to know
- **Real invitations need your own email service.** Supabase's built-in sender reaches only your project team's addresses, about 2 an hour.
  The page can be built and tested here with a stand-in, but a client cannot use it before that is set up (open since S8-T07).
- The Supabase service key would now also be used on an owner's request, not only on a staff request. The fixed calls and limits above
  are the protection.
- A wrong address gives a stranger a member's or viewer's view until they are removed. The form shows the address once more before sending.
- Two-step sign-in for owners comes with S10-T03. Until then a stolen owner password is enough to add a person.

## Not in it
Own roles or rights per agent, teams or groups, names of people (S10-T03), an email when somebody is removed, moving one person's mailboxes
to another person, a limit by plan.

## Checks
1. Real PostgreSQL: member, viewer, removed owner and another client's owner are refused; the worker and staff accounts cannot be touched or
   seen; the last owner stays, also with two removals at the same time; the limits hold; a removed person is refused at once and can come
   back; history rows cannot be changed; upgrade, rollback, upgrade.
2. API and web tests with a stand-in for Supabase: every answer it can give, no key or foreign address in errors or logs.
3. Browser on this computer: an owner invites a made-up colleague, makes them a viewer, makes them an owner, removes them; the colleague's
   open page stops working. Also at phone width.
4. Later on staging, each with its own approval: the migration, then one real invitation to an address in your Supabase project team.

## Sources for the Supabase behaviour
Read in its public code on 2027-01-02, not tried on a real project: [invite](https://github.com/supabase/auth/blob/master/internal/api/invite.go)
sends again to an account that never signed in and refuses one that did, without returning its id;
[user search](https://github.com/supabase/auth/blob/master/internal/models/user.go) finds parts of an address, so the exact match is ours to check.

## Result on this computer (2027-01-02)
- Real PostgreSQL: 173 tests in 15 files pass, 18 of them new. They include two owners removing each other at the same moment. The catalog
  snapshot was regenerated; its difference holds only the additions named above. The other PostgreSQL files were not run again.
- All other backend tests: 6,299 pass, 50 skipped (they need a live server or key). 251 web tests, types, style checks and the build pass.
- Browser, with a stand-in for Supabase: an owner invited a made-up colleague, sent the invitation again, made them viewer and owner, and removed
  them. "Owner" could not be chosen before the first sign-in; the only owner could not step down; a second invitation to the same person was
  refused. The colleague's open page answered "could not be found" on the next click, and their start page says they belong to no workspace.
  At 375 px nothing is cut off. Without the sign-in service the list shows short ids.

## Known limits
- **Tried on staging on 2027-01-02** with one real invitation by a client's owner: the email arrived, the person chose a password and was in the
  workspace as a member; changed to viewer and then removed, each effective in the person's browser (the owner's report). The list and the
  history on the owner's side agree. The two service accounts are not listed.
- **Not tried there:** sending an invitation again, making a person an owner, an address that already has an account, a real phone.
- "Active" means the address is confirmed. A mail program that opens links by itself can confirm it before the person does.
- A member or viewer added by hand in the database (not by an owner) is treated as a service account: not shown on the page. Check staging
  for such people before the first client.
- An invitation that could not be sent still counts towards the 20 per day.
- The history shows the newest 30 rows; older rows stay in the database.
- A removed person whose first invitation is still open can use its link to open an account, but sees no workspace.

## Staging, each step with its own approval
Both are on staging since 2027-01-02 (`docs/S10_STAGING_STEPS.md`); the page shows the owner there. `tm1_0001` comes after `wn1_0001`. Until both are applied, the page says the service is unavailable and the rest works.
