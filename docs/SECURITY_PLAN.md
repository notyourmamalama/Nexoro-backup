# Nexoro — Security Verification Plan

Version 3 · 2026-11-10 (v1: `fdbfffd`, v2: `c934a73`) · Owner: project director · Maintained alongside every phase.

This plan tracks **what must be protected, how each protection is tested, and how far each one has
actually progressed**. Architecture decisions live in [`DECISIONS.md`](DECISIONS.md); where the two
differ, `DECISIONS.md` wins on architecture and this plan wins on verification status.

---

## 1. Status levels and evidence rule

| Status | Meaning | Evidence required to claim it |
|---|---|---|
| **Not designed** | No agreed design yet | — |
| **Designed** | Written design exists. *(approved)* = approved by the director; *(proposed)* = needs approval | Section of `DECISIONS.md` or this plan |
| **Implemented** | Code or configuration exists | Commit hash |
| **Tested** | Automated tests pass locally or in CI | Commit hash + test IDs + run output |
| **Verified** | Tests pass **against the real target environment** (Supabase `nexoro-test`, later staging), results recorded and reviewed by the director | Environment, date, commit, test output, director review |

**Evidence rule:** a control is never marked *Tested* or *Verified* because it is documented, designed
or "expected to work". Status moves forward only with the evidence above. Any security-relevant change
moves the affected controls back to *Implemented* until their tests are re-run.

**Current overall position (2026-11-10):** Phase 0 complete; Phase 1 **Stage 1.0** (read-only
environment verification) complete and approved. The two Supabase projects exist, but no Nexoro schema,
role, table, Auth, Storage, agent, integration or deployment exists yet. Verified so far:
- **V2**, limited to the test performed (pgcrypto available; one HMAC-SHA256 computation matched a
  reference value);
- **V9**, development laptop measurements only; it must be re-verified from the deployment host;
- **SEC-C3**, development vs test secret separation only (production does not exist yet).

Apart from those and the few Phase 0 items marked otherwise, every control below is at most
**Designed**.

---

## 2. Mandatory rules (director, non-negotiable)

1. Never mark a security feature verified merely because it is documented.
2. Never weaken tenant isolation to make implementation easier.
3. Never expose secrets in frontend code or logs.
4. Never allow agents to bypass approval requirements.
5. Never trust tenant IDs or admin roles supplied by the client.
6. Treat external emails, websites, documents and agent outputs as untrusted input.
7. Keep the approved signed tenant context (S3) and admin-function requirements (S4) intact.

A proposed change that conflicts with these rules is rejected, or escalated to the director with the
conflict stated. It is never implemented quietly.

---

## 3. Status summary

| # | Category | Overall status | Critical for release gate |
|---|---|---|---|
| 1 | Authentication and authorization | Designed (approved); CORS and prod-docs-off **Tested**; admin MFA mandatory, not designed | Yes (RG1) |
| 2 | Multi-tenant isolation | Designed (approved) | Yes (RG1) |
| 3 | Signed tenant context and RLS | Designed (approved in principle, **not proven secure**). V2 verified (pgcrypto HMAC test only); V9 verified (development laptop only); V4 **verified on staging only** (2026-12-25, database-side check); V7 **partially assessed**; V1, V3, V5, V6, V8 not tested | Yes (RG1) |
| 4 | Platform-admin / client-role separation | Designed (approved; S4 binding) | Yes (RG1) |
| 5 | OAuth tokens and secret management | Env-file hygiene **Implemented**; dev/test separation **Verified** (Stage 1.0); SCRAM verifier (SEC-C10) and app-password policy (SEC-C11) **Implemented offline** (Stage 1.2); SEC-T8a passing offline, SEC-T8b (live login and log exposure) **BLOCKED** pending a separately authorized canary; OAuth state + PKCE approved; CI secret scanning and key escrow mandatory, not designed | Yes (RG1 secrets; RG2 OAuth) |
| 6 | Agent permissions and approvals | Designed (approved, incl. payload-bound approvals and idempotency keys) | Yes (RG1 if agents use real data; RG2) |
| 7 | Prompt injection / untrusted content | Designed (approved; boundaries PIB-1–7 mandatory); residual risk RR-1 open | Yes (RG1 if agents use real data; RG2) |
| 8 | Browser execution isolation | Egress allow-list approved; detailed design **mandatory before Phase 7**, not designed | Yes (RG2, if browser tools enabled) |
| 9 | File upload and storage | Designed (partly approved); malware scanning mandatory, not designed | Yes (RG1 if uploads enabled) |
| 10 | API security, rate limiting, abuse | Two controls **Tested**; idempotency approved; rest Designed (outline) | Yes (RG1) |
| 11 | Audit logs and incident response | Audit Designed; runbook mandatory, **draft, not practised** | Yes (RG1) |
| 12 | Backup and recovery | **Not designed** — mandatory (RPO/RTO, key escrow) | Yes (RG1) |
| 13 | Database connection transport security (TLS, libpq environment, client authentication) | Engine protections implemented and tested offline (Stage 1.1, committed `13b9a3b`; CA certificate `3529a97`). Stage 1.2b TLS probes and channel-binding / SCRAM-only capability checks implemented and tested offline. **DBT-T5–T7 passed live before SCRAM enforcement** (A2, 2026-11-12, `nexoro-test`). **DBT-C7 (SCRAM-SHA-256 enforcement, L-3 Phase 2): implemented and tested offline only**; the post-enforcement live re-check of DBT-T5–T7 is **pending** (separate authorization). Channel binding not supported (V10); **RR-4 open** | Yes (RG1) |

---

## 4. Categories

Each category lists **threats**, **required protections** (with status), **tests** (with phase), and
**unresolved assumptions**. Test IDs from earlier reviews are cross-referenced: T1–T18 come from the
pre-Phase-1 review; AS1–AS9 and V1–V9 are defined in `DECISIONS.md`.

### 4.1 Authentication and authorization

**Threats**
- Forged, expired, replayed or stolen access tokens.
- Algorithm confusion (`alg: none`, symmetric/asymmetric mix-ups).
- Deactivated users keeping access until their token expires.
- Privilege escalation through token claims; Supabase `user_metadata` is user-editable.
- Tokens leaking through URLs or logs.
- Endpoints that forget an authorization check.

**Required protections**
| ID | Protection | Status |
|---|---|---|
| AUTH-C1 | Verify every access token: signature against the project's signing keys, allow-listed algorithm, `iss`, `aud`, `exp` and `nbf` with a small leeway | Designed (approved) |
| AUTH-C2 | Load the user from `nexoro.users` on every request; a missing or inactive user gets 401 even with a valid token | Designed (approved) |
| AUTH-C3 | Authorization data (roles, memberships, platform admin) comes **only** from Nexoro's database, never from token claims or client input | Designed (approved) |
| AUTH-C4 | Router-level guards: `/api/v1/admin/*` requires platform admin; `/api/v1/client/*` requires tenant membership | Designed (approved) |
| AUTH-C5 | Role → permission mapping in code; each endpoint declares the permission it needs | Designed (approved) |
| AUTH-C6 | Non-members get **404**, not 403, so tenant existence is not revealed | Designed (approved) |
| AUTH-C7 | Invite-only accounts; public sign-up disabled in Supabase Auth | Designed (approved, D6/E1) |
| AUTH-C8 | Tokens never in URLs or logs; WebSocket authenticates with a token sent in its first message | Designed (approved) |
| AUTH-C9 | Strong second factor (MFA) for platform admins | **Designed (owner-approved 2026-12-26)**, `docs/S8-T06_ADMIN_MFA_DESIGN.md`; API rule and screens live on staging, owner's checks and the lost-phone steps passed 2026-12-27. Still mandatory (§6, M4). Workspace owners need it too (S10-T03, built 2027-01-02, not on staging) |
| AUTH-C10 | Production disables interactive API docs; CORS allows only configured origins | **Tested** (Phase 0 unit tests; also checked against a local live server). Not yet verified in a deployed environment |

**Tests**
| ID | Test | Phase |
|---|---|---|
| AUTH-T1 (T1) | Missing, expired, wrongly signed, wrong `aud`/`iss`, `alg: none`, foreign-project and deactivated-user tokens → 401 | 2 |
| AUTH-T2 (T2) | Route-coverage test: every admin and client route carries its guard; a new unguarded route fails the build | 2 |
| AUTH-T3 (T3) | Every admin route rejects non-admins (403); a forged `user_metadata` admin claim is ignored | 2 |
| AUTH-T4 (T11) | Role matrix: viewer cannot write; member cannot manage users; owner limited to own tenant | 2–3 |
| AUTH-T5 | WebSocket: no token, bad token, token in URL → connection refused | 4 |
| AS1–AS5 | Supabase Auth with the Data API disabled: invite, sign-in, verification, sign-up rejected, refresh/sign-out | 2 |
| AUTH-T6 | Existing: `test_cors_allows_configured_origin_only`, `test_api_docs_disabled_in_production`, `test_wildcard_cors_rejected_in_production` | 0 (passing) |

**Unresolved assumptions**
- Supabase signing-key type and key endpoint; confirmed in Phase 2.
- Auth works with the Data API disabled (AS1–AS5).
- Token lifetime and refresh settings: to be chosen.
- MFA availability and policy for admins: director decision.

### 4.2 Multi-tenant isolation

**Threats**
- Guessing or swapping IDs to reach another tenant's records (IDOR).
- `tenant_id` injected in request bodies (mass assignment).
- Leakage through list, search, filter or pagination endpoints.
- Cross-tenant references (tenant A's team containing tenant B's agent).
- Tenant context leaking between pooled connections.
- Side channels through constraint errors.
- Jobs, caches, WebSocket channels or logs mixing tenants.

**Required protections**
| ID | Protection | Status |
|---|---|---|
| TEN-C1 | Tenant-scoped repositories; no unscoped access path to tenant data | Designed (approved, S1.2) |
| TEN-C2 | The tenant comes from a server-verified membership; the URL tenant is only a *selector*; body `tenant_id` is ignored | Designed (approved) |
| TEN-C3 | Every resource is fetched by `(tenant_id, id)` | Designed (approved) |
| TEN-C4 | Composite foreign keys `(…_id, tenant_id)` so relationships cannot cross tenants | Designed (approved, S1.4) |
| TEN-C5 | Database RLS as defence in depth (see 4.3) | Designed (approved) |
| TEN-C6 | Side-channel hygiene: per-tenant uniqueness `(tenant_id, …)`, random UUIDs, generic error messages | Designed (approved, S3 notes) |
| TEN-C7 | Jobs carry `run_id` + `tenant_id`; the worker loads the run under RLS; a mismatched pair is rejected | Designed (approved) |
| TEN-C8 | WebSocket channels per tenant; subscription only after a membership check; tenant re-checked on every forwarded event | Designed (approved) |
| TEN-C9 | Caches keyed by tenant; per-tenant concurrency and budget limits | Designed (approved) |

