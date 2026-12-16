// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
/** #20711: useWorkflowVersions calls the three version routes and maps failures to i18n keys. */
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { HttpError } from '@autobot/ui'

const { mockCall } = vi.hoisted(() => ({ mockCall: vi.fn() }))
vi.mock('@/utils/ApiClient', () => ({ default: { call: mockCall } }))
vi.mock('@/utils/debugUtils', () => ({
  createLogger: () => ({ debug: vi.fn(), error: vi.fn(), warn: vi.fn(), info: vi.fn() }),
}))

import { useWorkflowVersions, versionErrorKey } from '@/composables/useWorkflowVersions'

const BASE = '/api/workflow-automation/workflow_versions/{workflow_id}'

describe('useWorkflowVersions', () => {
  beforeEach(() => {
    mockCall.mockReset()
  })

  it('lists versions newest first through the typed route', async () => {
    mockCall.mockResolvedValue({ versions: [{ version: 2 }, { version: 1 }], total: 2, restorable: false })
    const v = useWorkflowVersions()
    expect(await v.loadVersions('wf1')).toBe(true)
    expect(mockCall).toHaveBeenCalledWith('get', BASE, {
      path: { workflow_id: 'wf1' },
      query: { limit: 50, offset: 0 },
    })
    expect(v.versions.value.map((x) => x.version)).toEqual([2, 1])
    expect(v.total.value).toBe(2)
    expect(v.restorable.value).toBe(false)
  })

  it('a failed list is an error, never an empty list read as success', async () => {
    mockCall.mockRejectedValue(new HttpError(500))
    const v = useWorkflowVersions()
    expect(await v.loadVersions('wf1')).toBe(false)
    expect(v.errorKey.value).toBe('workflow.versions.errors.generic')
  })

  it('a failed Load more keeps the rows and total already shown and sets only the error', async () => {
    mockCall.mockResolvedValueOnce({ versions: [{ version: 2 }, { version: 1 }], total: 4, restorable: true })
    const v = useWorkflowVersions()
    await v.loadVersions('wf1')
    mockCall.mockRejectedValueOnce(new HttpError(500))
    expect(await v.loadVersions('wf1', 2)).toBe(false)
    expect(v.versions.value.map((x) => x.version)).toEqual([2, 1])
    expect(v.total.value).toBe(4)
    expect(v.errorKey.value).toBe('workflow.versions.errors.generic')
  })

  it('loads a diff between two versions', async () => {
    mockCall.mockResolvedValue({ from_version: 1, to_version: 2, added: [], removed: [], modified: [], changed_fields: {} })
    const v = useWorkflowVersions()
    expect(await v.loadDiff('wf1', 1, 2)).toBe(true)
    expect(mockCall).toHaveBeenCalledWith('get', `${BASE}/diff`, {
      path: { workflow_id: 'wf1' },
      query: { from_version: 1, to_version: 2 },
    })
    expect(v.diff.value?.to_version).toBe(2)
  })

  it('restores a version and resolves the new version number', async () => {
    mockCall.mockResolvedValue({ new_version: 5, restored_from: 2 })
    const v = useWorkflowVersions()
    expect(await v.restoreVersion('wf1', 2)).toBe(5)
    expect(mockCall).toHaveBeenCalledWith('post', `${BASE}/restore/{version}`, {
      path: { workflow_id: 'wf1', version: 2 },
    })
  })

  it('stops offering restore after a coded 409 refusal, but not after a generic failure', async () => {
    mockCall.mockResolvedValueOnce({ versions: [], total: 0, restorable: true })
    const v = useWorkflowVersions()
    await v.loadVersions('wf1')
    mockCall.mockRejectedValueOnce(new HttpError(500, '', null))
    expect(await v.restoreVersion('wf1', 2)).toBeNull()
    expect(v.restorable.value).toBe(true)
    for (const code of ['WORKFLOW_RESTORE_RUNNING', 'WORKFLOW_RESTORE_FINISHED']) {
      v.restorable.value = true
      mockCall.mockRejectedValueOnce(new HttpError(409, '', { detail: { code, message: 'any text' } }))
      expect(await v.restoreVersion('wf1', 2)).toBeNull()
      expect(v.restorable.value).toBe(false)
    }
  })

  it('restarts from the newest page when the history changed between pages', async () => {
    mockCall.mockResolvedValueOnce({ versions: [{ version: 51 }, { version: 50 }], total: 51, restorable: true })
    const v = useWorkflowVersions()
    await v.loadVersions('wf1')
    mockCall.mockResolvedValueOnce({ versions: [{ version: 1 }], total: 52, restorable: true }) // offset page, new total
    mockCall.mockResolvedValueOnce({ versions: [{ version: 52 }, { version: 51 }], total: 52, restorable: true })
    expect(await v.loadVersions('wf1', 2)).toBe(true)
    expect(mockCall).toHaveBeenLastCalledWith('get', BASE, { path: { workflow_id: 'wf1' }, query: { limit: 50, offset: 0 } })
    expect(v.versions.value.map((x) => x.version)).toEqual([52, 51])
    expect(v.total.value).toBe(52)
  })

  it('a list response that arrives after a coded refusal does not re-enable restore or clear the hint', async () => {
    mockCall.mockResolvedValueOnce({ versions: [{ version: 2 }], total: 2, restorable: true })
    const v = useWorkflowVersions()
    await v.loadVersions('wf1')
    mockCall.mockRejectedValueOnce(
      new HttpError(409, '', { detail: { code: 'WORKFLOW_RESTORE_RUNNING', message: 'x' } }),
    )
    await v.restoreVersion('wf1', 2)
    mockCall.mockResolvedValueOnce({ versions: [{ version: 1 }], total: 2, restorable: true })
    await v.loadVersions('wf1', 1)
    expect(v.restorable.value).toBe(false)
    expect(v.errorKey.value).toBe('workflow.versions.errors.running')
    v.reset()
    expect(v.restorable.value).toBe(true)
  })

  it('maps the refusal statuses to translated keys', () => {
    const coded = (code: string) => new HttpError(409, '', { detail: { code, message: 'any text' } })
    expect(versionErrorKey(coded('WORKFLOW_RESTORE_RUNNING'))).toBe('workflow.versions.errors.running')
    expect(versionErrorKey(coded('WORKFLOW_RESTORE_FINISHED'))).toBe('workflow.versions.errors.finished')
    // The English text is never parsed: an uncoded 409 is generic, whatever it says.
    expect(versionErrorKey(HttpError.withDetail(409, '', 'workflow w run is running'))).toBe(
      'workflow.versions.errors.generic',
    )
    expect(versionErrorKey(new HttpError(403))).toBe('workflow.versions.errors.forbidden')
    expect(versionErrorKey(new Error('boom'))).toBe('workflow.versions.errors.generic')
  })
})
