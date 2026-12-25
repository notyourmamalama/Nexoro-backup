# S8-T09 plan: the two customer workflows on hosted staging (DRAFT for owner approval, 2026-12-25)

Status: **Scope approved by the owner 2026-12-25. Nothing has been run.** Staging only, synthetic customer, one real mailbox you own.
Each model run and each real send still needs its own approval in chat.

## Criteria (from `PROJECT_STAGES.md`)
1. A customer's goal in chat is delegated, performed (including an email or browser step), approved and shown in history.
2. An inbound email becomes an approved sent reply.
Evidence required: a real-model run in a hosted environment. Verification: both workflows run with a test customer.

## What is already proven, locally only
S6-T03 (chat, delegation to a Research Agent, consolidated answer on real NVIDIA), S4-T13 and S6-T13 (draft, reject, revise,
owner approval, exactly one real send through Agent Identity), S3-T17 (browser step on E2B, scripted). Nothing ran on hosted staging.

## Scope decisions proposed
- **Email step, no browser step.** Criterion 1 says "an email or browser step", and workflow 2 needs email anyway. This avoids the E2B
  cost, key and template.
- **Inbound mail is pulled by the owner pressing the mailbox check** (`POST /channels/{id}/sync`, runs as the owner). The automatic
  scheduled sweeper needs `NEXORO_WEBHOOK_TARGETS`, a viewer-level service identity for the client, which staging does not have and
  no tool creates. Not built. So the "unattended intake" already shown locally in S4 is NOT re-shown on staging.
- **One real mailbox and one real recipient: yours.** Every message goes to or from an address you own. No third party is emailed.

