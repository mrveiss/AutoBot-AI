// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
//
// #17832: the conversation review is shown to exactly those the server lets list and open it:
// admin, superadmin and org_admin. No other /admin screen opens to an org_admin.

import { describe, it, expect } from 'vitest'
import { createRouter, createMemoryHistory } from 'vue-router'
import { adminRoutes, admitsOrgAdmin, resolveAdminPermissionRedirect } from '@/router/adminRoutes'
import { adminMenuItems, adminMenuItemsFor, paletteNavItems } from '@/config/navItems'

const router = createRouter({ history: createMemoryHistory(), routes: adminRoutes })
const review = router.resolve('/admin/conversations')
const users = router.resolve('/admin/users')
const signedIn = (role: string) => ({ isAuthenticated: true, isAdmin: false, currentUser: { role } })

describe('org conversation review gate (#17832)', () => {
  it('admits an org_admin to the review and to no other admin screen', () => {
    expect(resolveAdminPermissionRedirect(review, signedIn('org_admin'))).toBeNull()
    expect(admitsOrgAdmin(review, signedIn('org_admin'))).toBe(true)
    expect(resolveAdminPermissionRedirect(users, signedIn('org_admin'))).not.toBeNull()
    expect(admitsOrgAdmin(users, signedIn('org_admin'))).toBe(false)
  })

  it.each(['user', 'operator', 'readonly'])('refuses %s', (role) => {
    expect(resolveAdminPermissionRedirect(review, signedIn(role))).not.toBeNull()
    expect(adminMenuItemsFor(false, role)).toEqual([])
  })

  it('offers an org_admin the one menu entry, and an administrator all of them', () => {
    expect(adminMenuItemsFor(false, 'org_admin').map((i) => i.to)).toEqual(['/admin/conversations'])
    expect(adminMenuItemsFor(true, 'admin')).toEqual(adminMenuItems)
    const palette = paletteNavItems(false, {}, 'org_admin').map((i) => i.to)
    expect(palette).toContain('/admin/conversations')
    expect(palette).not.toContain('/admin/users')
  })
})
