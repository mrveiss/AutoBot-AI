// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// #24369: entries that arrive after the list was mounted make its container taller with no window resize.

import { afterEach, describe, expect, it, vi } from 'vitest'
import { defineComponent, h, nextTick, ref } from 'vue'
import { mount } from '@vue/test-utils'
import { useVirtualList } from '../useVirtualList'

const ROW_PX = 50
const MAX_HEIGHT_PX = 600

const observed = new Map<Element, () => void>()

class ControlledResizeObserver {
  constructor(private readonly notify: () => void) {}
  observe(element: Element) {
    observed.set(element, this.notify)
  }
  unobserve(element: Element) {
    observed.delete(element)
  }
  disconnect() {
    observed.clear()
  }
}

/** A list in a `max-height` container, which therefore grows with its entries up to that height. */
function mountList() {
  const items = ref<{ id: number }[]>([])
  const Host = defineComponent({
    setup() {
      const { containerRef, visibleItems, totalHeight } = useVirtualList(items, ROW_PX, 2)
      return () =>
        h('div', { ref: containerRef }, visibleItems.value.map((row) => h('p', { key: row.data.id }, `${totalHeight.value}`)))
    },
  })
  const wrapper = mount(Host)
  const height = () => Math.min(MAX_HEIGHT_PX, items.value.length * ROW_PX)
  Object.defineProperty(wrapper.element, 'clientHeight', { get: height })
  return { wrapper, items }
}

describe('useVirtualList with entries that arrive after mounting (#24369)', () => {
  afterEach(() => {
    observed.clear()
    vi.unstubAllGlobals()
  })

  it('draws every row in view once its container has grown', async () => {
    vi.stubGlobal('ResizeObserver', ControlledResizeObserver)
    const { wrapper, items } = mountList()
    await nextTick()

    items.value = Array.from({ length: 100 }, (_, id) => ({ id }))
    await nextTick()
    observed.get(wrapper.element)?.()
    await nextTick()

    expect(wrapper.findAll('p').length).toBeGreaterThanOrEqual(MAX_HEIGHT_PX / ROW_PX)
    expect(wrapper.findAll('p').length).toBeLessThan(items.value.length)
  })

  it('starts at the top again when its container was removed and made again', async () => {
    vi.stubGlobal('ResizeObserver', ControlledResizeObserver)
    const shown = ref(true)
    const items = ref(Array.from({ length: 100 }, (_, id) => ({ id })))
    const Host = defineComponent({
      setup() {
        const { containerRef, visibleItems } = useVirtualList(items, ROW_PX, 2)
        const rows = () => visibleItems.value.map((row) => h('p', { key: row.data.id }, `${row.data.id}`))
        return () => h('section', shown.value ? [h('div', { ref: containerRef }, rows())] : [])
      },
    })
    const wrapper = mount(Host)
    await nextTick()
    const container = wrapper.get('div').element
    Object.defineProperty(container, 'scrollTop', { value: 2000 })
    container.dispatchEvent(new Event('scroll'))
    await vi.waitFor(() => expect(wrapper.get('p').text()).not.toBe('0'))

    shown.value = false
    await nextTick()
    shown.value = true
    await vi.waitFor(() => expect(wrapper.get('p').text()).toBe('0'))
  })

  it('scrolls its container to the top when most entries are filtered away', async () => {
    vi.stubGlobal('ResizeObserver', ControlledResizeObserver)
    const { wrapper, items } = mountList()
    items.value = Array.from({ length: 100 }, (_, id) => ({ id }))
    await nextTick()
    Object.defineProperty(wrapper.element, 'scrollTop', { value: 2000, writable: true })
    wrapper.element.dispatchEvent(new Event('scroll'))
    await nextTick()

    items.value = items.value.slice(0, 10)
    await nextTick()

    expect(wrapper.element.scrollTop).toBe(0)
    expect(wrapper.findAll('p').length).toBeGreaterThan(0)
  })

  it('stops observing when the list is unmounted', async () => {
    vi.stubGlobal('ResizeObserver', ControlledResizeObserver)
    const { wrapper } = mountList()
    await nextTick()
    expect(observed.size).toBe(1)

    wrapper.unmount()
    expect(observed.size).toBe(0)
  })
})