## What staging needs (all entered by you in the dashboards; none in chat or in git)
| Where | Variable | Notes |
|---|---|---|
| API and worker | `NEXORO_CREDENTIAL_KEY_ID`, `NEXORO_CREDENTIAL_KEY` | A new random 32-byte key, base64url. Seals the provider key stored per client. **Keep a copy in your password manager: a database backup cannot recover it** (escrow is not designed). Same values on both services |
| Worker | `NVIDIA_API_KEY`, `NEXORO_NVIDIA_OPTIONS` | Added back for the model runs; remove again afterwards |
| API and worker | `NEXORO_MODEL_ROUTES` (worker tier), tier aliases, default allowed | Already set (S8-T07) |
| Studio | a specialist agent under the client's Lead (for example a Research Agent) | So the Lead has someone to delegate to |
| Integrations screen (signed in as the client's owner) | your Agent Identity organisation API key | Stored sealed. You type it into the screen; I never see it |

Possible further settings (provider base URL, timeouts) will be read from the code before the run; nothing guessed.

## Exact setup, read from the code (2026-12-25)
All of this is done in the app by the client's **owner** (and Studio for the first item). No script is needed.
1. **Studio (staff):** add a specialist to the client named exactly **`Staging Research Agent`**. The mailbox name is the agent's own name as a handle
   (`staging-research-agent`), and the API allows exactly one handle per environment (change of 2026-12-25, below). The earlier `Research Agent`
   (id `eac09b1f-...`) stays unused.
2. **Owner, in that agent's profile page** (`/app/<client>/team`, open the agent), "External identity" panel:
   - paste the Agent Identity **organisation** API key and press Connect (stored sealed; shown once at entry only);
   - press **Create mailbox**. It asks the provider for `research-agent@agent-identity.dev`.
   - **Risk:** your Agent Identity organisation may already hold a `research-agent` identity from the local run in November. A second
     create could be refused as a duplicate. If so the screen says "Could not create the mailbox. Nothing was linked." and I read the
     API log to see why. Fixes: delete or rename the old identity in the Agent Identity console, or use a different handle (a code
     change, which I would propose first).
3. **Owner, same profile page, Skills panel:** create a skill for sending replies (tools: the Agent Identity send tool, and the draft
   tool if listed) and assign it to the Research Agent only. This mirrors the S4-T13 live run (skill "Send approved replies").
4. **Sending stays off** (`can_send` false) until the test window; the owner enables it, and turns it off afterwards.
5. **Credential key (before step 2),** run on your own machine, never pasted to me:
   ```powershell
   $b = New-Object byte[] 32; [Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($b)
   [Convert]::ToBase64String($b).TrimEnd('=').Replace('+','-').Replace('/','_')
   ```
   The output is `NEXORO_CREDENTIAL_KEY`; choose any id of letters, digits, `.`, `_`, `-` (up to 64), for example `stg-2026-12`, as
   `NEXORO_CREDENTIAL_KEY_ID`. Set both on **the API and the worker** (the same values). The services refuse to start if only one of the
   two is set or the key is not exactly 32 bytes, and the log names the variable.

## Change of 2026-12-25: one allowed handle per environment, from a setting
Creating `research-agent` returned `409 identity.conflict` three times (provider request ids req-4501, req-469y, req-46di, req-46mi): handles are unique
across the whole Agent Identity service, a suspended identity keeps its name, and November's local run already holds `research-agent`. A new
organisation did not help (`GET /v1/identities` with the new key listed only `nexoro-placeholder`). Nexoro cannot adopt a hand-made mailbox.
So the fixed handle became a setting: `NEXORO_AGENT_IDENTITY_HANDLE` on the **API** (unset keeps `research-agent`; malformed allows nothing).
Staging sets `staging-research-agent`. Everything else is unchanged: owner only, one mailbox per agent, sending off, audited. A taken name now
gives the owner a plain message. **A successful create is permanent: the name stays reserved even if the identity is suspended.**
Needs: push, then redeploy the API and the web service, then set the variable on the API.

## Safeguards for every real send
- The channel starts with `can_send` **off**; you turn it on only for the test window and off again afterwards.
- The send tool is SENSITIVE: it never runs without your approval of the exact recipient, subject and body in the Replies screen.
- The only allowed recipient is your own address. I will check each proposal's recipient before you approve.
- At most 2 drafts and 1 send per workflow; I stop if a count is exceeded.
- Each billable model run and each send needs your explicit "approved" in this chat.

## Steps
1. **Me (offline):** read the delegation and channel code for the exact settings, write the run list, and add a small read-only
   `staging_smoke` check if useful. Commit only on your word.
2. **You:** generate and set the credential key (I give you the exact PowerShell command; the value stays on your machine and in
   Render), add the model key, redeploy API and worker.
3. **You:** the setup in "Exact setup" above (Studio specialist named `Research Agent`; owner connects Agent Identity, creates the
   mailbox, creates and assigns the send skill; `can_send` off).
4. **Workflow 1 (approval each):** the owner asks the Lead for a short task ending in an email to your own address. The Lead delegates,
   the specialist drafts, the draft appears in Replies, you approve, one email is sent. I read the task, reply and history records.
5. **Workflow 2 (approval each):** you email the mailbox from your own address; the owner presses the mailbox check; a draft task is
   planned; the agent drafts a reply; you approve; one reply is sent to you.
6. **Me:** evidence in `docs/evidence/S8-T09.md` (counts, ids, what was NOT shown) and a tracker update only on your decision.
7. **You:** turn `can_send` off, remove the model key and the provider key from Render, and delete the connection if you wish.

## Costs and risks
- NVIDIA model calls (small token caps) and possibly the Agent Identity plan, which I cannot see. Check its terms for sends and mailboxes.
- A sent email cannot be unsent; the approval step is the control.
- The credential key is new and unrecoverable except from your copy.
- Real model output can be wrong or odd; approving is your judgment.

## What this will NOT show
Unattended inbound intake on staging, a browser step, more than one client, real third-party recipients, load, or provider delivery
(only acceptance by the provider; delivery is confirmed by you opening the mailbox).

## Corrections (2026-12-25)
Where this plan disagrees with these points, these points win.
- **Workflow 2 needs a build after all.** A finished draft becomes a reviewable reply only with a viewer service identity: `S8-T09_SERVICE_IDENTITY_DESIGN.md`.
- **The send skill and `can_send` must be on before the draft runs**, not only after approval; otherwise the reply is created as blocked.
- **Workflow 1's email step cannot start from chat today.** Chat tasks get no tools by design (`app/memory/turns.py`). It needs an owner decision.
- First draft run (task `189b20da`): FAILED. Attempt 1 `lease_expired` (cause not confirmed); attempt 2 `token_budget_exhausted`, scope platform (a lifetime limit). Nothing was sent.
