// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// #23167: the analytics page is not a Company OS surface, so the project-label request names the selected company
// explicitly and is not sent without one.
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { nextTick, reactive, ref } from 'vue'

const h = vi.hoisted(() => ({ get: vi.fn(), company: { value: 'co-1' } }))
vi.mock('@/plugins/api', () => ({ useApiClient: () => ({ get: h.get }) }))
vi.mock('@/utils/orgContext', () => ({
  getSelectedCompanyId: () => h.company.value,
  orgScope: (id: string) => ({ headers: { 'X-Organization-Id': id } }),
}))

import { useProjectRepoLabels } from '../useProjectRepoLabels'

beforeEach(() => {
  h.get.mockReset().mockResolvedValue([
    { id: 'p1', name: 'Alpha', code_source_id: 's1' },
    { id: 'p2', name: 'Beta', code_source_id: null },
  ])
  h.company = reactive({ value: 'co-1' })
})

describe('useProjectRepoLabels', () => {
  it('names the selected company on the request and maps code source id to project name', async () => {
    const source = ref<{ id: string } | null>({ id: 's1' })
    const { codeSourceProjectMap, selectedSourceProject, loadProjectRepoMap } = useProjectRepoLabels(source)
    await loadProjectRepoMap()
    expect(h.get).toHaveBeenCalledWith('/api/llc/projects/with-repos', { headers: { 'X-Organization-Id': 'co-1' } })
    expect(codeSourceProjectMap.value).toEqual({ s1: 'Alpha' }) // a project without a code source is not mapped
    expect(selectedSourceProject.value).toBe('Alpha')
    source.value = { id: 'other' }
    expect(selectedSourceProject.value).toBeNull()
    source.value = null
    expect(selectedSourceProject.value).toBeNull()
  })

  it('requests nothing without a selected company', async () => {
    h.company.value = ''
    const { codeSourceProjectMap, loadProjectRepoMap } = useProjectRepoLabels(ref(null))
    await loadProjectRepoMap()
    expect(h.get).not.toHaveBeenCalled()
    expect(codeSourceProjectMap.value).toEqual({})
  })

  it('keeps the labels it has when the request fails', async () => {
    const { codeSourceProjectMap, loadProjectRepoMap } = useProjectRepoLabels(ref(null))
    await loadProjectRepoMap()
    h.get.mockRejectedValue(new Error('down'))
    await loadProjectRepoMap()
    expect(codeSourceProjectMap.value).toEqual({ s1: 'Alpha' })
  })

  it('clears the labels of the previous company when another is selected (#24005)', async () => {
    const { codeSourceProjectMap, loadProjectRepoMap } = useProjectRepoLabels(ref(null))
    await loadProjectRepoMap()
    h.company.value = 'co-2'
    await nextTick()
    expect(codeSourceProjectMap.value).toEqual({})
  })

  it('drops an answer that arrives after another company was selected (#24005)', async () => {
    let answer: (items: unknown) => void = () => {}
    h.get.mockReturnValue(new Promise((resolve) => (answer = resolve)))
    const { codeSourceProjectMap, loadProjectRepoMap } = useProjectRepoLabels(ref(null))
    const loading = loadProjectRepoMap()
    h.company.value = 'co-2'
    answer([{ id: 'p1', name: 'Alpha', code_source_id: 's1' }])
    await loading
    expect(codeSourceProjectMap.value).toEqual({})
  })
})
