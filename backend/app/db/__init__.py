"""Database access layer: settings, URL validation, engine/session factories and the test guard.

Stage 1.1 provides plumbing only. No roles, schemas, tables, RLS or signed tenant context exist yet.
The engine here connects as the Supabase ``postgres`` role, which has ``BYPASSRLS``: it is for
migrations and bootstrap only and must **never** carry application traffic (DECISIONS S1.3).
"""
