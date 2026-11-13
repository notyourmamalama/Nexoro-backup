# Nexoro Phase 2: identity and authorization contract (FROZEN)

Status: **frozen on the `phase2/integration` branch, 2026-11-13.** Authority: this file is a Phase 2
decision record. Where it differs from `DECISIONS.md` or `SECURITY_PLAN.md`, **those win**, and this
file narrows rather than changes them. It modifies no Phase 1 document and no Phase 1 security
implementation. `main` stays at `a5a53fb` until the project director decides otherwise after the C2
verification.

## 1. Product-owner decisions (2026-11-13)

1. Authentication is invite-only. No public self-registration.
2. Each agency has a separate, private workspace. Agency data never leaks across tenants.
3. Agency owners should eventually invite employees and collaborators into their own agency.
4. A user may belong to several agencies with one account, with separate permissions in each.
5. Three initial roles: **Owner** (full agency control), **Member** (permitted operational access),
   **Viewer** (read-only).
6. Platform administrators manage Nexoro itself, **not automatically every agency's data**.
   Exceptional support access must be explicitly authorized and audited.
7. Removing or suspending a member revokes access on subsequent requests.
8. Record important security and administrative actions (invitations, role changes, member removals,
   exceptional platform-admin access). Never log credentials, tokens or secrets.
9. MFA for platform administrators before production launch.
10. Secure Supabase SSR cookie-based sessions.

The M0.6 contract and the three identity endpoints below are approved subject to these rules.

## 2. Frozen files

| File | Content |
|---|---|
| `backend/app/core/security/contracts.py` | Types, Protocols, exceptions, error responses, context derivations |
| `backend/app/schemas/identity.py` | Response models of the three endpoints |
| `contracts/phase2/*.json` | Example payloads (three responses, three error bodies) |
| `contracts/phase2/FREEZE.sha256` | SHA-256 of every frozen file (the freeze marker) |
| `backend/tests/test_contract_phase2.py` | Contract tests, including the freeze check |

**Change control:** only the project director's written amendment changes a frozen file, with a new
freeze marker. Workers never edit them; a worker that finds a defect stops and reports.

## 3. Contract rules

- No authorization data comes from a token claim, header or request body (AUTH-C3, TEN-C2).
  `VerifiedToken` has no role, email or metadata field.
- Every Protocol method is a plain synchronous `def`.
- Platform-admin power cannot leak into tenant routes: `TenantPrincipal` and `AdminPrincipal` are
  different types. The tenant-context kind comes from the principal type, never from a flag.
- No cross-request caching of user, membership or tenant status. This is what makes removal and
  suspension take effect on the next request (rule 7).
- Non-member, inactive membership, suspended tenant and nonexistent tenant are indistinguishable (404).
- Error bodies are identical for every route: 401 `Not authenticated` (with `WWW-Authenticate:
  Bearer`), 403 `Forbidden`, 404 `Not Found`.
- Audit metadata keys that look like secrets are refused (rule 8).

## 4. Permission matrix (Phase 2)

| Permission | owner | member | viewer | platform_admin |
|---|---|---|---|---|
| `tenant.read` (client route) | yes | yes | yes | **no**, unless also a member (then acts as that role) |
| Admin guard (`/api/v1/admin/*`) | no | no | no | yes (from `users.is_platform_admin` only) |

No other permission exists in Phase 2. Role-matrix tests use a test-only second permission.

## 5. Endpoints (bearer token; no request bodies)

| Endpoint | Auth | 200 body (model) | Errors |
|---|---|---|---|
| `GET /api/v1/me` | any active user | `MeResponse`: own id, `is_platform_admin`, own active memberships | 401 |
| `GET /api/v1/client/tenants/{tenant_id}/me` | active membership + `tenant.read` | `TenantMeResponse` | 401, 404, 403 |
| `GET /api/v1/admin/me` | platform admin | `AdminMeResponse` | 401, 403 |

The path `tenant_id` is only a selector; the returned tenant comes from the verified membership.
Never returned: tokens or claims, key ids, email or display name, `is_active`, other users, other
tenants or their names, membership status values, internal identifiers, stack traces, SQL or
database errors.

## 6. Conflicts between the product decisions and the earlier design, and how they are handled

| Product rule | Existing design | Handling |
|---|---|---|
| 6: admins do not automatically see agency data; support access is explicit and audited | `ARCHITECTURE_PROPOSAL.md` §5.2 ("across all tenants") and `DECISIONS.md` S3 (`admin_tenant` needs only the admin flag, verified inside PostgreSQL) | **No `admin_tenant` derivation exists in this contract.** Requiring explicit authorization needs an extra condition in the S3 verifier, a Phase 1 security design change: tracked as **DS-14**. Not changed here. |
| 3: owners invite into their own agency | `DECISIONS.md` D6 and AUTH-C7 (accounts created from Master Studio) | Out of the current scope. Tracked as **F-INV**; needs a D6 amendment, a new permission, audit events and rate limits. |
| 10: Supabase SSR cookie sessions | `ARCHITECTURE_PROPOSAL.md` §3 and AUTH-C8 (bearer token from the browser to FastAPI) | The backend contract is unchanged (it always receives `Authorization: Bearer`). How the token is attached is open: **DS-7b**. |
| 9: MFA before production launch | `SECURITY_PLAN.md` AUTH-C9 (before RG1) | The earlier rule is stricter and stays. The MFA design is a separate milestone. |

## 7. Tracked follow-ups and dependencies (not part of this task)

| ID | Item | Required before |
|---|---|---|
| **F-INV** | Invitation and member-management workflows (invite, role change, suspend, remove), with audit events and rate limits | **Real agency onboarding** |
| **DS-1** | Principal lookup under RLS. **Implemented** (2026-11-13): `DECISIONS.md` S3a, migration `ds1_0001`, `app.db.directories`, amended bootstrap; exercised on a local PostgreSQL 17.12; application wiring present but disabled (`create_app(directories=...)`, no approved credential or key source). **Not verified on Supabase** (`docs/DS1_SUPABASE_COMPATIBILITY.md`; approval request `docs/DS1_BOOTSTRAP_APPROVAL.md`): V11, V14 (event triggers) and the pooler part of V15 remain, and the amended bootstrap needs a refreshed approval before it is applied | Real-database authentication |
| **DS-1b** | `users` active field; membership statuses (active, pending, suspended, revoked) | Stage 1.3 table design |
| **DS-5** | The Python signed-context signer stays in Stage 1.4 | Stage 1.4 |
| **DS-7b** | Browser-direct bearer versus server-side attachment of the token | Frontend work |
| **DS-9** | Admin MFA design and ownership | RG1 |
| **DS-14** | Explicit, audited platform-admin support access (amends S3) | Any admin-on-tenant feature |

Other open decisions from M0.6 (DS-2b, DS-6, DS-8, DS-11, DS-12, DS-13) are unchanged.

## 8. Freeze marker

The marker is `contracts/phase2/FREEZE.sha256` plus the commit that adds it. The contract tests fail
if a frozen file differs from its recorded hash.
