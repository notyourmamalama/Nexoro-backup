# S4-T19a inbound phone: live approval packet (prepared 2026-12-04)

**Status 2026-12-05: STOPPED before any live step. Free-plan phone eligibility is not established (section 5).
Builder (USD 19 per month) is NOT APPROVED. A separate decision is needed; silence is not approval.**

**Nothing here is approved or executed.** Preparing it used local files and Agent Identity's public documentation only.
Outbound calling (S4-T19b) is not part of this packet and stays BLOCKED.

## 1. Read this first: what could stop the run

| Finding (documentation, 2026-12-04) | Effect |
|---|---|
| The only documented way to create a webhook uses the **organisation** key. | Handled offline on 2026-12-04: Nexoro now subscribes with the organisation key when the owner links the number. Not tried against the real provider. |
| No event is documented for a caller who hangs up **before** leaving a message ("declined and blocked calls write no events"; nothing is said about this case). | `call.missed` may never fire in this setup. Only the voicemail path can be required for acceptance. The mock's missed-call tests do not prove the provider sends it. |
| Every connected call is recorded; retention and deletion at the provider are not documented. | The test caller must agree to be recorded. Use a harmless scripted sentence, no personal details. |
| The phone limits page says that on Free, getting a number returns `402 billing.plan_required` and incoming calls are declined (checked 2026-12-05). | **Blocks the Free-plan test.** Stop; no upgrade. Section 5. |
| Plan limits and numbers per plan contradict each other across three pages. | A written provider answer is needed before any step (section 5). |
| Buying a Canadian number is not documented. | The test number is a **US** number. |

## 2. Owner choices

**Recorded 2026-12-04:** agent **Research Agent**; **release** the number after the test (still approved at the time,
for that exact number); a test caller is available; environment: fresh disposable local stack (the recommendation;
confirm in the approval). These choices are **not** the approval in section 10.

**a. Agent that receives the number** (nothing is assumed):

| Candidate | Note |
|---|---|
| Customer Support Agent | Natural fit for answering a phone. Needs a **new provider identity** (separate approval). |
| Research Agent | The only agent Nexoro has already given a provider identity (`research-agent`), so no new identity. Voicemail settings are per identity; its mailbox is on the same identity. |
| Lead, Sales & Leads, Operations or Social Media Agent | Needs a new provider identity. |

The Lead always receives the follow-up task, whichever agent holds the number.

**b. Test caller** (owner, 2026-12-04: a caller who can dial a US number is available; the owner reported on 2026-12-05 that the caller agreed to be recorded). A caller to a +1 US number means: a US/Canada caller, or a VoIP client that can dial +1, or another arrangement
you approve. With none, live verification is **blocked on test logistics**: buy nothing.

**c. Environment:** a fresh disposable local dev stack (recommended: it applies all migrations including `ck1_0001`
and `ph1_0001`, and touches no existing database), or attach to an existing stack and apply migrations (separate
approval).

**d. Number afterwards:** release it (irreversible). Recorded choice; keeping it is not in scope.

## 3. Tenant, connections, credentials

- Tenant: the local dev-stack tenant `0980e9ee-c80d-58a4-9e12-7d183223270c`. Local only, never staging or production.
- Agent IDs are generated when the stack is seeded; the chosen agent's ID is read and confirmed before any provider call.
- Connections: one `agentidentity` (organisation key) and one `agentidentity_phone` (agent key bound to the chosen
  identity, connected **without** a webhook address; the address is given when the number is linked). A fresh stack has neither; your existing real connection is not touched, revoked or rotated.
- Keys: you create and enter both yourself, through a hidden prompt in your own shell. Never through chat. Creating
  the organisation key needs the organisation owner; the provider also requires a verified owner to buy a number.
- **Recommended:** make both keys for this test only and revoke them yourself afterwards. The dev stack seals
  credentials with a fixed development key that is written in the source, so the local database does not protect them.
- Webhook signing secret: returned by the provider and sealed by Nexoro. Never shown.

## 4. Preparation needed (each its own approval; none costs a provider request)

1. A public HTTPS endpoint that forwards **only** `POST /api/v1/webhooks/channels/{tenant}/{connection}` to
   `127.0.0.1:8000`. Never expose the whole API, and never port 8001 (the dev token issuer).
2. A viewer-level service user in the local database and `NEXORO_WEBHOOK_TARGETS` naming it, in both the API and the
   worker. It must not be the worker's own user. The release request also needs it.