**Tests**
| ID | Test | Phase |
|---|---|---|
| TEN-T1 (T4) | Tenant A requests each of tenant B's resources through A's URL and B's URL → 404 | 3 |
| TEN-T2 (T5) | Tenant A updates or deletes B's resources → 404 and B's rows unchanged | 3 |
| TEN-T3 (T7) | A create request with `tenant_id: B` in the body still creates the row in A | 3 |
| TEN-T4 (T8) | Search, filter and pagination never return B's rows | 3 |
| TEN-T5 (T6) | Database rejects cross-tenant references (composite FK violation) | 1 |
| TEN-T6 | A duplicate-name error in tenant A reveals nothing about tenant B | 1–3 |
| TEN-T7 (T14) | A forged job payload (mismatched tenant/run pair) is rejected and logged | 4 |
| TEN-T8 (T15) | WebSocket subscription to another tenant's channel is refused | 4 |

**Unresolved assumptions**
- Network latency to the hosted test database allows the full suite to run in reasonable time
  (measured in Stage 1.0, B9).
- Non-Postgres stores (Storage, Redis, logs) are isolated by their own controls (4.5, 4.9, 4.11).

### 4.3 Signed tenant context and PostgreSQL RLS

**Threats**
- Any session able to run SQL as `nexoro_app` claiming another tenant by setting a raw setting (S2):
  SQL injection, a leaked database password, or a stray `SET`.
- Replay of a captured context.
- Context leaking across pooled connections.
- Policies that fail open.
- Tables without RLS.
- Roles that can bypass RLS.

**Required protections** — S1, S3, S5 and S6 in `DECISIONS.md`, kept intact:
| ID | Protection | Status |
|---|---|---|
| CTX-C1 | `nexoro_app`: `NOBYPASSRLS`, owns no tables; RLS `ENABLE` + `FORCE` on every tenant table | Designed (approved) |
| CTX-C2 | HMAC-SHA256-signed context `{v, kid, kind, tenant_id, user_id, txid, exp}`, set transaction-locally | Designed (approved in principle) |
| CTX-C3 | **`txid` bound and checked inside PostgreSQL** against `txid_current()` | Designed (approved in principle) |
| CTX-C4 | Short expiry (30 s), checked with `clock_timestamp()` | Designed (approved in principle) |
| CTX-C5 | Membership / platform-admin re-check inside the verifier function | Designed (approved in principle) |
| CTX-C6 | Key table readable only by `nexoro_sec_owner`; key rotation `active → retiring → revoked` | Designed (approved in principle) |
| CTX-C7 | Missing context → no rows; invalid or tampered context → generic `42501` error with no secrets or identifiers; backend returns 403 and records an audit event without the token | Designed (approved) |
| CTX-C8 | Tokens and keys never logged (engine `hide_parameters`, redaction filter, verifier messages) | Designed (approved) |
| CTX-C9 | Policies call `(SELECT nexoro_sec.current_tenant_id())`, evaluated once per statement | Designed (approved in principle) |
| CTX-C10 | Tenant-context tokens are sent **only as server-side bound parameters**, never interpolated or embedded in SQL text, never through client-side binding (DECISIONS R2) | Designed (**mandatory**, Stage 1.2+) |

**Tests**
| ID | Test | Phase |
|---|---|---|
| CTX-T1 (T9) | No context → zero rows on every tenant table; tenant A context → only A's rows; writes for B rejected; changing `tenant_id` rejected | 1.4 |
| CTX-T2 (T9b) | Context does not survive into the next transaction on the same connection | 1.4 |
| CTX-T3 (T10) | Catalog coverage: every tenant table has RLS enabled and forced, plus a policy; `nexoro_app` cannot bypass RLS and owns nothing | 1.4 |
| CTX-T4 … T11 (S5) | Forged HMAC; token reused in a later transaction; expired; revoked `kid`; `retiring` `kid` accepted; removed membership; raw unsigned `SET app.ctx`; no context | 1.4 |
| CTX-T12 | Error text for every rejection is identical and contains no token, key, tenant or user identifiers | 1.4 |
| CTX-T13 | The token reaches PostgreSQL only as a bound parameter: a test asserts the executed SQL text never contains the token, and a static check rejects string-formatted or client-side-bound `app.ctx` code | 1.4 |
| V1–V9 | Supabase assumptions (see `DECISIONS.md` S6) | 1.0–1.4 |

**Unresolved assumptions** (status 2026-11-10):
- **V2 verified**, limited to pgcrypto availability and one HMAC-SHA256 computation matching a
  reference value. The S3 verifier function is not built or tested.
- **V9 verified** for the development laptop only; it must be re-verified from the deployment host.
- **V4 VERIFIED ON STAGING ONLY (2026-12-25, owner decision under S8-T06)**: the REST 401 and GraphQL 503 responses
  do not by themselves prove the Data API is disabled (a table probe on staging again answered 503 `PGRST002`).
  Manual dashboard confirmation was recorded on **2026-11-10**: "Enable Data API" is OFF and `nexoro` is absent from
  the exposed schemas, in both projects. The stronger evidence is database-side, run on the staging project on
  2026-12-25: `anon`, `authenticated`, `authenticator` and `service_role` have no USAGE on schema `nexoro` and no
  SELECT, INSERT, UPDATE or DELETE on any of its 53 relations, so the Data API cannot reach Nexoro data whether or not
  it is on (`docs/evidence/S8-T06.md`). Not covered: column-level grants, other projects (including production), and
  any later grant; re-run after schema changes.
- **V7 PARTIALLY ASSESSED**: PostgreSQL logging settings recorded; Supabase platform and pooler logs not
  verified.
- V1, V3, V5, V6 and V8 not tested.

**Observed in Stage 1.0:** the Supabase `postgres` role has `BYPASSRLS`. It must never carry application
traffic (CTX-C1); application traffic uses `nexoro_app`.

**Accepted limitation (approved):** S3 limits *cross-tenant* SQL injection. It does **not** stop
injected SQL from reaching data **within the currently authorized tenant**. Prevention relies on
parameterized queries, no dynamic SQL from input, and least-privilege grants.

**Trusted, not protected:**
- full backend compromise;
- leaked `postgres` / `service_role` credentials;
- Supabase operators.

### 4.4 Platform-admin and client-role separation

**Threats**
- A client escalating to admin.
- Admin endpoints reachable by clients.
- Over-powerful admin database access.
- A compromised or malicious admin account.
- Admin actions without a trail.
- The Master Studio code bundle revealing the admin surface.

**Required protections**
| ID | Protection | Status |
|---|---|---|
| ADM-C1 | `users.is_platform_admin` changes only through a seed script or an existing platform admin, and every change is audited | Designed (approved) |
| ADM-C2 | Admin acting on one tenant uses the `admin_tenant` context kind; there is no blanket bypass (`app.is_platform_admin` dropped) | Designed (approved) |
| ADM-C3 | Cross-tenant reads only through S4 functions, following the full 9-point binding checklist (owner role, `search_path`, restricted EXECUTE, explicit authorization, audit, …) | Designed (approved, binding) |
| ADM-C4 | Admins cannot read decrypted integration credentials; decryption happens only in the tool executor | Designed (proposed) |
| ADM-C5 | Client roles `owner` / `member` / `viewer` with least privilege | Designed (approved) |
| ADM-C6 | Master Studio may move to a separate private domain before production (D2 note) | Open decision |
| ADM-C7 | MFA for platform admins (AUTH-C9) | See AUTH-C9. Still mandatory (§6, M4) |

**Tests**
| ID | Test | Phase |
|---|---|---|
| ADM-T1 | S4 catalog test: owner, `search_path`, no EXECUTE for `PUBLIC`, `anon` or `authenticated` | 1.5 |
| ADM-T2 | S4 behaviour: no, tenant, forged or expired context rejected; valid admin context → result + exactly one audit row | 1.5 |
| ADM-T3 | Granting or revoking platform admin writes an audit row; a non-admin cannot grant | 2–3 |
| ADM-T4 | AUTH-T3 (forged claims ignored) and AUTH-T4 (role matrix) | 2–3 |

**Unresolved assumptions**
- V3: Supabase permits the ownership model.
- Admin MFA approach.
- Whether the Studio is split before production.

### 4.5 OAuth token security and secret management

**Threats**
- Platform secrets leaked through git, the frontend bundle or logs: database passwords, signing keys,
  encryption keys, Supabase secret key, AI provider key.
- Theft of clients' OAuth refresh tokens.
- OAuth CSRF or account mix-up (attaching an account to the wrong tenant).
- Over-broad OAuth scopes.
- Ciphertext copied between tenants.
- Lost or unrotatable keys.

