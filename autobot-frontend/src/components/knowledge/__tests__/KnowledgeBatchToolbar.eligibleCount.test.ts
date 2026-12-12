// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
/**
 * KnowledgeBatchToolbar's eligible-count note is bound to vectorizableIds through
 * useKnowledgeBrowserSelection().eligibleCount (#22851: the retired BatchSelectionToolbar
 * carried this case; nothing else tested the binding).
 */
import { describe, it, expect } from 'vitest'
import { defineComponent, h, ref } from 'vue'
import { mount } from '@vue/test-utils'
import KnowledgeBatchToolbar from '../KnowledgeBatchToolbar.vue'
import { useKnowledgeBrowserSelection } from '@/composables/knowledge/useKnowledgeBrowserSelection'

type Status = 'pending' | 'vectorized' | 'failed'

const passthrough = (tag: string) => defineComponent({ render() { return h(tag, this.$slots.default?.({ describedby: '' })) } })

function mountToolbar(selected: string[], states: Record<string, Status>) {
  const vec = {
    selectedDocumentsList: ref(new Set(selected)),
    documentStates: ref(new Map(Object.entries(states).map(([id, status]) => [id, { status }]))),
  }
  const { eligibleCount } = useKnowledgeBrowserSelection(vec as never)
  const wrapper = mount(
    defineComponent({
      render: () => h(KnowledgeBatchToolbar, {
        hasSelection: true,
        selectionCount: selected.length,
        canVectorize: true,
        eligibleCount: eligibleCount.value,
      }),
    }),
    {
      global: {
        mocks: { $t: (key: string, p?: { count?: number }) => `${key}:${p?.count ?? ''}` },
        stubs: { BaseButton: passthrough('button'), BaseTooltip: passthrough('div') },
      },
    },
  )
  return { wrapper, eligibleCount }
}

describe('KnowledgeBatchToolbar eligible-count note', () => {
  it('shows the count of not-yet-vectorized documents when it is below the selection', () => {
    const { wrapper, eligibleCount } = mountToolbar(['a', 'b', 'c'], { a: 'vectorized', b: 'pending' })
    expect(eligibleCount.value).toBe(2)
    expect(wrapper.find('.batch-eligible').text()).toBe('knowledge.batchSelection.eligible:2')
  })

  it('hides the note when every selected document is eligible', () => {
    const { wrapper, eligibleCount } = mountToolbar(['a', 'b'], { a: 'failed' })
    expect(eligibleCount.value).toBe(2)
    expect(wrapper.find('.batch-eligible').exists()).toBe(false)
  })
})