3. Start the dev stack on this code with `--auth dev --model scripted` (no paid model call).
4. The owner-run script `backend/tools/s4_t19_phone_live.py` (written and tested offline; section 11).

## 5. Plan and cost: Free first (checked 2026-12-05)

**Selected plan: Free, conditional on verified eligibility. Builder: NOT APPROVED.** No subscription upgrade, paid
number, add-on or other charge is authorised. If one is ever approved separately, only the account holder (the adult or
guardian) handles it.

**Result: eligibility is NOT established. The weight of the official text says Free cannot get a number.**

| Official page (own date) | What it says about numbers on Free |
|---|---|
| [limits](https://www.agent-identity.dev/docs/phone/limits.md) (2026-10-09) | "Phone is on paid plans." "On Free, getting a number or placing a call returns `402` with `billing.plan_required`, and incoming calls are declined." |
| [pricing](https://www.agent-identity.dev/pricing) (2026-10-27, the newest) | "Dedicated phone numbers included": Free "—", Builder 1. Free also lists 100 outgoing calls a day, against the limits page. |
| [numbers](https://www.agent-identity.dev/docs/phone/numbers.md) (2026-10-09) | Numbers per plan: Free "2 (set by the server)". The only statement found in favour. |

No separate phone setup guide is listed in the provider's `llms.txt`.

| Needed for the test | On Free |
|---|---|
| Research Agent identity | Yes: free for up to 5 identities (pricing). Nexoro already has `research-agent`. |
| Organisation and agent keys | No plan restriction stated (silence, not a confirmation). Only an owner creates an organisation key. |
| Provision one US number | **Blocking feature:** `402 billing.plan_required` (limits). |
| Voicemail and `auto_reject` | The incoming-calls page does not mention plans; limits says incoming calls are declined. |
| `call.voicemail_left`, `call.missed` webhooks | Events are documented without plan terms; declined calls "write no events". |
| API operations, keeping and releasing the number | Not reachable without a number. |

**Question for the provider** (you send it; the only published address is support@agent-identity.dev, given for terms
questions, and the contact page offers a booking link):

> We are on the Free plan. Your phone limits page says getting a number returns 402 billing.plan_required and incoming
> calls are declined; your numbers page lists 2 numbers for Free. Which is correct today? Can a Free organisation,
> with no card and no charge: (1) create an identity, an organisation key and an agent key; (2) get one US number by
> API; (3) set incoming_call_action=auto_reject with voicemail leave_message; (4) receive call.voicemail_left and
> call.missed webhooks, and is call.missed sent when a caller hangs up before the tone; (5) keep the number for a short
> test and release it? Is there any one-time or monthly number fee, and does releasing stop it? Is there a minimum age
> for the account holder?

**Charges**

- One-time number fee: none stated. The numbers page says a new number "is bought from the carrier and costs money",
  with no amount.
- Recurring: only the plan subscription is stated (Builder USD 19 per month, not approved). No monthly per-number fee.
- Usage: US/Canada minutes listed at USD 0.02, and "None of these are billed today". Terms say usage may be charged.
- Release gives the number back and cannot be undone. No page says it stops any charge. A paid plan renews until
  cancelled separately on the billing page. On Free there is no subscription to cancel.
- The test caller's own phone company may charge them for calling a US number.
- [Terms](https://www.agent-identity.dev/terms) (2026-10-24): no minimum age or guardian rule found; the account owner
  is responsible for the consents required, including consent to record.

Other sources:
[numbers](https://www.agent-identity.dev/docs/phone/numbers.md),
[incoming calls](https://www.agent-identity.dev/docs/phone/incoming-calls.md),
[calls and events](https://www.agent-identity.dev/docs/phone/calls-and-events.md),
[authentication](https://www.agent-identity.dev/docs/getting-started/authentication.md),
[webhooks](https://www.agent-identity.dev/docs/concepts/webhooks).

## 6. Incoming action and read-back

Purchase sends `incoming_call_action: auto_reject`. Nexoro then saves `auto_reject` again, sets voicemail
`leave_message` with the greeting "Sorry, nobody can take your call. This message is recorded. Please leave your
message after the tone.", and reads the action back. The number is `active` only if it reads `auto_reject`; otherwise
`unsafe`, not linkable, and the run stops. `auto_accept` and hosted-agent answering are never sent.

Not established: whether a hosted voice could answer in the moment between purchase and setup. Nobody should know the
number until the read-back passes.

## 7. Expected provider requests and calls

| Step | Requests | Count |
|---|---|---:|
| Connect organisation key | `GET /me` | 1 |
| Provision | `POST /phone/numbers`; `PUT` incoming-call-action; `PUT` hosted-agent; `GET` incoming-call-action | 4 |
| Connect agent key | `GET /me` | 1 |
| Link number | `GET /phone/numbers`; `POST /webhooks` (organisation key); `GET /phone/numbers` | 3 |
| Release, if chosen | `DELETE /phone/numbers/{id}` | 1 |
| **Total** | | **9, or 10 with release** |

Inbound calls: **2** (one that leaves a message, one that hangs up before the tone), each under one minute. Outbound
calls: **0**. No request is retried automatically. After a failure or unknown outcome the run stops; a retry or an
extra call needs your approval.

Release removes the number, not necessarily the webhook. Nexoro cannot delete webhooks: remove it yourself at the
provider (`DELETE /v1/webhooks/{id}`).

## 8. Stop and rollback

- **Order:** all preparation, then connect, provision, connect agent key, link, calls, checks, release.
- **Stop at once** if: the read-back is not `auto_reject`; the purchase outcome is unknown (check the provider console;
  Nexoro has no operation to clear an `uncertain` number); webhook creation is refused; a voice agent answers; any
  outbound call or message appears.
- **Stop receiving:** revoke the phone connection in Nexoro (tested offline) and close the public endpoint.
- **Release:** `release-request`, your approval of that exact number, then `release`. The provider says it cannot be
  undone. Release does not cancel any paid plan.
- **Also stop** on any `402`, plan or payment prompt: do not upgrade and do not retry.

## 9. Live acceptance criteria

Required:

1. The number is `active` and the provider reads back `auto_reject`.
2. The message call: the caller hears the recorded greeting and no voice agent. Nexoro stores **one** call record with
   status `voicemail` and seconds recorded **once** in usage.
3. It creates **one** task, assigned to the Lead, with no tool and no transcript or recording in its prompt.
4. An unsigned request to the public endpoint gets 401 and stores nothing.
5. Member refusal stays verified offline: the local dev token issuer signs only the owner.
6. No outbound call or message. No key, secret or recording link in responses, logs or evidence.
7. If release is chosen: it happens only after your approval, once, and the number reads `released`.

Observed and recorded, not pass/fail (not documented): what the hang-up call produces; the event types sent for a
voicemail call; the real event body shape; whether any transcript arrives; any redelivery. Duplicate handling stays
verified offline unless the provider happens to redeliver.

## 10. What to approve

One written approval, in these words. **It cannot be given yet:** the eligibility line must be filled from a written
provider answer first.

```text
I approve one live inbound-phone test for S4-T19a, as described in the live approval packet.
Plan: Free only. Builder (USD 19 a month) is NOT APPROVED.
Free eligibility confirmed by the provider in writing (who and date): ________
  While this line is blank, or if the answer does not cover everything the test needs,
  this approval authorises nothing. I will make a new, separate decision. Silence is not approval.
Cost: none. No paid plan, upgrade, paid number, add-on or other charge is authorised.
Agent: Research Agent.
Provider identity ID: ________
Environment: a fresh disposable local dev stack with --auth dev and the scripted model.
No staging or production system.
Public endpoint: ngrok free plan with the section 12 filter, running only for this test.
No payment method or paid add-on.
Number: one US number, released after the test; I will still confirm the exact number then.
Provider requests: at most 10, including the release.
Calls: 2 inbound calls, each under one minute. No outbound calls, no SMS.
The caller has explicitly consented to being recorded, before any call: yes / no
Keys: test-only organisation and agent keys, which I enter myself at the hidden prompt;
never printed, saved or put in chat; I revoke them afterwards.
Who runs it: I run the stack, ngrok and every script step myself.
Not approved: a second number, any retry, any extra call or request, commit, push or deploy,
or any unrelated change. Stop at the first failed check or unknown outcome.
```

Any paid subscription or purchase, if ever approved, needs its own written approval and is handled only by the account
holder (the adult or guardian).

## 11. Commands (after the written approval, in your own PowerShell)

Order: (1) the stack, (2) ngrok with the section 12 filter, (3) `preflight`, (4) `check-tunnel`, (5) continue only if
both pass and every approval and prerequisite is met, including confirmed Free eligibility.

Before the first run, delete any old state file:

```powershell
Remove-Item $env:TEMP\nexoro-s4-t19-live.json -ErrorAction SilentlyContinue
```

Terminal 1, the stack (the second value is the seeded viewer that receives webhooks):

```powershell
$env:NEXORO_WEBHOOK_TARGETS = "0980e9ee-c80d-58a4-9e12-7d183223270c:989f676c-946b-52bf-b966-10a09c13643c"
$env:NEXORO_IT_PG_BIN = "C:/Nexoro-tools/postgresql-17.11-2/pgsql/bin"
cd C:\Nexoro-worktrees\prototype\backend
$env:PYTHONPATH = "."
.\.venv\Scripts\python.exe tools/dev_stack.py --auth dev --model scripted
```

Then start ngrok in its own terminal with the policy file and command in section 12.

Terminal 2, one stage at a time. Each stage prints what it will do and waits for `yes`; a started stage is never
repeated. `<identity id>` is the Research Agent identity's id from the provider console.

```powershell
cd C:\Nexoro-worktrees\prototype\backend
```

```powershell
.\.venv\Scripts\python.exe tools/s4_t19_phone_live.py preflight
```

```powershell
.\.venv\Scripts\python.exe tools/s4_t19_phone_live.py check-tunnel --webhook-base-url https://<public host>
```

```powershell
.\.venv\Scripts\python.exe tools/s4_t19_phone_live.py connect-org
```

```powershell
.\.venv\Scripts\python.exe tools/s4_t19_phone_live.py provision --identity-id <identity id> --us-state NY
```

```powershell
.\.venv\Scripts\python.exe tools/s4_t19_phone_live.py connect-agent
```

```powershell
.\.venv\Scripts\python.exe tools/s4_t19_phone_live.py link --webhook-base-url https://<public host>
```

```powershell
.\.venv\Scripts\python.exe tools/s4_t19_phone_live.py unsigned --webhook-base-url https://<public host>
```

Make the two calls, then:

```powershell
.\.venv\Scripts\python.exe tools/s4_t19_phone_live.py status
```

```powershell
.\.venv\Scripts\python.exe tools/s4_t19_phone_live.py release
```

To stop receiving at any point after `connect-agent`, run the same command with `stop`. Keep the stack running until
release is finished: stopping it deletes the local database, including the record of the number.

The usage record, any redelivery, what the caller heard and the logs are not checked by the script; they are checked
after the calls.

## 12. Public endpoint: proposed tunnel (2026-12-05, not approved, nothing installed)

**ngrok, free plan.** One fixed dev domain, no own domain needed, and a Traffic Policy that refuses everything except
a signed-delivery path. Cloudflare quick tunnels need no account but document no path rules and change hostname each
time; named Cloudflare tunnels have path rules but use your own hostname.

Policy file (`ngrok-phone.yml`):

```yaml
on_http_request:
  - expressions:
      - "!(req.method == 'POST' && req.url.path.matches('^/api/v1/webhooks/channels/0980e9ee-c80d-58a4-9e12-7d183223270c/[0-9a-f-]{36}$'))"
    actions:
      - type: deny
        config:
          status_code: 404
```

```powershell
ngrok http 127.0.0.1:8000 --traffic-policy-file ngrok-phone.yml --inspect=false
```

Before any purchase, the script's `check-tunnel` stage checks from outside: `/api/v1/me` on the public host answers
404, and an unsigned delivery to the webhook path answers 401. `provision` is refused until it passes, and `link`
accepts only the address that passed. Anything else: stop the tunnel.

- ngrok ends the TLS connection, so it can see delivery contents (caller number, any transcript). Its cloud inspector
  keeps data for 24 hours on Free; whether bodies are captured is not clearly stated. Check the account setting.
- The pricing page lists Traffic Policy units as not included on Free, payable from a one-time USD 5 credit.
- The policy expression is untested. The two checks above are what proves it.
- The account, its terms, the download and the authtoken are yours; the authtoken never goes through chat.
- Run it only for the test, then stop it.

Sources: [free plan limits](https://ngrok.com/docs/pricing-limits/free-plan-limits),
[pricing](https://ngrok.com/pricing), [Traffic Policy](https://ngrok.com/docs/traffic-policy/),
[agent CLI](https://ngrok.com/docs/gateway/agent/cli.md),
[quick tunnels](https://developers.cloudflare.com/cloudflare-one/networks/connectors/cloudflare-tunnel/do-more-with-tunnels/trycloudflare/).
