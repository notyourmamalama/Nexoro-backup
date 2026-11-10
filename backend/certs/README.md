# TLS root certificate for Supabase (verify-full)

The backend connects to Supabase PostgreSQL with `sslmode=verify-full` only, a minimum of TLS 1.2,
and GSSAPI encryption disabled. There is no option to weaken it.
- If the certificate below is missing, cannot be parsed by Python's `ssl` module, or contains no
  CA certificate, the engine refuses to build (`DatabaseConfigError`).
- 15 libpq environment variables that could change TLS or routing are refused. The full list, the
  reason for each, and which ones Nexoro already enforces explicitly are in
  [`docs/SECURITY_PLAN.md`](../../docs/SECURITY_PLAN.md) §4.13.

TLS can never be silently downgraded.

## Provenance

- **Source:** the Supabase dashboard of each project → **Database Settings**
  (`https://supabase.com/dashboard/project/<ref>/database/settings`) → **SSL Configuration** →
  download the server root certificate. Supabase documents this as the certificate to use with
  `sslrootcert` for `verify-full`, including through the shared pooler.
- **Who downloads it:** the project owner, from the dashboard. Never from a third-party site, a chat,
  or an email.
- **What it is:** a **public CA certificate**, not a secret. It contains no private key.

## Where it goes

- Default path: `backend/certs/supabase-ca.crt` (setting `DATABASE_SSL_ROOT_CERT`; relative paths
  resolve against `backend/`).
- If `nexoro-dev` and `nexoro-test` provide **different** certificates, store both (e.g.
  `certs/supabase-ca-dev.crt`, `certs/supabase-ca-test.crt`) and set `DATABASE_SSL_ROOT_CERT` in
  each env file.
- Whether to commit the file is a director decision. It is public, so committing it is safe; until
  that decision, it is simply not present in the repository.

## Verification before first use

1. Confirm the file starts with `-----BEGIN CERTIFICATE-----`.
2. Record its SHA-256 fingerprint and expiry date here (fingerprint, not the file contents):

   | Project | File | SHA-256 fingerprint | Not after | Recorded |
   |---|---|---|---|---|
   | nexoro-dev | — | — | — | — |
   | nexoro-test | — | — | — | — |

3. If dev and test show the same fingerprint, a single file may serve both.

## Rotation

- Supabase may rotate its root certificate. Re-download it from the dashboard when Supabase
  announces a change, and in any case **before the recorded expiry date**.
- On rotation: replace the file, update the fingerprint table, and run the connection checks again.
  A verification failure after a rotation is expected until the new file is in place; the fix is
  always a new certificate, **never** a weaker `sslmode`.
