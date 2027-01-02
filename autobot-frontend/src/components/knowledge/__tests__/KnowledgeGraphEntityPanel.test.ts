// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/** #17612: the selected node's relationships and summaries, each with loading, empty and unreadable words. */
import { describe, it, expect, beforeEach, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import KnowledgeGraphEntityPanel from '../KnowledgeGraphEntityPanel.vue'

const source = vi.hoisted(() => ({ relationships: vi.fn(), summaries: vi.fn(), branch: vi.fn() }))
vi.mock('@/composables/knowledge/extractedGraphSource', () => ({
  readRelationships: source.relationships,
  readDocumentSummaries: source.summaries,
  readSummaryBranch: source.branch,
}))

const node = (id: string, metadata?: Record<string, unknown>) => ({
  id,
  name: `name of ${id}`,
  type: 'concept',
  observations: [],
  metadata,
})
const picked = node('e1', { extracted: true, documentId: 'doc-1' })
const link = { from: 'e1', to: 'e2', type: 'uses' }

const panel = (entity = picked, relations: (typeof link)[] = []) =>
  mount(KnowledgeGraphEntityPanel, {
    props: { entity, relations, entities: [picked, node('e2')] },
    global: { mocks: { $t: (key: string) => key }, stubs: { Icon: true } },
  })

beforeEach(() => {
  source.relationships.mockReset().mockResolvedValue([])
  source.summaries.mockReset().mockResolvedValue([])
  source.branch.mockReset()
})

describe('KnowledgeGraphEntityPanel', () => {
  it('says loading, then lists the relationships as buttons that navigate', async () => {
    source.relationships.mockResolvedValue([link])
    const wrapper = panel()
    expect(wrapper.text()).toContain('knowledge.graph.panel.loadingRelations')
    await flushPromises()

    const row = wrapper.find('.relations-list button')
    expect(row.text()).toContain('name of e2')
    await row.trigger('click')
    expect(wrapper.emitted('navigate')).toEqual([[link]])
  })

  it('says nothing is stored and could-not-be-read with different words', async () => {
    const empty = panel()
    await flushPromises()
    expect(empty.text()).toContain('knowledge.graph.panel.noRelations')
    expect(empty.text()).toContain('knowledge.graph.panel.noSummaries')

    source.relationships.mockRejectedValue(new Error('down'))
    source.summaries.mockRejectedValue(new Error('down'))
    const unread = panel()
    await flushPromises()
    expect(unread.text()).toContain('knowledge.graph.panel.relationsUnreadable')
    expect(unread.text()).toContain('knowledge.graph.panel.summariesUnreadable')
    expect(unread.text()).not.toContain('knowledge.graph.panel.noRelations')
  })

  it('drills from a summary of the source into the finer ones, and back', async () => {
    source.summaries.mockResolvedValue([{ id: 's1', content: 'whole' }])
    source.branch.mockResolvedValue({
      summary: { id: 's1', content: 'whole' },
      children: [{ id: 's2', content: 'finer' }],
    })
    const wrapper = panel()
    await flushPromises()
    expect(source.summaries).toHaveBeenCalledWith('doc-1')

    await wrapper.find('.summaries').find('.relations-list button').trigger('click')
    await flushPromises()
    expect(source.branch).toHaveBeenCalledWith('s1')
    expect(wrapper.find('.summaries').text()).toContain('finer')

    await wrapper.find('.summary-back').trigger('click')
    await flushPromises()
    expect(wrapper.find('.summaries').text()).not.toContain('finer')
  })

  it('reads again when a reload hands in a new object for the same entity', async () => {
    const wrapper = panel()
    await flushPromises()

    await wrapper.setProps({ entity: { ...picked } })
    await flushPromises()

    expect(source.relationships).toHaveBeenCalledTimes(2)
  })

  it('shows another node’s links from the graph and reads nothing for it', async () => {
    const wrapper = panel(node('e1'), [link])
    await flushPromises()

    expect(wrapper.find('.relations-list button').text()).toContain('name of e2')
    expect(wrapper.find('.summaries').exists()).toBe(false)
    expect(source.relationships).not.toHaveBeenCalled()
  })
})
