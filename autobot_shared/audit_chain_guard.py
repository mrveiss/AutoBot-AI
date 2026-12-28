# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The triggers that make the database refuse a change to a chained audit row (#22004).

One SQL source for both databases: the backend's Alembic revision ``20261227_141`` and the SLM's
``migrations/add_audit_logs_guard.py`` run ``INSTALL_STATEMENTS``. A later change to this SQL reaches an
installed database only through a new migration in each of them.

Installing refuses nothing yet, apart from one rule of order (below). The guard is in effect once
``audit_chain_anchors`` holds a row of kind ``guard``, which ``services/audit/db_guard.py`` writes after a
clean verification of the whole chain. A row instead of ``ALTER TABLE ... ENABLE TRIGGER`` needs no table lock
and no ownership of the table, and it records from which row on the guard has been in effect. Then:

* ``audit_logs``: DELETE and TRUNCATE are refused, and an INSERT without ``chain_seq`` or with a ``row_hash`` or
  ``row_mac`` that is not a digest (the writer could not continue after such a row). So is every UPDATE that
  changes something, except the one the foreign keys make: ``user_id`` or ``org_id`` becoming NULL with every
  other column unchanged.
* ``audit_chain_anchors``: UPDATE, DELETE, TRUNCATE and a second genesis are refused, so the guard cannot be
  switched off with one DELETE. An anchor of another kind can still be added.

A ``guard`` row is refused at any time while there is no genesis: the genesis comes first, or it could not be
written any more.

It stops a mistaken or injected UPDATE, DELETE or TRUNCATE. It does not cover a change of the table itself
(``ALTER TABLE``, ``DROP TABLE``), and it does not stop the role that owns the tables, which can drop or disable
a trigger, nor a superuser; the hash chain is what makes such a change visible afterwards.

Plain strings and no imports: the migration runners load this without the rest of the application.
"""

from __future__ import annotations

ROWS_TABLE = "audit_logs"
ANCHORS_TABLE = "audit_chain_anchors"
#: Every trigger the guard consists of, as ``(table, trigger)``.
TRIGGERS = (
    (ROWS_TABLE, "audit_logs_guard_rows"),
    (ROWS_TABLE, "audit_logs_guard_truncate"),
    (ANCHORS_TABLE, "audit_chain_anchors_guard_rows"),
    (ANCHORS_TABLE, "audit_chain_anchors_guard_truncate"),
)

# ``search_path`` is fixed: with the caller's, a temporary table or operator could stand in for the real one.
# The columns are compared as text: ``1`` and ``1.0`` are equal in jsonb but do not have the same hash.
_ROWS_FUNCTION = """
CREATE OR REPLACE FUNCTION public.audit_logs_guard() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, public, pg_temp AS $guard$
DECLARE
    guarded boolean := EXISTS (SELECT 1 FROM public.audit_chain_anchors WHERE kind = 'guard');
BEGIN
    IF TG_OP = 'INSERT' THEN
        IF guarded AND (
            NEW.chain_seq IS NULL
            OR COALESCE(NEW.row_hash, '') !~ '^[0-9a-f]{64}$'
            OR COALESCE(NEW.row_mac, '') !~ '^[0-9a-f]{64}$'
        ) THEN
            RAISE EXCEPTION USING ERRCODE = 'insufficient_privilege',
                MESSAGE = 'audit_logs: a row without a chain entry is refused',
                HINT = 'See "Database guard" in docs/developer/AUDIT_SYSTEMS.md. Restore whole backups only.';
        END IF;
        RETURN NEW;
    END IF;
    IF TG_OP = 'UPDATE' THEN
        IF NOT guarded OR (
            (NEW.user_id IS NULL OR NEW.user_id IS NOT DISTINCT FROM OLD.user_id)
            AND (NEW.org_id IS NULL OR NEW.org_id IS NOT DISTINCT FROM OLD.org_id)
            AND CAST(to_jsonb(NEW) - 'user_id' - 'org_id' AS text) = CAST(to_jsonb(OLD) - 'user_id' - 'org_id' AS text)
        ) THEN
            RETURN NEW;
        END IF;
    ELSIF NOT guarded THEN
        RETURN OLD;
    END IF;
    RAISE EXCEPTION USING ERRCODE = 'insufficient_privilege',
        MESSAGE = 'audit_logs: ' || TG_OP || ' is refused; stored audit rows are not changed or removed',
        HINT = 'See "Database guard" in docs/developer/AUDIT_SYSTEMS.md. Restore whole backups only.';
