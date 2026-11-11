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
- **Committed to the repository** (director decision, 2026-11-10). It is a public CA certificate
  with no private key, so committing it is safe, and it lets fresh checkouts verify TLS without a
  separate download.

## Verification before first use

1. Confirm the file starts with `-----BEGIN CERTIFICATE-----`.
2. Record its SHA-256 fingerprint and expiry date here (fingerprint, not the file contents):

   | File | Subject | SHA-256 fingerprint | Not before | Not after | Recorded |
   |---|---|---|---|---|---|
   | `certs/supabase-ca.crt` | `CN=Supabase Root 2021 CA, O=Supabase Inc` (self-signed root, `CA:TRUE`) | `80:70:25:AD:50:D4:ED:21:9D:2C:9C:7D:29:9C:00:4F:82:4E:B0:0C:F7:F6:5A:FE:F6:07:D0:7B:72:E6:CA:FA` | 2021-04-28 | **2031-04-26** | 2026-11-10 |

   **How it was verified (2026-11-10, offline):**
   - Python's `ssl` module loads it as one CA certificate.
   - The file contains no private key.
   - It is currently valid.
   - The engine's own certificate check accepts it at the default path.

   **Not yet verified:** a live `verify-full` connection through the shared pooler (DBT-T5, Stage
   1.2).

3. One file is used for both projects. This is the Supabase root CA, so `nexoro-dev` and
   `nexoro-test` are expected to use the same certificate. If either dashboard ever provides a
   different fingerprint, store separate files as described above.

## Rotation

- **Monitor the expiry: this certificate expires on 2031-04-26.** It must be rotated before then.
  Plan the rotation no later than **2030-10-26** (six months ahead) and track it as an operational
  reminder.
- Supabase may rotate its root certificate earlier. Re-download it from the dashboard when Supabase
  announces a change, and in any case **before the recorded expiry date**.
- After any rotation, confirm the new file's fingerprint against the dashboard download and update
  the table above.
- On rotation: replace the file, update the fingerprint table, and run the connection checks again.
  A verification failure after a rotation is expected until the new file is in place; the fix is
  always a new certificate, **never** a weaker `sslmode`.

## `unrelated-test-ca.pem` (wrong-CA probe only)

- **Purpose:** the Stage 1.2b TLS check (DBT-T5) proves that a connection is **refused** when the
  server certificate is checked against a CA that is not Supabase's. This file is that wrong CA. It
  is never used to trust anything.
- **What it is:** a public, self-signed test CA certificate generated for Nexoro's tests. Its
  private key was discarded when it was generated, so no certificate can ever be issued by it. It is
  not a secret.
- **Why it lives here:** production code (`app/db/tls_probe.py`) must not depend on the `tests/`
  tree. The file is byte-identical to `tests/fixtures/synthetic-ca.pem`; a test enforces this, and
  that it contains no private key and shares no certificate with `supabase-ca.crt`.
