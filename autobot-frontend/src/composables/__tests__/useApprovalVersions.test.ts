// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/** What counts as changed content, and when the notice to reload the page ends (#23882). */
import { effectScope, nextTick, ref } from 'vue'
import { describe, expect, it } from 'vitest'
import { useApprovalVersions, useReloadNotice } from '../useApprovalVersions'

interface Row {
  id: string
  content_version?: string | null
  payload?: Record<string, unknown>
}

function within<T>(make: () => T): T {
  const made = effectScope().run(make)
  if (made === undefined) throw new Error('the scope did not run')
  return made
}

describe('changedFields', () => {
  it.each([
    ['added', { reason: 'review' }, { reason: 'review', target: null }],
    ['removed', { reason: 'review', target: null }, { reason: 'review' }],
  ])('sees a key with the value null that was %s', async (_name, before, after) => {
    const rows = ref<Row[]>([{ id: 'a1', payload: before }])
    const versions = within(() => useApprovalVersions(() => rows.value))
    rows.value = [{ id: 'a1', payload: after }]
    await nextTick()
    expect(versions.changedFields(rows.value[0])).toEqual(['payload.target'])
    expect(versions.changed(rows.value[0])).toBe(true)
  })

  it('does not see another order of the same keys', async () => {
    const rows = ref<Row[]>([{ id: 'a1', payload: { reason: 'review', target: null } }])
    const versions = within(() => useApprovalVersions(() => rows.value))
    rows.value = [{ id: 'a1', payload: { target: null, reason: 'review' } }]
    await nextTick()
    expect(versions.changed(rows.value[0])).toBe(false)
  })
})

describe('useReloadNotice', () => {
  it('ends for each request when its row has a version again or has left the list', async () => {
    const rows = ref<Row[]>([{ id: 'a1' }, { id: 'a2' }])
    const { needReload, reloadNeeded } = within(() => useReloadNotice(() => rows.value))
    expect(reloadNeeded.value).toBe(false)
    needReload('a1')
    needReload('a2')
    rows.value = [{ id: 'a1', content_version: 'v1' }, { id: 'a2' }]
    await nextTick()
    expect(reloadNeeded.value).toBe(true)
    rows.value = [{ id: 'a1', content_version: 'v1' }]
    await nextTick()
    expect(reloadNeeded.value).toBe(false)
  })

  it('stays while the same row comes again without a version', async () => {
    const rows = ref<Row[]>([{ id: 'a1' }])
    const { needReload, reloadNeeded } = within(() => useReloadNotice(() => rows.value))
    needReload('a1')
    rows.value = [{ id: 'a1' }]
    await nextTick()
    expect(reloadNeeded.value).toBe(true)
  })
})
