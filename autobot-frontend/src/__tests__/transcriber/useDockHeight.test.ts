// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
/** The player's height is what keeps a focused row from ending up under it (#23668). */
import { describe, it, expect, vi, afterEach } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { defineComponent, h, ref, type Ref } from 'vue'
import { useDockHeight } from '@/composables/transcriber/useDockHeight'

describe('useDockHeight', () => {
  afterEach(() => {
    vi.unstubAllGlobals()
  })

  it('follows the dock as it grows and lets go of it on unmount', async () => {
    let resized = () => {}
    const disconnect = vi.fn()
    vi.stubGlobal('ResizeObserver', class {
      constructor(callback: () => void) { resized = callback }
      observe = vi.fn()
      disconnect = disconnect
    })
    let size = 120
    const element = document.createElement('div')
    Object.defineProperty(element, 'offsetHeight', { get: () => size })
    const dock = ref<HTMLElement | null>(null)
    let height!: Ref<number>
    const wrapper = mount(defineComponent({ setup() { height = useDockHeight(dock); return () => h('div') } }))

    dock.value = element
    await flushPromises()
    expect(height.value).toBe(120)
    size = 400
    resized()
    expect(height.value).toBe(400)
    wrapper.unmount()
    expect(disconnect).toHaveBeenCalled()
  })
})
