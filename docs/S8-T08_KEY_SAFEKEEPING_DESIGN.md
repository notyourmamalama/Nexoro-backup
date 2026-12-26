# S8-T08 step 4: keeping the encryption key safe (DESIGN, 2026-12-26)

Status: **D1 to D3 APPROVED by the owner (2026-12-26); D4 open. The key check tool is built and tested locally; the staging drill passed on 2026-12-26 (`docs/evidence/S8-T08.md`, Part 5). The re-lock tool is not built.** Covers SEC-C9, BAK-C5, and the test BAK-T3 (`docs/SECURITY_PLAN.md`).

## The problem
`NEXORO_CREDENTIAL_KEY` (AES-256-GCM, named by `NEXORO_CREDENTIAL_KEY_ID`) locks every client's connected account in `connection_credentials`. It is
deliberately not in the database, so no database backup contains it.
- **Key lost:** clients' tasks, chats and files are fine, but every connected account must be connected again.
- **Key and a database copy both stolen:** the thief can open every connected account.

Today it is in Render's settings (API and worker). The setup steps asked the owner to keep a copy in their password manager; until the drill of
2026-12-26 nobody had checked that the copy works. Staging holds 1 locked credential, under key `stg-2026-12b`.

## Other secrets: no safekeeping needed
| Secret | If lost |
|---|---|
| Tenant-context signing keys (API, worker) | make new ones (`app/db/context_keys.py`) |
| `nexoro_app` and `postgres` passwords | set new ones |
| Supabase service-role key, AI and other provider keys | issue new ones at the provider |
| `NEXORO_SANDBOX_ENV_KEY` (not used today) | decide when agent desktops are built |

## Where to keep the copy
| | A. Password manager + sealed paper copy | B. Cloud key service | C. In Supabase (Vault) |
|---|---|---|---|
| Cost | nothing extra | small monthly cost and a new vendor | nothing |
| Survives losing Render | yes | yes | yes |
| Survives losing Supabase | yes | yes | **no** |
| Key kept apart from the data | yes | yes | **no** |
| Work | none in the code | new code and access rules | new code |

**Recommended: A.** B is worth another look when more people run Nexoro. C is refused: one theft would give both the key and the data.

## Rules for the copy (A)
1. One password-manager entry per environment: key id, key, date made, "active" or "old". Two-step sign-in on the password manager itself.
2. For production only: one paper copy in a sealed, dated envelope, in a different place from the owner's computer.
3. A second named person can reach the production copy if the owner cannot. Without one, the owner is a single point of failure.
4. Never in chat, email, screenshots, the repository, or next to a database backup.
5. Every environment has its own key.

## Checking that the copy works (BAK-T3): `tools/key_check.py`
Run by the owner on their own computer, from `backend/`, with `python -m tools.key_check`:
- asks for the key id and key at hidden prompts, **typed from the safe copy, not from Render**;
- reads the locked credentials read-only, tries to open each in memory, prints only counts and key ids, for example `1 of 1 opened, locked with key id stg-2026-12b`;
- passes only if this one key opens every stored credential, and never when nothing is stored;
- never prints, stores or sends the key or a credential, and calls no provider.
When: now on staging, before the first real client, after every key change, and in every restore drill.

## Changing the key
The code can already hold two keys: the active one locks and opens, the "retired" one only opens. One part is missing: **nothing re-locks existing credentials
with the new key**; today that happens only when a connection is renewed.

Planned change, no downtime:
1. Make the new key; save the safe copy and check its format first.
2. Put the NEW key in the "retired" slot of the API and the worker, so both can open it.
3. Swap: new key active, old key retired. Now new credentials use the new key.
4. Run a re-lock tool (to build) that opens each credential with the old key and locks it with the new one, one transaction each, safe to repeat.
5. Check that 0 credentials use the old key, then remove it from Render.
6. **Keep the old key in safekeeping until the last backup made with it is gone** (7 days of daily backups, longer for weekly copies).

**If the key may have leaked,** changing it is not enough, because a stolen database copy still opens with the old key. Also cancel each client's connected
account at its provider and ask the client to connect again.

## What to build, and when
| | When |
|---|---|
| Key check tool, one drill on staging | now |
| Re-lock tool, one key change practised on staging | before the first real client |
| Paper copy and second person | when the production key is made |

## Decisions for the owner (D1 to D3: yes, 2026-12-26)
- **D1.** Keep the copy as in A (password manager, plus paper for production)?
- **D2.** Build the key check tool now and run the drill on staging?
- **D3.** Build the re-lock tool before the first real client?
- **D4.** Who is the second person? Can wait until production.