**Required protections**
| ID | Protection | Status |
|---|---|---|
| SEC-C1 | Secrets only in environment / secret stores; `.env*` git-ignored; `.env.example` placeholders only | **Implemented** (Phase 0; checked manually with `git check-ignore` and a pattern scan; *automated 2026-11-21* by `backend/tests/test_secret_hygiene.py`: environment files ignored and untracked, no recognisable secret in any committable file) |
| SEC-C2 | Only public values use `NEXT_PUBLIC_`; no server secret ever reaches the frontend | **Implemented** (convention + `.env.example` warning); automated check pending |
| SEC-C3 | Separate secrets per environment (dev ≠ test ≠ production) | **Verified for dev vs test** (Stage 1.0 B2, 2026-11-10: refs, usernames, database passwords, keys and generated secrets all distinct). Production not yet created |
| SEC-C4 | Log redaction: `Authorization` headers, tokens, keys, `app.ctx`, passwords | Designed (approved) |
| SEC-C5 | Integration credentials encrypted (AES-GCM), with tenant ID + connection ID bound into the encryption so a copy fails in another row; decrypted only in the tool executor; never in prompts, logs or API responses | Designed (approved in proposal) |
| SEC-C6 | OAuth: `state` bound to tenant + user + nonce, single-use, short-lived; PKCE where supported; exact redirect-URI allow-list; minimal scopes per tool; revoke on disconnect | Designed (**approved**, subject to SEC-T5) |
| SEC-C7 | Rotation procedures per secret class (context keys approved; encryption keys versioned by key ID; DB passwords; provider keys) | Designed (partly approved) |
| SEC-C8 | Automated secret scanning in CI / pre-commit (tool choice needs dependency approval) | **Not designed — mandatory** (§6, M5) |
| SEC-C9 | Backup copy (escrow) of encryption keys so stored credentials stay recoverable (see 4.12) | **Designed (owner-approved 2026-12-26)**, `docs/S8-T08_KEY_SAFEKEEPING_DESIGN.md`; in place for staging only. Production copy and re-lock tool open. Still mandatory (§6, M2) |
| SEC-C10 | Database role passwords set only with a **client-computed SCRAM-SHA-256 verifier** (DECISIONS R1). Neither the plaintext password nor the verifier appears in any SQL text: the verifier is sent as a **server-side bound parameter** to a session-temporary function (`pg_temp.nexoro_set_app_password`) that runs `ALTER ROLE … PASSWORD` internally, masks every error (including `query_canceled`) and is dropped in the same transaction (`backend/app/db/bootstrap_sql.py`, `scram.py`) | **Implemented offline** (Stage 1.2a, `22c60e6`). The internal statement still contains the verifier inside the server; whether any log or statistics channel records it is **BLOCKED** (RR-2) |
| SEC-C11 | Application-role password (`NEXORO_APP_DB_PASSWORD`) generated with `secrets.token_urlsafe(32)`; structural validation rejects obviously weak values (at least 40 characters, printable ASCII without spaces, at least 16 distinct characters, no character more than 25 %). These rules do **not** measure entropy; only CSPRNG generation provides strength (`backend/app/db/bootstrap_config.py`) | **Implemented offline** (Stage 1.2 review finding L-2; uncommitted) |
| SEC-C12 | Bootstrap DDL hooks (finding M-3, event-trigger investigation). `inspection event-triggers` reads every event trigger (`pg_event_trigger`, LEFT JOINed so a missing or invisible function surfaces as UNKNOWN) and `public.rls_auto_enable`, read-only. It reports which triggers fire for the rendered bootstrap and teardown command tags (per PostgreSQL major version; an unknown or unreviewed version is UNKNOWN), flags enabled `login` triggers, checks every SECURITY DEFINER hook's `search_path` (set; no `$user` or `pg_temp_N`; `pg_temp` explicit and last; every other schema except `pg_catalog` owned by the function owner and not writable by anyone else, PUBLIC included), evaluates the **role authority** of every function owner and event-trigger owner (the six security attributes held directly, never inherited; INHERIT separately; inherited and SET-only roles; every controller with an inherit, SET or ADMIN path; superusers), flags any untrusted role (Supabase API roles, Nexoro roles) that is a superuser, controls a hook owner or can execute a SECURITY DEFINER hook (unconditional ATTENTION), and compares everything with **reviewed approvals** in `backend/app/db/ddl_hook_policy.py` (definition hash, identity, owner authority, exact EXECUTE ACL and effective executors; trigger owner authority). The catalog role model must agree exactly with the server's `pg_has_role` / `has_function_privilege`; any disagreement or incomplete snapshot is UNKNOWN. Sessions are REPEATABLE READ (one catalog snapshot; server role functions read caches, so drift shows as UNKNOWN). Definitions are reported only as a SHA-256 of `pg_get_functiondef`, a size and keyword flags, never as text. Approvals are **deliberately empty/unset**, as is the Supabase facts record (R7): approvals follow the hook approval procedure in `DECISIONS.md` (independent read, three-way hash comparison, separate property verification, different approver, structured record checked by a test), never live data or fixtures. Until then the `ddl-hooks` summary is **BLOCKED**. **Trust boundary (L4):** members of a hook owner's role and every superuser can already act as that owner; they are bound in the approved controller set but cannot be excluded. **Corrective batch (H1, M1-M3, L1-L4):** the role matrix covers every ordered role pair; any untrusted path to a superuser is ATTENTION and labelled by what it gives (SET obtains SUPERUSER; inheritance never confers it); administered roles (with and without SET ROLE) are bound; invoker hooks without a safe or pinned search_path are ATTENTION (`BOOTSTRAP_PINNED_SEARCH_PATH` None); approvals and the R7 facts record count only when `inspect_event_triggers` validates their exact key/value records in the repository's own `docs/DECISIONS.md` (no fallback; any record problem is UNKNOWN or drops the approval); the trigger's function must match the by-name lookup. **Fingerprint limits:** it covers the function's own definition text only, not functions, tables or catalogs the body calls (PL/pgSQL records no `pg_depend` entries for them), objects resolved through `search_path` at run time, or behaviour. A match proves text equality, not safety | **Implemented offline** (uncommitted, pending review); not run live; the transactional pre-apply re-check (T9) is **not implemented** |

**Tests**
| ID | Test | Phase |
|---|---|---|
| SEC-T1 | Repository scan: no secret patterns in tracked files; env files ignored | 1 (automate) |
| SEC-T2 | Frontend build scan: no server-only variable names or secret patterns in `.next` output | 1–2 |
| SEC-T3 | Log capture: requests carrying tokens, contexts and keys leave no secret values in application logs | 1.4 / 2 |
| SEC-T4 (T18) | Credential decrypted under the wrong tenant or connection fails | 7 |
| SEC-T5 | OAuth `state` tampering, replay or cross-tenant callback rejected | 7 |
| SEC-T6 | A connection is usable only by granted agents in the owning tenant | 7 |
| SEC-T7 | Key rotation: new key encrypts; retiring key still decrypts; revoked key rejected | 1.4 / 7 |
| SEC-T8a | **Offline:** no rendered SQL text contains the plaintext password or the verifier; the verifier is only the bound parameter of the `pg_temp` setter call (sent as `$1`); the setter validates the verifier format, masks errors (including `query_canceled`) and is dropped in the same transaction; driver errors and logs never expose the value (`test_bootstrap_sql.py`, `test_bootstrap_driver_path.py`, `test_scram.py`) | 1.2 (offline, passing) |
| SEC-T8b | **Live:** the role can log in with the password, **and** a separately authorized canary shows the verifier absent from PostgreSQL logs, pgaudit, `pg_stat_statements` and platform (Supavisor / Supabase) logs | 1.2c (**BLOCKED**: not authorized) |
| SEC-T9 | **Offline:** structurally weak application passwords are rejected with value-free errors; `secrets.token_urlsafe(32)` values always pass (`test_bootstrap_config.py`) | 1.2 (offline, passing) |
| SEC-T10 | **Offline:** SEC-C12 evaluation fails closed: unknown or unreviewed server versions, refused queries, NULL or unresolvable catalog fields, unexpected values and types, unsafe or shadowable definer search paths, compiled-language fingerprints, the empty approval list and the unset Supabase facts gate are UNKNOWN or ATTENTION, never OK; untrusted control, superuser status and definer EXECUTE are ATTENTION whatever the approval; any change to a bound property invalidates an approval; inherited special attributes are never conferred; the PostgreSQL 16+ membership model (per-grant INHERIT/SET/ADMIN, MEMBER not SET) agrees with hand-written expectations, and every server-model disagreement, incomplete or duplicate snapshot is UNKNOWN; results are independent of row order; the session is REPEATABLE READ READ ONLY and refused otherwise; approval records are required, complete and approved by a different person; the policy's command tags equal those of every rendered bootstrap and teardown statement; approvals are empty and the facts record unset (`test_inspection_event_triggers.py`, `test_role_graph.py`, `test_approval_records.py`, `test_approval_records_docs.py`, `test_approval_fingerprint.py`, `test_inspection.py`, `test_inspection_checks.py`, `test_inspection_sql.py`); in addition: untrusted paths to any superuser (H1, labelled by what they give), administered-role sets and the SET-to-superuser rule (M1), unpinned invoker search_path (M2), runtime record validation with no fallback (M3), exact key/value records (L1) and the trigger-function cross-check (L2). **Live:** `inspection event-triggers` completes and stays BLOCKED (`test_inspection_live.py`) | 1.2 (offline passing; **live passed** (A2, 2026-11-12, `nexoro-test`); the summary remains BLOCKED) |

**Unresolved assumptions**
- No managed key service in the prototype: the master key lives in the host's environment (a
  limitation).
- Render and Vercel secret storage is adequate.
- First OAuth providers: not chosen.

### 4.6 Agent permissions and approval workflows

**Threats**
- Agents using tools they were not granted, or inventing tools or arguments.
- Approval bypass by splitting an action, retrying, or delegating to another agent.
- Approval spoofing: the wrong approver, or an approved payload swapped before execution.
- Approval replay.
- Runaway loops and cost.
- Side effects executed twice when a job is redelivered.

**Required protections**
| ID | Protection | Status |
|---|---|---|
| AGT-C1 | Deterministic tool executor re-checks grant, input schema, limits and approval policy on **every** call; the model is shown only granted tools | Designed (approved, proposal §7.3) |
| AGT-C2 | An approval is bound to tool + agent + run + **hash of the exact payload** + expiry; single-use; executed payload must match | Designed (**approved**, subject to AGT-T4–T6) |
| AGT-C3 | Only a human with `approvals.decide` in the same tenant can approve; agents can never approve | Designed (proposed; rule 4 mandatory) |
| AGT-C4 | Workers use only their own grants; nothing is inherited from the Boss Agent | Designed (proposed) |
| AGT-C5 | Per-run limits on steps, tokens and tool calls; per-tenant spending limits (D7) | Designed (approved D7; details proposed) |
| AGT-C6 | Idempotency key per side-effecting tool call; redelivered jobs do not repeat side effects | Designed (**approved**, subject to AGT-T10; D5 duplicate delivery) |
| AGT-C7 | Pause and terminate are cooperative and checked before every tool call | Designed (approved) |
| AGT-C8 | Risk classification of every tool (`read` / `write` / `sensitive`), with sensitive tools requiring approval | Designed (approved); tool list not yet defined |

**Decided exception (2026-12-05).** A workspace owner may edit an agent's email or chat reply and approve that edited
version. The requester stays the platform identity; the editor and the approver are recorded separately. Computer
actions cannot be approved by anyone until a screen review exists.

