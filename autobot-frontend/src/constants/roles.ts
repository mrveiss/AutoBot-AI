// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
/**
 * Canonical admin-role predicate (#14937).
 *
 * `autobot_shared/auth/permissions.py::is_admin_role()` is the backend source
 * of truth: a role is administrative when it is `admin` OR `superadmin`.
 * `superadmin` carries no granular ROLE_PERMISSIONS entries by design — it is
 * an administrative *predicate*, not a permission grant — so a hand-rolled
 * `role === 'admin'` check on the frontend silently rejects it. That bug
 * class was fixed on the backend by `is_admin_role()`; this is the frontend
 * equivalent, so there is exactly one place that answers "is this role an
 * administrator" instead of a per-file `=== 'admin'` comparison.
 *
 * Both lists below are checked against the generated canonical `Role` (#14937):
 * a member the backend vocabulary does not carry fails to compile.
 */

import { ROLE_PRIORITY, type Role } from '@/types/_generated/workflow'

export const ADMIN_ROLES = ['admin', 'superadmin'] as const satisfies readonly Role[]

export type AdminRole = (typeof ADMIN_ROLES)[number]

/**
 * The highest administrative role (#19125). Platform-wide actions are gated on it
 * alone on the backend with `require_role(Role.SUPERADMIN)` -- e.g. revoking the
 * LLM sign-in token every org may share (#19241).
 */
export const SUPERADMIN_ROLE = 'superadmin' as const satisfies Role

export function isSuperadminRole(role: string | null | undefined): boolean {
  return role === SUPERADMIN_ROLE
}

/**
 * The roles an administrator may assign in the UI (#14937). `superadmin` is not offered:
 * `set_user_role` is guarded by `require_platform_admin`, so it would let an admin grant
 * a role above their own. `admin` is not offered either (#20670): the role route writes
 * permission rows only and never changes platform admin status, which has its own route,
 * `PUT /users/{id}/admin`, and its own control. The backend's `RoleUpdateRequest` still
 * accepts `admin`, as a permission role.
 */
export const ASSIGNABLE_ROLES = ['user', 'readonly'] as const satisfies readonly Role[]

/** The role a user record without one is treated as -- the least-privileged named role an account is created with. */
export const DEFAULT_ROLE: Role = 'user'

export function isAssignableRole(role: string): boolean {
  return (ASSIGNABLE_ROLES as readonly string[]).includes(role)
}

/** Mirrors `is_admin_role()` — true for every administrative role, case-insensitively. */
export function isAdminRole(role: string | null | undefined): boolean {
  if (!role) return false
  return (ADMIN_ROLES as readonly string[]).includes(role.toLowerCase())
}

/**
 * The organization-level role the backend's org checks accept beside the administrative ones (#17832).
 * It is a string those checks compare, not a member of the platform `Role`.
 */
export const ORG_ADMIN_ROLE = 'org_admin'

/** Whom the server lets list and open an organization's conversations: an administrative role, or `org_admin`. */
export function mayReviewOrgConversations(role: string | null | undefined): boolean {
  return isAdminRole(role) || role === ORG_ADMIN_ROLE
}

/**
 * Role rank: the backend's authoritative ordering, generated from
 * `autobot_shared/auth/permissions.py::_ROLE_META` priorities (#16244, #16491)
 * rather than hand-copied, so a priority changed there reaches this guard with
 * the next regeneration. `superadmin` ranks above `admin` for the reason
 * `_ROLE_META`'s own comment gives: it is administrative at every gate that
 * admits `admin`, and a lower rank would sort the most privileged role below
 * `readonly`.
 *
 * UI ROUTING ONLY — this never grants access the backend refuses. It backs
 * `meta.minRole`'s router guard alone; every actual permission decision
 * still goes through the backend's own gates.
 */
export const ROLE_RANK: Readonly<Record<Role, number>> = ROLE_PRIORITY

/** True when `role` meets or exceeds `minRole` in the ranking above. Unknown/missing `role` never meets any `minRole`. */
export function meetsMinRole(role: string | null | undefined, minRole: Role): boolean {
  if (!role || !Object.hasOwn(ROLE_RANK, role)) return false
  return ROLE_RANK[role as Role] >= ROLE_RANK[minRole]
}