END
$guard$
"""

_ANCHORS_FUNCTION = """
CREATE OR REPLACE FUNCTION public.audit_chain_anchors_guard() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, public, pg_temp AS $guard$
BEGIN
    IF TG_OP = 'INSERT' THEN
        IF NEW.kind = 'guard'
            AND NOT EXISTS (SELECT 1 FROM public.audit_chain_anchors WHERE kind = 'genesis') THEN
            RAISE EXCEPTION USING ERRCODE = 'object_not_in_prerequisite_state',
                MESSAGE = 'audit_chain_anchors: a guard is refused before the chain has its genesis';
        END IF;
        IF NEW.kind <> 'genesis' THEN
            RETURN NEW;
        END IF;
    END IF;
    IF EXISTS (SELECT 1 FROM public.audit_chain_anchors WHERE kind = 'guard') THEN
        RAISE EXCEPTION USING ERRCODE = 'insufficient_privilege',
            MESSAGE = 'audit_chain_anchors: ' || TG_OP || ' is refused; the anchors of the audit chain are kept',
            HINT = 'See "Database guard" in docs/developer/AUDIT_SYSTEMS.md. Restore whole backups only.';
    END IF;
    IF TG_OP IN ('INSERT', 'UPDATE') THEN
        RETURN NEW;
    END IF;
    RETURN OLD;
END
$guard$
"""

# Creating a trigger locks out writers, so one that is there already is left alone.
_CREATE_TRIGGERS = """
DO $install$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_trigger
                   WHERE tgrelid = to_regclass('public.audit_logs') AND tgname = 'audit_logs_guard_rows') THEN
        CREATE TRIGGER audit_logs_guard_rows BEFORE INSERT OR UPDATE OR DELETE ON public.audit_logs
            FOR EACH ROW EXECUTE FUNCTION public.audit_logs_guard();
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_trigger
                   WHERE tgrelid = to_regclass('public.audit_logs') AND tgname = 'audit_logs_guard_truncate') THEN
        CREATE TRIGGER audit_logs_guard_truncate BEFORE TRUNCATE ON public.audit_logs
            FOR EACH STATEMENT EXECUTE FUNCTION public.audit_logs_guard();
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_trigger
                   WHERE tgrelid = to_regclass('public.audit_chain_anchors')
                   AND tgname = 'audit_chain_anchors_guard_rows') THEN
        CREATE TRIGGER audit_chain_anchors_guard_rows
            BEFORE INSERT OR UPDATE OR DELETE ON public.audit_chain_anchors
            FOR EACH ROW EXECUTE FUNCTION public.audit_chain_anchors_guard();
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_trigger
                   WHERE tgrelid = to_regclass('public.audit_chain_anchors')
                   AND tgname = 'audit_chain_anchors_guard_truncate') THEN
        CREATE TRIGGER audit_chain_anchors_guard_truncate BEFORE TRUNCATE ON public.audit_chain_anchors
            FOR EACH STATEMENT EXECUTE FUNCTION public.audit_chain_anchors_guard();
    END IF;
END
$install$
"""

#: Run in this order, one statement per call; safe to run again. No stored row is changed.
INSTALL_STATEMENTS = (_ROWS_FUNCTION, _ANCHORS_FUNCTION, _CREATE_TRIGGERS)