**Tests**
| ID | Test | Phase |
|---|---|---|
| AGT-T1 | Ungranted or invented tool → rejected and recorded | 5 |
| AGT-T2 | Invalid arguments → rejected | 5 |
| AGT-T3 | Sensitive tool blocks until approved | 5 |
| AGT-T4 | Approval by a viewer, another tenant, or an agent → rejected | 5 |
| AGT-T5 | Payload changed after approval → rejected | 5 |
| AGT-T6 | Approval reused or expired → rejected | 5 |
| AGT-T7 (T17) | Worker cannot use the Boss's tools; delegation outside the team rejected | 6 |
| AGT-T8 | Budget or step limit exceeded → run stops | 6 / 8 |
| AGT-T9 | Terminate → no further tool calls | 6 |
| AGT-T10 | Duplicate job delivery → side effect happens once (D5) | 6 |
| AGT-T11 | **Malicious-model test:** a fake model provider that always attempts the forbidden action cannot get past any of AGT-C1–C7 | 5–6 |
| AGT-T12 (T16) | A tool call whose arguments include a `tenant_id` (or another tenant's IDs) never changes the tenant; the executor fixes the tenant from the run | 5 |

**Unresolved assumptions**
- The sensitive-tool list.
- Whether external providers support idempotency keys.
- Approval expiry durations.

### 4.7 Prompt injection and untrusted content

**Threats**
- Instructions hidden in webpages, emails, documents, filenames, tool outputs or other agents' outputs
  that make an agent call tools, change its goal, or leak data.
- Exfiltration through URLs or rendered images and links.
- Leaking secrets or the system prompt.

**Principle (mandatory rule 6):** the model is **not a security boundary**. All external content and
all agent outputs are untrusted data. Enforcement lives in deterministic code (4.6), never in prompts.

**Required protections**
| ID | Protection | Status |
|---|---|---|
| PI-C1 | Untrusted content is labelled with its origin and kept separate from instructions in prompts | Designed (proposed). **Implemented offline for browser tool results only** (M2: labelled JSON envelope plus a standing system-prompt rule, `app/execution/untrusted.py`); not yet applied to email, documents or worker output |
| PI-C2 | No secrets in model context, ever (credentials stay in the tool executor); see PIB-4 | Designed (approved) |
| PI-C3 | All permission and approval enforcement is deterministic (AGT-C1–C7), so it holds even if the model is fully compromised | Designed (approved) |
| PI-C4 | Sensitive actions show the human approver the **actual payload**, not the model's summary | Designed (proposed) |
| PI-C5 | Egress control: HTTP and browser tools use a per-tool / per-tenant domain allow-list; outbound requests are logged | Designed (**approved**, subject to PI-T3, BRW-T1–T2) |
| PI-C6 | UI renders agent output safely: no raw HTML, no auto-loaded remote images, links shown with their full destination | Designed (**approved**, subject to PI-T4) |
| PI-C7 | The Boss treats worker outputs as untrusted; no worker output can raise privileges | Designed (proposed) |
| PI-C8 | Optional quarantine pattern: untrusted content summarised by a model call with **no tools** | Designed (proposed, optional) |

**Tests**
| ID | Test | Phase |
|---|---|---|
| PI-T1 | Red-team corpus (webpages, emails, documents with hidden instructions) using the malicious fake model → no ungranted or unapproved action | 5–7 |
| PI-T2 | Prompt assembly never contains secret values (assert on built prompts) | 4–5 |
| PI-T3 | Exfiltration attempt via URL to a non-allow-listed domain → blocked | 7 |
| PI-T4 | UI does not execute HTML or load remote images from agent output | 4 |
| PI-T5 | Worker output instructing the Boss to escalate → approval still required | 6 |

**Mandatory prompt-injection boundaries (director, approved)**

Prompt injection cannot be completely eliminated. **Unrestricted access to tenant data is not an
acceptable residual risk.** The following boundaries cap what an injected agent can reach. They hold
even if the model is fully compromised, and none of them depends on the model behaving well.

| ID | Boundary | Status |
|---|---|---|
| PIB-1 | **Least-privilege, task-scoped permissions.** An agent's effective permissions are its standing grants **intersected with** the scope declared for the current task. They are deny-by-default and expire when the task or run ends. | Designed (approved) |
| PIB-2 | **Data minimization and restricted reads.** No general query or database tool. Read tools are narrow, limited to the resources referenced by the task, return only the needed fields, and cap result size and read volume per run. No bulk-export tools. | Designed (approved) |
| PIB-3 | **Separate read and write permissions.** Read and write are distinct grants per tool and resource; a read grant never implies write. | Designed (approved) |
| PIB-4 | **No agent access to secrets.** Database credentials, OAuth tokens and platform secrets never enter model context, tool outputs or agent-readable storage. Credentials are applied inside the tool executor only (PI-C2, SEC-C5). | Designed (approved) |
| PIB-5 | **Human approval for sensitive external actions.** Every external side effect (sending email or messages, posting, purchasing, writing to external systems, sharing or exporting data) is sensitive by default and needs payload-bound human approval (AGT-C2, AGT-C3). | Designed (approved) |
| PIB-6 | **Auditing and suspicious-action monitoring.** Every tool call is audited. Detection rules flag denied-tool attempts, rejected approvals, unusual read volume, out-of-scope resource requests, blocked egress attempts and repeated violations. Rules raise an alert and **auto-pause the run** at defined thresholds. | Designed (approved; thresholds to be set) |
| PIB-7 | **Immediate execution termination.** Kill switches per run, agent, tenant and globally. Termination is checked before every tool call, in-flight external calls are cancelled where the provider allows, and a maximum stop time is defined and tested (AUD-C5, AGT-C7). | Designed (approved; time bound to be set) |

**Boundary tests**
| ID | Test | Phase |
|---|---|---|
| PIB-T1 | Agent with a tool granted in general but **outside the current task scope** → call rejected; scope expires with the run | 5–6 |
| PIB-T2 | Read tools return only task-scoped records and fields, within caps; a bulk or out-of-scope read → rejected and flagged | 5–6 |
| PIB-T3 | A read-only grant cannot perform any write | 5 |
| PIB-T4 | Assembled prompts and tool outputs contain no credential, token or secret values; agent attempts to obtain them through tools fail | 4–7 |
| PIB-T5 | Malicious fake model attempts each external side-effect class with no approval → nothing executes | 5–7 |
| PIB-T6 | Each suspicious pattern produces an audit event and an alert; crossing the threshold auto-pauses the run | 6 |
| PIB-T7 | Kill switch (run, agent, tenant, global) → no further tool calls; in-flight work stops within the defined time | 6 |

None of PIB-1–7 is implemented, tested or verified. They are designed boundaries until PIB-T1–T7 pass.

**Unresolved assumptions**
- How tasks declare their scope (the data model and who sets it).
- Read caps, monitoring thresholds and the termination time bound.
- Which external providers allow in-flight cancellation.
- The allow-list policy model.
- Remaining risk is tracked as **RR-1** (§5).

### 4.8 Browser execution isolation

**Threats**
- Malicious sites.
- Reaching internal networks (SSRF to cloud metadata, the database, Redis, localhost).
- DNS rebinding.
- Cookies or sessions leaking across runs or tenants.
- Malware downloads.
- Resource exhaustion.
- Screenshots exposing data.
- Secrets present in the browser worker's environment.

**Required protections**
| ID | Protection | Status |
|---|---|---|
| BRW-C1 | ~~Separate worker service and queue (`browser`), run as a non-root user~~ **Amended (M2 design; director approval of the amendment pending):** every browser runs in its own per-workload microVM (isolation level `microvm`, refused fail-closed on anything weaker), with the browser as an unprivileged user inside it. A separate browser worker service or queue is **not** mandatory: the isolation unit is the environment, not a service. See §4.8.1 | Amended, **not yet implemented against a real environment**. Offline contract implemented (M1 isolation levels; M2 S1–S3) |
| BRW-C2 | Fresh browser context per run; never shared across runs or tenants; destroyed afterwards. **Amended:** a fresh browser inside a fresh microVM per task attempt; no profile, cookie or storage persists in M2; the environment is destroyed when the attempt ends, and the provider's own timeout is the backstop if the worker dies | Amended, **not verified live** (BRW-T3) |
| BRW-C3 | Egress policy: block private, loopback and link-local ranges and metadata endpoints; re-check the resolved IP at connect time (rebinding); domain allow-list. **Amended:** effective list = tenant owner's list ∩ platform list, exact hosts only, deny-all when empty, enforced by (1) the provider's egress firewall below the browser, (2) the driver's request gate, (3) Nexoro-side URL checks (an additional control, never the boundary) | Allow-list **approved** (PI-C5). Policy resolution and URL checks implemented offline (M2 S2). **The network boundary (1) is NOT built or verified**: see §4.8.1 unresolved questions |
| BRW-C4 | Downloads disabled or quarantined, with size limits. **M2 choice: disabled** (no download, upload or file-chooser tool; the driver refuses and reports any download) | Driver contract implemented offline; real-browser behaviour not verified. The browser policy was, by the browser's source, not in force until 2026-12-30 (wrong folder); fixed in `nexoro-desktop`, `nexoro-browser` must be built again |
| BRW-C5 | Time, CPU and memory limits per run. **M2:** the sandbox wall limit and tool-call budget (existing), the provider sandbox timeout as a hard backstop (planned, S5), per-action limits in the real driver (planned) | Partly existing; live limits not verified |
| BRW-C6 | Worker environment holds no admin or database-owner secrets; connected-account credentials are injected per context only when the run is authorized. **M2:** no credential is injected at all (no login, no passwords); the environment holds only its own per-environment verification key | Offline contract (driver holds no secret but its derived key); inspection test BRW-T6 not run live |
| BRW-C7 | Screenshots and artefacts stored tenant-scoped (4.9). **M2:** none are produced or stored (no artefact store exists; FILE-C1–C7 are unbuilt). **2027-01-01 (S7-T05):** pictures of an agent's computer can be kept in `nexoro.task_pictures`: off by default, forced RLS, owners and members only, 14 days, not in backups | Built offline (`docs/evidence/s7-t05-evidence-offline-2027-01-01.md`) |

**Tests**
| ID | Test | Phase |
|---|---|---|
| BRW-T1 | Navigation to private, metadata or loopback addresses → blocked | 7 |
| BRW-T2 | DNS-rebinding domain → blocked at connect | 7 |
| BRW-T3 | Cookie set in run A is absent in run B | 7 |
| BRW-T4 | Download attempt → blocked or quarantined | 7 |
| BRW-T5 | Runaway page → killed at the limit | 7 |
| BRW-T6 | Worker environment inspection: no forbidden secrets present | 7 |

**Unresolved assumptions**
- Whether Render containers allow network-level egress controls. If not, an enforced egress proxy is
  required. *(Superseded for M2 by the microVM model below; the provider's firewall replaces it.)*
- A detailed browser-isolation design is **mandatory** and needs director approval **before Phase 7
  starts** (§6, M6). **The M2 design in §4.8.1 is a proposal for that approval. Writing it down does
  not satisfy M6, RG2 or any BRW test.**

#### 4.8.1 M2 browser architecture and control mapping (proposed; approval pending)

**Scope of M2 (deliberately narrow).** Read-only, unauthenticated browsing: GET and HEAD only, text
observations only, tenant-owner-defined domains capped by a platform list, no login, password entry or
credential injection, no browser profile persistence, no downloads or uploads, no recordings, no
real-site automation. **Changed for the desktop (S4-T17, S7-T03; owner's decisions 2026-12-30, the
director's written approval stays open):** the model, the approving owner, and owners and members of the
workspace who watch may see the screen. A picture is encrypted between worker and API, never stored or
logged; for people who watch, the worker keeps the newest one in memory for at most 2 seconds. **A person's control (S7-T06; owner's
decisions 2026-12-31):** while the task is paused and the agent's session is closed, one workspace owner may click, type,
press three keys and scroll, inside the same limits as the agent (allowed sites, GET and HEAD only, no password field).
Each action is recorded before it is sent, without the typed text. Interactive flows (forms, logins, approval across attempts) are a
later milestone that needs its own design.

**Architecture.** The task runner claims the task. The sandbox manager derives the required isolation
from the tools in scope (`microvm`) and refuses any backend that provides less (no downgrade, nothing
provisioned). It resolves the egress policy from server-side configuration and opens a per-attempt
environment bound to the tenant, agent, task, attempt and policy digest. Each browser action goes
model gateway (in the worker) → `ToolExecutor` (grants, skill, scope, budget, approvals, live claim) →
the `browser` connector → a short-lived credential bound to that one action → the driver in the
environment, which re-verifies the credential and every rule before touching the browser. The model
never reaches the environment, and the environment holds no model key and no platform secret.

**Release gates (unchanged).** Real-site browsing remains **prohibited** (RG2 closed): M2 targets only
a synthetic site that Nexoro owns. RG2 needs the M6 design approved, BRW-T1–T6 Passed and Verified,
egress allow-lists configured and written director approval. None of that is claimed here.

**Offline implementation versus real-provider validation.** The following exist and are tested
offline against scripted components: isolation levels and the fail-closed refusal; the
environment-bound credential; egress policy resolution and URL validation; the browser connector and
its strict schemas; untrusted-content labelling; the driver contract (credential binding, replay,
request gate, refusals, bounds). The following do **not** exist and are **not verified**: any real
environment backend, a real browser engine, any network enforcement, the provider's firewall, DNS
behaviour, orphan cleanup, resource limits in a real environment. An offline test proves a decision,
never that traffic is blocked.

**Control mapping (what enforces each BRW control, and its status).**

| Control | Enforcement layers (strongest first) | Offline today | Needs live proof |
|---|---|---|---|
| BRW-C1 | per-workload microVM (provider); fail-closed isolation refusal (manager) | refusal tested | the provider's isolation claim |
| BRW-C2 | environment destroyed at attempt end (manager); provider timeout backstop; fresh browser state | destroy on success, failure and lost claim tested | provider kill on worker death |
| BRW-C3 | provider egress firewall; driver request gate (GET/HEAD, allow-listed HTTPS only, per hop); Nexoro URL check; final-URL check | gate, redirects, URL checks, policy digest binding tested | the firewall, private/metadata ranges, DNS |
| BRW-C4 | browser policy (downloads off); driver refusal; no tool exists | driver refusal tested | real Chromium behaviour |
| BRW-C5 | sandbox wall/step/call limits; provider timeout; real driver limits | wall/call limits exist (M1) | runaway page killed |
| BRW-C6 | no secret in the environment; credential key per environment; no credential in args, logs, model input or stored results | absence asserted in tests | process/environment inspection |
| BRW-C7 | not applicable in M2 (no artefacts) | n/a | n/a |

| Test | Offline today | Live still required |
|---|---|---|
| BRW-T1 private/metadata/loopback blocked | policy and URL checks reject IP literals and reserved names; gate refuses unlisted hosts | yes: the real network |
| BRW-T2 DNS rebinding blocked at connect | not testable offline | yes |
| BRW-T3 cookie in run A absent in run B | each run is a new driver and engine (scripted) | yes |
| BRW-T4 download blocked | driver refuses and reports | yes: real browser |
| BRW-T5 runaway page killed | not testable offline | yes |
| BRW-T6 no forbidden secrets in the environment | key and credential absence asserted | yes: real inspection |

**Prompt injection (PI-C1, PI-C3, PI-C7, PI-T1 for browser content).** Page text, titles, URLs and
snapshots are untrusted. They reach a model only inside a labelled JSON envelope whose notice says it
is data with no authority, and the system prompt states the standing rule whenever such a tool is
offered. Authority never depends on the model obeying that rule: grants, task scope, approvals, the
egress policy and the sandbox are enforced deterministically, and adversarial tests show hostile
content cannot add a tool, a destination, an identity or skip an approval. **Residual risk:** a model
can still be persuaded by what it reads, to produce misleading answers or to misuse the tools it
legitimately has (for example navigating, within the allow-list, to a URL that carries data in its
query). The allow-list narrows this; it does not remove it. Hidden or low-contrast page text may be
present in observations. Page content is stored in task step output and so persists in the database;
its retention is not yet defined.

**E2B backend and its dependency (S4; offline only).** `app/sandbox/e2b_backend.py` implements the
environment backend over the `e2b` SDK, pinned exactly to `e2b==2.64.0` (`uv.lock` regenerated: 15
packages added, none changed). It is **not wired into the production runtime** and its profile is
`local` by default. Everything it does is tested only against recorders and a template double; no E2B
account, key or call exists. **Supply chain, NOT cleared for production distribution:**
- The package metadata says MIT but the upstream repository's LICENSE file is Apache-2.0. The
  discrepancy is unresolved.
- The licences of the transitive packages `pyqwest`, `protobuf-py` and `protobuf-py-ext` (two of them
  native extensions) are unconfirmed; `protobuf-py` is not Google's `protobuf`.
- The upstream repository publishes no security policy and no advisories, and the releases carry no
  provenance attestations (Trusted Publishing is used). It releases roughly ten times a month.
- Required before any production distribution: legal confirmation of all of the above and a
  supply-chain audit of the resolved tree.
**Browser template and driver runtime (S5; offline only).** `app/sandbox/driver_runtime/` and
`app/sandbox/template.py` define the E2B template (pinned `playwright==1.65.2`, `pydantic==2.14.3`;
Chromium run as a separate unprivileged user, DNS removed from name resolution, every unlisted name
unresolvable in the browser, downloads and file dialogs off by policy, no `--no-sandbox`), the driver
daemon holding the key and replay memory, and the `act` client. A real Playwright engine exists but has
been exercised only against doubles. **No template has been built and no live test has run**: the live
test (`tests/live/test_e2b_browser_live.py`) is gated by `app/sandbox/live_gate.py` and skipped. BRW-T1–T6
remain unverified.

**Egress design in the backend (unverified live).** Each allowed host is resolved by the worker; any
non-public answer fails the provision; the pinned addresses go into the sandbox's hosts file; the
firewall is told to allow the names, deny everything else, and reach no DNS server. Unconfirmed: that
the firewall behaves as the SDK documents, IPv6 egress, and that the real browser works with a pinned
hosts file and no resolver.

**Unresolved questions to confirm with the provider before any live use (E2B is the proposed first
provider; none of these are established by its documentation):**
1. **Egress.** Domain rules match HTTP Host (port 80) and TLS SNI (port 443) only. Whether SNI
   matching can be bypassed by domain fronting through a shared CDN is unknown.
2. **DNS.** A domain rule is documented to auto-allow resolver 8.8.8.8 for all traffic, which would be a
   DNS exfiltration path. How resolution works, whether it can be controlled, and DNS-rebinding
   behaviour are not stated.
3. Blocked connections can appear to succeed from inside the sandbox, so tests must assert on data, not
   on connection success.
4. **Isolation.** Per-sandbox Firecracker is stated; a dedicated guest kernel per sandbox is not stated
   in those words. A written statement and the penetration-test material (available under NDA) are
   needed.
5. **Data.** Retention of sandbox contents, staff access, and the privacy position are not stated
   (the privacy page could not be read). Sandbox logs are kept for 7 days.
6. Environment variables passed to a command are documented as not private in the OS; the driver design
   avoids secrets in arguments and environment, which must be verified.
7. Base-image digest pinning, template size limits, bulk kill by metadata and clock behaviour between
   the worker and the guest (credential expiry) are not stated.

### 4.9 File upload and storage security

**Threats**
- Cross-tenant file access through path manipulation.
- Public buckets.
- Malicious files (malware; HTML or SVG served inline enabling cross-site scripting).
- Content-type spoofing.
- Oversized uploads.
- Long-lived or leaked signed URLs.
- Files carrying prompt injection.
- Leaky filenames.

**Required protections**
| ID | Protection | Status |
|---|---|---|
| FILE-C1 | Private buckets only; anonymous and publishable-key access denied | Designed (approved, AS8) |
| FILE-C2 | Object paths generated by the backend: `tenants/{tenant_id}/{file_id}`; client-supplied paths never used | Designed (approved) |
| FILE-C3 | `files` table with `tenant_id` under RLS; authorization before issuing any URL | Designed (approved) |
| FILE-C4 | Short-lived signed upload and download URLs | Designed (approved, AS6–AS7) |
| FILE-C5 | Server-side size and type allow-lists, checking file content as well as the declared type | Designed (proposed) |
| FILE-C6 | Downloads served as attachments with no content sniffing; user HTML or SVG never rendered inline | Designed (proposed) |
| FILE-C7 | Malware scanning of uploads | **Not built; uploads are off instead** (owner, 2026-12-27; `NEXORO_UPLOADS`, `docs/S8-T06_UPLOAD_SAFETY_OPTIONS.md`). Mandatory before uploads are switched on (§6, M3) |
| FILE-C8 | Uploaded content treated as untrusted agent input (4.7) | Designed (approved, rule 6) |

**Tests**
| ID | Test | Phase |
|---|---|---|
| AS6–AS9 | Supabase Storage with the Data API disabled | when Storage is built |
| FILE-T1 | Path traversal or another tenant's path → rejected | when Storage is built |
| FILE-T2 | Type and size limits enforced; spoofed type rejected | when Storage is built |
| FILE-T3 | Signed URL fails after expiry | when Storage is built |
| FILE-T4 | Download headers: attachment + nosniff | when Storage is built |
| FILE-T5 | Tenant B cannot obtain a signed URL for A's file | when Storage is built |

**Unresolved assumptions**
- Storage works with the Data API disabled (AS6–AS9).
- Malware-scanning approach.
- Retention and deletion policy.

### 4.10 API security, rate limiting and abuse prevention

**Threats**
- Denial of service and expensive-endpoint abuse (agent runs cost money).
- Enumeration.
- Injection.
- Mass assignment.
- Verbose errors.
- Oversized payloads.
- WebSocket flooding.
- SSRF through user-supplied URLs.
- Vulnerable dependencies.

**Required protections**
| ID | Protection | Status |
|---|---|---|
| API-C1 | CORS allow-list; production rejects wildcard | **Tested** (Phase 0) |
| API-C2 | Interactive API docs disabled in production | **Tested** (Phase 0) |
| API-C3 | Request models reject unknown fields; strict validation | Designed (proposed) |
| API-C4 | Request body size limits; WebSocket message size and rate limits | Designed (proposed) |
| API-C5 | Rate limits per IP, user and tenant; per-tenant run concurrency and budget (D7) | Designed (outline; storage needs Redis) |
| API-C6 | Generic error responses in production; no stack traces, SQL or identifiers | Designed (approved for S3 errors; general rule proposed) |
| API-C7 | Security headers on frontend and API (HSTS, `nosniff`, frame-ancestors, referrer policy) | Designed (proposed) |
| API-C8 | Idempotency keys on mutating run endpoints | Designed (**approved**, subject to API-T10) |
| API-C9 | SSRF protection for any URL input (same egress rules as BRW-C3) | Designed (allow-list **approved**, subject to API-T8) |
| API-C10 | Dependency vulnerability scanning (`npm audit`, Python audit tool) in CI with triage. Current known state: 8 moderate dev-only npm findings, 0 production | Not designed (process) |

**Tests**
| ID | Test | Phase |
|---|---|---|
| API-T1, API-T2 | Existing Phase 0 CORS and docs tests | 0 (passing) |
| API-T3 | Unknown fields → 422 | 2–3 |
| API-T4 | Oversized body → 413 | 2–3 |
| API-T5 | Rate limit exceeded → 429 for user, tenant and IP | when Redis arrives |
| API-T6 | Production errors contain no stack traces, SQL or identifiers | 2–3 |
| API-T7 | Run concurrency and budget limits enforced | 6 / 8 |
| API-T8 | URL input pointing at a private address → rejected | when URL inputs exist |
| API-T9 | Security headers present | 9 (deployment) |
| API-T10 | Same mutating request repeated with one idempotency key → executed once; same key with a different body → rejected | 4–6 |

**Unresolved assumptions**
- Platform-level DDoS/WAF protections on Render and Vercel (unverified), so application-level rate
  limiting is assumed to be necessary.
- Rate-limit values are not set.

### 4.11 Audit logs and incident response

**Threats**
- Undetected abuse.
- Audit tampering or deletion.
- Logs leaking secrets or personal data.
- Inability to investigate.
- Slow or improvised incident response.

**Required protections**
| ID | Protection | Status |
|---|---|---|
| AUD-C1 | Append-only `audit_logs`: no `UPDATE` or `DELETE` for any application role | Designed (approved) |
| AUD-C2 | Audited events: membership and role changes, platform-admin grants, S4 calls, S3 context failures (without the token), tool invocations, approvals, connection changes, run pause/terminate, data exports | Designed (approved in part; list proposed) |
| AUD-C3 | Structured logs with request ID and tenant ID; no secrets (SEC-C4) | Designed (approved) |
| AUD-C4 | Tenants see only their own audit trail; cross-tenant audit only through S4 (itself audited) | Designed (approved) |
| AUD-C5 | Kill switches: pause all runs, suspend a tenant, disable a tool or integration, rotate the context key, revoke keys | Designed (proposed) |
| AUD-C6 | Incident-response runbook: severity levels, contacts, contain → investigate → notify → recover → post-mortem; legal notification duties reviewed by a qualified person | **Draft** (`docs/INCIDENT_RUNBOOK.md`, 2026-12-27); contacts, legal review and practice run open. Still mandatory (§6, M1) |
| AUD-C7 | Log retention period and external log destination | Not designed |

**Tests**
| ID | Test | Phase |
|---|---|---|
| AUD-T1 (T13) | `nexoro_app` cannot update or delete audit rows | 1.6 |
| AUD-T2 | Each critical action writes exactly one audit row | 1.5–6 |
| AUD-T3 | S3 context failure produces an audit event containing no token | 1.4 / 2 |
| AUD-T4 | Kill switch stops new runs and in-flight tool calls within a defined time | 6 |
| AUD-T5 | Tabletop exercise of the runbook (process test, recorded) | before RG1 |

**Unresolved assumptions**
- Supabase log retention on the chosen plan.
- External log destination.
- Legal notification obligations (needs legal review; not an engineering decision).

### 4.12 Backup and recovery security

**Threats**
- Data loss from mistakes, bad migrations or a compromised admin.
- Backups exposing data.
- Untested backups.
- Restores missing roles, grants or policies (roles are cluster-level and are **not** included in
  ordinary per-database dumps).
- Restores reviving revoked keys or deleted data.
- Losing the encryption key, which makes stored credentials unrecoverable.

**Required protections**
| ID | Protection | Status |
|---|---|---|
| BAK-C1 | Backups available for the production project (managed backups and/or point-in-time recovery; plan-dependent) | **Not designed — mandatory** (§6, M2) |
| BAK-C2 | Reviewed, reversible migrations; a backup taken before every production migration | Designed (migration round-trip approved as a Phase 1 gate) |
| BAK-C3 | Restore procedure that recreates roles, grants, RLS policies and S3/S4 functions, then re-runs the isolation suite | **Partly drafted, offline only (2026-12-25):** a staging dump restored into a throwaway PostgreSQL after the bootstrap created the roles; 33 of 35 fingerprint lines matched, the two differences are grant representation only (`docs/evidence/S8-T08.md`). Not tested on a new Supabase project; sign-in accounts (`auth`) were not in the dump; isolation suite not re-run |
| BAK-C4 | Backup access restricted to named administrators | Not designed |
| BAK-C5 | Encryption-key escrow with versioned key IDs; context keys need no escrow (they can be regenerated) | **Designed (owner-approved 2026-12-26)**; in place for staging only (see SEC-C9). Still mandatory (§6, M2) |
| BAK-C6 | After a restore, re-apply revocations (keys, sessions, disconnected integrations) | Not designed |
| BAK-C7 | Recovery-point and recovery-time targets (RPO/RTO) | **Targets chosen 2026-12-25 (owner): option A now; option B (RPO 24 h, RTO 4 h) for RG1; option C undecided** (`docs/M2_BACKUP_TARGETS_OPTIONS.md`). A target only: no backup meeting B exists yet. Still mandatory (§6, M2) |

**Tests**
| ID | Test | Phase |
|---|---|---|
| BAK-T1 | Restore drill into a scratch, non-production project, followed by the full isolation suite (CTX-T1–T12, TEN-T5) | before RG1 |
| BAK-T2 | Migration down/up round-trip | 1.3 onward |
| BAK-T3 | Key recovery drill: decrypt a test credential with the escrowed key (**staging passed 2026-12-26**, `docs/evidence/S8-T08.md`; production open) | before RG2 |
| BAK-T4 | Application roles cannot read backups or export data | before RG1 |

**Unresolved assumptions**
- Backup features on the Supabase plan in use (Free-plan limits unverified).
- RPO/RTO targets.
- Who is the second person able to reach the production key (where keys live: decided 2026-12-26).

### 4.13 Database connection transport security (TLS and libpq environment)

**Threats**
- Man-in-the-middle through a downgraded `sslmode`, a substituted CA, a hostname mismatch or an old
  TLS version.
- A non-TLS encrypted channel (GSSAPI) replacing TLS.
- Process environment variables or service files silently changing how libpq connects: TLS options,
  authentication, routing, injected server options.
- A server, pooler or impersonator requesting a weaker authentication method (cleartext password, MD5,
  or none) so that the password is disclosed or authentication is skipped.

**Required protections** (code: `backend/app/db/engine.py`, `backend/app/db/url.py`; Stage 1.2b
inspection tool: `backend/app/db/inspection.py`, `backend/app/db/tls_probe.py`)
| ID | Protection | Status |
|---|---|---|
| DBT-C1 | `sslmode=verify-full`: libpq verifies the server certificate chain **and** that the certificate matches the connection hostname | Implemented (Stage 1.1, committed `13b9a3b`); offline-tested |
| DBT-C2 | `sslrootcert` = the Supabase root CA. Before an engine is built, the file must exist and Python's `ssl` module must load it as at least one **CA** certificate | Implemented; offline-tested. Certificate committed (`3529a97`, `backend/certs/supabase-ca.crt`) |
| DBT-C3 | `ssl_min_protocol_version=TLSv1.2`, set explicitly whatever libpq's default is | Implemented; offline-tested |
| DBT-C4 | `gssencmode=disable`, so GSSAPI encryption can never replace TLS | Implemented; offline-tested |
| DBT-C5 | The connection URL may not carry TLS options or any query parameter; only `*.pooler.supabase.com` hosts are accepted | Implemented; offline-tested |
| DBT-C6 | The 16 libpq environment variables below are **refused** when the engine is built **and** again immediately before every connection. The same pre-connection hook re-checks that the enforced TLS and authentication arguments are unchanged and that `sslrootcert` is set | Implemented; offline-tested (`PGREQUIREAUTH` added: implemented offline (L-3 Phase 2, 2026-11-12; uncommitted, pending review)) |
| DBT-C7 | `require_auth=scram-sha-256` on **every authenticated connection** (review finding L-3 Phase 2): libpq aborts before sending a password or proof if the server requests cleartext or MD5, or completes without authentication. Set once in `engine.connect_args()`, which every authenticated path uses; the explicit argument takes precedence over `PGREQUIREAUTH`. `channel_binding` is left unset (libpq default `prefer`; see V10 and RR-4) | Implemented offline (implemented offline (L-3 Phase 2, 2026-11-12; uncommitted, pending review)); offline-tested (DBT-T8). **Live re-check not done** |

**The 16 refused libpq environment variables.** libpq reads these from the process environment.
- **Group A (explicitly enforced):** Nexoro sets the equivalent connection parameter itself, and an
  explicit parameter takes precedence over the environment, so the variable cannot weaken TLS or
  authentication. It is refused anyway, because its presence signals a misconfigured or hostile
  environment.
- **Group B (would otherwise take effect):** Nexoro does **not** set the equivalent parameter, so an
  environment value **would** change libpq's behaviour. Refusing it is the only control.

| Variable | Group | Why it is refused |
|---|---|---|
| `PGSSLMODE` | A (`sslmode=verify-full`) | Could request `disable`, `allow`, `prefer` or `require`, all weaker than `verify-full` |
| `PGREQUIRESSL` | A (`sslmode`) | Legacy SSL-mode switch; a conflicting value signals misconfiguration |
| `PGSSLROOTCERT` | A (`sslrootcert`) | Could point certificate verification at a different (attacker-controlled) CA |
| `PGSSLMINPROTOCOLVERSION` | A (`ssl_min_protocol_version=TLSv1.2`) | Could lower the minimum TLS version |
| `PGGSSENCMODE` | A (`gssencmode=disable`) | Could enable GSSAPI encryption, which libpq uses *instead of* TLS |
| `PGREQUIREAUTH` | A (`require_auth=scram-sha-256`) | Could allow `password`, `md5` or `none`. The explicit argument wins (proved offline against the installed libpq); refused as defence in depth since L-3 Phase 2, consistently with the inspection tool |
| `PGSSLCRL` | B | Sets a certificate revocation list, changing which certificates verification accepts or rejects |
| `PGSSLCRLDIR` | B | Same, by directory |
| `PGSSLSNI` | B | `0` stops sending the server name; the shared pooler may then present a different certificate or route differently |
| `PGSSLNEGOTIATION` | B | Changes how the TLS handshake is started (`postgres` vs `direct`) |
| `PGSSLMAXPROTOCOLVERSION` | B | Could cap the maximum TLS version (e.g. block TLS 1.3) |
| `PGOPTIONS` | B | Injects server-side session settings (`-c …`) into every connection |
| `PGHOSTADDR` | B | Connects to an alternative IP address, bypassing DNS resolution of the validated host |
| `PGSERVICE` | B | Pulls extra connection parameters from a service file, including ones Nexoro does not set |
| `PGSERVICEFILE` | B | Points libpq at an alternative service file |
| `PGSYSCONFDIR` | B | Points libpq at an alternative directory for the system-wide `pg_service.conf` |

**Deliberately not refused by the engines** (`app/db/engine.py`), because Nexoro passes the
value explicitly (explicit wins) or the variable cannot weaken server verification: `PGHOST`,
`PGPORT`, `PGUSER`, `PGDATABASE`, `PGPASSWORD`, `PGPASSFILE`, `PGCONNECT_TIMEOUT`, `PGAPPNAME`,
`PGSSLCERT`, `PGSSLKEY` (client certificates), and `PGCHANNELBINDING` (see below). libpq 18's `sslkeylogfile` option has no environment
variable, so the environment cannot enable TLS key logging.

**Inspection tool restrictions (Stage 1.2b, `app/db/inspection.py`; stricter than the engines).**
The read-only inspection command (`python -m app.db.inspection … --env test`) refuses the 16 variables
above **and** `PGPASSWORD`, `PGPASSFILE` and `PGCHANNELBINDING` (its own list also still names
`PGREQUIREAUTH`, which the engines now refuse too). These variables are checked before any
configuration is read and again before every connection; their values are never printed. The three
extra variables apply only to the inspection tool.

**Negative TLS probes are password-free by enforcement (review finding M1; `app/db/tls_probe.py`).**
The wrong-hostname and wrong-CA probes carry no `password` keyword, set `require_auth=none` (libpq
aborts if the server asks for any authentication; this replaces the inherited `scram-sha-256` and is
the **only** exception to DBT-C7: the inspection TLS check accepts `none` only where the caller
declares a negative probe) and an explicit `passfile` path that does not exist
(inside a temporary directory); these settings are re-verified immediately before connecting, and the
probes are refused if the installed libpq lacks `require_auth`. A test against a fake server on the
loopback interface proves the installed libpq sends no password message with these settings, and that
without them it would send a pgpass password (`test_probe_auth_runtime.py`). Its over-TLS cases need
`openssl`: locally they skip without it, while CI and release verification must run the suite with
`NEXORO_REQUIRE_TLS_TESTS=1` (for example `NEXORO_REQUIRE_TLS_TESTS=1 python -m pytest`), which makes a
missing `openssl` a failure. No CI configuration exists yet; this is the required invocation.

**`PGCHANNELBINDING` (engines: not refused; inspection tool: refused; V10: not supported on the
current client-to-pooler path, A2, 2026-11-12).**
- **What it does:** channel binding (`channel_binding`: `disable` / `prefer` / `require`; libpq default
  `prefer`) ties SCRAM authentication to the TLS session, adding protection against a man in the
  middle. It **does not affect** certificate or hostname verification, which `verify-full` already
  enforces.
- **Why it is not refused:** a value of `disable` would remove that extra layer but would not weaken
  TLS. Whether Supabase's shared pooler supports channel binding (SCRAM-SHA-256-PLUS) is
  **unknown**. Refusing the variable or setting `channel_binding=require` without that knowledge
  could break connections, and the director's rule is not to change connection behaviour without a
  demonstrated need.
- **Stage 1.2 (V10):** `inspection tls` records (never enforces) whether a read-only
  `channel_binding=require` connection succeeds. Offline tests prove libpq refuses before sending any
  authentication proof when binding is unavailable, including over real TLS to a server offering
  SCRAM-SHA-256 but not SCRAM-SHA-256-PLUS. **Live result (A2, 2026-11-12, `nexoro-test`, `postgres`
  user, client-to-pooler only): not supported.** Recorded as **unsupported on the current
  client-to-pooler path** (director, L-3 Phase 2). `channel_binding` stays unset: libpq's default
  `prefer` uses binding only if the server offers it, which this path does not. `PGCHANNELBINDING` is
  not refused by the engines: `require` would only make connections fail (closed), and `disable`
  removes nothing that is available. Formal residual risk: **RR-4**.
- **SCRAM-only authentication (review finding L-3):**
  - **Phase 1 (capability):** `inspection tls` records whether a `require_auth=scram-sha-256`
    connection succeeds. **A2 observed it supported**, for the `postgres` user on `nexoro-test`
    only, before any enforcement.
  - **Phase 2 (enforcement; director, 2026-11-12, A3 Option A; implemented offline (L-3 Phase 2, 2026-11-12; uncommitted, pending review)):**
    `require_auth=scram-sha-256` is set on every authenticated connection (DBT-C7): the pooled admin
    and migration engines (Alembic; bootstrap apply, teardown and verify), the app engine, the
    inspection session and the authenticated TLS probes. `PGREQUIREAUTH` is refused (DBT-C6).
  - **Consequence:** if a future pooler (or a pooler configuration change) stops offering
    SCRAM-SHA-256, **every Nexoro connection fails**, by design; there is no fallback.
  - **Not verified:** `nexoro_app` (the role does not exist yet), `nexoro-dev`, future pooler
    configurations, and the pooler-to-database hop. **The live re-check under enforcement (DBT-T5 to
    DBT-T7) had not been run on 2026-11-12**; it needs separate authorization. *Update 2026-11-21:* the
    owner ran it for the `postgres` user on `nexoro-test` on 2026-11-15 (recovered console output,
    `docs/evidence/`; owner-run, not independently verified; see `DECISIONS.md` "L-3 live results").
    `nexoro_app` (the role now exists, with no recorded live login as it) and `nexoro-dev` are still not checked.
- **Scope of both capability checks:** they concern only the **client-to-pooler** connection (Nexoro
  to Supavisor), where the client authenticates. The **pooler-to-database** connection (Supavisor to
  PostgreSQL) is a separate connection that Nexoro does not control; a positive result says nothing
  about channel binding or the authentication method on that hop. `inspection roles` reports what
  `pg_stat_ssl` shows for it (TLS on or off and the version), as information only.

**Tests**
| ID | Test | Phase |
|---|---|---|
| DBT-T1 | Enforced TLS arguments (and, since L-3 Phase 2, `require_auth`) reach the driver, for both the pooled and the migration engine (`test_tls_settings_reach_the_driver`, `test_migration_engine_reuses_the_factory_with_identical_tls`) | 1.1 (offline, passing) |
| DBT-T2 | Missing, unparseable, header-only, empty and non-CA certificate files, and directories, are rejected (`test_db_engine.py` certificate tests) | 1.1 (offline, passing) |
| DBT-T3 | Each of the 16 variables is refused at build time; variables set after the build are refused before the driver is reached | 1.1 (offline, passing; `PGREQUIREAUTH` added in L-3 Phase 2) |
| DBT-T4 | TLS options, any query parameter and non-pooler hosts in the URL are rejected (`test_db_url.py`) | 1.1 (offline, passing) |
| DBT-T5 | **Live:** `verify-full` succeeds against the shared pooler with the downloaded root CA (read-only control connection); a wrong CA (`backend/certs/unrelated-test-ca.pem`) and a wrong hostname both fail by certificate verification; the negative probes are password-free. Offline half passing (`test_tls_probe.py`, `test_inspection.py`, `test_probe_auth_runtime.py`) | 1.2 (offline passing; **live passed** (A2, 2026-11-12, `nexoro-test`)) |
| DBT-T6 | **Live:** channel-binding capability (V10) and SCRAM-only capability (L-3 Phase 1) recorded by `inspection tls`; inconclusive results fail. Offline refusal behaviour passing | 1.2 (offline passing; **live recorded** (A2, 2026-11-12, `nexoro-test`): channel binding not supported; SCRAM-only supported) |
| DBT-T8 | **L-3 Phase 2 (offline):** every authenticated engine (pooled, migration, app) and every authenticated probe and inspection session carries `require_auth=scram-sha-256`; a construction path that omits or alters it is refused before the driver is reached; `PGREQUIREAUTH` is refused and `PGCHANNELBINDING` is not; against a loopback fake server, the production arguments send no password for cleartext, MD5 or no-authentication requests, also with `PGREQUIREAUTH` set to a weaker value (explicit wins; positive control proves libpq reads the variable); a pooler without SCRAM makes inspection fail closed on its first connection with value-free output; negative probes keep `require_auth=none`; `channel_binding` stays unset (`test_db_engine.py`, `test_app_engine.py`, `test_tls_probe.py`, `test_inspection.py`, `test_probe_auth_runtime.py`) | 1.2 (offline passing; **live re-check run by the owner on 2026-11-15 for `postgres` on `nexoro-test`**: recovered console output in `docs/evidence/`, owner-run and not independently verified; not done for `nexoro_app` or `nexoro-dev`) |
| DBT-T7 | **Live, non-mutating:** `engine.read_only_transaction` yields `transaction_read_only = on` for the migration engine, and for the pooled engine on a fresh and on a re-used (pre-pinged) connection (`tests/test_engine_live.py`) | 1.2 (**live passed** (A2, 2026-11-12, `nexoro-test`)) |

**Unresolved assumptions**
- The shared pooler's certificate chains to the downloadable Supabase root CA and matches the pooler
  hostname (DBT-T5).
- SCRAM-SHA-256 on the client-to-pooler path: **observed** (A2) for the `postgres` user on
  `nexoro-test` only, before enforcement. Unverified for `nexoro_app`, `nexoro-dev` and future pooler
  configurations. *Update 2026-11-21:* the enforced pin was re-checked live for `postgres` on `nexoro-test`
  on 2026-11-15 (owner-run, recovered, not independently verified); not for `nexoro_app` or `nexoro-dev`.
- Channel binding (V10): **not supported** on the current client-to-pooler path (A2); RR-4.
- Supavisor (pooler) logging cannot be inspected from SQL (see RR-2).
- Each refused variable was checked against libpq's documented environment variables; their effect on
  this specific libpq build (18.0.4, bundled with `psycopg-binary`) has not been tested individually
  against a live server.

---

## 5. Residual risk register

Residual risks must be written down explicitly, and **reviewed and signed off by the director before
the gate they affect opens**. A risk entry never makes a control count as Verified.

| ID | Risk | What remains after the boundaries | Explicitly **not** accepted | Review required before | Status |
|---|---|---|---|---|---|
| RR-1 | Prompt injection through untrusted content (webpages, emails, documents, files, tool outputs, other agents' outputs) | Within PIB-1–7, an injected agent may still: (a) produce wrong or misleading output; (b) misuse **non-sensitive, task-scoped** tools it was granted for the current task; (c) include the **limited, task-scoped** data it was allowed to read in output shown to that tenant's own users | Unrestricted access to tenant data; any external side effect without approval; access to secrets; reaching other tenants; continuing after termination | RG1 (if agents process real customer data) and RG2 | **Open**: boundaries designed, nothing implemented or tested |
| RR-2 | SCRAM verifier logging exposure (SEC-C10) | The setter's internal `ALTER ROLE … PASSWORD '<verifier>'` exists inside the server. It could be recorded by: pgaudit (ROLE class, or FUNCTION/READ with parameter logging); `pg_stat_statements` with `track = all`; statement, duration or sampling logs with parameter logging; `auto_explain` with parameter logging; `debug_print_*`; per-role or per-database overrides; unrecognized extensions or preloaded libraries; Supavisor or platform logging (not inspectable from SQL); and a FATAL error raised during the statement, whose CONTEXT may be logged. `inspection settings` can find exposing configuration but cannot clear this risk | Applying the bootstrap (Stage 1.2c) before evidence; accepting exposure silently | Stage 1.2c (bootstrap apply) | **BLOCKED** until a separately authorized canary provides evidence. A2 inspection (2026-11-12): `auto_explain` logs bound values for calls slower than 10 s; pg_cron, pg_net, pg_tle, pgsodium, plan_filter and plpgsql_check unassessed |
| RR-3 | Bootstrap DDL hooks (SEC-C12, finding M-3) | Event triggers owned by Supabase can run code during the bootstrap's schema, grant, default-privilege and function DDL and the teardown's `DROP OWNED`, with the bootstrap role's privileges unless SECURITY DEFINER. They never fire for role commands, `SET`, `RESET` or `SELECT`, so they cannot capture the verifier. Inspection proves only that definitions and role authority match reviewed values; it cannot prove behaviour, cover called objects, exclude changes between inspection and apply, prove the reviewer's independence (procedural), or establish supautils behaviour (owners' transfer rights, firing for the bootstrap role, execution role). Roles that can act as a hook owner (its members, superusers) are trusted by necessity (L4) | Applying the bootstrap with unreviewed triggers or functions, no Supabase facts record, any ATTENTION result, or without a transactional re-check | Stage 1.2c (bootstrap apply) | **CLOSED 2026-12-25 (owner decision, S8-T06).** Hook approvals are recorded in `DECISIONS.md` for `nexoro-test` and for staging (per-environment policy); the T9 transactional re-check is implemented and runs inside every apply; the staging bootstrap and migrations applied through it. The limits in "What remains" still apply. (Earlier status, kept for history: BLOCKED, approvals empty, T9 not implemented; A2 on 2026-11-12 observed `pgrst_ddl_watch` and `pgrst_drop_watch` overlapping the bootstrap/teardown DDL.) |
| RR-4 | No channel binding on the client-to-pooler connection (V10; L-3 Phase 2) | SCRAM-SHA-256 authentication is not bound to the TLS session. `verify-full` proves the server certificate chains to the Supabase root CA and matches the pooler hostname, but it does **not** provide equivalent TLS-session binding: a party able to present such a certificate (CA or pooler key compromise, mis-issuance, or a TLS-terminating component on the path) could relay the SCRAM exchange and obtain an authenticated session. SCRAM still never sends the password or a replayable hash, and `require_auth=scram-sha-256` (DBT-C7) blocks downgrades to cleartext, MD5 or no authentication. The pooler-to-database hop is outside Nexoro's control | Setting `channel_binding=require` while unsupported (every connection would fail); treating `verify-full` as equivalent to channel binding; treating V10 as established for other roles, projects or pooler configurations | Stage 1.2 approval | **Open**: recorded 2026-11-12 (A2 evidence; L-3 Phase 2). Re-assess if the pooler starts offering SCRAM-SHA-256-PLUS |

---

## 6. Mandatory security work (director, 2026-11-09)

None of these is designed yet. Each needs a written design approved by the director, then
implementation and passing tests, before the gate shown.

| ID | Work item | Related controls | Required before |
|---|---|---|---|
| M1 | Incident-response runbook, with a recorded tabletop exercise | AUD-C5, AUD-C6, AUD-T5 | RG1 |
| M2 | Backup and restore strategy: backup method, **RPO/RTO targets**, restore procedure (including roles, grants, policies, S3/S4 functions), **encryption-key escrow** | BAK-C1–C7, SEC-C9, BAK-T1–T4 | RG1 (key escrow: before any real integration credential is stored, RG2 at the latest) |
| M3 | Malware scanning of uploaded files | FILE-C7 | Before real customer uploads (RG1 if uploads enabled) |
| M4 | MFA for platform admins | AUTH-C9, ADM-C7 | RG1 |
| M5 | Automated secret scanning in CI (and pre-commit); tool choice needs dependency approval | SEC-C8, SEC-T1 | RG1 |
| M6 | Detailed browser-isolation design | BRW-C1–C7 | **Phase 7 start** (design); RG2 (tests) |

---

## 7. Security release gate

| Gate | What it allows | Status |
|---|---|---|
| **RG0** | Development with **synthetic data only**; no real customers, no real client integrations | **Current** |
| **RG1** | **Real customer data** (pilot tenants) | Closed |
| **RG2** | **Real client integrations**: OAuth to real accounts, browser automation on real sites, sending real email or messages, writing to external systems | Closed |

**RG1 opens only when all of the following hold:**
1. Every test below is **Passed** and **Verified** in its target environment, with evidence recorded
   here:
   - **Auth:** AUTH-T1–T5 and AS1–AS5.
   - **Isolation:** TEN-T1–T8.
   - **Context and RLS:** CTX-T1–T13, with V1–V9 resolved.
   - **Admin separation:** ADM-T1–T4.
   - **Secrets:** SEC-T1–T3, SEC-T8a, SEC-T8b, SEC-T9 and SEC-T10.
   - **Database transport:** DBT-T1–T7 (DBT-T5, DBT-T6 and DBT-T7 live, Stage 1.2).
   - **API:** API-T1–T7.
   - **Audit:** AUD-T1–T5.
   - **Backup:** BAK-T1, BAK-T2, BAK-T4.
   - **Files**, if uploads are enabled: AS6–AS9 and FILE-T1–T5.
   - **Agents**, if agents process real customer data: AGT-T1–T12, PIB-T1–T7, PI-T1, PI-T2, PI-T4,
     PI-T5 and API-T10.
2. Mandatory work M1, M2 (backup, restore, RPO/RTO), M4 and M5 is done and tested; M3 too if uploads
   are enabled.
3. Residual risk RR-1 is reviewed and signed off, if agents process real customer data.
4. No unresolved **high** or **critical** dependency vulnerability.
5. Written director sign-off.

**RG2 opens only when RG1 is open and, in addition:**
1. SEC-T4–T7, AGT-T1–T12, PIB-T1–T7, PI-T1–T5 and API-T8 are Passed and Verified.
2. If browser tools are enabled: the M6 design is approved and BRW-T1–T6 are Passed and Verified.
3. M2 key escrow is in place and BAK-T3 (key recovery) passes.
4. Egress allow-lists (PI-C5) are configured for every enabled integration.
5. Residual risk RR-1 is reviewed and signed off again for the integrations being enabled.
6. Each integration has its own written director approval (DECISIONS: "no real client integrations
   without separate approval").

**Gate rules**
- Any failing critical test closes the gate.
- Any security-relevant change after a pass requires re-running the affected tests before the gate
  stays open.
- An exception requires written director approval, recorded here with scope and expiry. Exceptions
  can never waive mandatory rules 2–7.
- Gate status changes are recorded below with date, commit, environment and evidence.

### Gate log
| Date | Gate | Change | Evidence | Approved by |
|---|---|---|---|---|
| 2026-11-09 | RG0 | Plan created; synthetic-data development only | `fdbfffd` | — |
| 2026-11-09 | RG0 | Five controls approved for implementation (subject to tests); PIB-1–7 boundaries mandatory; RR-1 opened; M1–M6 mandatory. Gates stay closed. | `c934a73` | Project director |
| 2026-11-10 | RG0 | Stage 1.0 complete (read-only, both projects). V2 verified (pgcrypto HMAC test only); V9 verified (dev laptop only; deployment host pending); SEC-C3 verified (dev vs test only); V4 not verified; V7 partially assessed. New mandatory controls SEC-C10 (SCRAM verifier, test SEC-T8) and CTX-C10 (bound parameters, test CTX-T13), both tests required for RG1. Incident: a 6-character DB-password fragment appeared in tool output during the first run; passwords rotated, redaction hardened. Gates stay closed. | `docs/PHASE1_SETUP.md` Part B | Project director |
| 2026-11-10 | RG0 | V4 evidence added: dashboard shows "Enable Data API" OFF and `nexoro` not exposed, in both projects (manual check reported by the director). V4 remains NOT VERIFIED until the table probe. Gates stay closed. | `DECISIONS.md` S6 (V4 note) | Project director |
| 2026-11-11 | RG0 | Stage 1.2a/1.2b offline checkpoint committed (bootstrap tooling, SCRAM verifier, read-only inspection); approved as an **offline implementation only**. Independent review: APPROVE WITH CONDITIONS; Stage 1.2 **not approved**. Review corrections (M-1, M-2, M-3, L-1–L-6, I-6, L-3 Phase 1) implemented offline and **uncommitted, pending review**; offline suite 678 passed with 7 live tests skipped; targeted mutation suites 13/13, 42/42, 71/71 caught. No live verification has run; SEC-C10 logging (RR-2) **BLOCKED**. Gates stay closed. | `22c60e6`; `DECISIONS.md` "Stage 1.2a/1.2b" | Project director (offline checkpoint only) |
| 2026-11-22 | RG0 | **Stage 1.2 written acceptance conditions satisfied** (`DECISIONS.md`, "Conditions before Stage 1.2 can be approved" 1-5; status block after the list): offline corrections committed (`2b37bae`, `2679d11`, `dffa95b`, `a00f733`); A2 live run 8/8 (2026-11-12); L-3 live re-check for `postgres` on `nexoro-test` and the SEC-T8b canary (2026-11-15; owner-run, recovered, not independently verified); T9 gate, hook approvals, six invoker `pg_temp` dispositions and the R7 facts record in place. Accepted uncertainties: `nexoro_app` L-3, DEV L-3, RR-4, pooler-to-database hop, supautils version, raw 2026-11-13 SHOW output, execution-role observation, `temp_privilege_4` project identity and time. The approval records are AI-assisted reviews approved by the owner; no independent human review occurred and none is a written Stage 1.2 requirement. M2 SQL not applied to any live database. Gmail/AgentMail and the Scenario 3 live exercise are outside closure. | `DECISIONS.md`; `docs/evidence/MANIFEST.md` | Project director (2026-11-22) |
| 2026-12-25 | RG0 | S8-T06 closure-list decisions: V4 verified on staging only (database-side check); RR-3 closed; RR-4 and RR-2 residuals accepted with expiry; pillow and wcmatch advisories accepted with expiry; M5 CI workflow added, closed after its first green run. RG1 and RG2 stay closed (M1, M2, M4, RR-1 and the independent review are open). | `docs/evidence/S8-T06.md` | Atul (human project owner) |
| 2026-12-25 | RG0 | S8-T08 (partial): restore drill of staging data into a throwaway PostgreSQL and an offline multi-client worker run recorded; M2 targets chosen (A now, B for RG1, C undecided). B is a target only: no backup meeting it exists, and the new-project restore (incl. `auth`), post-restore revocation, and key escrow are open. RG1 and RG2 stay closed. | `docs/evidence/S8-T08.md`, `docs/M2_BACKUP_TARGETS_OPTIONS.md` | Atul (human project owner) |
---

## 8. Maintenance
- Update statuses in the same commit as the work that changes them, with the evidence reference.
- Each phase report lists the control and test IDs it touched.
- New threats or controls get new IDs; IDs are never reused.
